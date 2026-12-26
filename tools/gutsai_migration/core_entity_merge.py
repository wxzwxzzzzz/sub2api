#!/usr/bin/env python3
"""Plan a safe merge of the six Sub2API core entity tables.

This module is deliberately a *planner*, not a database importer.  It accepts
a local JSON snapshot of the old enhanced Sub2API and Lite rows and produces a
deterministic, reviewable mapping plan.  It never connects to PostgreSQL,
never reads New API data, and never decides that two records are the same.

The input snapshot has this shape::

    {
      "format": "gutsai-core-entity-snapshot-v1",
      "target": {"users": [{"id": 1, "email": "..."}], ...},
      "sources": [
        {"prefix": "legacy", "entities": {"users": [{"id": 7}], ...}},
        {"prefix": "lite", "entities": {"users": [{"id": 3}], ...}}
      ],
      "foreign_keys": {"accounts": {"group_id": "groups"}}
    }

Only ``legacy`` and ``lite`` are accepted source prefixes.  Every candidate
conflict is reported with hashed identifying values and a ``manual_review``
action.  A source row gets a new destination id only when it has no conflict
and all of its planned foreign keys resolve to a mapped parent.  This is the
important safety boundary: there is no automatic merge, reuse, or overwrite.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping, Sequence


SNAPSHOT_FORMAT = "gutsai-core-entity-snapshot-v1"
PLAN_FORMAT = "gutsai-core-entity-merge-plan-v1"
CONFLICT_REVIEW_FORMAT = "gutsai-core-conflict-review-v1"
ALLOWED_SOURCES = ("legacy", "lite")
ENTITIES = ("users", "accounts", "groups", "proxies", "api_keys", "channels")
ENTITY_SET = set(ENTITIES)
SOURCE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
BATCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
MAX_INPUT_BYTES = 128 * 1024 * 1024

# These are the known single-column relationships needed by the core tables.
# A snapshot may add/override a relationship through its ``foreign_keys``
# object, but an unknown entity or column is rejected rather than guessed.
DEFAULT_FOREIGN_KEYS: dict[str, dict[str, str]] = {
    # These relationships match the current six core tables.  Account-group
    # and channel-group links live in join tables and are intentionally not
    # inferred here; they are handled by the non-call table phase.
    "accounts": {"proxy_id": "proxies"},
    "api_keys": {"user_id": "users", "group_id": "groups"},
    "channels": {},
}

NAME_FIELDS = ("name", "username", "display_name", "group_name", "channel_name")
EMAIL_FIELDS = ("email", "email_address", "login_email", "account_email")
KEY_FIELDS = ("key", "token", "api_key", "secret", "value", "access_token")
FINGERPRINT_FIELDS = ("fingerprint", "account_fingerprint", "account_id_fingerprint")
NAME_CONFLICT_ENTITIES = frozenset({"users", "groups", "channels"})
DERIVED_ACCOUNT_FINGERPRINT_FIELDS = (
    "chatgpt_account_id", "provider_account_id", "external_id", "oauth_subject",
    "email", "account_email",
)


class PlannerError(ValueError):
    """Fixed-code error used by both the Python API and CLI."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def fail(code: str) -> None:
    raise PlannerError(code)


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
    except PlannerError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        fail("invalid_json")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value) if not isinstance(value, bytes) else value).hexdigest()


def _digest(value: Any) -> str:
    """Hash a comparison value so reports never echo email, key, or credentials."""
    return hashlib.sha256(_canonical(value)).hexdigest()


def _identifier(value: Any, *, code: str = "invalid_identifier") -> str:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        fail(code)
    return value


def _positive_id(value: Any) -> int:
    if type(value) is not int or isinstance(value, bool) or value <= 0 or value >= 2**63:
        fail("invalid_old_id")
    return value


def _normalized_text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip().casefold()
    return text or None


def _first_normalized(row: Mapping[str, Any], fields: Iterable[str]) -> str | None:
    for field in fields:
        if field in row:
            value = _normalized_text(row[field])
            if value is not None:
                return value
    return None


