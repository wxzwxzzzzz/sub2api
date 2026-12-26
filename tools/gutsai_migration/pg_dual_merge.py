#!/usr/bin/env python3
"""Local-only PostgreSQL dual-source merge skeleton.

This tool deliberately does not discover or connect to a production database.
It accepts only local PostgreSQL DSNs and local pg_dump files.  A dump is a
source *artifact*; merge execution requires a separate local restore DSN so
that restoring a dump is an explicit, isolated step.

The first version is intentionally plan-driven.  It copies only tables named
by a JSON plan, allocates destination IDs through PostgreSQL defaults, and
records ``source_prefix + entity + old_id -> new_id`` in a batch-scoped map.
It does not infer business identity, replay payments, merge wallets, or
deduplicate rows by time/amount.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit


FORMAT = "gutsai-pg-dual-merge-v1"
MAX_PLAN_BYTES = 2 * 1024 * 1024
MAX_DUMP_BYTES = 512 * 1024 * 1024 * 1024
MAX_ROWS = 2_000_000
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
BATCH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class MergeError(RuntimeError):
    """Fixed-code error; CLI output never echoes DSNs, SQL, paths, or rows."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def fail(code: str) -> None:
    raise MergeError(code)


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
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        fail("invalid_json")


def _regular_file(path: Path, maximum: int) -> bytes:
    try:
        stat = path.lstat()
    except OSError:
        fail("input_not_found")
    if path.is_symlink() or not path.is_file():
        fail("input_not_regular")
    if stat.st_size > maximum:
        fail("input_too_large")
    try:
        return path.read_bytes()
    except OSError:
        fail("input_unreadable")


def _file_sha256(path: Path, maximum: int) -> tuple[int, str, bytes]:
    try:
        stat = path.lstat()
    except OSError:
        fail("input_not_found")
    if path.is_symlink() or not path.is_file():
        fail("input_not_regular")
    if stat.st_size > maximum:
        fail("input_too_large")
    digest = hashlib.sha256()
    prefix = bytearray()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                if len(prefix) < 32:
                    prefix.extend(chunk[:32 - len(prefix)])
                digest.update(chunk)
    except OSError:
        fail("input_unreadable")
    return stat.st_size, digest.hexdigest(), bytes(prefix)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        fail("invalid_identifier")
    return value


def quote_identifier(value: str) -> str:
    """Quote an already validated PostgreSQL identifier."""
    return '"' + _identifier(value).replace('"', '""') + '"'


def quote_qualified(schema: str, table: str) -> str:
    return f"{quote_identifier(schema)}.{quote_identifier(table)}"


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True)
class ForeignKey:
    column: str
    entity: str


@dataclass(frozen=True)
class TableSpec:
    schema: str
    name: str
    entity: str
    id_column: str
    foreign_keys: tuple[ForeignKey, ...]


@dataclass(frozen=True)
class SourceSpec:
    name: str
    prefix: str


@dataclass(frozen=True)
class RowRewrite:
    source_prefix: str
    entity: str
    old_id: int
    columns: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class MergePlan:
    schema: str
    sources: tuple[SourceSpec, ...]
    tables: tuple[TableSpec, ...]
    rewrites: tuple[RowRewrite, ...]
    raw_sha256: str

    @property
    def entities(self) -> set[str]:
        return {item.entity for item in self.tables}


@dataclass(frozen=True)
class InputRef:
    name: str
    kind: str  # dsn or dump
    value: str
    fingerprint: str


@dataclass(frozen=True)
class Column:
    name: str
    nullable: bool
    default: str | None
    identity: str
    generated: str

    @property
    def insertable(self) -> bool:
        return self.identity == "NO" and self.generated == "NEVER"


