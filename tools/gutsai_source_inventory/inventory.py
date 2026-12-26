#!/usr/bin/env python3
"""Validate a redacted/synthetic source export and write a read-only inventory."""

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


FORMAT = "gutsai-source-inventory-v1"
SOURCES = {"legacy", "lite"}
DOMAINS = (
    "users", "api_keys", "accounts", "groups", "channels", "proxies",
    "usage_logs", "payment_orders", "procurement", "pricing", "quota_samples",
)
DOMAIN_STATUS = {"present", "empty", "not_available"}
MAX_INPUT = 512 * 1024 * 1024
MAX_LINE = 32 * 1024
MAX_ROWS = 1_000_000
REF = re.compile(r"[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z][A-Za-z0-9_.:/-]{0,95}")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
FORBIDDEN = re.compile(
    r"(?i)(^|_)(password|passwd|secret|cookie|authorization|credential|private_key|"
    r"api_key|access_key|refresh_token|email|phone|mobile|ip|address|host|dsn|sql|raw)(_|$)"
)

HEADER_FIELDS = {"format", "classification", "source", "version", "start", "end", "exported_at", "domain_status"}
ATTESTATION_FIELDS = {
    "source_snapshot_verified", "original_ids_verified", "time_watermarks_verified",
    "amount_usage_reconciled", "settlements_resolved",
}

# The export is deliberately not a mirror of any database table. These are the
# smallest anonymous facts needed for a source inventory and later review.
DOMAIN_FIELDS = {
    "users": {"domain", "id", "ref", "state", "observed_at"},
    "api_keys": {"domain", "id", "ref", "owner_ref", "state", "observed_at"},
    "accounts": {"domain", "id", "ref", "state", "plan", "group_ref", "proxy_ref", "observed_at"},
    "groups": {"domain", "id", "ref", "state", "rate_multiplier", "account_refs", "observed_at"},
    "channels": {"domain", "id", "ref", "state", "group_ref", "observed_at"},
    "proxies": {"domain", "id", "ref", "state", "region", "protocol", "observed_at"},
    "usage_logs": {"domain", "id", "ref", "event_ref", "subject_ref", "account_ref", "group_ref", "channel_ref", "model_ref", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "amount", "currency", "state", "observed_at"},
    "payment_orders": {"domain", "id", "ref", "event_ref", "subject_ref", "status", "currency", "amount", "bonus_amount", "refund_amount", "observed_at"},
    "procurement": {"domain", "id", "ref", "event_ref", "account_ref", "product_ref", "status", "currency", "amount", "quantity", "observed_at"},
    "pricing": {"domain", "id", "ref", "state", "model_ref", "effective_at", "input_rate", "output_rate", "cache_read_rate", "cache_write_rate", "currency", "observed_at"},
    "quota_samples": {"domain", "id", "ref", "state", "subject_ref", "account_ref", "window_start", "window_end", "limit", "used", "observed_at"},
}

REQUIRED = {
    "users": {"domain", "id", "ref", "state", "observed_at"},
    "api_keys": {"domain", "id", "ref", "owner_ref", "state", "observed_at"},
    "accounts": {"domain", "id", "ref", "state", "plan", "group_ref", "proxy_ref", "observed_at"},
    "groups": {"domain", "id", "ref", "state", "rate_multiplier", "account_refs", "observed_at"},
    "channels": {"domain", "id", "ref", "state", "group_ref", "observed_at"},
    "proxies": {"domain", "id", "ref", "state", "region", "protocol", "observed_at"},
    "usage_logs": {"domain", "id", "ref", "event_ref", "subject_ref", "account_ref", "group_ref", "channel_ref", "model_ref", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "amount", "currency", "state", "observed_at"},
    "payment_orders": {"domain", "id", "ref", "event_ref", "subject_ref", "status", "currency", "amount", "bonus_amount", "refund_amount", "observed_at"},
    "procurement": {"domain", "id", "ref", "event_ref", "account_ref", "product_ref", "status", "currency", "amount", "quantity", "observed_at"},
    "pricing": {"domain", "id", "ref", "state", "model_ref", "effective_at", "input_rate", "output_rate", "cache_read_rate", "cache_write_rate", "currency", "observed_at"},
    "quota_samples": {"domain", "id", "ref", "state", "subject_ref", "account_ref", "window_start", "window_end", "limit", "used", "observed_at"},
}


class Rejected(ValueError):
    """Fixed public error; never include input values or local paths."""


def reject(reason):
    raise Rejected(reason)


def exact(obj, fields):
    if type(obj) is not dict or set(obj) != set(fields):
        reject("unexpected_fields")