def _account_fingerprint(row: Mapping[str, Any]) -> str | None:
    explicit = _first_normalized(row, FINGERPRINT_FIELDS)
    if explicit is not None:
        return explicit
    # Only stable provider/account identity fields are used.  A database
    # ``account_id`` is intentionally not used: it would create false unique
    # fingerprints and silently defeat duplicate detection.
    return _first_normalized(row, DERIVED_ACCOUNT_FINGERPRINT_FIELDS)


_NEWAPI_MARKER_KEYS = frozenset({
    "source", "source_system", "system", "database", "repository", "origin",
    "platform", "table", "source_table", "target_table", "dataset", "prefix",
})


def _has_newapi(value: Any, *, marker_key: bool = False) -> bool:
    """Reject explicit New API provenance, not ordinary user text.

    A user email or note may legitimately contain the substring ``newapi``.
    Only provenance/table/platform fields are treated as a source marker; this
    keeps the guardrail strict without rejecting real account data.
    """
    if isinstance(value, str):
        return marker_key and ("newapi" in value.casefold() or "new-api" in value.casefold())
    if isinstance(value, Mapping):
        return any(
            _has_newapi(key, marker_key=True)
            or _has_newapi(item, marker_key=str(key).casefold() in _NEWAPI_MARKER_KEYS)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_newapi(item, marker_key=marker_key) for item in value)
    return False


@dataclass(frozen=True)
class Record:
    source: str
    prefix: str
    entity: str
    old_id: int
    row: Mapping[str, Any]

    @property
    def key(self) -> tuple[str, str, int]:
        return self.prefix, self.entity, self.old_id

    @property
    def ref(self) -> dict[str, Any]:
        return {"source": self.source, "source_prefix": self.prefix, "entity": self.entity, "old_id": self.old_id}


@dataclass(frozen=True)
class TargetRecord:
    entity: str
    target_id: int
    row: Mapping[str, Any]


@dataclass(frozen=True)
class Snapshot:
    target: tuple[TargetRecord, ...]
    sources: tuple[Record, ...]
    foreign_keys: dict[str, dict[str, str]]
    source_fingerprint: str


def _entity_rows(value: Any, *, allow_empty: bool = True) -> dict[str, list[Mapping[str, Any]]]:
    if not isinstance(value, Mapping):
        fail("invalid_entities")
    unknown = set(value) - ENTITY_SET
    if unknown:
        fail("unsupported_entity")
    result: dict[str, list[Mapping[str, Any]]] = {}
    for entity in ENTITIES:
        rows = value.get(entity, [])
        if not isinstance(rows, list) or (not allow_empty and not rows):
            fail("invalid_entity_rows")
        checked: list[Mapping[str, Any]] = []
        seen: set[int] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                fail("invalid_entity_row")
            if set(row) - {str(key) for key in row}:
                fail("invalid_entity_row")
            if "id" not in row:
                fail("missing_entity_id")
            item_id = _positive_id(row["id"])
            if item_id in seen:
                fail("duplicate_source_id")
            seen.add(item_id)
            checked.append(dict(row))
        result[entity] = checked
    return result


def _parse_foreign_keys(value: Any) -> dict[str, dict[str, str]]:
    result = {entity: dict(items) for entity, items in DEFAULT_FOREIGN_KEYS.items()}
    if value is None:
        return result
    if not isinstance(value, Mapping):
        fail("invalid_foreign_keys")
    for entity, mapping in value.items():
        if entity not in ENTITY_SET or not isinstance(mapping, Mapping):
            fail("invalid_foreign_keys")
        for column, target in mapping.items():
            if type(column) is not str or not column or target not in ENTITY_SET:
                fail("invalid_foreign_keys")
            result.setdefault(entity, {})[column] = target
    return result


