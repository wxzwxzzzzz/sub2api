#!/usr/bin/env python3
"""Extract retained non-call rows from a PostgreSQL custom-format dump.

This is an offline, read-only extractor for the Lite half of the GutsAi data
merge.  It uses ``pg_restore --data-only --column-inserts`` and turns the
resulting INSERT statements into JSONL records of the form::

    {"table": "lite_units", "row": {"id": 1, "name": "..."}}

The dump is never opened for writing and no database connection is possible:
the command never passes ``-d``/``--dbname`` to ``pg_restore``.  The policy is
fail-closed.  Explicit usage/call/log/queue/runtime/session tables and unknown
tables cannot be selected; without an explicit whitelist they are reported as
skipped, while every unknown table in the dump blocks the extraction.

Examples::

    python3 -IB tools/gutsai_migration/pg_dump_non_call_rows.py \\
      --source lite --dump /private/tmp/lite.dump --dry-run --manifest /tmp/lite.json

    python3 -IB tools/gutsai_migration/pg_dump_non_call_rows.py \\
      --source legacy --dump /private/tmp/legacy.dump \\
      --table accounts --table openai_siwc_credentials \\
      --row-limit 1000 --output /tmp/lite-rows.jsonl \\
      --manifest /tmp/lite-manifest.json
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterable, Mapping, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import non_call_allowlist as policy  # noqa: E402


FORMAT = "gutsai-non-call-row-export-v2"
TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
NUMBER_RE = re.compile(r"^[+-]?(?:\d+|\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$")
MAX_DUMP_BYTES = 512 * 1024 * 1024 * 1024
SOURCES = tuple(policy.SOURCES)


class DumpRowsError(ValueError):
    """Stable error code used by the CLI and tests."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class DumpInfo:
    path: Path
    size: int
    sha256: str


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _fail(code: str, detail: str | None = None) -> None:
    raise DumpRowsError(code, detail)


def _regular_file(path: Path) -> DumpInfo:
    try:
        info = path.lstat()
    except OSError:
        _fail("dump_not_found")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail("dump_not_regular")
    if info.st_size > MAX_DUMP_BYTES:
        _fail("dump_too_large")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        _fail("dump_unreadable")
    return DumpInfo(path=path.resolve(), size=info.st_size, sha256=digest.hexdigest())


def _check_pg_restore(executable: str | None) -> str:
    value = executable or shutil.which("pg_restore")
    if not value:
        _fail("pg_restore_not_found")
    return value


def normalize_source(value: str) -> str:
    if not isinstance(value, str):
        _fail("invalid_source")
    source = value.strip().lower()
    if source not in SOURCES:
        _fail("invalid_source", source)
    return source


