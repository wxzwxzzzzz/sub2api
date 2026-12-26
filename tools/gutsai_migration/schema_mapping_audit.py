#!/usr/bin/env python3
"""Audit source-dump fields against the current Sub2API migration schema.

This is an offline, read-only audit.  It reads two ``pg_dump --schema-only``
SQL files (legacy and Lite) and one or more migration SQL files/directories.
It does not connect to PostgreSQL, execute SQL, modify a dump, or write source
files.  The report is intended to be reviewed before the data merge planner is
allowed to produce import actions.

The parser deliberately handles the PostgreSQL constructs used by this
repository: ``CREATE TABLE``, ``ALTER TABLE ... ADD COLUMN``, ``ALTER COLUMN ...
TYPE`` and foreign-key constraints.  Unknown SQL is ignored rather than guessed.  Every potentially
lossy difference is surfaced as a deterministic ``manual_confirmation`` item.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping, Sequence


FORMAT = "gutsai-schema-mapping-audit-v1"
DEFAULT_SCHEMA = "public"
DEFAULT_CORE_TABLES = (
    "users",
    "accounts",
    "groups",
    "proxies",
    "api_keys",
    "channels",
)
MAX_INPUT_BYTES = 512 * 1024 * 1024


class AuditError(ValueError):
    """Stable public error code for CLI and tests."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fail(code: str) -> None:
    raise AuditError(code)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_regular(path: Path) -> bytes:
    try:
        info = path.lstat()
    except OSError:
        _fail("input_not_found")
    if not path.is_file() or path.is_symlink():
        _fail("input_not_regular")
    if info.st_size > MAX_INPUT_BYTES:
        _fail("input_too_large")
    try:
        return path.read_bytes()
    except OSError:
        _fail("input_unreadable")


def _clean_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return value[1:-1].replace('""', '"')
    return value.lower()


def _read_identifier(text: str, start: int = 0) -> tuple[str, int]:
    while start < len(text) and text[start].isspace():
        start += 1
    if start >= len(text):
        raise ValueError("missing identifier")
    if text[start] == '"':
        cursor = start + 1
        while cursor < len(text):
            if text[cursor] == '"':
                if cursor + 1 < len(text) and text[cursor + 1] == '"':
                    cursor += 2
                    continue
                return text[start : cursor + 1], cursor + 1
            cursor += 1
        raise ValueError("unterminated identifier")
    match = re.match(r"[A-Za-z_][A-Za-z0-9_$]*", text[start:])
    if not match:
        raise ValueError("invalid identifier")
    end = start + len(match.group(0))
    return text[start:end], end


def _read_qualified_name(text: str, start: int = 0) -> tuple[str, str, int]:
    first, cursor = _read_identifier(text, start)
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor < len(text) and text[cursor] == ".":
        second, cursor = _read_identifier(text, cursor + 1)
        return _clean_identifier(first), _clean_identifier(second), cursor
    return DEFAULT_SCHEMA, _clean_identifier(first), cursor


