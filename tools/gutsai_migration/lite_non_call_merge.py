#!/usr/bin/env python3
"""Build an offline, idempotent merge plan for Lite-only non-call data.

This module intentionally stops at a JSON plan.  It never imports a database
driver, opens a socket, runs SQL, or writes to a production target.  The plan
can be reviewed and used by a later, separately approved migration runner.

Inputs are either a table inventory or JSON/JSONL rows.  A table inventory may
be a JSON list of table names, or an object containing ``tables``.  Row input
accepts records such as::

    {"table": "lite_order_records", "id": 7, "status": "paid"}
    {"table": "lite_order_records", "row": {"id": 7, "status": "paid"}}

The default policy keeps Lite-specific business/history tables and excludes
usage, call, log, queue, runtime, and session tables.  Unknown/non-Lite tables
are reported as skipped rather than being imported accidentally.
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


FORMAT = "gutsai-lite-non-call-merge-v1"
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_ROWS = 1_000_000
MAX_TABLE_NAME = 63
TABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
TOKEN = re.compile(r"[a-z0-9]+")

# This is deliberately a policy list, not an inferred database schema.
DEFAULT_EXCLUDED_TOKENS = frozenset(
    {"usage", "call", "calls", "log", "logs", "queue", "runtime", "session", "sessions"}
)

# Known Lite-only tables observed during the offline inventory.  The pattern
# fallback below allows a future Lite release to add the same business domain
# with a slightly different suffix without importing unrelated tables.
EXPLICIT_RETAINED_TABLES = frozenset(
    {
        "lite_account_events",
        "lite_account_load",
        "lite_account_login_materials",
        "lite_authorizations",
        "lite_quota_samples",
        "lite_activity",
        "lite_delivery_items",
        "lite_order_records",
        "lite_units",
        "procurement_prices",
        "procurement_merchant_names",
        "procurement_storefronts",
    }
)
RETAINED_DOMAIN_TOKENS = frozenset(
    {
        "procurement",
        "merchant",
        "merchants",
        "storefront",
        "storefronts",
        "delivery",
        "deliveries",
        "order",
        "orders",
        "inventory",
        "unit",
        "units",
        "quota",
        "authorization",
        "authorizations",
        "activity",
    }
)


class LiteMergeError(ValueError):
    """A fixed public error code; no input rows or local paths are echoed."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TableEntry:
    name: str
    row_count: int | None = None
    columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class RowEntry:
    table: str
    row: dict[str, Any]


def _fail(code: str) -> None:
    raise LiteMergeError(code)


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


def _json_load(raw: bytes) -> Any:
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
    except LiteMergeError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        _fail("invalid_json")


def _load_json_or_jsonl(path: Path) -> Any:
    raw = _regular_file(path)
    if not raw.strip():
        _fail("empty_input")
    try:
        return _json_load(raw)
    except LiteMergeError as error:
        if error.code not in {"invalid_json", "invalid_json_number"}:
            raise
    # JSONL is accepted only after the complete JSON document path fails.  A
    # malformed line therefore fails closed and never produces a partial plan.
    values: list[Any] = []
    try:
        for line in raw.decode("utf-8").splitlines():
            if not line.strip():
                continue
            values.append(_json_load(line.encode("utf-8")))
    except (UnicodeDecodeError, LiteMergeError):
        _fail("invalid_json")
    if not values:
        _fail("empty_input")
    return values


def normalize_table_name(value: Any) -> str:
    if not isinstance(value, str):
        _fail("invalid_table_name")
    name = value.strip().lower()
    if len(name) > MAX_TABLE_NAME or not TABLE_NAME.fullmatch(name):
        _fail("invalid_table_name")
    return name


def _non_negative_int(value: Any, *, optional: bool = True) -> int | None:
    if value is None and optional:
        return None
    if type(value) is not int or value < 0:
        _fail("invalid_row_count")
    return value