def load_plan(path: Path) -> MergePlan:
    raw = _regular_file(path, MAX_PLAN_BYTES)
    value = _strict_json(raw)
    if not isinstance(value, dict) or value.get("format") != FORMAT:
        fail("invalid_plan_format")
    if set(value) - {"format", "schema", "sources", "tables", "rewrites"}:
        fail("invalid_plan_fields")

    schema = _identifier(value["schema"])
    sources_value = value["sources"]
    if not isinstance(sources_value, list) or not sources_value:
        fail("invalid_plan_sources")
    sources: list[SourceSpec] = []
    seen_sources: set[str] = set()
    seen_prefixes: set[str] = set()
    for item in sources_value:
        if not isinstance(item, dict) or set(item) != {"name", "prefix"}:
            fail("invalid_plan_source")
        name, prefix = item["name"], item["prefix"]
        if (not isinstance(name, str) or not SOURCE_NAME.fullmatch(name)
                or not isinstance(prefix, str) or not SOURCE_NAME.fullmatch(prefix)
                or name in seen_sources or prefix in seen_prefixes):
            fail("invalid_plan_source")
        seen_sources.add(name)
        seen_prefixes.add(prefix)
        sources.append(SourceSpec(name, prefix))

    tables_value = value["tables"]
    if not isinstance(tables_value, list) or not tables_value:
        fail("invalid_plan_tables")
    tables: list[TableSpec] = []
    seen_tables: set[str] = set()
    seen_entities: set[str] = set()
    for item in tables_value:
        if not isinstance(item, dict):
            fail("invalid_plan_table")
        allowed = {"schema", "name", "entity", "id_column", "foreign_keys"}
        if set(item) - allowed or not {"name", "entity", "id_column"} <= set(item):
            fail("invalid_plan_table")
        table_schema = _identifier(item.get("schema", schema))
        name = _identifier(item["name"])
        entity = item["entity"]
        id_column = _identifier(item["id_column"])
        if (not isinstance(entity, str) or not SOURCE_NAME.fullmatch(entity)
                or (table_schema, name) in seen_tables or entity in seen_entities):
            fail("invalid_plan_table")
        raw_fks = item.get("foreign_keys", {})
        if not isinstance(raw_fks, dict):
            fail("invalid_plan_foreign_keys")
        foreign_keys: list[ForeignKey] = []
        seen_fk_columns: set[str] = set()
        for column, target_entity in raw_fks.items():
            column = _identifier(column)
            if (column in seen_fk_columns or not isinstance(target_entity, str)
                    or not SOURCE_NAME.fullmatch(target_entity)):
                fail("invalid_plan_foreign_keys")
            seen_fk_columns.add(column)
            foreign_keys.append(ForeignKey(column, target_entity))
        seen_tables.add((table_schema, name))
        seen_entities.add(entity)
        tables.append(TableSpec(table_schema, name, entity, id_column, tuple(foreign_keys)))

    rewrites_value = value.get("rewrites", [])
    if not isinstance(rewrites_value, list):
        fail("invalid_plan_rewrites")
    known_prefixes = {item.prefix for item in sources}
    known_entities = {item.entity for item in tables}
    rewrites: list[RowRewrite] = []
    seen_rewrites: set[tuple[str, str, int]] = set()
    for item in rewrites_value:
        if not isinstance(item, dict) or set(item) != {"source_prefix", "entity", "old_id", "columns"}:
            fail("invalid_plan_rewrite")
        prefix = item["source_prefix"]
        entity = item["entity"]
        old_id = item["old_id"]
        columns = item["columns"]
        if (prefix not in known_prefixes or entity not in known_entities
                or type(old_id) is not int or old_id <= 0 or not isinstance(columns, dict)
                or not columns):
            fail("invalid_plan_rewrite")
        key = (prefix, entity, old_id)
        if key in seen_rewrites:
            fail("duplicate_plan_rewrite")
        seen_rewrites.add(key)
        checked_columns: list[tuple[str, Any]] = []
        for column, value_item in sorted(columns.items()):
            if not isinstance(column, str) or not IDENTIFIER.fullmatch(column):
                fail("invalid_plan_rewrite_column")
            checked_columns.append((column, value_item))
        rewrites.append(RowRewrite(prefix, entity, old_id, tuple(checked_columns)))

    # The first version requires parent mappings to be created before child rows.
    entity_index = {item.entity: index for index, item in enumerate(tables)}
    for table in tables:
        for foreign_key in table.foreign_keys:
            if foreign_key.entity not in entity_index:
                fail("foreign_key_entity_not_in_plan")
            if entity_index[foreign_key.entity] >= entity_index[table.entity]:
                fail("plan_requires_parent_first")

    return MergePlan(schema, tuple(sources), tuple(tables), tuple(rewrites), _sha256(raw))


