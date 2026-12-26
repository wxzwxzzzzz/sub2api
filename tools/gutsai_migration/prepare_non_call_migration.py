#!/usr/bin/env python3
"""Prepare a strict, offline non-call-data migration plan.

This is the orchestration layer for the three policy/planning tools in this
directory.  It validates the legacy and Lite table inventories with
``non_call_allowlist``, builds the core entity ID plan with
``core_entity_merge``, and builds the Lite business/history plan with
``lite_non_call_merge``.

The command is deliberately a dry-run only.  It does not import a PostgreSQL
driver, open a socket, execute SQL, connect to a database, or write anything
except an explicitly requested local JSON report.  Unknown tables, call
records, and New API data fail closed before any migration actions are
returned.

Examples::

    python3 -IB prepare_non_call_migration.py \
        --legacy-tables legacy-tables.json \
        --lite-tables lite-tables.json \
        --legacy-rows legacy-rows.jsonl \
        --lite-rows lite-rows.json \
        --target-rows current-core-rows.json \
        --output prepare.json

Table files accept a JSON list/object, JSONL table objects, or the plain table
file format already supported by ``non_call_allowlist``.  Row files accept a
JSON list/object or JSONL records with ``table``/``entity`` and either inline
columns or a nested ``row``/``data`` object.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import stat
import sys
from typing import Any, Iterable, Mapping, Sequence


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import core_entity_merge as core  # noqa: E402
import lite_non_call_merge as lite  # noqa: E402
import non_call_allowlist as policy  # noqa: E402


FORMAT = "gutsai-non-call-migration-prepare-v1"
MAX_INPUT_BYTES = 128 * 1024 * 1024
SOURCES = ("legacy", "lite")
CORE_ENTITIES = frozenset(core.ENTITIES)
BATCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


class PrepareError(ValueError):
    """A stable public error code for input and CLI failures."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RowEntry:
    table: str
    row: dict[str, Any]


def _fail(code: str) -> None:
    raise PrepareError(code)


def _regular_file(path: Path) -> bytes:
    try:
        info = path.lstat()
    except OSError:
        _fail("input_not_found")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail("input_not_regular")
    if info.st_size > MAX_INPUT_BYTES:
        _fail("input_too_large")
    try:
        return path.read_bytes()
    except OSError:
        _fail("input_unreadable")