def _columns(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        _fail("invalid_columns")
    names = tuple(normalize_table_name(item) for item in value)
    if len(set(names)) != len(names):
        _fail("duplicate_column")
    return names


def _table_from_item(item: Any) -> TableEntry:
    if isinstance(item, str):
        return TableEntry(normalize_table_name(item))
    if not isinstance(item, dict):
        _fail("invalid_table_entry")
    name = item.get("name", item.get("table", item.get("source_table")))
    if name is None:
        _fail("invalid_table_entry")
    allowed = {"name", "table", "source_table", "row_count", "count", "columns"}
    if set(item) - allowed:
        _fail("invalid_table_entry")
    row_count = item.get("row_count", item.get("count"))
    return TableEntry(normalize_table_name(name), _non_negative_int(row_count), _columns(item.get("columns")))


def parse_table_inventory(value: Any) -> list[TableEntry]:
    """Parse a source table list without touching a database."""
    if isinstance(value, dict) and "tables" in value:
        if set(value) - {"tables", "source", "format"} or not isinstance(value["tables"], list):
            _fail("invalid_table_inventory")
        items = value["tables"]
    elif isinstance(value, dict) and any(key in value for key in ("name", "table", "source_table")):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        _fail("invalid_table_inventory")

    entries: dict[str, TableEntry] = {}
    for item in items:
        entry = _table_from_item(item)
        previous = entries.get(entry.name)
        if previous is not None and previous != entry:
            _fail("conflicting_table_entry")
        entries[entry.name] = entry
    return [entries[name] for name in sorted(entries)]


def _row_payload(item: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    table = item.get("table", item.get("source_table", item.get("_table")))
    if table is None:
        _fail("row_missing_table")
    if "row" in item or "data" in item:
        payload = item.get("row", item.get("data"))
        if not isinstance(payload, dict):
            _fail("row_payload_not_object")
        reserved = {"table", "source_table", "_table", "row", "data"}
        if set(item) - reserved:
            _fail("ambiguous_row_payload")
    else:
        payload = {key: value for key, value in item.items() if key not in {"table", "source_table", "_table"}}
    return table, payload


def parse_rows(value: Any) -> list[RowEntry]:
    """Parse JSON or JSONL rows with an explicit source table per row."""
    if isinstance(value, dict) and "rows" in value:
        if set(value) - {"rows", "source", "format"} or not isinstance(value["rows"], list):
            _fail("invalid_rows_document")
        items = value["rows"]
    elif isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        items = [value]
    else:
        _fail("invalid_rows_document")

    if len(items) > MAX_ROWS:
        _fail("too_many_rows")
    result: list[RowEntry] = []
    for item in items:
        if not isinstance(item, dict):
            _fail("invalid_row")
        table, payload = _row_payload(item)
        result.append(RowEntry(normalize_table_name(table), dict(payload)))
    return result


def load_table_inventory(path: Path) -> list[TableEntry]:
    return parse_table_inventory(_load_json_or_jsonl(path))


def load_rows(path: Path) -> list[RowEntry]:
    return parse_rows(_load_json_or_jsonl(path))


def _tokens(table: str) -> set[str]:
    return set(TOKEN.findall(table))


def exclusion_reason(table: str, excluded_tokens: Iterable[str] = DEFAULT_EXCLUDED_TOKENS) -> str | None:
    tokens = _tokens(normalize_table_name(table))
    if tokens & set(excluded_tokens):
        return "default_non_call_exclusion"
    return None


def retained_reason(table: str, excluded_tokens: Iterable[str] = DEFAULT_EXCLUDED_TOKENS) -> str | None:
    name = normalize_table_name(table)
    if exclusion_reason(name, excluded_tokens):
        return None
    if name in EXPLICIT_RETAINED_TABLES:
        return "explicit_lite_business_table"
    tokens = _tokens(name)
    # A lite_ prefix is required for generic Lite tables.  Procurement and
    # storefront tables are known Lite domains even when their prefix is absent.
    if name.startswith("lite_"):
        return "lite_prefixed_business_table"
    if tokens & RETAINED_DOMAIN_TOKENS:
        return "known_lite_business_domain"
    return None


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        _fail("row_not_json_serializable")


def _row_identity(row: Mapping[str, Any]) -> tuple[str, str]:
    # Prefer stable database identity columns.  Values are represented as
    # canonical JSON so numeric/string IDs cannot silently collide.
    for key in ("id", "uuid", "key", "code", "slug"):
        if key in row and row[key] is not None:
            return key, json.dumps(row[key], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256", hashlib.sha256(_json_bytes(dict(row))).hexdigest()


def _source_id(identity: tuple[str, str]) -> str:
    field, value = identity
    return f"{field}={value}"


def _row_action(source: str, target_schema: str, entry: RowEntry) -> tuple[dict[str, Any], dict[str, Any]]:
    identity = _source_id(_row_identity(entry.row))
    digest = hashlib.sha256(_json_bytes(entry.row)).hexdigest()
    key = f"{source}:{entry.table}:{identity}"
    mapping = {
        "source": source,
        "source_table": entry.table,
        "source_id": identity,
        "target_schema": target_schema,
        "target_table": entry.table,
        "idempotency_key": key,
    }
    action = {
        "action": "upsert",
        "source": source,
        "source_table": entry.table,
        "target_schema": target_schema,
        "target_table": entry.table,
        "idempotency_key": key,
        "match": {"source": source, "source_table": entry.table, "source_id": identity},
        "row_sha256": digest,
        "on_conflict": "update_if_hash_diff",
        "row": entry.row,
    }
    return action, mapping


def build_plan(
    *,
    inventory: Sequence[TableEntry] | None = None,
    rows: Sequence[RowEntry] | None = None,
    source: str = "lite",
    target_schema: str = "public",
    excluded_tokens: Iterable[str] = DEFAULT_EXCLUDED_TOKENS,
) -> dict[str, Any]:
    """Create a deterministic plan.  This function performs no I/O."""
    if inventory is None and rows is None:
        _fail("missing_input")
    if not isinstance(source, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", source):
        _fail("invalid_source")
    if not isinstance(target_schema, str) or not TABLE_NAME.fullmatch(target_schema):
        _fail("invalid_target_schema")
    excluded = sorted({normalize_table_name(token) for token in excluded_tokens})
    inventory_entries = list(inventory or ())
    row_entries = list(rows or ())
    if len(row_entries) > MAX_ROWS:
        _fail("too_many_rows")

    all_tables: set[str] = set()
    table_entries: dict[str, TableEntry] = {}
    for entry in inventory_entries:
        if not isinstance(entry, TableEntry):
            _fail("invalid_table_entry")
        name = normalize_table_name(entry.name)
        normalized = TableEntry(name, _non_negative_int(entry.row_count), _columns(list(entry.columns)))
        previous = table_entries.get(name)
        if previous is not None and previous != normalized:
            _fail("conflicting_table_entry")
        table_entries[name] = normalized
        all_tables.add(name)
    for entry in row_entries:
        if not isinstance(entry, RowEntry):
            _fail("invalid_row")
        all_tables.add(normalize_table_name(entry.table))

    table_actions: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    retained_tables: set[str] = set()
    excluded_tables: set[str] = set()
    for name in sorted(all_tables):
        excluded_reason = exclusion_reason(name, excluded)
        if excluded_reason:
            excluded_tables.add(name)
            skipped.append({"table": name, "reason": excluded_reason})
            continue
        reason = retained_reason(name, excluded)
        if reason is None:
            skipped.append({"table": name, "reason": "not_lite_specific"})
            continue
        retained_tables.add(name)
        entry = table_entries.get(name, TableEntry(name))
        table_actions.append(
            {
                "action": "import_table",
                "source": source,
                "source_table": name,
                "target_schema": target_schema,
                "target_table": name,
                "idempotency_key": f"{source}:table:{name}",
                "on_conflict": "same_source_table",
                "row_count": entry.row_count,
                "columns": list(entry.columns),
            }
        )

    row_actions: list[dict[str, Any]] = []
    mappings: list[dict[str, Any]] = []
    seen_rows: dict[str, str] = {}
    duplicate_rows = 0
    for entry in row_entries:
        table = normalize_table_name(entry.table)
        if table not in retained_tables:
            continue
        action, mapping = _row_action(source, target_schema, RowEntry(table, dict(entry.row)))
        key = action["idempotency_key"]
        previous_hash = seen_rows.get(key)
        if previous_hash is not None:
            if previous_hash != action["row_sha256"]:
                _fail("conflicting_duplicate_row")
            duplicate_rows += 1
            continue
        seen_rows[key] = action["row_sha256"]
        row_actions.append(action)
        mappings.append(mapping)

    table_actions.sort(key=lambda item: item["target_table"])
    row_actions.sort(key=lambda item: item["idempotency_key"])
    mappings.sort(key=lambda item: item["idempotency_key"])
    skipped.sort(key=lambda item: (item["table"], item["reason"]))
    actions = [*table_actions, *row_actions]
    return {
        "format": FORMAT,
        "source": source,
        "target_schema": target_schema,
        "dry_run": True,
        "read_only": True,
        "production_connected": False,
        "writes": [],
        "idempotency": {
            "key": "source:table:source_id",
            "row_conflict": "update_if_hash_diff",
            "duplicate_identical_rows": "deduplicate",
        },
        "excluded_tokens": excluded,
        "table_actions": table_actions,
        "row_actions": row_actions,
        "actions": actions,
        "mappings": mappings,
        "skipped": skipped,
        "summary": {
            "tables_seen": len(all_tables),
            "tables_retained": len(retained_tables),
            "tables_excluded": len(excluded_tables),
            "tables_skipped": len(skipped) - len(excluded_tables),
            "rows_seen": len(row_entries),
            "rows_planned": len(row_actions),
            "rows_deduplicated": duplicate_rows,
        },
    }


def plan_from_files(
    *,
    inventory_path: Path | None = None,
    rows_path: Path | None = None,
    source: str = "lite",
    target_schema: str = "public",
) -> dict[str, Any]:
    if inventory_path is None and rows_path is None:
        _fail("missing_input")
    inventory = load_table_inventory(inventory_path) if inventory_path else None
    rows = load_rows(rows_path) if rows_path else None
    return build_plan(inventory=inventory, rows=rows, source=source, target_schema=target_schema)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, help="local JSON/JSONL source table inventory")
    parser.add_argument("--rows", type=Path, help="local JSON/JSONL source rows")
    parser.add_argument("--source", default="lite")
    parser.add_argument("--target-schema", default="public")
    parser.add_argument("--output", type=Path, help="local JSON plan path; stdout when omitted")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="rejected intentionally: this tool never connects to or writes a database",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.execute:
            _fail("execution_not_supported")
        plan = plan_from_files(
            inventory_path=args.inventory,
            rows_path=args.rows,
            source=args.source,
            target_schema=args.target_schema,
        )
        rendered = json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except LiteMergeError as error:
        sys.stderr.write(error.code + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