def _source_items(value: Any) -> list[tuple[str, Mapping[str, Any]]]:
    if isinstance(value, list):
        output: list[tuple[str, Mapping[str, Any]]] = []
        for item in value:
            if not isinstance(item, Mapping) or set(item) - {"name", "prefix", "entities"}:
                fail("invalid_source")
            prefix = item.get("prefix")
            entities = item.get("entities")
            if not isinstance(prefix, str) or not SOURCE_RE.fullmatch(prefix) or not isinstance(entities, Mapping):
                fail("invalid_source")
            output.append((prefix, entities))
        return output
    if isinstance(value, Mapping):
        output = []
        for prefix, entities in value.items():
            if not isinstance(prefix, str) or not SOURCE_RE.fullmatch(prefix) or not isinstance(entities, Mapping):
                fail("invalid_source")
            output.append((prefix, entities))
        return output
    fail("invalid_sources")


def load_snapshot(value: Mapping[str, Any]) -> Snapshot:
    """Validate a snapshot and normalize it into deterministic records."""
    if not isinstance(value, Mapping) or value.get("format") != SNAPSHOT_FORMAT:
        fail("invalid_snapshot_format")
    if _has_newapi(value):
        fail("newapi_data_forbidden")
    allowed = {"format", "target", "sources", "foreign_keys"}
    if set(value) - allowed or "target" not in value or "sources" not in value:
        fail("invalid_snapshot_fields")

    target_value = value["target"]
    if isinstance(target_value, Mapping) and "entities" in target_value:
        if set(target_value) - {"name", "entities"}:
            fail("invalid_target")
        if _has_newapi(target_value.get("name")):
            fail("newapi_data_forbidden")
        target_value = target_value["entities"]
    target_rows = _entity_rows(target_value)
    target: list[TargetRecord] = []
    for entity in ENTITIES:
        for row in target_rows[entity]:
            target.append(TargetRecord(entity, _positive_id(row["id"]), row))

    source_items = _source_items(value["sources"])
    if {prefix for prefix, _ in source_items} != set(ALLOWED_SOURCES) or len(source_items) != len(ALLOWED_SOURCES):
        fail("source_set_mismatch")
    sources: list[Record] = []
    for prefix, entities_value in sorted(source_items):
        if prefix not in ALLOWED_SOURCES:
            fail("unsupported_source")
        rows_by_entity = _entity_rows(entities_value)
        for entity in ENTITIES:
            for row in rows_by_entity[entity]:
                sources.append(Record(prefix, prefix, entity, _positive_id(row["id"]), row))

    foreign_keys = _parse_foreign_keys(value.get("foreign_keys"))
    # Compute the source fingerprint from normalized content, not object order.
    normalized = {
        "format": SNAPSHOT_FORMAT,
        "target": {entity: target_rows[entity] for entity in ENTITIES},
        "sources": {prefix: _entity_rows(entities) for prefix, entities in sorted(source_items)},
        "foreign_keys": foreign_keys,
    }
    return Snapshot(tuple(target), tuple(sources), foreign_keys, _sha256(normalized))


def load_snapshot_file(path: Path) -> Snapshot:
    try:
        stat = path.lstat()
    except OSError:
        fail("input_not_found")
    if path.is_symlink() or not path.is_file():
        fail("input_not_regular")
    if stat.st_size > MAX_INPUT_BYTES:
        fail("input_too_large")
    try:
        value = _strict_json(path.read_bytes())
    except OSError:
        fail("input_unreadable")
    if not isinstance(value, Mapping):
        fail("invalid_snapshot_format")
    return load_snapshot(value)


def _topological_entities(foreign_keys: Mapping[str, Mapping[str, str]]) -> tuple[str, ...]:
    dependencies = {entity: {target for target in foreign_keys.get(entity, {}).values() if target != entity} for entity in ENTITIES}
    result: list[str] = []
    remaining = set(ENTITIES)
    while remaining:
        ready = sorted(entity for entity in remaining if dependencies[entity].isdisjoint(remaining))
        if not ready:
            # A cycle must not make the planner guess an insertion order.  The
            # caller will receive a blocked report with no mappings.
            return tuple()
        result.extend(ready)
        remaining.difference_update(ready)
    return tuple(result)


