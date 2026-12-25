#!/usr/bin/env python3
"""Compare offline Lite and Core migration sources. Never applies or approves a migration."""

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


MAX_SNAPSHOT_BYTES = 16 * 1024
COUNT_FIELDS = (
    "billing_events",
    "distinct_billing_events",
    "fingerprint_conflicts",
    "pending_settlements",
    "lite_writers",
    "core_writers",
)
FLAG_FIELDS = (
    "writer_fencing_verified",
    "rollback_read_verified",
    "rollback_write_verified",
)
SNAPSHOT_FIELDS = {"schema_version", "kind", *COUNT_FIELDS, *FLAG_FIELDS}
ATTESTATION_FIELDS = {
    "source_snapshot_verified",
    "original_ids_verified",
    "time_watermarks_verified",
    "amount_usage_reconciled",
    "settlements_resolved",
}
SQL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.sql")
NUMBER = re.compile(r"[0-9]+")
LIMITS = {"static_only": True, "migration_ready": False}


class InputError(ValueError):
    """Only fixed, public error codes may be returned to the caller."""


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise InputError("invalid_arguments")


def regular_file(path: Path):
    # Do not follow a migration or snapshot symlink, or wait on a pipe.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise InputError("not_regular_file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    handle = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise InputError("not_regular_file")
    return handle


def inventory(directory: Path) -> dict[str, str]:
    """Hash raw bytes. Do not normalize line endings or interpret SQL."""
    if not stat.S_ISDIR(directory.lstat().st_mode):
        raise InputError("not_directory")
    files = {}
    for path in sorted(directory.iterdir()):
        if not path.name.lower().endswith(".sql"):
            continue
        if not SQL_NAME.fullmatch(path.name):
            raise InputError("invalid_sql_filename")
        sha = hashlib.sha256()
        nonempty = False
        with regular_file(path) as source:
            for chunk in iter(lambda: source.read(65536), b""):
                sha.update(chunk)
                nonempty = nonempty or bool(chunk.strip())
        if not nonempty:
            raise InputError("empty_sql_file")
        files[path.name] = sha.hexdigest()
    if not files:
        raise InputError("empty_sql_directory")
    return files


def catalog_sha256(files: dict[str, str]) -> str:
    rows = "".join(f"{digest}  {name}\n" for name, digest in sorted(files.items()))
    return hashlib.sha256(rows.encode("ascii")).hexdigest()


def group_by_number(files: dict[str, str]) -> dict[str, list[str]]:
    groups = defaultdict(list)
    for name in sorted(files):
        match = NUMBER.match(name)
        if match:
            # The number is a review hint only. Keep every filename, including suffixes.
            groups[match[0].lstrip("0") or "0"].append(name)
    return groups


def compare(lite: dict[str, str], core: dict[str, str]) -> dict:
    shared = sorted(lite.keys() & core.keys())
    lite_only = sorted(lite.keys() - core.keys())
    core_only = sorted(core.keys() - lite.keys())
    by_lite, by_core = group_by_number(lite), group_by_number(core)
    collisions = []
    for number in sorted(by_lite.keys() & by_core.keys(), key=int):
        left, right = by_lite[number], by_core[number]
        if left == right:
            continue
        collisions.append({
            "number": number,
            "lite": left,
            "core": right,
            "both_have_unmatched_names": bool(set(left) - set(right) and set(right) - set(left)),
        })

    # Equal bytes under two names may indicate a rename. Retain both one-sided entries.
    by_digest = defaultdict(list)
    for name in core_only:
        by_digest[core[name]].append(name)
    return {
        "identical": [
            {"filename": name, "sha256": lite[name]}
            for name in shared if lite[name] == core[name]
        ],
        "different": [
            {"filename": name, "lite_sha256": lite[name], "core_sha256": core[name]}
            for name in shared if lite[name] != core[name]
        ],
        "lite_only": [{"filename": name, "sha256": lite[name]} for name in lite_only],
        "core_only": [{"filename": name, "sha256": core[name]} for name in core_only],
        "same_number_different_names": collisions,
        "possible_renames": [
            {"lite": name, "core": by_digest[lite[name]], "sha256": lite[name]}
            for name in lite_only if lite[name] in by_digest
        ],
    }


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise InputError("duplicate_snapshot_field")
        data[key] = value
    return data