def _strict_json(raw: bytes) -> Any:
    def duplicate_check(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                _fail("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        _fail("invalid_json_number")

    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=duplicate_check,
            parse_constant=reject_constant,
        )
    except PrepareError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        _fail("invalid_json")


def _load_json_or_jsonl(path: Path) -> tuple[Any, bool]:
    """Return the parsed value and whether the source was JSON/JSONL.

    A plain text fallback is intentionally left to ``load_table_names``.  It
    lets existing table inventories be reused without weakening JSON row
    validation.
    """

    raw = _regular_file(path)
    if not raw.strip():
        _fail("empty_input")
    try:
        return _strict_json(raw), True
    except PrepareError as error:
        if error.code not in {"invalid_json", "invalid_json_number"}:
            raise

    values: list[Any] = []
    try:
        text = raw.decode("utf-8")
        for line in text.splitlines():
            if not line.strip():
                continue
            values.append(_strict_json(line.encode("utf-8")))
    except (UnicodeDecodeError, PrepareError):
        _fail("invalid_json")
    if not values:
        _fail("empty_input")
    return values, True


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        _fail("non_json_value")


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


_NEWAPI_MARKER_KEYS = frozenset({
    "source", "source_system", "system", "database", "repository", "origin",
    "platform", "table", "source_table", "target_table", "dataset", "prefix",
})


def _has_newapi(value: Any, *, marker_key: bool = False) -> bool:
    """Reject explicit New API provenance, not ordinary user text."""
    if isinstance(value, str):
        normalized = value.casefold().replace("-", "_")
        return marker_key and ("newapi" in normalized or "new_api" in normalized)
    if isinstance(value, Mapping):
        return any(
            _has_newapi(key, marker_key=True)
            or _has_newapi(item, marker_key=str(key).casefold() in _NEWAPI_MARKER_KEYS)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_newapi(item, marker_key=marker_key) for item in value)
    return False


def _normalize_table(value: Any) -> str:
    if not isinstance(value, str):
        _fail("invalid_table_name")
    try:
        table = policy.normalize_table_name(value)
    except policy.AllowlistError as error:
        _fail(str(error))
    if not TABLE_RE.fullmatch(table):
        _fail("invalid_table_name")
    return table


def _load_table_names(path: Path) -> tuple[tuple[str, ...], Any]:
    """Load a table inventory and return normalized names plus raw document."""

    try:
        value, _ = _load_json_or_jsonl(path)
    except PrepareError as error:
        if error.code not in {"invalid_json", "invalid_json_number"}:
            raise
        try:
            return policy.parse_table_file(path), None
        except policy.AllowlistError as policy_error:
            _fail(str(policy_error))

    try:
        entries = lite.parse_table_inventory(value)
    except lite.LiteMergeError as error:
        _fail(error.code)
    return tuple(entry.name for entry in entries), value


def _row_payload(item: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    table = item.get("table", item.get("source_table", item.get("entity", item.get("_table"))))
    if table is None:
        _fail("row_missing_table")
    if "row" in item or "data" in item:
        payload = item.get("row", item.get("data"))
        if not isinstance(payload, dict):
            _fail("row_payload_not_object")
        reserved = {"table", "source_table", "entity", "_table", "row", "data"}
        if set(item) - reserved:
            _fail("ambiguous_row_payload")
    else:
        payload = {
            key: value
            for key, value in item.items()
            if key not in {"table", "source_table", "entity", "_table"}
        }
    return table, dict(payload)


def _row_items(value: Any) -> list[Any]:
    if isinstance(value, Mapping) and "rows" in value:
        if set(value) - {"rows", "source", "format"} or not isinstance(value["rows"], list):
            _fail("invalid_rows_document")
        return list(value["rows"])
    if isinstance(value, list):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    _fail("invalid_rows_document")


def _load_rows(path: Path) -> tuple[tuple[RowEntry, ...], Any]:
    value, _ = _load_json_or_jsonl(path)
    try:
        items = _row_items(value)
    except PrepareError:
        raise
    rows: list[RowEntry] = []
    for item in items:
        if not isinstance(item, Mapping):
            _fail("invalid_row")
        table_value, payload = _row_payload(item)
        table = _normalize_table(table_value)
        rows.append(RowEntry(table, payload))
    return tuple(rows), value


def _input_tables(
    names: Iterable[str],
    rows: Iterable[RowEntry],
) -> tuple[str, ...]:
    result = {_normalize_table(name) for name in names}
    result.update(_normalize_table(row.table) for row in rows)
    return tuple(sorted(result))


def _blocking_policy_violations(
    report: Mapping[str, Any],
    *,
    raw_documents: Iterable[Any],
    extra_tables: Mapping[str, Iterable[str]] | None = None,
) -> list[dict[str, str]]:
    violations: list[dict[str, str]] = []
    if any(_has_newapi(document) for document in raw_documents if document is not None):
        violations.append({"code": "newapi_data_forbidden", "scope": "input"})

    for source, item in sorted(report["sources"].items()):
        for table in item["unknown_tables"]:
            violations.append({"code": "unknown_table", "scope": source, "table": table})
        # Known call/runtime tables in a table inventory are intentionally
        # excluded, not a reason to block the complete non-call plan.  A
        # supplied row from one of these tables is blocked below via the
        # explicit *_rows scopes.  This lets a full pg_restore inventory be
        # used safely while still preventing accidental call-data import.

    for scope, tables in sorted((extra_tables or {}).items()):
        for table in sorted(set(tables)):
            normalized = _normalize_table(table)
            if "newapi" in normalized or "new_api" in normalized:
                violations.append({"code": "newapi_data_forbidden", "scope": scope, "table": normalized})
            category = policy.classify_table(normalized)
            if category is None:
                violations.append({"code": "unknown_table", "scope": scope, "table": normalized})
            elif category == "exclude_call_records":
                violations.append({"code": "call_record_forbidden", "scope": scope, "table": normalized})
    # The same table can appear in both the explicit inventory and row input;
    # one deterministic violation is enough for a blocked report.
    unique = {tuple(sorted(item.items())) for item in violations}
    return [dict(item) for item in sorted(unique, key=lambda item: tuple(item))]


def _retained_table_plan(report: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for source, item in sorted(report["sources"].items()):
        result[source] = [
            {
                "action": "retain_table",
                "source": source,
                "source_table": table,
                "target_table": table,
                "idempotency_key": f"{source}:table:{table}",
                "dry_run": True,
            }
            for table in item["tables"]["retain"]
        ]
    return result


def _exclusion_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for source, item in sorted(report["sources"].items()):
        summary[source] = {
            "observed": len(item["observed_tables"]),
            "retained": item["counts"]["retain"],
            "excluded_call_records": item["counts"]["exclude_call_records"],
            "excluded_runtime_state": item["counts"]["exclude_runtime_state"],
            "excluded_non_scope": item["counts"]["exclude_non_scope"],
            "unknown": len(item["unknown_tables"]),
            "excluded_tables": sorted(
                item["tables"]["exclude_call_records"]
                + item["tables"]["exclude_runtime_state"]
                + item["tables"]["exclude_non_scope"]
            ),
        }
    return summary


def _core_snapshot(
    *,
    target_rows: Sequence[RowEntry],
    legacy_rows: Sequence[RowEntry],
    lite_rows: Sequence[RowEntry],
) -> dict[str, Any]:
    def entities(rows: Sequence[RowEntry]) -> dict[str, list[dict[str, Any]]]:
        result = {entity: [] for entity in core.ENTITIES}
        for entry in rows:
            if entry.table in CORE_ENTITIES:
                result[entry.table].append(dict(entry.row))
        return result

    return {
        "format": core.SNAPSHOT_FORMAT,
        "target": entities(target_rows),
        "sources": [
            {"prefix": "legacy", "entities": entities(legacy_rows)},
            {"prefix": "lite", "entities": entities(lite_rows)},
        ],
    }


def _core_plan_or_skip(
    *,
    target_rows: Sequence[RowEntry],
    legacy_rows: Sequence[RowEntry],
    lite_rows: Sequence[RowEntry],
    batch_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source_core_rows = [
        entry
        for entry in (*legacy_rows, *lite_rows)
        if entry.table in CORE_ENTITIES
    ]
    if not source_core_rows and not target_rows:
        return {
            "format": "gutsai-core-entity-merge-plan-v1",
            "status": "not_run",
            "reason": "no_core_entity_rows",
            "dry_run": True,
            "writes": [],
            "conflicts": [],
            "conflict_summary": {
                "same_name": 0,
                "same_email": 0,
                "same_key": 0,
                "same_account_fingerprint": 0,
            },
        }, []
    try:
        plan = core.plan_from_value(_core_snapshot(
            target_rows=target_rows,
            legacy_rows=legacy_rows,
            lite_rows=lite_rows,
        ), batch_id=f"{batch_id}:core")
    except core.PlannerError as error:
        return {
            "format": "gutsai-core-entity-merge-plan-v1",
            "status": "blocked",
            "reason": error.code,
            "dry_run": True,
            "writes": [],
            "conflicts": [],
            "conflict_summary": {
                "same_name": 0,
                "same_email": 0,
                "same_key": 0,
                "same_account_fingerprint": 0,
            },
        }, [{"code": error.code, "scope": "core_entity_merge"}]
    return plan, list(plan.get("conflicts", []))


def _conflict_report(
    *,
    core_plan: Mapping[str, Any],
    lite_error: str | None,
) -> dict[str, Any]:
    summary = dict(core_plan.get("conflict_summary", {}))
    return {
        "status": "blocked" if core_plan.get("status") == "blocked" or lite_error else "ok",
        "core": {
            "status": core_plan.get("status", "not_run"),
            "summary": summary,
            "conflicts": list(core_plan.get("conflicts", [])),
        },
        "lite": {
            "status": "blocked" if lite_error else "ok",
            "error": lite_error,
        },
    }


def _batch_seed(
    *,
    source_tables: Mapping[str, Sequence[str]],
    target_tables: Sequence[str],
    legacy_rows: Sequence[RowEntry],
    lite_rows: Sequence[RowEntry],
    target_rows: Sequence[RowEntry],
) -> dict[str, Any]:
    def rows_value(rows: Sequence[RowEntry]) -> list[dict[str, Any]]:
        return sorted(
            ({"table": row.table, "row": row.row} for row in rows),
            key=lambda item: _canonical(item),
        )

    return {
        "format": FORMAT,
        "source_tables": {source: list(source_tables[source]) for source in SOURCES},
        "target_tables": list(target_tables),
        "legacy_rows": rows_value(legacy_rows),
        "lite_rows": rows_value(lite_rows),
        "target_rows": rows_value(target_rows),
    }


def prepare(
    *,
    legacy_tables: Sequence[str],
    lite_tables: Sequence[str],
    legacy_rows: Sequence[RowEntry] = (),
    lite_rows: Sequence[RowEntry] = (),
    target_tables: Sequence[str] = (),
    target_rows: Sequence[RowEntry] = (),
    raw_documents: Sequence[Any] = (),
    batch_id: str | None = None,
) -> dict[str, Any]:
    """Build the aggregate JSON plan without database access or writes."""

    source_tables = {
        "legacy": _input_tables(legacy_tables, legacy_rows),
        "lite": _input_tables(lite_tables, lite_rows),
    }
    normalized_target_tables = _input_tables(target_tables, target_rows)
    report = policy.build_report(source_tables, normalized_target_tables or None)
    violations = _blocking_policy_violations(
        report,
        raw_documents=raw_documents,
        extra_tables={
            "legacy": (),
            "lite": (),
            "target": normalized_target_tables,
            "legacy_rows": tuple(row.table for row in legacy_rows),
            "lite_rows": tuple(row.table for row in lite_rows),
            "target_rows": tuple(row.table for row in target_rows),
        },
    )

    seed = _batch_seed(
        source_tables=source_tables,
        target_tables=normalized_target_tables,
        legacy_rows=legacy_rows,
        lite_rows=lite_rows,
        target_rows=target_rows,
    )
    if batch_id is not None and not BATCH_RE.fullmatch(batch_id):
        _fail("invalid_batch_id")
    effective_batch = batch_id or f"prepare-{_sha256(seed)[:24]}"

    core_plan: dict[str, Any]
    lite_plan: dict[str, Any]
    core_conflicts: list[dict[str, Any]] = []
    lite_error: str | None = None
    if violations:
        core_plan = {
            "format": "gutsai-core-entity-merge-plan-v1",
            "status": "blocked",
            "reason": "input_policy_blocked",
            "dry_run": True,
            "writes": [],
            "conflicts": [],
            "conflict_summary": {},
        }
        lite_plan = {
            "format": lite.FORMAT,
            "status": "blocked",
            "reason": "input_policy_blocked",
            "dry_run": True,
            "writes": [],
            "actions": [],
            "summary": {},
        }
    else:
        core_plan, core_conflicts = _core_plan_or_skip(
            target_rows=target_rows,
            legacy_rows=legacy_rows,
            lite_rows=lite_rows,
            batch_id=effective_batch,
        )
        try:
            lite_plan = lite.build_plan(
                inventory=[lite.TableEntry(name) for name in source_tables["lite"]],
                rows=[lite.RowEntry(entry.table, dict(entry.row)) for entry in lite_rows],
                source="lite",
            )
        except lite.LiteMergeError as error:
            lite_error = error.code
            lite_plan = {
                "format": lite.FORMAT,
                "status": "blocked",
                "reason": error.code,
                "dry_run": True,
                "writes": [],
                "actions": [],
                "summary": {},
            }

    conflicts = _conflict_report(core_plan=core_plan, lite_error=lite_error)
    blocked = bool(violations) or conflicts["status"] == "blocked"
    return {
        "format": FORMAT,
        "batch_id": effective_batch,
        "status": "blocked" if blocked else "ready",
        "dry_run": True,
        "read_only": True,
        "production_connected": False,
        "writes": [],
        "newapi_included": False,
        "sources": list(SOURCES),
        "policy": report,
        "exclusion_summary": _exclusion_summary(report),
        "retained_table_plan": _retained_table_plan(report) if not violations else {},
        "core_entity_plan": core_plan,
        "lite_non_call_plan": lite_plan,
        "conflict_report": conflicts,
        "blocking": violations + [
            {"code": "core_conflict", "scope": "core_entity_merge"}
            for _ in ([1] if core_plan.get("status") == "blocked" and not violations else [])
        ] + ([{"code": lite_error, "scope": "lite_non_call_merge"}] if lite_error else []),
        "guardrails": {
            "unknown_tables_block": True,
            "call_records_block": True,
            "newapi_data_block": True,
            "usage_logs_migrated": False,
            "newapi_wallet_or_customer_merge": False,
            "database_access": False,
            "automatic_merge": False,
        },
        "input_summary": {
            "legacy_tables": len(source_tables["legacy"]),
            "lite_tables": len(source_tables["lite"]),
            "target_tables": len(normalized_target_tables),
            "legacy_rows": len(legacy_rows),
            "lite_rows": len(lite_rows),
            "target_rows": len(target_rows),
        },
    }


def prepare_from_files(
    *,
    legacy_tables_path: Path,
    lite_tables_path: Path,
    legacy_rows_path: Path | None = None,
    lite_rows_path: Path | None = None,
    target_tables_path: Path | None = None,
    target_rows_path: Path | None = None,
    batch_id: str | None = None,
) -> dict[str, Any]:
    legacy_tables, legacy_doc = _load_table_names(legacy_tables_path)
    lite_tables, lite_doc = _load_table_names(lite_tables_path)
    legacy_rows, legacy_rows_doc = _load_rows(legacy_rows_path) if legacy_rows_path else ((), None)
    lite_rows, lite_rows_doc = _load_rows(lite_rows_path) if lite_rows_path else ((), None)
    target_tables, target_tables_doc = _load_table_names(target_tables_path) if target_tables_path else ((), None)
    target_rows, target_rows_doc = _load_rows(target_rows_path) if target_rows_path else ((), None)
    return prepare(
        legacy_tables=legacy_tables,
        lite_tables=lite_tables,
        legacy_rows=legacy_rows,
        lite_rows=lite_rows,
        target_tables=target_tables,
        target_rows=target_rows,
        raw_documents=(
            legacy_doc,
            lite_doc,
            legacy_rows_doc,
            lite_rows_doc,
            target_tables_doc,
            target_rows_doc,
        ),
        batch_id=batch_id,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-tables", "--legacy-inventory", dest="legacy_tables", type=Path, required=True)
    parser.add_argument("--lite-tables", "--lite-inventory", dest="lite_tables", type=Path, required=True)
    parser.add_argument("--legacy-rows", type=Path)
    parser.add_argument("--lite-rows", type=Path)
    parser.add_argument("--target-tables", "--target-inventory", dest="target_tables", type=Path)
    parser.add_argument("--target-rows", type=Path)
    parser.add_argument("--batch-id")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="rejected intentionally: this command never connects to or writes a database",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.execute:
            _fail("execution_not_supported")
        report = prepare_from_files(
            legacy_tables_path=args.legacy_tables,
            lite_tables_path=args.lite_tables,
            legacy_rows_path=args.legacy_rows,
            lite_rows_path=args.lite_rows,
            target_tables_path=args.target_tables,
            target_rows_path=args.target_rows,
            batch_id=args.batch_id,
        )
        rendered = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.output:
            if args.output.exists() or args.output.is_symlink():
                _fail("output_exists")
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0 if report["status"] == "ready" else 1
    except PrepareError as error:
        sys.stderr.write(error.code + "\n")
        return 2
    except (OSError, TypeError, ValueError):
        sys.stderr.write("tool_failure\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