def _run(
    command: Sequence[str],
    *,
    timeout: int,
    runner: Runner = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    # This guard is intentionally independent of the command builder.  A
    # future edit cannot accidentally turn this offline extractor into a DB
    # client without making the tests fail.
    forbidden = {"-d", "--dbname", "--database", "--host", "--hostaddr", "--port", "--username"}
    if any(argument in forbidden or argument.startswith("--dbname=") for argument in command):
        _fail("database_connection_forbidden")
    try:
        result = runner(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        _fail("pg_restore_not_found")
        raise AssertionError from exc
    except subprocess.TimeoutExpired as exc:
        _fail("pg_restore_timeout")
        raise AssertionError from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "pg_restore_failed").strip().splitlines()[-1]
        _fail("pg_restore_failed", detail)
    return result


def normalize_table_name(value: str) -> str:
    if not isinstance(value, str):
        _fail("invalid_table_name")
    table = value.strip()
    if table.startswith("public."):
        table = table[7:]
    if not TABLE_RE.fullmatch(table):
        _fail("invalid_table_name")
    if policy.classify_table(table) is None:
        _fail("unknown_table", table)
    return table


def _unquote_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return value[1:-1].replace('""', '"')
    if not IDENTIFIER_RE.fullmatch(value):
        _fail("invalid_sql_identifier")
    return value


def _split_top_level(value: str, delimiter: str = ",") -> list[str]:
    """Split SQL text while respecting strings, dollar quotes and nesting."""

    result: list[str] = []
    start = 0
    cursor = 0
    depth = 0
    quote: str | None = None
    dollar_tag: str | None = None
    while cursor < len(value):
        char = value[cursor]
        if dollar_tag is not None:
            if value.startswith(dollar_tag, cursor):
                cursor += len(dollar_tag)
                dollar_tag = None
            else:
                cursor += 1
            continue
        if quote == "'":
            if char == "'":
                if cursor + 1 < len(value) and value[cursor + 1] == "'":
                    cursor += 2
                else:
                    quote = None
                    cursor += 1
            elif char == "\\":
                cursor += 2
            else:
                cursor += 1
            continue
        if quote == '"':
            if char == '"':
                if cursor + 1 < len(value) and value[cursor + 1] == '"':
                    cursor += 2
                else:
                    quote = None
                    cursor += 1
            else:
                cursor += 1
            continue
        if char in "'\"":
            quote = char
            cursor += 1
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", value[cursor:])
            if match:
                dollar_tag = match.group(0)
                cursor += len(dollar_tag)
                continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                _fail("unbalanced_sql")
            depth -= 1
        elif char == delimiter and depth == 0:
            result.append(value[start:cursor].strip())
            start = cursor + 1
        cursor += 1
    if quote is not None or dollar_tag is not None or depth != 0:
        _fail("unbalanced_sql")
    result.append(value[start:].strip())
    return result


def _split_statements(sql: str) -> list[str]:
    """Return semicolon-terminated SQL statements outside quoted values."""

    statements: list[str] = []
    start = 0
    cursor = 0
    quote: str | None = None
    dollar_tag: str | None = None
    line_comment = False
    block_comment = False
    while cursor < len(sql):
        char = sql[cursor]
        next_char = sql[cursor + 1] if cursor + 1 < len(sql) else ""
        if line_comment:
            if char in "\r\n":
                line_comment = False
            cursor += 1
            continue
        if block_comment:
            if char == "*" and next_char == "/":
                block_comment = False
                cursor += 2
            else:
                cursor += 1
            continue
        if dollar_tag is not None:
            if sql.startswith(dollar_tag, cursor):
                cursor += len(dollar_tag)
                dollar_tag = None
            else:
                cursor += 1
            continue
        if quote == "'":
            if char == "'":
                if next_char == "'":
                    cursor += 2
                else:
                    quote = None
                    cursor += 1
            elif char == "\\":
                cursor += 2
            else:
                cursor += 1
            continue
        if quote == '"':
            if char == '"':
                if next_char == '"':
                    cursor += 2
                else:
                    quote = None
                    cursor += 1
            else:
                cursor += 1
            continue
        if char == "-" and next_char == "-":
            line_comment = True
            cursor += 2
            continue
        if char == "/" and next_char == "*":
            block_comment = True
            cursor += 2
            continue
        if char in "'\"":
            quote = char
            cursor += 1
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", sql[cursor:])
            if match:
                dollar_tag = match.group(0)
                cursor += len(dollar_tag)
                continue
        if char == ";":
            statements.append(sql[start:cursor + 1].strip())
            start = cursor + 1
        cursor += 1
    if quote is not None or dollar_tag is not None or block_comment:
        _fail("unbalanced_sql")
    tail = sql[start:].strip()
    if tail:
        statements.append(tail)
    return [statement for statement in statements if statement]


def _decode_sql_string(token: str) -> str:
    extended = False
    if len(token) >= 2 and token[:2].casefold() == "e'":
        extended = True
        token = token[1:]
    if len(token) < 2 or token[0] != "'" or token[-1] != "'":
        _fail("invalid_sql_string")
    body = token[1:-1]
    body = body.replace("''", "'")
    if not extended:
        return body
    result: list[str] = []
    cursor = 0
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "\\": "\\", "'": "'"}
    while cursor < len(body):
        if body[cursor] != "\\":
            result.append(body[cursor])
            cursor += 1
            continue
        cursor += 1
        if cursor >= len(body):
            result.append("\\")
            break
        char = body[cursor]
        if char in escapes:
            result.append(escapes[char])
            cursor += 1
        elif char == "x" and cursor + 2 < len(body) and re.fullmatch(r"[0-9A-Fa-f]{2}", body[cursor + 1:cursor + 3]):
            result.append(chr(int(body[cursor + 1:cursor + 3], 16)))
            cursor += 3
        elif char in "01234567":
            match = re.match(r"[0-7]{1,3}", body[cursor:])
            assert match is not None
            result.append(chr(int(match.group(0), 8)))
            cursor += len(match.group(0))
        else:
            result.append(char)
            cursor += 1
    return "".join(result)