def _strip_comments(sql: str) -> str:
    """Remove SQL comments while preserving quoted strings and dollar quotes."""
    output: list[str] = []
    cursor = 0
    quote: str | None = None
    dollar_tag: str | None = None
    while cursor < len(sql):
        if dollar_tag is not None:
            end = sql.find(dollar_tag, cursor)
            if end < 0:
                output.append(sql[cursor:])
                break
            output.append(sql[cursor : end + len(dollar_tag)])
            cursor = end + len(dollar_tag)
            dollar_tag = None
            continue
        char = sql[cursor]
        if quote:
            output.append(char)
            if char == quote:
                if cursor + 1 < len(sql) and sql[cursor + 1] == quote:
                    output.append(sql[cursor + 1])
                    cursor += 2
                    continue
                quote = None
            elif char == "\\" and quote == "'" and cursor + 1 < len(sql):
                output.append(sql[cursor + 1])
                cursor += 2
                continue
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
            output.append(char)
            cursor += 1
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", sql[cursor:])
            if match:
                dollar_tag = match.group(0)
                output.append(dollar_tag)
                cursor += len(dollar_tag)
                continue
        if char == "-" and cursor + 1 < len(sql) and sql[cursor + 1] == "-":
            end = sql.find("\n", cursor + 2)
            output.append("\n" if end < 0 else "\n")
            cursor = len(sql) if end < 0 else end + 1
            continue
        if char == "/" and cursor + 1 < len(sql) and sql[cursor + 1] == "*":
            end = sql.find("*/", cursor + 2)
            if end < 0:
                _fail("unterminated_block_comment")
            output.append(" " )
            cursor = end + 2
            continue
        output.append(char)
        cursor += 1
    return "".join(output)


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL at top-level semicolons."""
    clean = _strip_comments(sql)
    statements: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    dollar_tag: str | None = None
    cursor = 0
    while cursor < len(clean):
        if dollar_tag is not None:
            end = clean.find(dollar_tag, cursor)
            if end < 0:
                break
            cursor = end + len(dollar_tag)
            dollar_tag = None
            continue
        char = clean[cursor]
        if quote:
            if char == quote:
                if cursor + 1 < len(clean) and clean[cursor + 1] == quote:
                    cursor += 2
                    continue
                quote = None
            elif char == "\\" and quote == "'":
                cursor += 2
                continue
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", clean[cursor:])
            if match:
                dollar_tag = match.group(0)
                cursor += len(dollar_tag)
                continue
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == ";" and depth == 0:
            item = clean[start:cursor].strip()
            if item:
                statements.append(item)
            start = cursor + 1
        cursor += 1
    item = clean[start:].strip()
    if item:
        statements.append(item)
    return statements


def split_top_level(text: str, delimiter: str = ",") -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    cursor = 0
    while cursor < len(text):
        char = text[cursor]
        if quote:
            if char == quote:
                if cursor + 1 < len(text) and text[cursor + 1] == quote:
                    cursor += 2
                    continue
                quote = None
            elif char == "\\" and quote == "'":
                cursor += 2
                continue
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == delimiter and depth == 0:
            parts.append(text[start:cursor].strip())
            start = cursor + 1
        cursor += 1
    parts.append(text[start:].strip())
    return [part for part in parts if part]


def _balanced_parenthesized(text: str, opening: int) -> tuple[str, int] | None:
    if opening < 0 or opening >= len(text) or text[opening] != "(":
        return None
    depth = 0
    quote: str | None = None
    cursor = opening
    while cursor < len(text):
        char = text[cursor]
        if quote:
            if char == quote:
                if cursor + 1 < len(text) and text[cursor + 1] == quote:
                    cursor += 2
                    continue
                quote = None
            elif char == "\\" and quote == "'":
                cursor += 2
                continue
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[opening + 1 : cursor], cursor + 1
        cursor += 1
    return None


def _normalize_sql(value: str | None) -> str | None:
    if value is None:
        return None
    return re.sub(r"\s+", " ", value.strip()).casefold()


def _canonical_type(value: str) -> str:
    """Collapse PostgreSQL spelling aliases so syntax is not reported as drift."""
    normalized = _normalize_sql(value) or ""
    normalized = re.sub(r"\s*,\s*", ",", normalized)
    aliases = (
        (r"^character varying", "varchar"),
        (r"^timestamp with time zone$", "timestamptz"),
        (r"^timestamp without time zone$", "timestamp"),
        (r"^double precision$", "float8"),
        (r"^integer$", "int"),
        (r"^smallint$", "int2"),
        (r"^bigint$", "int8"),
        # pg_dump materializes SERIAL/BIGSERIAL as bigint/integer plus a
        # sequence/default.  For data mapping, the stored column type is the
        # integer type rather than the migration shorthand.
        (r"^bigserial$", "int8"),
        (r"^serial$", "int4"),
        (r"^numeric", "decimal"),
    )
    for pattern, replacement in aliases:
        if re.match(pattern, normalized):
            normalized = re.sub(pattern, replacement, normalized, count=1)
            break
    return normalized


def _canonical_default(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = _normalize_sql(value)
    if normalized is None:
        return None
    # pg_dump emits casts for defaults while migration source often relies on
    # PostgreSQL's implicit cast.  Compare the value, not this representation.
    normalized = re.sub(
        r"::(?:character varying|varchar|text|jsonb|numeric|decimal|integer|int|bigint|boolean|bool|timestamp with time zone|timestamptz)$",
        "",
        normalized,
    )
    return normalized


def _type_and_tail(definition: str) -> tuple[str, str]:
    # A type can contain spaces, parentheses and array suffixes.  The first
    # constraint keyword at top level terminates the type expression.
    depth = 0
    quote: str | None = None
    cursor = 0
    boundary = len(definition)
    while cursor < len(definition):
        char = definition[cursor]
        if quote:
            if char == quote:
                if cursor + 1 < len(definition) and definition[cursor + 1] == quote:
                    cursor += 2
                    continue
                quote = None
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif depth == 0 and (cursor == 0 or definition[cursor - 1].isspace()):
            match = re.match(
                r"(?:NOT\s+NULL|NULL|DEFAULT|PRIMARY\s+KEY|UNIQUE|REFERENCES|CHECK|CONSTRAINT|GENERATED|COLLATE)\b",
                definition[cursor:],
                re.IGNORECASE,
            )
            if match:
                boundary = cursor
                break
        cursor += 1
    return _normalize_sql(definition[:boundary]) or "", definition[boundary:].strip()


def _extract_default(tail: str) -> str | None:
    match = re.search(r"\bDEFAULT\s+", tail, re.IGNORECASE)
    if not match:
        return None
    start = match.end()
    depth = 0
    quote: str | None = None
    cursor = start
    while cursor < len(tail):
        char = tail[cursor]
        if quote:
            if char == quote:
                if cursor + 1 < len(tail) and tail[cursor + 1] == quote:
                    cursor += 2
                    continue
                quote = None
            cursor += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif depth == 0 and (cursor == start or tail[cursor - 1].isspace()):
            if re.match(
                r"(?:NOT\s+NULL|NULL|PRIMARY\s+KEY|UNIQUE|REFERENCES|CHECK|CONSTRAINT|GENERATED|COLLATE)\b",
                tail[cursor:],
                re.IGNORECASE,
            ):
                break
        cursor += 1
    return _normalize_sql(tail[start:cursor])


def _parse_reference(text: str) -> tuple[str, str, tuple[str, ...]] | None:
    match = re.search(r"\bREFERENCES\s+", text, re.IGNORECASE)
    if not match:
        return None
    try:
        schema, table, cursor = _read_qualified_name(text, match.end())
    except ValueError:
        return None
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor >= len(text) or text[cursor] != "(":
        return None
    parsed = _balanced_parenthesized(text, cursor)
    if parsed is None:
        return None
    columns = tuple(_clean_identifier(item) for item in split_top_level(parsed[0]))
    return schema, table, columns


@dataclass
class Column:
    name: str
    type: str
    nullable: bool
    default: str | None
    references: dict[str, Any] | None = None
    source_order: int = 0

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "default": self.default,
        }
        if self.references is not None:
            result["references"] = self.references
        return result


@dataclass
class ForeignKey:
    columns: tuple[str, ...]
    target_schema: str
    target_table: str
    target_columns: tuple[str, ...]
    on_delete: str | None = None
    name: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "columns": list(self.columns),
            "target_schema": self.target_schema,
            "target_table": self.target_table,
            "target_columns": list(self.target_columns),
            "on_delete": self.on_delete,
            "name": self.name,
        }


@dataclass
class Table:
    schema: str
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    foreign_keys: list[ForeignKey] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.schema}.{self.name}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "name": self.name,
            "columns": [self.columns[name].as_dict() for name in sorted(self.columns)],
            "foreign_keys": [fk.as_dict() for fk in sorted(self.foreign_keys, key=_fk_sort_key)],
        }


def _fk_sort_key(fk: ForeignKey) -> tuple[Any, ...]:
    return (fk.columns, fk.target_schema, fk.target_table, fk.target_columns, fk.on_delete or "", fk.name or "")


def _is_constraint(item: str) -> bool:
    return bool(re.match(r"^(?:CONSTRAINT\s+\S+\s+)?(?:PRIMARY|UNIQUE|CHECK|FOREIGN)\b", item, re.IGNORECASE))


def _constraint_name(item: str) -> str | None:
    match = re.match(r"^CONSTRAINT\s+([^\s]+)\s+", item, re.IGNORECASE)
    return _clean_identifier(match.group(1)) if match else None


def _parse_fk(item: str, table: Table) -> ForeignKey | None:
    match = re.search(r"\bFOREIGN\s+KEY\s*", item, re.IGNORECASE)
    if not match:
        return None
    opening = item.find("(", match.end())
    parsed_columns = _balanced_parenthesized(item, opening)
    reference = _parse_reference(item)
    if parsed_columns is None or reference is None:
        return None
    target_schema, target_table, target_columns = reference
    on_delete_match = re.search(r"\bON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)\b", item, re.IGNORECASE)
    on_delete = _normalize_sql(on_delete_match.group(1)) if on_delete_match else None
    return ForeignKey(
        tuple(_clean_identifier(item) for item in split_top_level(parsed_columns[0])),
        target_schema,
        target_table,
        target_columns,
        on_delete,
        _constraint_name(item),
    )


def _parse_column(item: str, order: int) -> Column | None:
    try:
        raw_name, cursor = _read_identifier(item)
    except ValueError:
        return None
    name = _clean_identifier(raw_name)
    definition = item[cursor:].strip()
    if not definition:
        return None
    type_name, tail = _type_and_tail(definition)
    if not type_name:
        return None
    primary = bool(re.search(r"\bPRIMARY\s+KEY\b", tail, re.IGNORECASE))
    nullable = not bool(re.search(r"\bNOT\s+NULL\b", tail, re.IGNORECASE)) and not primary
    reference = _parse_reference(tail)
    reference_dict: dict[str, Any] | None = None
    if reference is not None:
        schema, table, columns = reference
        on_delete_match = re.search(r"\bON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)\b", tail, re.IGNORECASE)
        reference_dict = {
            "schema": schema,
            "table": table,
            "columns": list(columns),
            "on_delete": _normalize_sql(on_delete_match.group(1)) if on_delete_match else None,
        }
    return Column(name, _canonical_type(type_name), nullable, _canonical_default(_extract_default(tail)), reference_dict, order)


def _find_create_body(statement: str) -> tuple[str, str, str] | None:
    match = re.match(r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?", statement, re.IGNORECASE)
    if not match:
        return None
    try:
        schema, table, cursor = _read_qualified_name(statement, match.end())
    except ValueError:
        return None
    opening = statement.find("(", cursor)
    parsed = _balanced_parenthesized(statement, opening)
    if parsed is None:
        return None
    return schema, table, parsed[0]


def _get_table(tables: dict[str, Table], schema: str, name: str) -> Table:
    key = f"{schema}.{name}"
    return tables.setdefault(key, Table(schema, name))


def _apply_create(statement: str, tables: dict[str, Table]) -> None:
    parsed = _find_create_body(statement)
    if parsed is None:
        return
    schema, name, body = parsed
    table = _get_table(tables, schema, name)
    for order, item in enumerate(split_top_level(body)):
        if _is_constraint(item):
            fk = _parse_fk(item, table)
            if fk is not None and fk not in table.foreign_keys:
                table.foreign_keys.append(fk)
            continue
        column = _parse_column(item, order)
        if column is None:
            continue
        table.columns[column.name] = column
        if column.references is not None:
            ref = column.references
            fk = ForeignKey((column.name,), ref["schema"], ref["table"], tuple(ref["columns"]), ref.get("on_delete"), None)
            if fk not in table.foreign_keys:
                table.foreign_keys.append(fk)


def _parse_alter_table(statement: str) -> tuple[Table, str] | None:
    match = re.match(r"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?", statement, re.IGNORECASE)
    if not match:
        return None
    try:
        schema, name, cursor = _read_qualified_name(statement, match.end())
    except ValueError:
        return None
    return Table(schema, name), statement[cursor:].strip()


def _apply_alter(statement: str, tables: dict[str, Table]) -> None:
    parsed = _parse_alter_table(statement)
    if parsed is None:
        return
    identity, action = parsed
    table = _get_table(tables, identity.schema, identity.name)
    for part in split_top_level(action):
        add_column = re.match(r"^ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?", part, re.IGNORECASE)
        if add_column:
            column = _parse_column(part[add_column.end() :].strip(), len(table.columns))
            if column is not None:
                table.columns[column.name] = column
                if column.references is not None:
                    ref = column.references
                    fk = ForeignKey((column.name,), ref["schema"], ref["table"], tuple(ref["columns"]), ref.get("on_delete"), None)
                    if fk not in table.foreign_keys:
                        table.foreign_keys.append(fk)
            continue
        alter_column = re.match(
            r"^ALTER\s+COLUMN\s+(?P<column>(?:\"(?:\"\"|[^\"])+\"|[A-Za-z_][A-Za-z0-9_$]*))\s+"
            r"(?:SET\s+DATA\s+)?TYPE\s+(?P<definition>.+)$",
            part,
            re.IGNORECASE | re.DOTALL,
        )
        if alter_column:
            column_name = _clean_identifier(alter_column.group("column"))
            column = table.columns.get(column_name)
            if column is not None:
                type_name, _ = _type_and_tail(alter_column.group("definition").strip())
                if type_name:
                    column.type = _canonical_type(type_name)
            continue
        if re.match(r"^(?:ADD\s+)?CONSTRAINT\b", part, re.IGNORECASE) or re.search(r"\bFOREIGN\s+KEY\b", part, re.IGNORECASE):
            fk = _parse_fk(part, table)
            if fk is not None and fk not in table.foreign_keys:
                table.foreign_keys.append(fk)


def _apply_nested_foreign_keys(sql: str, tables: dict[str, Table]) -> None:
    """Find FK DDL nested inside PostgreSQL DO blocks.

    A few migrations guard ``ALTER TABLE ... ADD CONSTRAINT`` inside a
    ``DO $$`` block.  The ordinary statement splitter intentionally treats the
    block as one procedural statement, so a small, non-executing textual pass
    is needed to keep the schema audit from mistaking a guarded constraint for
    a missing one.
    """
    identifier = r'(?:"(?:""|[^"])+"|[A-Za-z_][A-Za-z0-9_$]*)'
    qualified = rf"{identifier}(?:\s*\.\s*{identifier})?"
    pattern = re.compile(
        rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?P<table>{qualified})"
        rf"(?:(?!\bALTER\s+TABLE\b).)*?\bFOREIGN\s+KEY\s*\((?P<columns>[^()]*)\)\s*"
        rf"REFERENCES\s+(?P<reference>{qualified})\s*\((?P<target_columns>[^()]*)\)"
        rf"(?P<tail>[^;]*)(?:;|$)",
        re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(sql):
        try:
            schema, name, _ = _read_qualified_name(match.group("table"))
            target_schema, target_table, _ = _read_qualified_name(match.group("reference"))
        except ValueError:
            continue
        on_delete_match = re.search(
            r"\bON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)\b",
            match.group("tail"),
            re.IGNORECASE,
        )
        on_delete = _normalize_sql(on_delete_match.group(1)) if on_delete_match else None
        fk = ForeignKey(
            tuple(_clean_identifier(item) for item in split_top_level(match.group("columns"))),
            target_schema,
            target_table,
            tuple(_clean_identifier(item) for item in split_top_level(match.group("target_columns"))),
            on_delete,
            None,
        )
        table = _get_table(tables, schema, name)
        if fk not in table.foreign_keys:
            table.foreign_keys.append(fk)


def parse_schema_sql(sql: str) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for statement in split_sql_statements(sql):
        upper = statement.lstrip().upper()
        if upper.startswith("CREATE TABLE"):
            _apply_create(statement, tables)
        elif upper.startswith("ALTER TABLE"):
            _apply_alter(statement, tables)
    _apply_nested_foreign_keys(_strip_comments(sql), tables)
    return dict(sorted(tables.items()))


def _load_sql_paths(paths: Sequence[str | Path]) -> tuple[str, dict[str, str]]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(item for item in sorted(path.rglob("*.sql")) if item.is_file() and not item.is_symlink())
        else:
            files.append(path)
    if not files:
        _fail("no_sql_inputs")
    chunks: list[str] = []
    hashes: dict[str, str] = {}
    used_labels: set[str] = set()
    for path in sorted(set(files), key=lambda item: str(item.resolve())):
        raw = _read_regular(path)
        relative_label = path.name
        if relative_label in used_labels:
            relative_label = "/".join(path.resolve().parts[-2:])
        if relative_label in used_labels:
            relative_label = "/".join(path.resolve().parts[-3:])
        used_labels.add(relative_label)
        hashes[relative_label] = _sha256(raw)
        chunks.append(raw.decode("utf-8"))
    return "\n".join(chunks), dict(sorted(hashes.items()))


def _column_diff(source: Column, target: Column) -> dict[str, Any] | None:
    differences: dict[str, Any] = {}
    if source.type != target.type:
        differences["type"] = {"source": source.type, "target": target.type}
    if source.nullable != target.nullable:
        differences["nullable"] = {"source": source.nullable, "target": target.nullable}
    if source.default != target.default:
        differences["default"] = {"source": source.default, "target": target.default}
    if not differences:
        return None
    return {"column": source.name, "differences": differences}


def _fk_signature(fk: ForeignKey) -> tuple[Any, ...]:
    return (fk.columns, fk.target_schema, fk.target_table, fk.target_columns, fk.on_delete or "")


def _compare_foreign_keys(source: Table | None, target: Table | None) -> dict[str, Any]:
    source_fks = [] if source is None else sorted((_fk_signature(fk) for fk in source.foreign_keys))
    target_fks = [] if target is None else sorted((_fk_signature(fk) for fk in target.foreign_keys))
    source_set = set(source_fks)
    target_set = set(target_fks)
    def render(items: Iterable[tuple[Any, ...]]) -> list[dict[str, Any]]:
        return [
            {
                "columns": list(item[0]),
                "target_schema": item[1],
                "target_table": item[2],
                "target_columns": list(item[3]),
                "on_delete": item[4] or None,
            }
            for item in sorted(items)
        ]
    return {
        "source": render(source_fks),
        "target": render(target_fks),
        "source_only": render(source_set - target_set),
        "target_only": render(target_set - source_set),
    }


def _manual_item(table: str, code: str, detail: Mapping[str, Any]) -> dict[str, Any]:
    return {"table": table, "code": code, **dict(detail)}


def _audit_table(table_name: str, source: Table | None, target: Table | None) -> dict[str, Any]:
    source_columns = {} if source is None else source.columns
    target_columns = {} if target is None else target.columns
    intersection = sorted(set(source_columns) & set(target_columns))
    source_only = sorted(set(source_columns) - set(target_columns))
    target_only = sorted(set(target_columns) - set(source_columns))
    differences = [_column_diff(source_columns[name], target_columns[name]) for name in intersection]
    differences = [item for item in differences if item is not None]
    fks = _compare_foreign_keys(source, target)
    manual: list[dict[str, Any]] = []
    if source is None:
        manual.append(_manual_item(table_name, "source_table_missing", {"source": True}))
    if target is None:
        manual.append(_manual_item(table_name, "target_table_missing", {"target": True}))
    for name in source_only:
        manual.append(_manual_item(table_name, "source_column_not_in_target", {"column": name, "source": source_columns[name].as_dict()}))
    for name in target_only:
        manual.append(_manual_item(table_name, "target_column_missing_in_source", {"column": name, "target": target_columns[name].as_dict()}))
    for item in differences:
        manual.append(_manual_item(table_name, "column_definition_difference", item))
    if fks["source_only"]:
        manual.append(_manual_item(table_name, "source_foreign_key_not_in_target", {"foreign_keys": fks["source_only"]}))
    if fks["target_only"]:
        manual.append(_manual_item(table_name, "target_foreign_key_missing_in_source", {"foreign_keys": fks["target_only"]}))
    return {
        "source_present": source is not None,
        "target_present": target is not None,
        "source_columns": [source_columns[name].as_dict() for name in sorted(source_columns)],
        "target_columns": [target_columns[name].as_dict() for name in sorted(target_columns)],
        "intersection": intersection,
        "source_only": source_only,
        "target_only": target_only,
        "differences": differences,
        "foreign_keys": fks,
        "manual_confirmation": manual,
    }


def _dependencies(tables: Mapping[str, Table], core_tables: Sequence[str]) -> list[dict[str, Any]]:
    core = set(core_tables)
    result: list[dict[str, Any]] = []
    for table in tables.values():
        if table.name not in core and not any(fk.target_table in core for fk in table.foreign_keys):
            continue
        for fk in table.foreign_keys:
            result.append({"table": table.key, **fk.as_dict()})
    return sorted(result, key=lambda item: (
        item["table"], tuple(item["columns"]), item["target_schema"], item["target_table"], tuple(item["target_columns"]), item["on_delete"] or ""
    ))


def build_report(
    legacy_sql: str,
    lite_sql: str,
    migration_sql: str,
    *,
    legacy_sha256: str | None = None,
    lite_sha256: str | None = None,
    migration_sha256: str | None = None,
    core_tables: Sequence[str] = DEFAULT_CORE_TABLES,
) -> dict[str, Any]:
    core = tuple(sorted({_clean_identifier(name) for name in core_tables}))
    if not core:
        _fail("empty_core_tables")
    legacy = parse_schema_sql(legacy_sql)
    lite = parse_schema_sql(lite_sql)
    target = parse_schema_sql(migration_sql)
    tables: dict[str, Any] = {}
    manual: list[dict[str, Any]] = []
    for table_name in core:
        comparisons = {
            "legacy": _audit_table(table_name, legacy.get(f"{DEFAULT_SCHEMA}.{table_name}"), target.get(f"{DEFAULT_SCHEMA}.{table_name}")),
            "lite": _audit_table(table_name, lite.get(f"{DEFAULT_SCHEMA}.{table_name}"), target.get(f"{DEFAULT_SCHEMA}.{table_name}")),
        }
        tables[table_name] = comparisons
        for label, comparison in comparisons.items():
            for item in comparison["manual_confirmation"]:
                manual.append({"source": label, **item})
    return {
        "format": FORMAT,
        "core_tables": list(core),
        "inputs": {
            "legacy_schema_sha256": legacy_sha256 or _sha256(legacy_sql.encode("utf-8")),
            "lite_schema_sha256": lite_sha256 or _sha256(lite_sql.encode("utf-8")),
            "migration_sql_sha256": migration_sha256 or _sha256(migration_sql.encode("utf-8")),
        },
        "table_count": {
            "legacy": len(legacy),
            "lite": len(lite),
            "target": len(target),
        },
        "tables": tables,
        "foreign_key_dependencies": {
            "legacy": _dependencies(legacy, core),
            "lite": _dependencies(lite, core),
            "target": _dependencies(target, core),
        },
        "manual_confirmation": sorted(
            manual,
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
        ),
        "summary": {
            "core_table_count": len(core),
            "manual_confirmation_count": len(manual),
            "source_tables_missing": {
                "legacy": [name for name in core if f"{DEFAULT_SCHEMA}.{name}" not in legacy],
                "lite": [name for name in core if f"{DEFAULT_SCHEMA}.{name}" not in lite],
            },
            "target_tables_missing": [name for name in core if f"{DEFAULT_SCHEMA}.{name}" not in target],
        },
    }


def audit_paths(
    legacy_schema: str | Path,
    lite_schema: str | Path,
    migrations: Sequence[str | Path],
    *,
    core_tables: Sequence[str] = DEFAULT_CORE_TABLES,
) -> dict[str, Any]:
    legacy_raw = _read_regular(Path(legacy_schema).expanduser())
    lite_raw = _read_regular(Path(lite_schema).expanduser())
    migration_sql, migration_hashes = _load_sql_paths(migrations)
    report = build_report(
        legacy_raw.decode("utf-8"),
        lite_raw.decode("utf-8"),
        migration_sql,
        legacy_sha256=_sha256(legacy_raw),
        lite_sha256=_sha256(lite_raw),
        migration_sha256=_sha256("\n".join(f"{key}:{value}" for key, value in migration_hashes.items()).encode("utf-8")),
        core_tables=core_tables,
    )
    report["inputs"]["migration_files"] = migration_hashes
    return report


def render_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def render_text(report: Mapping[str, Any]) -> str:
    lines = [
        f"format: {report['format']}",
        f"core tables: {', '.join(report['core_tables'])}",
        "table counts: " + ", ".join(f"{key}={value}" for key, value in report["table_count"].items()),
        f"manual confirmation items: {report['summary']['manual_confirmation_count']}",
        "",
    ]
    for table_name in report["core_tables"]:
        lines.append(f"[{table_name}]")
        for source in ("legacy", "lite"):
            item = report["tables"][table_name][source]
            lines.append(
                f"{source}: intersection={len(item['intersection'])} source_only={len(item['source_only'])} "
                f"target_only={len(item['target_only'])} differences={len(item['differences'])} "
                f"fk_source_only={len(item['foreign_keys']['source_only'])} fk_target_only={len(item['foreign_keys']['target_only'])}"
            )
            for manual in item["manual_confirmation"]:
                detail = manual.get("column") or manual.get("code")
                lines.append(f"  ! {manual['code']}: {detail}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-schema", required=True)
    parser.add_argument("--lite-schema", required=True)
    parser.add_argument("--migrations", required=True, action="append", help="SQL file or directory; repeatable")
    parser.add_argument("--table", dest="tables", action="append", help="core table; repeatable")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = audit_paths(args.legacy_schema, args.lite_schema, args.migrations, core_tables=args.tables or DEFAULT_CORE_TABLES)
        rendered = render_json(report) if args.format == "json" else render_text(report)
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except AuditError as error:
        print(error.code, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
