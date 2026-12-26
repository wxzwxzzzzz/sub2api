#!/usr/bin/env python3
"""Import approved non-call rows into the local continuity archive.

The Core merge writes the six operational entities into their normal tables.
This runner preserves the remaining approved rows in two explicit archive
tables, so Lite-only account reset material, quota observations, procurement
history, delivery state and configuration are not silently lost while the
corresponding Lite UI/worker is being ported.

It accepts only local PostgreSQL targets and local JSONL exports. By default
it is a read-only plan. ``--execute`` is required for a local rehearsal write;
remote DSNs are rejected before any psql process is started.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import non_call_allowlist as policy  # noqa: E402
from pg_dual_merge import (  # noqa: E402
    BATCH_ID,
    MAX_ROWS,
    LocalPsql,
    MergeError,
    quote_qualified,
    quote_literal,
)


FORMAT = "gutsai-pg-non-call-archive-v1"
MAX_INPUT_BYTES = 512 * 1024 * 1024
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
CORE_TABLES = frozenset({"users", "accounts", "groups", "proxies", "api_keys", "channels"})


class ArchiveError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fail(code: str) -> None:
    raise ArchiveError(code)


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        _fail("row_not_json_serializable")


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _regular_file(path: Path) -> bytes:
    try:
        info = path.lstat()
    except OSError:
        _fail("input_not_found")
    if path.is_symlink() or not path.is_file():
        _fail("input_not_regular")
    if info.st_size > MAX_INPUT_BYTES:
        _fail("input_too_large")
    try:
        return path.read_bytes()
    except OSError:
        _fail("input_unreadable")


def _strict_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                _fail("duplicate_json_key")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        _fail("invalid_json")


def _load_rows(path: Path) -> list[tuple[str, dict[str, Any]]]:
    raw = _regular_file(path)
    rows: list[tuple[str, dict[str, Any]]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        value = _strict_json(line)
        if not isinstance(value, Mapping) or set(value) != {"table", "row"}:
            _fail("invalid_row_record")
        table = value["table"]
        row = value["row"]
        if not isinstance(table, str) or not TABLE_NAME.fullmatch(table):
            _fail("invalid_table_name")
        if not isinstance(row, dict):
            _fail("invalid_row")
        category = policy.classify_table(table)
        if category is None:
            _fail("unknown_table")
        if category != "retain":
            _fail("non_call_policy_blocked")
        rows.append((table, dict(row)))
        if len(rows) > MAX_ROWS:
            _fail("row_limit_exceeded")
    return rows


def _source_id(row: Mapping[str, Any]) -> str:
    for key in ("id", "uuid", "key", "code", "slug"):
        if key in row and row[key] is not None:
            value = json.dumps(row[key], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            return f"{key}={value}"
    return f"sha256={_sha256(dict(row))}"


def _parse_source_arg(value: str) -> tuple[str, Path]:
    if "=" not in value:
        _fail("invalid_source_argument")
    source, raw_path = value.split("=", 1)
    if not SOURCE_NAME.fullmatch(source) or source not in policy.SOURCES or not raw_path:
        _fail("invalid_source_argument")
    return source, Path(raw_path).expanduser()


def _copy_field(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _copy_block(rows: Sequence[Mapping[str, str]]) -> str:
    columns = "batch_id,source,source_table,source_id,row_sha256,row_data,storage_mode"
    lines = [
        f"COPY {quote_qualified('public', 'gutsai_non_call_archive_rows')} ({columns}) FROM STDIN WITH (FORMAT text);"
    ]
    for row in rows:
        lines.append("\t".join(_copy_field(str(row[key])) for key in columns.split(",")))
    lines.append(r"\.")
    return "\n".join(lines) + "\n"


def build_plan(
    *,
    source_rows: Mapping[str, Sequence[tuple[str, Mapping[str, Any]]]],
    batch_id: str,
) -> dict[str, Any]:
    if not BATCH_ID.fullmatch(batch_id):
        _fail("invalid_batch_id")
    if set(source_rows) != set(policy.SOURCES):
        _fail("source_set_mismatch")

    table_counts: dict[str, dict[str, int]] = {source: {} for source in policy.SOURCES}
    rows: list[dict[str, str]] = []
    seen: dict[tuple[str, str, str], str] = {}
    for source in policy.SOURCES:
        for table, row in source_rows[source]:
            if policy.classify_table(table) != "retain":
                _fail("non_call_policy_blocked")
            source_id = _source_id(row)
            digest = _sha256(dict(row))
            identity = (source, table, source_id)
            previous = seen.get(identity)
            if previous is not None:
                if previous != digest:
                    _fail("conflicting_duplicate_row")
                continue
            seen[identity] = digest
            table_counts[source][table] = table_counts[source].get(table, 0) + 1
            rows.append({
                "batch_id": batch_id,
                "source": source,
                "source_table": table,
                "source_id": source_id,
                "row_sha256": digest,
                "row_data": json.dumps(dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                "storage_mode": "active_core_snapshot" if table in CORE_TABLES else "archive",
            })
    rows.sort(key=lambda item: (item["source"], item["source_table"], item["source_id"]))
    plan_sha256 = _sha256({"format": FORMAT, "batch_id": batch_id, "table_counts": table_counts, "rows": rows})
    return {
        "format": FORMAT,
        "batch_id": batch_id,
        "plan_sha256": plan_sha256,
        "status": "ready",
        "read_only": True,
        "production_connected": False,
        "newapi_included": False,
        "call_records_migrated": False,
        "runtime_state_migrated": False,
        "table_counts": table_counts,
        "rows": rows,
        "summary": {
            "rows_planned": len(rows),
            "tables_planned": sum(len(items) for items in table_counts.values()),
            "active_core_snapshot_rows": sum(1 for item in rows if item["storage_mode"] == "active_core_snapshot"),
            "archive_rows": sum(1 for item in rows if item["storage_mode"] == "archive"),
        },
        "guardrails": {
            "allowlist": "retain_only",
            "usage_logs_migrated": False,
            "newapi_wallet_or_customer_merge": False,
            "remote_target_allowed": False,
            "writes": [],
        },
    }


def _metadata_sql() -> str:
    return """
CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_batches (
    batch_id text PRIMARY KEY,
    plan_sha256 text NOT NULL,
    source_fingerprints jsonb NOT NULL DEFAULT '{}'::jsonb,
    row_counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL CHECK (status IN ('running', 'committed')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz
);
CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_rows (
    batch_id text NOT NULL REFERENCES gutsai_non_call_archive_batches(batch_id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('legacy', 'lite')),
    source_table text NOT NULL,
    source_id text NOT NULL,
    row_sha256 text NOT NULL,
    row_data jsonb NOT NULL,
    storage_mode text NOT NULL DEFAULT 'archive'
        CHECK (storage_mode IN ('archive', 'active_core_snapshot')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (batch_id, source, source_table, source_id)
);
""".strip() + "\n"


def execute_plan(plan: Mapping[str, Any], target_dsn: str, *, dry_run: bool) -> dict[str, Any]:
    try:
        target = LocalPsql(target_dsn)
    except MergeError as error:
        _fail(error.code)
    if dry_run:
        return {key: value for key, value in plan.items() if key != "rows"} | {"writes": []}

    # Ensure the archive tables exist even when the caller is rehearsing
    # against a schema snapshot from just before migration 454.
    try:
        target.run(_metadata_sql(), write=True)
        batch_id = plan["batch_id"]
        plan_sha256 = plan["plan_sha256"]
        existing = target.rows(
            f"SELECT row_to_json(t)::text FROM {quote_qualified('public', 'gutsai_non_call_archive_batches')} t "
            f"WHERE batch_id={quote_literal(batch_id)};"
        )
        if existing:
            item = existing[0]
            if item.get("plan_sha256") == plan_sha256 and item.get("status") == "committed":
                return {
                    "format": FORMAT,
                    "batch_id": batch_id,
                    "plan_sha256": plan_sha256,
                    "status": "unchanged",
                    "idempotent_replay": True,
                    "writes": [],
                }
            _fail("batch_id_reused")

        sql = (
            "BEGIN;\n"
            + f"INSERT INTO gutsai_non_call_archive_batches(batch_id,plan_sha256,row_counts,status) VALUES ({quote_literal(batch_id)},{quote_literal(plan_sha256)},{quote_literal(json.dumps(plan['table_counts'], sort_keys=True))}::jsonb,'running');\n"
            + _copy_block(plan["rows"])
            + f"UPDATE gutsai_non_call_archive_batches SET status='committed',completed_at=clock_timestamp() WHERE batch_id={quote_literal(batch_id)};\nCOMMIT;\n"
        )
        target.run(sql, write=True, timeout=600)
    except MergeError as error:
        _fail(error.code)
    return {
        "format": FORMAT,
        "batch_id": plan["batch_id"],
        "plan_sha256": plan["plan_sha256"],
        "status": "committed",
        "summary": plan["summary"],
        "table_counts": plan["table_counts"],
        "writes": ["gutsai_non_call_archive_batches", "gutsai_non_call_archive_rows"],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", action="append", required=True, metavar="SOURCE=JSONL")
    parser.add_argument("--target-dsn", required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.dry_run and args.execute:
            _fail("conflicting_mode")
        sources: dict[str, Path] = {}
        for raw in args.rows:
            source, path = _parse_source_arg(raw)
            if source in sources:
                _fail("duplicate_source")
            sources[source] = path
        if set(sources) != set(policy.SOURCES):
            _fail("source_set_mismatch")
        source_rows = {source: _load_rows(path) for source, path in sources.items()}
        plan = build_plan(source_rows=source_rows, batch_id=args.batch_id)
        result = execute_plan(plan, args.target_dsn, dry_run=not args.execute)
        rendered = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.report:
            if args.report.exists() or args.report.is_symlink():
                _fail("report_exists")
            args.report.write_text(rendered, encoding="utf-8")
        sys.stdout.write(rendered)
        return 0 if result.get("status") in {"ready", "dry_run", "committed", "unchanged"} else 1
    except (ArchiveError, MergeError) as error:
        sys.stderr.write(str(error) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