def snapshot_checks(path: Path) -> list[str]:
    with regular_file(path) as source:
        raw = source.read(MAX_SNAPSHOT_BYTES + 1)
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise InputError("snapshot_too_large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except InputError:
        raise
    except (ValueError, RecursionError):
        raise InputError("invalid_snapshot_json") from None
    if type(data) is not dict or not {"schema_version", "kind"} <= data.keys():
        raise InputError("invalid_snapshot_fields")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise InputError("invalid_snapshot_version")
    if data["kind"] not in ("synthetic", "redacted"):
        raise InputError("invalid_snapshot_kind")
    if data["kind"] == "redacted":
        if data.keys() != SNAPSHOT_FIELDS | {"attestation"}:
            raise InputError("invalid_snapshot_fields")
        attestation = data["attestation"]
        if type(attestation) is not dict or attestation.keys() != ATTESTATION_FIELDS:
            raise InputError("invalid_snapshot_attestation")
        if any(type(attestation[key]) is not bool for key in ATTESTATION_FIELDS):
            raise InputError("invalid_snapshot_attestation")
    elif data.keys() != SNAPSHOT_FIELDS:
        raise InputError("invalid_snapshot_fields")
    for key in COUNT_FIELDS:
        if type(data[key]) is not int or not 0 <= data[key] <= (1 << 63) - 1:
            raise InputError("invalid_snapshot_count")
    if any(type(data[key]) is not bool for key in FLAG_FIELDS):
        raise InputError("invalid_snapshot_flag")
    if data["distinct_billing_events"] > data["billing_events"]:
        raise InputError("inconsistent_billing_counts")

    reasons = []
    if not data["billing_events"]:
        reasons.append("no_billing_sample")
    if data["distinct_billing_events"] < data["billing_events"]:
        reasons.append("duplicate_billing_events")
    if data["fingerprint_conflicts"]:
        reasons.append("billing_fingerprint_conflicts")
    if data["pending_settlements"]:
        reasons.append("unresolved_settlements")
    writers = data["lite_writers"] + data["core_writers"]
    if writers != 1:
        reasons.append("multiple_writers" if writers else "no_active_writer")
    for key in FLAG_FIELDS:
        if not data[key]:
            reasons.append(key.removesuffix("_verified") + "_unverified")
    if data["kind"] == "redacted":
        attestation = data["attestation"]
        if not attestation["source_snapshot_verified"]:
            reasons.append("source_not_connected")
        if not attestation["original_ids_verified"]:
            reasons.append("original_ids_unverified")
        if not attestation["time_watermarks_verified"]:
            reasons.append("time_watermarks_unverified")
        if not attestation["amount_usage_reconciled"]:
            reasons.append("amount_usage_unverified")
        if not attestation["settlements_resolved"]:
            reasons.append("unresolved_settlements")
    return reasons


def preflight(args) -> dict:
    lite = inventory(args.lite)
    core = inventory(args.core)
    groups = compare(lite, core)
    reasons = [key for key in ("different", "lite_only", "core_only") if groups[key]]
    if args.snapshot is not None:
        reasons.extend(snapshot_checks(args.snapshot))
    totals = {key: len(items) for key, items in groups.items()}
    totals["both_have_unmatched_names"] = sum(
        item["both_have_unmatched_names"] for item in groups["same_number_different_names"]
    )
    result = {
        **LIMITS,
        "status": "blocked" if reasons else "no_static_findings",
        "snapshot": "not_provided" if args.snapshot is None else "checked",
        "reasons": reasons,
        "counts": {"lite": len(lite), "core": len(core), **totals},
        "catalog_sha256": {"lite": catalog_sha256(lite), "core": catalog_sha256(core)},
    }
    if not args.summary:
        result["files"] = groups
    return result


def main() -> int:
    parser = Arguments(
        description=__doc__, allow_abbrev=False, prog="preflight.py",
    )
    parser.add_argument("--lite", required=True, type=Path, help="Lite SQL directory")
    parser.add_argument("--core", required=True, type=Path, help="Core SQL directory")
    parser.add_argument("--snapshot", type=Path, help="strict synthetic/redacted JSON counters")
    parser.add_argument("--summary", action="store_true", help="omit filenames and file hashes")
    try:
        report = preflight(parser.parse_args())
    except (InputError, OSError, ValueError) as error:
        code = str(error) if isinstance(error, InputError) else "unreadable_input"
        report = {**LIMITS, "status": "invalid_input", "reasons": [code]}
        exit_code = 2
    else:
        exit_code = 1 if report["reasons"] else 0
    json.dump(report, sys.stdout, sort_keys=True, indent=2)
    print()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