def _parse_literal(token: str) -> Any:
    token = token.strip()
    if not token:
        _fail("empty_sql_value")
    upper = token.upper()
    if upper == "NULL" or upper.startswith("NULL::"):
        return None
    if upper == "TRUE":
        return True
    if upper == "FALSE":
        return False
    if token[:1].casefold() == "e" and len(token) > 1 and token[1] == "'":
        return _decode_sql_string(token)
    if token[:1] == "'":
        return _decode_sql_string(token)
    if token.startswith("$$") or re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$", token):
        match = re.match(r"(\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$)", token)
        assert match is not None
        tag = match.group(1)
        if not token.endswith(tag):
            _fail("invalid_dollar_string")
        return token[len(tag):-len(tag)]
    if token[:1].casefold() == "b" and len(token) > 1 and token[1] == "'":
        return _decode_sql_string(token[1:])
    if token.upper().startswith("ARRAY[") and token.endswith("]"):
        inner = token[token.find("[") + 1:-1]
        return [_parse_literal(item) for item in _split_top_level(inner)] if inner.strip() else []
    if NUMBER_RE.fullmatch(token):
        try:
            if not any(char in token for char in ".eE"):
                return int(token)
            value = float(token)
            if not math.isfinite(value):
                _fail("invalid_sql_number")
            return value
        except ValueError:
            _fail("invalid_sql_number")
    # pg_restore normally quotes dates, JSON, UUIDs and bytea values.  Keep an
    # uncommon unquoted scalar as text rather than evaluating SQL.
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.$:+-]*", token):
        return token
    _fail("unsupported_sql_literal")


def _parse_insert(statement: str) -> tuple[str, dict[str, Any]] | None:
    match = re.match(
        r"^\s*INSERT\s+INTO\s+(?P<table>(?:\"(?:\"\"|[^\"])+\"|[A-Za-z_][A-Za-z0-9_$]*)(?:\s*\.\s*(?:\"(?:\"\"|[^\"])+\"|[A-Za-z_][A-Za-z0-9_$]*))?)\s*\((?P<columns>.*)\)\s+VALUES\s*\((?P<values>.*)\)\s*;?\s*$",
        statement,
        re.IGNORECASE | re.DOTALL,
    )
    if match is None:
        return None
    raw_table = match.group("table")
    table_parts = _split_top_level(raw_table, delimiter=".")
    if len(table_parts) == 1:
        schema, table = "public", _unquote_identifier(table_parts[0])
    elif len(table_parts) == 2:
        schema, table = _unquote_identifier(table_parts[0]), _unquote_identifier(table_parts[1])
    else:
        _fail("invalid_insert_table")
    if schema != "public":
        _fail("unsupported_schema", schema)
    normalized = normalize_table_name(table)
    columns = [_unquote_identifier(item) for item in _split_top_level(match.group("columns"))]
    values = [_parse_literal(item) for item in _split_top_level(match.group("values"))]
    if len(columns) != len(values):
        _fail("column_value_count_mismatch", normalized)
    if len(set(columns)) != len(columns):
        _fail("duplicate_column", normalized)
    return normalized, dict(zip(columns, values))


def parse_insert_rows(sql: str, *, expected_table: str | None = None) -> list[dict[str, Any]]:
    """Parse column-insert SQL into JSON-compatible ``{table,row}`` records."""

    expected = normalize_table_name(expected_table) if expected_table is not None else None
    rows: list[dict[str, Any]] = []
    for statement in _split_statements(sql):
        parsed = _parse_insert(statement)
        if parsed is None:
            continue
        table, row = parsed
        if expected is not None and table != expected:
            _fail("unexpected_table", f"{expected}!={table}")
        rows.append({"table": table, "row": row})
    return rows


def _decode_copy_field(token: str) -> Any:
    """Decode one PostgreSQL COPY text field without executing SQL."""

    if token == r"\N":
        return None
    result: list[str] = []
    cursor = 0
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "\\": "\\"}
    while cursor < len(token):
        char = token[cursor]
        if char != "\\":
            result.append(char)
            cursor += 1
            continue
        cursor += 1
        if cursor >= len(token):
            result.append("\\")
            break
        char = token[cursor]
        if char in escapes:
            result.append(escapes[char])
            cursor += 1
        elif char == "x" and cursor + 2 < len(token) and re.fullmatch(r"[0-9A-Fa-f]{2}", token[cursor + 1:cursor + 3]):
            result.append(chr(int(token[cursor + 1:cursor + 3], 16)))
            cursor += 3
        elif char in "01234567":
            match = re.match(r"[0-7]{1,3}", token[cursor:])
            assert match is not None
            result.append(chr(int(match.group(0), 8)))
            cursor += len(match.group(0))
        else:
            result.append(char)
            cursor += 1
    value = "".join(result)
    if value == "t":
        return True
    if value == "f":
        return False
    return value


