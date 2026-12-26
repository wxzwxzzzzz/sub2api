#!/usr/bin/env python3
"""Create a safe, human-reviewable report for core group conflicts.

This is a read-only companion to :mod:`core_entity_merge`.  It never merges
rows and never connects to a database.  Group names are useful review labels,
but credentials and other secret-bearing fields are not copied to the report;
only stable SHA-256 digests and counts are emitted.

The default decision for every conflict is ``blocked``.  A resolution file can
explicitly choose ``keep_distinct``, ``merge_into`` or ``skip``.  ``merge_into``
is accepted only when it names one of the records in the conflict and carries
review evidence for every record hash.  Even then this tool only records the
decision; it does not perform a merge.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping, Sequence

try:  # Works both as a package import and as ``python path/to/tool.py``.
    import core_entity_merge as planner
except ModuleNotFoundError:  # pragma: no cover - exercised by the CLI test.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import core_entity_merge as planner  # type: ignore[no-redef]


REPORT_FORMAT = "gutsai-core-conflict-review-v1"
RESOLUTION_FORMAT = "gutsai-core-conflict-resolution-v1"
DEFAULT_SNAPSHOT = Path("/private/tmp/gutsai-core-dual-snapshot.json")
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_RESOLUTION_BYTES = 2 * 1024 * 1024
ASSOCIATED_ENTITIES = ("accounts", "api_keys", "channels")
RESOLUTION_ACTIONS = frozenset({"keep_distinct", "merge_into", "skip"})
NAME_FIELDS = ("name", "group_name", "display_name")
VOLATILE_FIELDS = frozenset({
    "created_at", "updated_at", "deleted_at", "last_used_at", "disabled_at",
})
SECRET_FIELD_RE = re.compile(
    r"(?:^|_)(?:key|token|secret|password|credential|authorization|cookie)(?:$|_)|"
    r"(?:^|_)(?:access|refresh|id)_token(?:$|_)|^credentials$",
    re.IGNORECASE,
)


class ReviewError(ValueError):
    """Stable, non-sensitive error codes for the CLI and tests."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def fail(code: str) -> None:
    raise ReviewError(code)


def _strict_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                fail("duplicate_json_key")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except ReviewError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        fail("invalid_json")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else _canonical(value)).hexdigest()


def _normalized_name(row: Mapping[str, Any]) -> str | None:
    for field in NAME_FIELDS:
        value = row.get(field)
        if value is None or isinstance(value, (dict, list)):
            continue
        text = " ".join(str(value).strip().casefold().split())
        if text:
            return text
    return None