def _parse_keyword_dsn(value: str) -> dict[str, str]:
    try:
        tokens = shlex.split(value)
    except ValueError:
        fail("invalid_dsn")
    result: dict[str, str] = {}
    for token in tokens:
        if "=" not in token:
            fail("invalid_dsn")
        key, item = token.split("=", 1)
        if not key or key in result:
            fail("invalid_dsn")
        result[key] = item
    return result


def _dsn_parts(value: str) -> tuple[str, dict[str, str], str | None]:
    """Return command-safe DSN, parsed values, and password for the environment."""
    if value.startswith(("postgres://", "postgresql://")):
        parsed = urlsplit(value)
        query = parse_qs(parsed.query, keep_blank_values=True)
        if "service" in query or "hostaddr" in query:
            fail("unsupported_dsn_option")
        if len(query.get("host", [])) > 1:
            fail("multi_host_dsn_rejected")
        host = parsed.hostname or ""
        password = parsed.password
        safe_netloc = parsed.netloc
        if "@" in safe_netloc:
            userinfo, hostpart = safe_netloc.rsplit("@", 1)
            user = userinfo.split(":", 1)[0]
            safe_netloc = f"{user}@{hostpart}"
        values = {
            "host": host,
            "port": str(parsed.port or ""),
            "dbname": parsed.path.lstrip("/"),
        }
        for key, items in query.items():
            if items:
                values[key] = items[-1]
        safe_query = urlencode({key: items[-1] for key, items in query.items()})
        safe = urlunsplit((parsed.scheme, safe_netloc, parsed.path, safe_query, parsed.fragment))
        return safe, values, password
    values = _parse_keyword_dsn(value)
    if "service" in values or "hostaddr" in values:
        fail("unsupported_dsn_option")
    if "," in values.get("host", ""):
        fail("multi_host_dsn_rejected")
    safe_tokens = [
        token for token in shlex.split(value)
        if not token.lower().startswith("password=")
    ]
    return shlex.join(safe_tokens), values, values.get("password")


def _local_host(value: str) -> bool:
    if not value:
        return True
    if value.lower() in LOCAL_HOSTS:
        return True
    # PostgreSQL keyword DSNs may use a Unix socket path as host.
    return value.startswith("/")


def validate_local_dsn(value: str) -> tuple[str, str]:
    safe, values, _ = _dsn_parts(value)
    host = values.get("host") or values.get("hostaddr") or ""
    if not _local_host(host):
        fail("non_local_dsn_rejected")
    if not values.get("dbname") and not values.get("database"):
        fail("dsn_database_required")
    return safe, _sha256(json.dumps({key: value for key, value in values.items() if key != "password"},
                                    sort_keys=True).encode())