def _comparison_values(record: Record | TargetRecord) -> list[tuple[str, str]]:
    row = record.row
    entity = record.entity
    values: list[tuple[str, str]] = []
    if entity in NAME_CONFLICT_ENTITIES:
        name = _first_normalized(row, NAME_FIELDS)
        if name is not None:
            values.append(("same_name", name))
    if entity == "users":
        email = _first_normalized(row, EMAIL_FIELDS)
        if email is not None:
            values.append(("same_email", email))
    if entity == "api_keys":
        key = _first_normalized(row, KEY_FIELDS)
        if key is not None:
            values.append(("same_key", key))
    if entity == "accounts":
        fingerprint = _account_fingerprint(row)
        if fingerprint is not None:
            values.append(("same_account_fingerprint", fingerprint))
    return values


def _record_ref(record: Record | TargetRecord) -> dict[str, Any]:
    if isinstance(record, Record):
        return record.ref
    return {"source": "target", "source_prefix": "target", "entity": record.entity, "target_id": record.target_id}


def _conflicts(snapshot: Snapshot) -> tuple[list[dict[str, Any]], set[tuple[str, str, int]]]:
    buckets: dict[tuple[str, str, str], list[Record | TargetRecord]] = {}
    for record in (*snapshot.target, *snapshot.sources):
        for code, value in _comparison_values(record):
            buckets.setdefault((record.entity, code, _digest(value)), []).append(record)

    conflicts: list[dict[str, Any]] = []
    blocked: set[tuple[str, str, int]] = set()
    for (entity, code, value_digest), records in sorted(buckets.items()):
        refs = sorted((_record_ref(record) for record in records), key=lambda item: (
            item["source_prefix"], item.get("old_id", item.get("target_id", 0))
        ))
        if len(refs) < 2:
            continue
        conflicts.append({
            "code": code,
            "entity": entity,
            "value_sha256": value_digest,
            "records": refs,
            "resolution": "manual_review",
            "automatic_merge": False,
        })
        for record in records:
            if isinstance(record, Record):
                blocked.add(record.key)
    return conflicts, blocked


def _target_maxima(snapshot: Snapshot) -> dict[str, int]:
    maxima = {entity: 0 for entity in ENTITIES}
    for record in snapshot.target:
        maxima[record.entity] = max(maxima[record.entity], record.target_id)
    return maxima


def _mapping_entry(record: Record, new_id: int | None, action: str, reason: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "source": record.source,
        "source_prefix": record.prefix,
        "entity": record.entity,
        "old_id": record.old_id,
        "new_id": new_id,
        "action": action,
    }
    if reason is not None:
        item["reason"] = reason
    return item