def _safe_value(value: Any, *, field: str | None = None) -> Any:
    """Return a deterministic projection without preserving secret values."""
    if field is not None and (SECRET_FIELD_RE.search(field) or field.casefold() in {"key", "token", "secret"}):
        return {"redacted": True}
    if isinstance(value, Mapping):
        return {
            str(key): _safe_value(item, field=str(key))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in VOLATILE_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [_safe_value(item) for item in value]
    return value


def _group_hash(row: Mapping[str, Any]) -> str:
    projection = {
        str(key): _safe_value(value, field=str(key))
        for key, value in row.items()
        if str(key) != "id"
        and str(key) not in VOLATILE_FIELDS
        and str(key) not in NAME_FIELDS
    }
    return _sha256(projection)


def _record_hash(source_prefix: str, old_id: int, row: Mapping[str, Any]) -> str:
    return _sha256({
        "source_prefix": source_prefix,
        "old_id": old_id,
        "group": _group_hash(row),
        "name": _normalized_name(row),
    })


@dataclass(frozen=True)
class GroupRecord:
    source_prefix: str
    old_id: int
    row: Mapping[str, Any]
    name: str | None
    name_sha256: str | None
    group_sha256: str
    record_sha256: str
    associations: Mapping[str, int]

    @property
    def ref(self) -> dict[str, Any]:
        return {
            "source_prefix": self.source_prefix,
            "entity": "groups",
            "old_id": self.old_id,
            "record_sha256": self.record_sha256,
        }


def _read_json_file(path: Path, *, max_bytes: int, missing_code: str) -> Any:
    try:
        stat = path.lstat()
    except OSError:
        fail(missing_code)
    if path.is_symlink() or not path.is_file():
        fail("input_not_regular")
    if stat.st_size > max_bytes:
        fail("input_too_large")
    try:
        return _strict_json(path.read_bytes())
    except OSError:
        fail("input_unreadable")


def _rows_by_prefix(snapshot: planner.Snapshot) -> dict[str, dict[str, list[Mapping[str, Any]]]]:
    result: dict[str, dict[str, list[Mapping[str, Any]]]] = {
        "target": {entity: [] for entity in planner.ENTITIES},
        **{prefix: {entity: [] for entity in planner.ENTITIES} for prefix in planner.ALLOWED_SOURCES},
    }
    for record in snapshot.target:
        result["target"][record.entity].append(record.row)
    for record in snapshot.sources:
        result[record.prefix][record.entity].append(record.row)
    return result


def _build_group_records(snapshot: planner.Snapshot) -> list[GroupRecord]:
    rows = _rows_by_prefix(snapshot)
    records: list[GroupRecord] = []
    for prefix in ("target", *planner.ALLOWED_SOURCES):
        groups = rows[prefix]["groups"]
        for group in sorted(groups, key=lambda item: int(item["id"])):
            group_id = int(group["id"])
            counts = {
                entity: sum(1 for row in rows[prefix][entity] if row.get("group_id") == group_id)
                for entity in ASSOCIATED_ENTITIES
            }
            name = _normalized_name(group)
            records.append(GroupRecord(
                source_prefix=prefix,
                old_id=group_id,
                row=group,
                name=name,
                name_sha256=_sha256(name) if name is not None else None,
                group_sha256=_group_hash(group),
                record_sha256=_record_hash(prefix, group_id, group),
                associations=counts,
            ))
    return records


def _bucket(records: Iterable[GroupRecord], attribute: str) -> dict[str, list[GroupRecord]]:
    buckets: dict[str, list[GroupRecord]] = {}
    for record in records:
        value = getattr(record, attribute)
        if value is not None:
            buckets.setdefault(value, []).append(record)
    return buckets


def _conflict_id(kind: str, digest: str) -> str:
    return "grp-" + _sha256({"entity": "groups", "kind": kind, "digest": digest})[:32]


def _record_summary(record: GroupRecord) -> dict[str, Any]:
    return {
        "source_prefix": record.source_prefix,
        "entity": "groups",
        "old_id": record.old_id,
        "record_sha256": record.record_sha256,
        "group_sha256": record.group_sha256,
        "association_counts": dict(record.associations),
    }


def _make_conflict(kind: str, digest: str, records: list[GroupRecord]) -> dict[str, Any]:
    records = sorted(records, key=lambda item: (item.source_prefix, item.old_id))
    first_name = next((record.name for record in records if record.name is not None), None)
    name_sha256 = _sha256(first_name) if first_name is not None else None
    source_counts = Counter(record.source_prefix for record in records)
    associated_totals = {
        entity: sum(record.associations[entity] for record in records)
        for entity in ASSOCIATED_ENTITIES
    }
    conflict_id = _conflict_id(kind, digest)
    return {
        "conflict_id": conflict_id,
        "entity": "groups",
        "conflict_kind": kind,
        "name": first_name,
        "name_sha256": name_sha256,
        "conflict_digest": digest,
        "source_record_count": sum(count for prefix, count in source_counts.items() if prefix != "target"),
        "target_record_count": source_counts.get("target", 0),
        "source_counts": {prefix: source_counts.get(prefix, 0) for prefix in ("legacy", "lite")},
        "associated_totals": associated_totals,
        "records": [_record_summary(record) for record in records],
        "recommendation": "保留为独立分组",
        "automatic_merge": False,
        "resolution": {"action": None, "status": "blocked"},
    }


def _build_conflicts(records: list[GroupRecord]) -> list[dict[str, Any]]:
    name_buckets = _bucket(records, "name_sha256")
    hash_buckets = _bucket(records, "group_sha256")
    conflicts: list[dict[str, Any]] = []
    name_record_keys: set[tuple[str, int]] = set()
    for digest, bucket in sorted(name_buckets.items()):
        if len(bucket) > 1:
            conflicts.append(_make_conflict("same_name", digest, bucket))
            name_record_keys.update((item.source_prefix, item.old_id) for item in bucket)
    for digest, bucket in sorted(hash_buckets.items()):
        if len(bucket) > 1 and not all((item.source_prefix, item.old_id) in name_record_keys for item in bucket):
            conflicts.append(_make_conflict("same_hash", digest, bucket))
    return sorted(conflicts, key=lambda item: item["conflict_id"])


def _parse_resolution_items(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping) and "resolutions" in value:
        if value.get("format") not in (None, RESOLUTION_FORMAT):
            fail("invalid_resolution_format")
        items = value["resolutions"]
    elif isinstance(value, list):
        items = value
    elif isinstance(value, Mapping):
        # Small, explicit convenience form: {"conflict-id": "keep_distinct"}.
        items = [{"conflict_id": key, "action": action} for key, action in value.items()]
    else:
        fail("invalid_resolution_format")
    if not isinstance(items, list):
        fail("invalid_resolutions")
    output: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            fail("invalid_resolution_item")
        output.append(item)
    return output


def _validate_resolution(item: Mapping[str, Any], conflict: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"conflict_id", "action", "target", "evidence"}
    if set(item) - allowed or item.get("conflict_id") != conflict["conflict_id"]:
        fail("invalid_resolution_item")
    action = item.get("action")
    if action not in RESOLUTION_ACTIONS:
        fail("invalid_resolution_action")
    result: dict[str, Any] = {"action": action, "status": "accepted"}
    if action == "merge_into":
        target = item.get("target")
        if not isinstance(target, Mapping):
            fail("merge_target_required")
        target_prefix = target.get("source_prefix", target.get("source"))
        target_id = target.get("old_id")
        candidates = {
            (record["source_prefix"], record["old_id"]): record
            for record in conflict["records"]
        }
        if (target_prefix, target_id) not in candidates:
            fail("merge_target_not_in_conflict")
        evidence = item.get("evidence")
        if not isinstance(evidence, Mapping):
            fail("merge_evidence_required")
        basis = evidence.get("basis", evidence.get("reason"))
        reviewer = evidence.get("reviewed_by")
        record_hashes = evidence.get("record_hashes")
        if not isinstance(basis, str) or not basis.strip() or not isinstance(reviewer, str) or not reviewer.strip():
            fail("merge_evidence_required")
        expected = sorted(record["record_sha256"] for record in conflict["records"])
        if not isinstance(record_hashes, list) or sorted(record_hashes) != expected:
            fail("merge_evidence_mismatch")
        result["target"] = {"source_prefix": target_prefix, "old_id": target_id}
        result["evidence"] = {
            "basis": basis.strip(),
            "reviewed_by": reviewer.strip(),
            "record_hashes": expected,
        }
    return result


def _apply_resolutions(conflicts: list[dict[str, Any]], resolution_value: Any) -> None:
    by_id = {item["conflict_id"]: item for item in conflicts}
    seen: set[str] = set()
    for item in _parse_resolution_items(resolution_value):
        conflict_id = item.get("conflict_id")
        if not isinstance(conflict_id, str) or conflict_id not in by_id:
            fail("unknown_conflict_id")
        if conflict_id in seen:
            fail("duplicate_resolution")
        seen.add(conflict_id)
        by_id[conflict_id]["resolution"] = _validate_resolution(item, by_id[conflict_id])


def build_report(snapshot_value: Mapping[str, Any], resolution_value: Any | None = None) -> dict[str, Any]:
    snapshot = planner.load_snapshot(snapshot_value)
    records = _build_group_records(snapshot)
    conflicts = _build_conflicts(records)
    if resolution_value is not None:
        _apply_resolutions(conflicts, resolution_value)
    unresolved = [item["conflict_id"] for item in conflicts if item["resolution"]["status"] == "blocked"]
    report = {
        "format": REPORT_FORMAT,
        "snapshot_fingerprint": snapshot.source_fingerprint,
        "automatic_merge": False,
        "newapi_included": False,
        "recommendation": "保留为独立分组",
        "status": "blocked" if unresolved else "ready",
        "summary": {
            "groups_total": len(records),
            "conflicts_total": len(conflicts),
            "unresolved_conflicts": len(unresolved),
            "conflict_kinds": {
                "same_name": sum(item["conflict_kind"] == "same_name" for item in conflicts),
                "same_hash": sum(item["conflict_kind"] == "same_hash" for item in conflicts),
            },
        },
        "unresolved_conflict_ids": unresolved,
        "conflicts": conflicts,
    }
    return report


def build_report_from_files(snapshot_path: Path, resolution_path: Path | None = None) -> dict[str, Any]:
    snapshot_value = _read_json_file(snapshot_path, max_bytes=MAX_INPUT_BYTES, missing_code="input_not_found")
    if not isinstance(snapshot_value, Mapping):
        fail("invalid_snapshot_format")
    resolution_value = None
    if resolution_path is not None:
        resolution_value = _read_json_file(
            resolution_path, max_bytes=MAX_RESOLUTION_BYTES, missing_code="resolution_not_found"
        )
    return build_report(snapshot_value, resolution_value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--resolution", type=Path)
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        report = build_report_from_files(args.snapshot, args.resolution)
        raw = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.report is not None:
            if args.report.exists() or args.report.is_symlink():
                fail("report_exists")
            args.report.write_text(raw, encoding="utf-8")
        sys.stdout.write(raw)
        return 0 if report["status"] == "ready" else 1
    except ReviewError as error:
        sys.stderr.write(error.code + "\n")
        return 2
    except (OSError, TypeError, ValueError):
        sys.stderr.write("tool_failure\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