def parse(raw):
    try:
        def unique(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    reject("duplicate_json_key")
                obj[key] = value
            return obj
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except Rejected:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        reject("invalid_json")


def regular_file(path):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            reject("not_regular_file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        handle = os.fdopen(os.open(path, flags), "rb")
    except (OSError, ValueError):
        reject("unreadable_input")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        reject("not_regular_file")
    return handle


def timestamp(value):
    if type(value) is not str or not UTC.fullmatch(value):
        reject("invalid_time")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        reject("invalid_time")


def ref(value):
    if type(value) is not str or not REF.fullmatch(value) or value == "0" * 64:
        reject("invalid_reference")
    return value


def integer(value, *, nonnegative=True):
    if type(value) is not int or isinstance(value, bool) or value < (0 if nonnegative else 1) or value >= 2**63:
        reject("invalid_integer")
    return value


def decimal(value):
    if type(value) is not str or not DECIMAL.fullmatch(value):
        reject("invalid_decimal")
    return value


def label(value):
    if type(value) is not str or not LABEL.fullmatch(value):
        reject("invalid_label")
    return value


def nullable_ref(value):
    return None if value is None else ref(value)


def check_header(row):
    expected = HEADER_FIELDS | {"attestation"} if row.get("classification") == "redacted" else HEADER_FIELDS
    exact(row, expected)
    if row["format"] != FORMAT or row["classification"] not in {"synthetic", "redacted"}:
        reject("invalid_header")
    if row["source"] not in SOURCES:
        reject("invalid_source")
    if row["classification"] == "legacy" or row["version"] == "":
        reject("invalid_version")
    if row["source"] == "legacy" and row["version"] != "2.30.2":
        reject("invalid_version")
    if row["source"] == "lite" and (type(row["version"]) is not str or not re.fullmatch(r"[0-9a-f]{40}", row["version"])):
        reject("invalid_version")
    start, end, exported = map(timestamp, (row["start"], row["end"], row["exported_at"]))
    if start >= end or exported < end:
        reject("invalid_range")
    if type(row["domain_status"]) is not dict or set(row["domain_status"]) != set(DOMAINS):
        reject("invalid_domain_status")
    if any(value not in DOMAIN_STATUS for value in row["domain_status"].values()):
        reject("invalid_domain_status")
    if row["classification"] == "redacted":
        attestation = row["attestation"]
        exact(attestation, ATTESTATION_FIELDS)
        if any(type(attestation[key]) is not bool for key in ATTESTATION_FIELDS):
            reject("invalid_attestation")
    return row, start, end


def forbid_keys(row):
    if any(type(key) is not str or FORBIDDEN.search(key) for key in row):
        reject("forbidden_field")


def check_row(row, source, seen):
    if type(row) is not dict:
        reject("invalid_record")
    forbid_keys(row)
    domain = row.get("domain")
    if domain not in DOMAINS:
        reject("invalid_domain")
    exact(row, DOMAIN_FIELDS[domain])
    integer(row["id"], nonnegative=False)
    ref(row["ref"])
    timestamp(row["observed_at"])
    if row["ref"] in seen[domain] or row["id"] in seen[domain + ":id"]:
        reject("duplicate_record")
    seen[domain].add(row["ref"])
    seen[domain + ":id"].add(row["id"])
    label(row["state"])
    if domain in {"accounts", "groups", "channels", "proxies", "usage_logs", "payment_orders", "procurement", "pricing", "quota_samples"}:
        if domain == "accounts":
            label(row["plan"]); nullable_ref(row["group_ref"]); nullable_ref(row["proxy_ref"])
        elif domain == "groups":
            decimal(row["rate_multiplier"])
            if type(row["account_refs"]) is not list or any(ref(v) for v in row["account_refs"]): reject("invalid_reference_list")
        elif domain == "channels":
            nullable_ref(row["group_ref"])
        elif domain == "proxies":
            label(row["region"]); label(row["protocol"])
        elif domain == "usage_logs":
            for key in ("event_ref", "subject_ref", "model_ref"): ref(row[key])
            for key in ("account_ref", "group_ref", "channel_ref"): nullable_ref(row[key])
            for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"): integer(row[key])
            decimal(row["amount"]); label(row["currency"])
        elif domain == "payment_orders":
            ref(row["event_ref"]); ref(row["subject_ref"]); label(row["status"]); label(row["currency"])
            for key in ("amount", "bonus_amount", "refund_amount"): decimal(row[key])
        elif domain == "procurement":
            ref(row["event_ref"]); ref(row["account_ref"]); ref(row["product_ref"]); label(row["status"]); label(row["currency"])
            decimal(row["amount"]); integer(row["quantity"])
        elif domain == "pricing":
            ref(row["model_ref"]); timestamp(row["effective_at"]); label(row["currency"])
            for key in ("input_rate", "output_rate", "cache_read_rate", "cache_write_rate"): decimal(row[key])
        elif domain == "quota_samples":
            ref(row["subject_ref"]); nullable_ref(row["account_ref"])
            start, end = timestamp(row["window_start"]), timestamp(row["window_end"])
            if start >= end: reject("invalid_range")
            integer(row["limit"]); integer(row["used"])
            if row["used"] > row["limit"]: reject("quota_exceeds_limit")
    return row


def check_references(rows):
    refs = {domain: {row["ref"] for row in rows if row["domain"] == domain} for domain in DOMAINS}
    def exists(domain, key):
        if key is not None and key not in refs[domain]:
            reject("unmapped_reference")
    for row in rows:
        domain = row["domain"]
        if domain == "api_keys": exists("users", row["owner_ref"])
        elif domain == "accounts":
            exists("groups", row["group_ref"]); exists("proxies", row["proxy_ref"])
        elif domain == "groups":
            for item in row["account_refs"]: exists("accounts", item)
        elif domain == "channels": exists("groups", row["group_ref"])
        elif domain == "usage_logs":
            exists("users", row["subject_ref"]); exists("accounts", row["account_ref"])
            exists("groups", row["group_ref"]); exists("channels", row["channel_ref"])
        elif domain == "payment_orders": exists("users", row["subject_ref"])
        elif domain == "procurement": exists("accounts", row["account_ref"])
        elif domain == "quota_samples":
            exists("users", row["subject_ref"]); exists("accounts", row["account_ref"])


def fingerprint(values):
    raw = json.dumps(sorted(values), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def run(input_path, output_path):
    with regular_file(input_path) as handle:
        raw = handle.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        reject("input_too_large")
    input_sha256 = hashlib.sha256(raw).hexdigest()
    lines = raw.splitlines(keepends=True)
    if not lines:
        reject("empty_input")
    if any(len(line) > MAX_LINE for line in lines):
        reject("line_too_large")
    header, start, end = check_header(parse(lines[0]))
    rows, seen = [], {domain: set() for domain in DOMAINS}
    seen.update({domain + ":id": set() for domain in DOMAINS})
    for line in lines[1:]:
        if not line.strip():
            reject("blank_line")
        row = check_row(parse(line), header["source"], seen)
        observed = timestamp(row["observed_at"])
        if not start <= observed < end:
            reject("record_outside_window")
        rows.append(row)
        if len(rows) > MAX_ROWS:
            reject("too_many_records")
    for domain in DOMAINS:
        present = sum(row["domain"] == domain for row in rows)
        status = header["domain_status"][domain]
        if status == "present" and not present:
            reject("domain_count_mismatch")
        if status == "empty" and present:
            reject("domain_count_mismatch")
        if status == "not_available" and present:
            reject("domain_count_mismatch")
    check_references(rows)
    normalized = sorted(rows, key=lambda row: (row["domain"], row["id"]))
    records_raw = b"".join((json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii") for row in normalized)
    counts = {domain: sum(row["domain"] == domain for row in rows) for domain in DOMAINS}
    refs = {domain: fingerprint([row["ref"] for row in normalized if row["domain"] == domain]) for domain in DOMAINS}
    unavailable = [domain for domain in DOMAINS if header["domain_status"][domain] == "not_available"]
    complete = not unavailable and all(header["domain_status"][domain] in {"present", "empty"} for domain in DOMAINS)
    attestation = header.get("attestation")
    provenance = bool(attestation) and all(attestation.values()) if attestation else header["classification"] == "synthetic"
    manifest = {
        "format": "gutsai-source-inventory-manifest-v1",
        "classification": header["classification"],
        "source": header["source"],
        "version": header["version"],
        "window": {"start": header["start"], "end": header["end"]},
        "input_sha256": input_sha256,
        "records_sha256": hashlib.sha256(records_raw).hexdigest(),
        "record_count": len(normalized),
        "domains": {domain: {"status": header["domain_status"][domain], "count": counts[domain], "refs_sha256": refs[domain]} for domain in DOMAINS},
        "unavailable_domains": unavailable,
        "source_snapshot_verified": provenance,
        "read_only": True,
        "production_connected": False,
        "migration_ready": False,
    }
    if output_path is None:
        return manifest, records_raw
    if output_path.exists():
        reject("destination_exists")
    output_path.mkdir(mode=0o700, parents=True)
    try:
        (output_path / "inventory.json").write_text(json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="ascii")
        (output_path / "records.jsonl").write_bytes(records_raw)
        for path in (output_path / "inventory.json", output_path / "records.jsonl"):
            path.chmod(0o600)
    except OSError:
        for path in output_path.iterdir():
            path.unlink()
        output_path.rmdir()
        raise
    return manifest, records_raw


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        reject("invalid_arguments")


def main(argv=None):
    parser = Arguments(prog="inventory.py", allow_abbrev=False)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    try:
        args = parser.parse_args(argv)
        if args.input.anchor == "//" or args.input.suffix != ".jsonl" or args.input.absolute() != args.input.resolve():
            reject("invalid_local_input")
        if args.out is not None and (args.out.anchor == "//" or args.out.absolute() != args.out.resolve()):
            reject("invalid_destination")
        manifest, _ = run(args.input, args.out)
        print(json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except Rejected as error:
        print(json.dumps({"format": "gutsai-source-inventory-manifest-v1", "status": "blocked", "reason": str(error), "read_only": True, "production_connected": False, "migration_ready": False}, ensure_ascii=True, sort_keys=True), file=sys.stdout)
        return 1
    except (OSError, ValueError, OverflowError):
        print(json.dumps({"format": "gutsai-source-inventory-manifest-v1", "status": "blocked", "reason": "unreadable_input", "read_only": True, "production_connected": False, "migration_ready": False}, ensure_ascii=True, sort_keys=True), file=sys.stdout)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