def _parse_copy_table_reference(value: str) -> tuple[str, str]:
    parts = _split_top_level(value.strip(), delimiter=".")
    if len(parts) == 1:
        schema, table = "public", _unquote_identifier(parts[0])
    elif len(parts) == 2:
        schema, table = _unquote_identifier(parts[0]), _unquote_identifier(parts[1])
    else:
        _fail("invalid_copy_table")
    if schema != "public":
        _fail("unsupported_schema", schema)
    return schema, normalize_table_name(table)


def parse_copy_rows(sql: str, *, expected_table: str | None = None) -> list[dict[str, Any]]:
    """Parse PostgreSQL COPY text emitted by clients without --column-inserts.

    This compatibility path is needed for the locally installed PostgreSQL 17
    client, which removed the old insert-format switches.  It is still a
    read-only ``pg_restore`` path and emits the same JSONL shape.
    """

    expected = normalize_table_name(expected_table) if expected_table is not None else None
    pattern = re.compile(
        r"COPY\s+(?P<table>(?:\"(?:\"\"|[^\"])+\"|[A-Za-z_][A-Za-z0-9_$]*)(?:\s*\.\s*(?:\"(?:\"\"|[^\"])+\"|[A-Za-z_][A-Za-z0-9_$]*))?)\s*"
        r"\((?P<columns>.*?)\)\s+FROM\s+stdin;\s*\r?\n"
        r"(?P<data>.*?)\r?\n\\\.\s*(?:\r?\n|$)",
        re.IGNORECASE | re.DOTALL,
    )
    rows: list[dict[str, Any]] = []
    for match in pattern.finditer(sql):
        _schema, table = _parse_copy_table_reference(match.group("table"))
        if expected is not None and table != expected:
            _fail("unexpected_table", f"{expected}!={table}")
        columns = [_unquote_identifier(item) for item in _split_top_level(match.group("columns"))]
        if len(set(columns)) != len(columns):
            _fail("duplicate_column", table)
        data = match.group("data")
        if not data:
            continue
        for line in data.splitlines():
            fields = line.split("\t")
            if len(fields) != len(columns):
                _fail("copy_column_value_count_mismatch", table)
            rows.append({"table": table, "row": dict(zip(columns, (_decode_copy_field(field) for field in fields)))})
    return rows


def parse_restore_rows(
    sql: str,
    *,
    expected_table: str | None = None,
    column_inserts: bool,
) -> list[dict[str, Any]]:
    """Parse either column-insert output or the PG17 COPY fallback."""

    if column_inserts:
        return parse_insert_rows(sql, expected_table=expected_table)
    return parse_copy_rows(sql, expected_table=expected_table)


def _toc_tables(list_output: str) -> tuple[tuple[str, str], ...]:
    """Read TABLE entries from pg_restore --list without executing a restore."""

    tables: set[tuple[str, str]] = set()
    for raw in list_output.splitlines():
        line = raw.strip()
        if not line or line.startswith(";") or ";" not in line:
            continue
        _dump_id, payload = line.split(";", 1)
        parts = payload.strip().split(None, 2)
        if len(parts) < 3 or parts[2].startswith("TABLE DATA ") or parts[2].startswith("SEQUENCE SET "):
            continue
        if parts[2].startswith("TABLE "):
            descriptor = parts[2][len("TABLE "):].split()
            if len(descriptor) >= 2:
                schema = descriptor[0]
                table = " ".join(descriptor[1:-1]) if len(descriptor) >= 3 else descriptor[1]
                tables.add((schema, table))
    return tuple(sorted(tables))


def _read_table_file(path: Path) -> tuple[str, ...]:
    try:
        values = policy.parse_table_file(path)
    except policy.AllowlistError as exc:
        _fail(str(exc))
    return tuple(values)