def validate_dump(path: Path) -> str:
    size, digest, prefix = _file_sha256(path, MAX_DUMP_BYTES)
    if not size:
        fail("empty_dump")
    # pg_restore --list validates custom/tar/directory archive headers without
    # opening a database.  Plain SQL is accepted as an artifact as well.
    pg_restore = shutil.which("pg_restore")
    if pg_restore and not prefix.lstrip().startswith((b"--", b"SET ", b"BEGIN", b"CREATE ")):
        try:
            result = subprocess.run(
                [pg_restore, "--list", str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            fail("dump_validation_failed")
        if result.returncode != 0:
            fail("dump_validation_failed")
    return digest


def parse_input_ref(item: str) -> InputRef:
    if "=" not in item:
        fail("invalid_source_argument")
    name, value = item.split("=", 1)
    if not SOURCE_NAME.fullmatch(name) or not value:
        fail("invalid_source_argument")
    candidate = Path(value).expanduser()
    if "=" not in value and not value.startswith(("postgres://", "postgresql://")):
        return InputRef(name, "dump", str(candidate), validate_dump(candidate))
    _, fingerprint = validate_local_dsn(value)
    return InputRef(name, "dsn", value, fingerprint)


def parse_named_values(values: Iterable[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in values:
        if "=" not in item:
            fail("invalid_named_argument")
        name, value = item.split("=", 1)
        if not SOURCE_NAME.fullmatch(name) or not value or name in result:
            fail("invalid_named_argument")
        result[name] = value
    return result


def _parse_json_lines(raw: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line:
            continue
        value = _strict_json(line.encode("utf-8"))
        if not isinstance(value, dict):
            fail("source_row_not_object")
        rows.append(value)
    return rows


class LocalPsql:
    """Small psql adapter; every command is tied to one validated local DSN."""

    def __init__(self, dsn: str):
        self.dsn, _ = validate_local_dsn(dsn)
        self._safe_dsn, values, password = _dsn_parts(dsn)
        self._env = {
            "LC_ALL": "C", "TZ": "UTC", "PGCONNECT_TIMEOUT": "10",
            "PGHOST": "", "PGHOSTADDR": "",
            "PGPASSWORD": "", "PGPASSFILE": "",
        }
        if password is not None:
            self._env["PGPASSWORD"] = password
        self._values = values

    def _args(self) -> list[str]:
        return ["-X", "-A", "-t", "-q", "-v", "ON_ERROR_STOP=1", self._safe_dsn]

    def run(self, sql: str, *, write: bool = False, timeout: int = 120) -> str:
        psql = shutil.which("psql")
        if not psql:
            fail("psql_required")
        env = os.environ.copy()
        env.update(self._env)
        if not write:
            env["PGOPTIONS"] = "-c default_transaction_read_only=on"
        try:
            result = subprocess.run(
                [psql, *self._args()], input=sql, text=True, capture_output=True,
                env=env, check=False, timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            fail("psql_unavailable")
        if result.returncode != 0:
            fail("postgres_command_failed")
        return result.stdout

    def rows(self, sql: str) -> list[dict[str, Any]]:
        return _parse_json_lines(self.run(sql))


def introspect_table(db: LocalPsql, schema: str, table: str) -> list[Column]:
    statement = f"""
SELECT json_build_object(
  'name', column_name,
  'nullable', (is_nullable = 'YES'),
  'default', column_default,
  'identity', is_identity,
  'generated', is_generated
)::text
FROM information_schema.columns
WHERE table_schema = {quote_literal(schema)} AND table_name = {quote_literal(table)}
ORDER BY ordinal_position;
"""
    result: list[Column] = []
    for row in db.rows(statement):
        try:
            result.append(Column(
                _identifier(row["name"]), bool(row["nullable"]), row.get("default"),
                row["identity"], row["generated"],
            ))
        except (KeyError, TypeError):
            fail("invalid_schema_metadata")
    if not result:
        fail("table_not_found")
    return result


def source_rows(db: LocalPsql, table: TableSpec, max_rows: int) -> list[dict[str, Any]]:
    sql = (
        f"SELECT row_to_json(t)::text FROM "
        f"{quote_qualified(table.schema, table.name)} AS t "
        f"ORDER BY t.{quote_identifier(table.id_column)} "
        f"LIMIT {int(max_rows) + 1};"
    )
    rows = _parse_json_lines(db.run(sql))
    if len(rows) > max_rows:
        fail("row_limit_exceeded")
    return rows


def mapping_key(batch_id: str, source_prefix: str, entity: str, old_id: int) -> tuple[str, str, str, int]:
    if not BATCH_ID.fullmatch(batch_id) or not SOURCE_NAME.fullmatch(source_prefix):
        fail("invalid_mapping_key")
    if not SOURCE_NAME.fullmatch(entity) or type(old_id) is not int or old_id <= 0:
        fail("invalid_mapping_key")
    return batch_id, source_prefix, entity, old_id


def _payload_sql(
    schema: str, table: str, id_column: str,
    payload: Mapping[str, Any], columns: Sequence[str],
    foreign_key_lookups: Mapping[str, tuple[str, str, str, str]] | None = None,
) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encoded = base64.b64encode(raw).decode("ascii")
    payload_sql = (
        "convert_from(decode(" + quote_literal(encoded) + ", 'base64'), 'UTF8')::jsonb"
    )
    target = quote_qualified(schema, table)
    selected_parts: list[str] = []
    for column in columns:
        lookup = (foreign_key_lookups or {}).get(column)
        if lookup is None:
            selected_parts.append(f"r.{quote_identifier(column)}")
            continue
        batch_id, source_prefix, entity, old_column = lookup
        selected_parts.append(
            f"(SELECT m.new_id FROM {quote_qualified(schema, 'gutsai_merge_id_map')} m "
            f"WHERE m.batch_id={quote_literal(batch_id)} "
            f"AND m.source_prefix={quote_literal(source_prefix)} "
            f"AND m.entity={quote_literal(entity)} "
            f"AND m.old_id=r.{quote_identifier(old_column)})"
        )
    selected = ", ".join(selected_parts)
    names = ", ".join(quote_identifier(column) for column in columns)
    return f"""WITH payload AS (SELECT {payload_sql} AS value),
row_data AS (SELECT * FROM jsonb_populate_record(NULL::{target}, (SELECT value FROM payload)))
INSERT INTO {target} ({names})
SELECT {selected} FROM row_data AS r
RETURNING {quote_identifier(id_column)};"""


def _metadata_ddl(schema: str) -> str:
    qschema = quote_identifier(schema)
    return f"""
CREATE TABLE IF NOT EXISTS {qschema}.gutsai_merge_batches (
    batch_id text PRIMARY KEY,
    plan_sha256 text NOT NULL,
    source_fingerprints jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('running', 'committed')),
    dry_run boolean NOT NULL DEFAULT false,
    row_counts jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    report jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz
);
CREATE TABLE IF NOT EXISTS {qschema}.gutsai_merge_id_map (
    batch_id text NOT NULL REFERENCES {qschema}.gutsai_merge_batches(batch_id) ON DELETE CASCADE,
    source_prefix text NOT NULL,
    entity text NOT NULL,
    old_id bigint NOT NULL,
    new_id bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (batch_id, source_prefix, entity, old_id),
    UNIQUE (batch_id, source_prefix, entity, new_id)
);
CREATE TABLE IF NOT EXISTS {qschema}.gutsai_merge_conflicts (
    batch_id text NOT NULL,
    source_prefix text NOT NULL,
    entity text NOT NULL,
    old_id bigint,
    code text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
"""


def _sequence_repair_sql(schema: str, table: str, id_column: str) -> str:
    target = quote_qualified(schema, table)
    sequence_name = quote_literal(f"{schema}.{table}")
    column_name = quote_literal(id_column)
    return f"""
DO $$
DECLARE seq_name text; max_id bigint;
BEGIN
  seq_name := pg_get_serial_sequence({sequence_name}, {column_name});
  IF seq_name IS NOT NULL THEN
    SELECT max({quote_identifier(id_column)}) INTO max_id FROM {target};
    IF max_id IS NULL THEN
      PERFORM setval(seq_name, 1, false);
    ELSE
      PERFORM setval(seq_name, max_id, true);
    END IF;
  END IF;
END $$;
"""


def _existing_batch(db: LocalPsql, schema: str, batch_id: str) -> dict[str, Any] | None:
    rows = db.rows(
        f"SELECT row_to_json(t)::text FROM {quote_qualified(schema, 'gutsai_merge_batches')} t "
        f"WHERE t.batch_id = {quote_literal(batch_id)};"
    )
    return rows[0] if rows else None


def _validate_source_names(plan: MergePlan, refs: Sequence[InputRef]) -> dict[str, InputRef]:
    expected = {source.name for source in plan.sources}
    actual = {ref.name for ref in refs}
    if actual != expected or len(refs) != len(actual):
        fail("source_set_mismatch")
    return {item.name: item for item in refs}


def _source_dbs(plan: MergePlan, refs: Mapping[str, InputRef], restore_dsns: Mapping[str, str]) -> dict[str, LocalPsql]:
    result: dict[str, LocalPsql] = {}
    for source in plan.sources:
        ref = refs[source.name]
        if ref.kind == "dump":
            if source.name not in restore_dsns:
                fail("dump_requires_local_restore_dsn")
            result[source.name] = LocalPsql(restore_dsns[source.name])
        else:
            result[source.name] = LocalPsql(ref.value)
    return result


def _prepare_table(db: LocalPsql, table: TableSpec, target_db: LocalPsql) -> tuple[list[Column], list[Column], list[str]]:
    source_columns = introspect_table(db, table.schema, table.name)
    target_columns = introspect_table(target_db, table.schema, table.name)
    source_by_name = {column.name: column for column in source_columns}
    target_by_name = {column.name: column for column in target_columns}
    if table.id_column not in source_by_name or table.id_column not in target_by_name:
        fail("id_column_not_found")
    id_column = target_by_name[table.id_column]
    if id_column.identity == "NO" and id_column.generated == "NEVER" and id_column.default is None:
        fail("id_column_not_generated")
    for fk in table.foreign_keys:
        if fk.column not in source_by_name or fk.column not in target_by_name:
            fail("foreign_key_column_not_found")
    insertable = [
        column.name for column in source_columns
        if column.name != table.id_column and column.name in target_by_name
        and target_by_name[column.name].insertable
    ]
    missing_target = [
        column.name for column in target_columns
        if column.insertable and not column.nullable and column.default is None
        and column.name not in insertable and column.name != table.id_column
    ]
    if missing_target:
        fail("required_target_column_missing")
    return source_columns, target_columns, insertable


def _build_report(plan: MergePlan, refs: Mapping[str, InputRef]) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "plan_sha256": plan.raw_sha256,
        "sources": {
            source.name: {"prefix": source.prefix, "kind": refs[source.name].kind,
                          "fingerprint": refs[source.name].fingerprint}
            for source in plan.sources
        },
        "tables": {},
        "conflicts": [],
        "rewrites": len(plan.rewrites),
        "sequence_repair": "not_requested",
        "migration_ready": False,
    }


def analyze(
    plan: MergePlan,
    refs: Sequence[InputRef],
    target_dsn: str,
    restore_dsns: Mapping[str, str],
    batch_id: str,
    max_rows: int,
) -> tuple[dict[str, Any], list[str], LocalPsql]:
    if not BATCH_ID.fullmatch(batch_id):
        fail("invalid_batch_id")
    ref_by_name = _validate_source_names(plan, refs)
    source_db_by_name = _source_dbs(plan, ref_by_name, restore_dsns)
    target_db = LocalPsql(target_dsn)
    report = _build_report(plan, ref_by_name)
    sql_statements: list[str] = []
    source_cache: dict[str, dict[str, tuple[TableSpec, list[Column], list[dict[str, Any]], set[int]]]] = {}
    rewrite_map = {
        (item.source_prefix, item.entity, item.old_id): dict(item.columns)
        for item in plan.rewrites
    }

    # Read every planned table once per source.  This is a local snapshot
    # analysis only; it lets us detect dangling source foreign keys before any
    # target write and keeps execution order deterministic.
    for source in plan.sources:
        db = source_db_by_name[source.name]
        cache: dict[str, tuple[TableSpec, list[Column], list[dict[str, Any]], set[int]]] = {}
        for table in plan.tables:
            try:
                source_columns, _, insertable = _prepare_table(db, table, target_db)
                rows = source_rows(db, table, max_rows)
            except MergeError as error:
                report["conflicts"].append({"source": source.prefix, "entity": table.entity, "code": error.code})
                continue
            ids: set[int] = set()
            for row in rows:
                old_id = row.get(table.id_column)
                if type(old_id) is not int or old_id <= 0:
                    report["conflicts"].append({"source": source.prefix, "entity": table.entity,
                                                "code": "invalid_old_id"})
                elif old_id in ids:
                    report["conflicts"].append({"source": source.prefix, "entity": table.entity,
                                                "code": "duplicate_old_id"})
                else:
                    ids.add(old_id)
            cache[table.entity] = (table, source_columns, rows, ids)
            table_report = report["tables"].setdefault(table.entity, {})
            table_report[source.prefix] = {"source_rows": len(rows), "planned_rows": 0}
        source_cache[source.name] = cache

    if report["conflicts"]:
        report["status"] = "blocked"
        return report, sql_statements, target_db

    for source in plan.sources:
        cache = source_cache[source.name]
        for table in plan.tables:
            if table.entity not in cache:
                continue
            _, _, rows, ids = cache[table.entity]
            for row in rows:
                old_id = row.get(table.id_column)
                if old_id not in ids:
                    continue
                _, target_columns, insertable = _prepare_table(source_db_by_name[source.name], table, target_db)
                target_by_name = {column.name: column for column in target_columns}
                payload: dict[str, Any] = {}
                null_default_conflict = False
                for column in insertable:
                    value = row.get(column)
                    target_column = target_by_name[column]
                    if value is None and not target_column.nullable:
                        if target_column.default is not None:
                            # Let PostgreSQL apply the audited target default.
                            continue
                        report["conflicts"].append({
                            "source": source.prefix,
                            "entity": table.entity,
                            "code": "required_target_column_null",
                            "column": column,
                        })
                        null_default_conflict = True
                        continue
                    payload[column] = value
                if null_default_conflict:
                    continue
                payload.update({
                    column: value
                    for column, value in rewrite_map.get((source.prefix, table.entity, old_id), {}).items()
                    if column in insertable
                })
                missing_mapping = False
                lookups: dict[str, tuple[str, str, str, str]] = {}
                for foreign_key in table.foreign_keys:
                    value = payload.get(foreign_key.column)
                    if value is None:
                        continue
                    if type(value) is not int or value <= 0:
                        report["conflicts"].append({"source": source.prefix, "entity": table.entity,
                                                    "code": "invalid_foreign_key"})
                        missing_mapping = True
                        continue
                    parent = cache.get(foreign_key.entity)
                    if parent is None or value not in parent[3]:
                        report["conflicts"].append({"source": source.prefix, "entity": table.entity,
                                                    "code": "missing_parent_mapping"})
                        missing_mapping = True
                    else:
                        lookups[foreign_key.column] = (
                            batch_id, source.prefix, foreign_key.entity, foreign_key.column
                        )
                if missing_mapping:
                    continue
                table_report = report["tables"][table.entity][source.prefix]
                table_report["planned_rows"] += 1
                payload_columns = [column for column in insertable if column in payload]
                insert_sql = _payload_sql(
                    table.schema, table.name, table.id_column, payload, payload_columns, lookups
                ).rstrip(";")
                map_insert = f"""
WITH inserted AS (
{insert_sql}
)
INSERT INTO {quote_qualified(plan.schema, 'gutsai_merge_id_map')}
    (batch_id, source_prefix, entity, old_id, new_id)
SELECT {quote_literal(batch_id)}, {quote_literal(source.prefix)}, {quote_literal(table.entity)},
       {old_id}, inserted.{quote_identifier(table.id_column)}
FROM inserted;
"""
                sql_statements.append(map_insert)

    if report["conflicts"]:
        report["status"] = "blocked"
    else:
        report["status"] = "ready"
    return report, sql_statements, target_db


def _replace_fk_with_sql_map(
    payload: Mapping[str, Any], table: TableSpec, source: SourceSpec, batch_id: str,
) -> dict[str, Any]:
    # Kept as a named seam for the next version, where child rows may be
    # streamed after parent inserts instead of being materialized in analysis.
    # The v1 analyzer already verifies all references in the local snapshot.
    return dict(payload)


def execute_merge(
    plan: MergePlan,
    refs: Sequence[InputRef],
    target_dsn: str,
    restore_dsns: Mapping[str, str],
    batch_id: str,
    dry_run: bool,
    repair_sequences: bool,
    max_rows: int,
) -> dict[str, Any]:
    report, statements, target_db = analyze(
        plan, refs, target_dsn, restore_dsns, batch_id, max_rows
    )
    if repair_sequences:
        report["sequence_repair"] = "planned"
    if dry_run:
        report["status"] = "dry_run" if not report["conflicts"] else "blocked"
        return report
    if report["conflicts"]:
        return report

    # Metadata is created only for a real local execution.  Dry-run remains
    # read-only and therefore never creates the idempotency or mapping tables.
    target_db.run(_metadata_ddl(plan.schema), write=True)
    previous = _existing_batch(target_db, plan.schema, batch_id)
    if previous is not None:
        if (previous.get("plan_sha256") == plan.raw_sha256
                and previous.get("source_fingerprints") == {
                    name: item["fingerprint"] for name, item in report["sources"].items()
                }
                and previous.get("status") == "committed"):
            report["status"] = "unchanged"
            report["idempotent_replay"] = True
            return report
        report["status"] = "blocked"
        report["conflicts"].append({"code": "batch_id_reused"})
        return report

    source_fingerprints = {
        name: item["fingerprint"] for name, item in report["sources"].items()
    }
    row_counts = report["tables"]
    sql: list[str] = ["BEGIN;", _metadata_ddl(plan.schema)]
    sql.append(
        f"INSERT INTO {quote_qualified(plan.schema, 'gutsai_merge_batches')} "
        "(batch_id, plan_sha256, source_fingerprints, status, dry_run, row_counts, report) VALUES ("
        f"{quote_literal(batch_id)}, {quote_literal(plan.raw_sha256)}, "
        f"{quote_literal(json.dumps(source_fingerprints, sort_keys=True))}::jsonb, 'running', false, "
        f"{quote_literal(json.dumps(row_counts, sort_keys=True))}::jsonb, "
        f"{quote_literal(json.dumps(report, sort_keys=True))}::jsonb);"
    )
    sql.extend(statements)
    if repair_sequences:
        for table in plan.tables:
            sql.append(_sequence_repair_sql(table.schema, table.name, table.id_column))
    report["status"] = "committed"
    sql.append(
        f"UPDATE {quote_qualified(plan.schema, 'gutsai_merge_batches')} SET status='committed', "
        f"completed_at=clock_timestamp(), report={quote_literal(json.dumps(report, sort_keys=True))}::jsonb "
        f"WHERE batch_id={quote_literal(batch_id)};"
    )
    sql.append("COMMIT;")
    try:
        target_db.run("\n".join(sql), write=True, timeout=600)
    except MergeError as error:
        report["status"] = "blocked"
        report["conflicts"].append({"code": error.code})
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--source", action="append", default=[], metavar="NAME=DSN_OR_DUMP")
    parser.add_argument("--restore-dsn", action="append", default=[], metavar="NAME=LOCAL_DSN")
    parser.add_argument("--target-dsn", required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--repair-sequences", action="store_true")
    parser.add_argument("--max-rows", type=int, default=MAX_ROWS)
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if not 1 <= args.max_rows <= MAX_ROWS:
            fail("invalid_max_rows")
        plan = load_plan(args.plan)
        refs = [parse_input_ref(item) for item in args.source]
        restore_dsns = parse_named_values(args.restore_dsn)
        for name, dsn in restore_dsns.items():
            validate_local_dsn(dsn)
        report = execute_merge(
            plan, refs, args.target_dsn, restore_dsns, args.batch_id,
            args.dry_run, args.repair_sequences, args.max_rows,
        )
        raw = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.report is not None:
            if args.report.exists() or args.report.is_symlink():
                fail("report_exists")
            args.report.write_text(raw, encoding="utf-8")
        sys.stdout.write(raw)
        return 0 if report.get("status") in {"dry_run", "ready", "committed", "unchanged"} else 1
    except MergeError as error:
        sys.stderr.write(error.code + "\n")
        return 2
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.stderr.write("tool_failure\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