def _load_conflict_review(value: Mapping[str, Any] | Path | str, snapshot: Snapshot) -> tuple[set[tuple[str, str, int]], dict[tuple[str, str, str], str]]:
    if isinstance(value, (str, Path)):
        try:
            review = json.loads(Path(value).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            fail("invalid_conflict_review")
    else:
        review = value
    if not isinstance(review, Mapping) or review.get("format") != CONFLICT_REVIEW_FORMAT:
        fail("invalid_conflict_review_format")
    if review.get("snapshot_fingerprint") != snapshot.source_fingerprint:
        fail("conflict_review_snapshot_mismatch")
    if review.get("status") != "ready":
        fail("conflict_review_not_ready")
    conflicts = review.get("conflicts")
    if not isinstance(conflicts, list):
        fail("invalid_conflict_review_conflicts")
    accepted: set[tuple[str, str, int]] = set()
    decisions: dict[tuple[str, str, str], str] = {}
    for item in conflicts:
        if not isinstance(item, Mapping) or item.get("entity") != "groups":
            fail("invalid_conflict_review_conflict")
        resolution = item.get("resolution")
        if not isinstance(resolution, Mapping) or resolution.get("status") != "accepted":
            fail("conflict_review_not_ready")
        action = resolution.get("action")
        if action != "keep_distinct":
            fail("unsupported_conflict_resolution")
        digest = item.get("conflict_digest")
        kind = item.get("conflict_kind")
        if not isinstance(digest, str) or not isinstance(kind, str):
            fail("invalid_conflict_review_conflict")
        decisions[("groups", kind, digest)] = action
        records = item.get("records")
        if not isinstance(records, list) or not records:
            fail("invalid_conflict_review_records")
        for record in records:
            if not isinstance(record, Mapping):
                fail("invalid_conflict_review_record")
            prefix = record.get("source_prefix")
            old_id = record.get("old_id")
            if prefix in ALLOWED_SOURCES and type(old_id) is int and old_id > 0:
                accepted.add((prefix, "groups", old_id))
    return accepted, decisions


def build_plan(
    snapshot: Snapshot,
    batch_id: str | None = None,
    conflict_review: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    """Build a deterministic plan; this function performs no writes."""
    if batch_id is not None and not BATCH_RE.fullmatch(batch_id):
        fail("invalid_batch_id")
    effective_batch = batch_id or f"core-{snapshot.source_fingerprint[:24]}"
    conflicts, blocked_by_identity = _conflicts(snapshot)
    review_decisions: dict[tuple[str, str, str], str] = {}
    accepted_distinct: set[tuple[str, str, int]] = set()
    if conflict_review is not None:
        accepted_distinct, review_decisions = _load_conflict_review(conflict_review, snapshot)
        for item in conflicts:
            key = (item["entity"], item["code"], item["value_sha256"])
            if review_decisions.get(key) == "keep_distinct":
                item["resolution"] = "keep_distinct"
                blocked_by_identity.difference_update(
                    ref_key for ref_key in accepted_distinct
                    if any(
                        ref.get("source_prefix") == ref_key[0]
                        and ref.get("entity") == ref_key[1]
                        and ref.get("old_id") == ref_key[2]
                        for ref in item["records"]
                    )
                )
    conflict_keys = {
        (ref["source_prefix"], ref["entity"], ref["old_id"])
        for item in conflicts
        if item.get("resolution") != "keep_distinct"
        for ref in item["records"]
        if ref["source_prefix"] in ALLOWED_SOURCES and "old_id" in ref
    }

    entity_order = _topological_entities(snapshot.foreign_keys)
    planning_order = entity_order or ENTITIES
    maxima = _target_maxima(snapshot)
    allocated = dict(maxima)
    mappings: list[dict[str, Any]] = []
    mapping_index: dict[tuple[str, str, int], int] = {}
    foreign_key_remaps: list[dict[str, Any]] = []
    blocked_reasons: dict[tuple[str, str, int], str] = {}

    by_key = {record.key: record for record in snapshot.sources}
    by_source_entity_id = {(record.prefix, record.entity, record.old_id): record for record in snapshot.sources}

    for entity in planning_order:
        for record in sorted((item for item in snapshot.sources if item.entity == entity), key=lambda item: (item.prefix, item.old_id)):
            key = record.key
            if key in blocked_by_identity or key in conflict_keys:
                blocked_reasons[key] = "identity_conflict"
                continue

            row_remaps: list[dict[str, Any]] = []
            fk_block: str | None = None
            for column, target_entity in sorted(snapshot.foreign_keys.get(record.entity, {}).items()):
                if column not in record.row or record.row[column] is None:
                    row_remaps.append({"column": column, "target_entity": target_entity, "old_id": None, "new_id": None, "status": "null"})
                    continue
                old_parent = record.row[column]
                if type(old_parent) is not int or isinstance(old_parent, bool) or old_parent <= 0:
                    fk_block = "invalid_foreign_key"
                    row_remaps.append({"column": column, "target_entity": target_entity, "old_id": old_parent, "new_id": None, "status": "blocked", "reason": fk_block})
                    continue
                parent_key = (record.prefix, target_entity, old_parent)
                mapped_parent = mapping_index.get(parent_key)
                parent_exists = parent_key in by_source_entity_id
                if mapped_parent is None:
                    fk_block = "foreign_key_parent_unresolved" if parent_exists else "foreign_key_parent_missing"
                    row_remaps.append({"column": column, "target_entity": target_entity, "old_id": old_parent, "new_id": None, "status": "blocked", "reason": fk_block})
                else:
                    row_remaps.append({"column": column, "target_entity": target_entity, "old_id": old_parent, "new_id": mapped_parent, "status": "planned"})

            foreign_key_remaps.append({
                "source_prefix": record.prefix, "entity": record.entity, "old_id": record.old_id,
                "status": "blocked" if fk_block else "planned", "foreign_keys": row_remaps,
            })
            if fk_block:
                blocked_reasons[key] = fk_block
                continue
            allocated[entity] += 1
            new_id = allocated[entity]
            mapping_index[key] = new_id
            mappings.append(_mapping_entry(record, new_id, "insert"))

    # Include blocked rows in the mapping table so every source old id has a
    # visible, idempotent decision.  A null new_id is never an instruction to
    # merge; it is an explicit stop requiring review.
    for record in sorted(snapshot.sources, key=lambda item: (ENTITIES.index(item.entity), item.prefix, item.old_id)):
        if record.key in mapping_index:
            continue
        reason = blocked_reasons.get(record.key, "identity_conflict")
        mappings.append(_mapping_entry(record, None, "manual_review", reason))
    mappings.sort(key=lambda item: (ENTITIES.index(item["entity"]), item["source_prefix"], item["old_id"]))
    foreign_key_remaps.sort(key=lambda item: (ENTITIES.index(item["entity"]), item["source_prefix"], item["old_id"]))

    unresolved_conflicts = [item for item in conflicts if item.get("resolution") != "keep_distinct"]
    status = "ready" if not unresolved_conflicts and not blocked_reasons and entity_order else "blocked"
    plan = {
        "format": PLAN_FORMAT,
        "batch_id": effective_batch,
        "idempotency_key": _sha256({"batch_id": effective_batch, "source_fingerprint": snapshot.source_fingerprint}),
        "source_fingerprint": snapshot.source_fingerprint,
        "target": "sub2api",
        "automatic_merge": False,
        "newapi_included": False,
        "entities": list(ENTITIES),
        "source_counts": {
            prefix: {entity: sum(1 for item in snapshot.sources if item.prefix == prefix and item.entity == entity) for entity in ENTITIES}
            for prefix in ALLOWED_SOURCES
        },
        "target_counts": {entity: sum(1 for item in snapshot.target if item.entity == entity) for entity in ENTITIES},
        "conflict_summary": {
            code: sum(1 for item in conflicts if item["code"] == code)
            for code in ("same_name", "same_email", "same_key", "same_account_fingerprint")
        },
        "conflicts": conflicts,
        "id_mappings": mappings,
        "foreign_key_remaps": foreign_key_remaps,
        "status": status,
    }
    return plan


def plan_from_value(
    value: Mapping[str, Any],
    batch_id: str | None = None,
    conflict_review: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    return build_plan(load_snapshot(value), batch_id=batch_id, conflict_review=conflict_review)


def plan_from_file(
    path: Path,
    batch_id: str | None = None,
    conflict_review: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    return build_plan(load_snapshot_file(path), batch_id=batch_id, conflict_review=conflict_review)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--batch-id")
    parser.add_argument("--conflict-review", type=Path, help="accepted keep_distinct conflict-review report")
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        report = plan_from_file(args.snapshot, args.batch_id, args.conflict_review)
        raw = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.report is not None:
            if args.report.exists() or args.report.is_symlink():
                fail("report_exists")
            args.report.write_text(raw, encoding="utf-8")
        sys.stdout.write(raw)
        return 0 if report["status"] == "ready" else 1
    except PlannerError as error:
        sys.stderr.write(error.code + "\n")
        return 2
    except (OSError, TypeError, ValueError):
        sys.stderr.write("tool_failure\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