def _requested_tables(
    values: Iterable[str],
    table_file: Path | None,
    *,
    source: str,
) -> tuple[str, ...]:
    raw: list[str] = []
    for value in values:
        raw.extend(part.strip() for part in value.split(",") if part.strip())
    if table_file is not None:
        raw.extend(_read_table_file(table_file))
    normalized = {normalize_table_name(value) for value in raw}
    for table in normalized:
        category = policy.classify_table(table)
        if category != "retain":
            _fail("table_not_migratable", f"{table}:{category}")
        if table not in policy.SOURCE_TABLES[source]:
            _fail("table_not_in_source_catalog", f"{source}:{table}")
    return tuple(sorted(normalized))


def _pg_list_command(executable: str, dump: Path) -> list[str]:
    return [executable, "--list", str(dump)]


def _pg_extract_command(
    executable: str,
    dump: Path,
    table: str,
    *,
    column_inserts: bool = True,
) -> list[str]:
    command = [executable, "--data-only"]
    if column_inserts:
        command.append("--column-inserts")
    command.extend(
        [
            "--no-owner",
            "--no-privileges",
            "--schema=public",
            # Keep --table unqualified.  PostgreSQL 17 accepts the schema
            # filter and relation filter separately; the qualified pattern is
            # silently unmatched by that client for this archive.
            f"--table={table}",
            "--file=-",
            str(dump),
        ]
    )
    return command


def _supports_column_inserts(
    executable: str,
    *,
    timeout: int,
    runner: Runner,
) -> bool:
    """Check the local client once.

    PostgreSQL 17's ``pg_restore`` no longer advertises the historical
    ``--column-inserts`` flag, while older clients do.  The requested path is
    used whenever supported.  The fallback remains offline and uses the same
    table-scoped ``--data-only`` restore, parsing its COPY text output.
    """

    result = _run([executable, "--help"], timeout=timeout, runner=runner)
    return "--column-inserts" in (result.stdout or "")


def _base_manifest(info: DumpInfo, *, source: str, dry_run: bool) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "source": source,
        "policy": "non_call_data_only",
        "status": "dry_run" if dry_run else "pending",
        "dry_run": dry_run,
        "dump": {"path": str(info.path), "bytes": info.size, "sha256": info.sha256},
        "dump_modified": False,
        "database_connected": False,
        "rows_seen": 0,
        "rows_written": 0,
        "selected_tables": [],
        "skipped_tables": [],
        "tables": {},
        "writes": [],
    }


def extract_rows(
    dump: str | Path,
    *,
    source: str = "lite",
    tables: Iterable[str] = (),
    table_file: str | Path | None = None,
    row_limit: int | None = None,
    output: str | Path | None = None,
    manifest: str | Path | None = None,
    dry_run: bool = False,
    pg_restore: str | None = None,
    timeout: int = 300,
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    """Build a dry-run plan or extract rows to a local JSONL file."""

    source = normalize_source(source)
    if timeout <= 0:
        _fail("invalid_timeout")
    if row_limit is not None and row_limit < 0:
        _fail("invalid_row_limit")
    dump_path = Path(dump).expanduser()
    info = _regular_file(dump_path)
    executable = _check_pg_restore(pg_restore)
    requested = _requested_tables(
        tables,
        Path(table_file).expanduser() if table_file else None,
        source=source,
    )
    output_path = Path(output).expanduser().resolve() if output is not None else None
    manifest_path = Path(manifest).expanduser().resolve() if manifest is not None else None
    if output_path is not None and output_path == info.path:
        _fail("output_overwrites_dump")
    if manifest_path is not None and manifest_path == info.path:
        _fail("manifest_overwrites_dump")
    if output_path is not None and manifest_path is not None and output_path == manifest_path:
        _fail("output_manifest_same_path")
    if not dry_run and output_path is None:
        _fail("output_required")

    list_result = _run(_pg_list_command(executable, info.path), timeout=timeout, runner=runner)
    observed = _toc_tables(list_result.stdout)
    manifest_data = _base_manifest(info, source=source, dry_run=dry_run)
    observed_public: list[str] = []
    for schema, table in observed:
        if schema != "public":
            _fail("unknown_schema", schema)
        observed_public.append(table)
    observed_names = tuple(sorted(set(observed_public)))
    unknown = [table for table in observed_names if policy.classify_table(table) is None]
    if unknown:
        _fail("unknown_table", ",".join(unknown))
    source_catalog_mismatch = [
        table for table in observed_names if table not in policy.SOURCE_TABLES[source]
    ]
    if source_catalog_mismatch:
        _fail("table_not_in_source_catalog", f"{source}:{','.join(source_catalog_mismatch)}")

    if requested:
        missing = sorted(set(requested) - set(observed_names))
        if missing:
            _fail("table_not_in_dump", ",".join(missing))
        selected = requested
    else:
        selected = tuple(
            table for table in observed_names
            if policy.classify_table(table) == "retain"
        )
    selected_set = set(selected)
    for table in observed_names:
        if table in selected_set:
            continue
        category = policy.classify_table(table)
        manifest_data["skipped_tables"].append(
            {
                "table": table,
                "category": category,
                "reason": "default_non_call_exclusion" if category != "retain" else "not_in_whitelist",
            }
        )
    manifest_data["selected_tables"] = list(selected)
    manifest_data["table_whitelist"] = list(requested) if requested else None
    manifest_data["observed_tables"] = list(observed_names)
    column_inserts = None if dry_run else _supports_column_inserts(executable, timeout=timeout, runner=runner)
    manifest_data["restore_output_format"] = (
        "not_probed" if column_inserts is None else ("column_inserts" if column_inserts else "copy_text_fallback")
    )
    manifest_data["column_inserts_requested"] = True
    manifest_data["column_inserts_supported"] = column_inserts

    for table in selected:
        manifest_data["tables"][table] = {
            "category": "retain",
            "rows_seen": 0,
            "rows_written": 0,
            "row_limit_hit": False,
            "status": "planned" if dry_run else "pending",
        }
    if dry_run:
        if manifest_path is not None:
            _write_json(manifest_path, manifest_data)
        return manifest_data

    assert output_path is not None
    assert column_inserts is not None
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    total_written = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{output_path.name}.",
            suffix=".partial",
            dir=str(output_path.parent),
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            for table in selected:
                if row_limit is not None and total_written >= row_limit:
                    manifest_data["tables"][table]["status"] = "row_limit_reached_before_table"
                    manifest_data["tables"][table]["row_limit_hit"] = True
                    continue
                result = _run(
                    _pg_extract_command(
                        executable,
                        info.path,
                        table,
                        column_inserts=column_inserts,
                    ),
                    timeout=timeout,
                    runner=runner,
                )
                rows = parse_restore_rows(
                    result.stdout,
                    expected_table=table,
                    column_inserts=column_inserts,
                )
                table_report = manifest_data["tables"][table]
                table_report["rows_seen"] = len(rows)
                manifest_data["rows_seen"] += len(rows)
                available = len(rows)
                if row_limit is None:
                    allowed = available
                else:
                    allowed = max(0, min(available, row_limit - total_written))
                for row in rows[:allowed]:
                    handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                    handle.write("\n")
                table_report["rows_written"] = allowed
                table_report["status"] = "ok" if allowed == available else "row_limit_reached"
                table_report["row_limit_hit"] = allowed < available
                total_written += allowed
                if allowed < available:
                    # The output is deliberately bounded.  Remaining selected
                    # tables are not invoked after the global limit is hit.
                    for remaining in selected[selected.index(table) + 1:]:
                        manifest_data["tables"][remaining]["status"] = "row_limit_reached_before_table"
                        manifest_data["tables"][remaining]["row_limit_hit"] = True
                    break
        temp_path.replace(output_path)
    except Exception:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    manifest_data["status"] = "ok"
    manifest_data["rows_written"] = total_written
    manifest_data["writes"] = [str(output_path)]
    if manifest_path is not None:
        manifest_data["writes"].append(str(manifest_path))
        _write_json(manifest_path, manifest_data)
    return manifest_data


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    if path.exists() and path.is_dir():
        _fail("output_is_directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".partial",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
        temporary.replace(path)
    except Exception:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise DumpRowsError("invalid_arguments")


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCES, default="lite")
    parser.add_argument("--dump", required=True, type=Path)
    parser.add_argument("--table", action="append", default=[], metavar="TABLE[,TABLE]")
    parser.add_argument("--table-file", "--tables-file", dest="table_file", type=Path)
    parser.add_argument("--row-limit", "--max-rows", dest="row_limit", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    report = extract_rows(
        args.dump,
        source=args.source,
        tables=args.table,
        table_file=args.table_file,
        row_limit=args.row_limit,
        output=args.output,
        manifest=args.manifest,
        dry_run=args.dry_run,
        timeout=args.timeout,
    )
    if args.dry_run:
        if args.manifest is None:
            sys.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DumpRowsError as exc:
        print(f"pg_dump_non_call_rows: {exc}", file=sys.stderr)
        raise SystemExit(2)
