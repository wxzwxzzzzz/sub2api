#!/usr/bin/env python3
"""Extract the six core Sub2API tables from local PostgreSQL custom dumps.

This is an offline snapshot tool.  It only invokes the local ``pg_restore``
binary, never supplies a database/host option, never writes to a dump, and
never opens a database connection.  The snapshot is intentionally suitable
for the later, reviewed core-entity merge planner; it is not an importer.

``pg_restore`` does not implement ``--column-inserts`` (that option belongs to
``pg_dump``).  The tool still tries the requested command first so the
contract is explicit.  On stock PostgreSQL clients it detects that unsupported
option and safely retries with ``pg_restore --data-only --file=- --table=...``.
The normal output is PostgreSQL ``COPY`` text, which is parsed locally.  The
parser also accepts column-qualified ``INSERT ... VALUES`` text for fixtures
and for clients that provide such output.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence


SNAPSHOT_FORMAT = "gutsai-core-entity-snapshot-v1"
TOOL_FORMAT = "gutsai-pg-dump-rows-v1"
CORE_TABLES = ("users", "accounts", "groups", "proxies", "api_keys", "channels")
CORE_SET = frozenset(CORE_TABLES)
TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_DUMP_BYTES = 512 * 1024 * 1024 * 1024
MAX_OUTPUT_BYTES = 256 * 1024 * 1024


class ExtractionError(RuntimeError):
    """A stable, user-facing extraction error."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DumpSpec:
    label: str
    path: Path


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _fail(code: str, detail: str | None = None) -> None:
    raise ExtractionError(code, detail)


def _regular_file(path: Path, *, max_bytes: int = MAX_DUMP_BYTES) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ExtractionError("dump_not_found") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail("dump_not_regular")
    if info.st_size > max_bytes:
        _fail("dump_too_large")


def sha256_file(path: Path) -> tuple[int, str]:
    _regular_file(path)
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise ExtractionError("dump_unreadable") from exc
    return size, digest.hexdigest()


def parse_dump_spec(value: str) -> DumpSpec:
    if "=" not in value:
        _fail("invalid_dump_spec")
    label, raw_path = value.split("=", 1)
    label = label.strip().lower()
    if label not in {"legacy", "lite"}:
        _fail("invalid_source_label")
    path = Path(raw_path).expanduser()
    _regular_file(path)
    return DumpSpec(label, path.resolve())


def _check_pg_restore() -> str:
    executable = shutil.which("pg_restore")
    if not executable:
        _fail("pg_restore_not_found")
    return executable


def _run(
    command: Sequence[str],
    *,
    timeout: int,
    runner: Runner = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    try:
        result = runner(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise ExtractionError("pg_restore_not_found") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError("pg_restore_timeout") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "pg_restore_failed").strip().splitlines()
        raise ExtractionError("pg_restore_failed", detail[-1] if detail else None)
    return result


def _assert_offline_command(command: Sequence[str]) -> None:
    forbidden = {"-d", "--dbname", "--dbname=", "-h", "--host", "--host=", "--hostaddr", "--service"}
    for item in command:
        if item in forbidden or any(item.startswith(prefix) for prefix in ("--dbname=", "--host=", "--hostaddr=", "--service=")):
            _fail("remote_restore_forbidden")


def _qualified_table(table: str) -> str:
    if table not in CORE_SET or not TABLE_RE.fullmatch(table):
        _fail("unsupported_table")
    # pg_restore's --table matcher is not consistently schema-qualified
    # across PostgreSQL client versions.  The dump is already checked for the
    # required public table, so use the portable relation name here.
    return table


def _toc_tables(output: str) -> set[tuple[str, str]]:
    tables: set[tuple[str, str]] = set()
    # pg_restore --list descriptors are stable enough for table existence;
    # retain only public TABLE entries, not TABLE DATA or comments.
    for raw in output.splitlines():
        if ";" not in raw or raw.lstrip().startswith(";"):
            continue
        _, rest = raw.split(";", 1)
        parts = rest.strip().split(None, 3)
        if len(parts) < 4 or parts[2] != "TABLE":
            continue
        descriptor = parts[3].split()
        if len(descriptor) >= 2 and descriptor[0] == "public":
            tables.add((descriptor[0], descriptor[1]))
    return tables


def _list_dump_tables(
    spec: DumpSpec,
    *,
    pg_restore: str,
    timeout: int,
    runner: Runner,
) -> set[tuple[str, str]]:
    command = [pg_restore, "--list", str(spec.path)]
    _assert_offline_command(command)
    return _toc_tables(_run(command, timeout=timeout, runner=runner).stdout)


def _unsupported_column_inserts(result: subprocess.CompletedProcess[str]) -> bool:
    text = f"{result.stderr}\n{result.stdout}".casefold()
    return "unrecognized option" in text and "column-inserts" in text


def _restore_table_text(
    spec: DumpSpec,
    table: str,
    *,
    pg_restore: str,
    timeout: int,
    runner: Runner,
) -> tuple[str, str, list[str]]:
    qualified = _qualified_table(table)
    preferred = [
        pg_restore,
        "--data-only",
        "--column-inserts",
        "--strict-names",
        f"--table={qualified}",
        "--file=-",
        str(spec.path),
    ]
    _assert_offline_command(preferred)
    first = runner(preferred, check=False, capture_output=True, text=True, timeout=timeout)
    warnings: list[str] = []
    if first.returncode == 0:
        return first.stdout, "column-inserts", warnings
    if not _unsupported_column_inserts(first):
        detail = (first.stderr or first.stdout or "pg_restore_failed").strip().splitlines()
        raise ExtractionError("pg_restore_failed", detail[-1] if detail else None)

    # pg_restore has no --column-inserts.  Its safe stdout format is COPY;
    # never use a database just to convert it to INSERTs.
    fallback = [
        pg_restore,
        "--data-only",
        "--strict-names",
        f"--table={qualified}",
        "--file=-",
        str(spec.path),
    ]
    _assert_offline_command(fallback)
    second = _run(fallback, timeout=timeout, runner=runner)
    warnings.append("pg_restore_has_no_column_inserts_used_copy_fallback")
    return second.stdout, "copy-fallback", warnings


def _split_top_level(text: str, delimiter: str = ",") -> list[str]:
    """Split SQL text outside quotes and nested parentheses."""
    result: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    dollar_tag: str | None = None
    i = 0
    while i < len(text):
        char = text[i]
        if dollar_tag is not None:
            if text.startswith(dollar_tag, i):
                i += len(dollar_tag)
                dollar_tag = None
                continue
            i += 1
            continue
        if quote == "'":
            if char == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            elif char == "\\" and i + 1 < len(text):
                i += 2
                continue
            i += 1
            continue
        if quote == '"':
            if char == '"':
                if i + 1 < len(text) and text[i + 1] == '"':
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if char in "'\"":
            quote = char
            i += 1
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                i += len(dollar_tag)
                continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                raise ExtractionError("malformed_sql_parentheses")
            depth -= 1
        elif char == delimiter and depth == 0:
            result.append(text[start:i].strip())
            start = i + 1
        i += 1
    if quote is not None or dollar_tag is not None or depth != 0:
        raise ExtractionError("malformed_sql_value_list")
    result.append(text[start:].strip())
    return result


def _unquote_identifier(value: str) -> str:
    value = value.strip()
    if value.startswith('"') and value.endswith('"'):
        return value[1:-1].replace('""', '"')
    if not TABLE_RE.fullmatch(value):
        raise ExtractionError("invalid_sql_identifier")
    return value


def _decode_escape(text: str) -> str:
    result: list[str] = []
    i = 0
    escapes = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"'}
    while i < len(text):
        if text[i] != "\\" or i + 1 >= len(text):
            result.append(text[i])
            i += 1
            continue
        nxt = text[i + 1]
        if nxt in escapes:
            result.append(escapes[nxt])
            i += 2
        elif nxt == "x" and i + 3 < len(text) and re.fullmatch(r"[0-9A-Fa-f]{2}", text[i + 2:i + 4]):
            result.append(chr(int(text[i + 2:i + 4], 16)))
            i += 4
        elif nxt in "01234567":
            match = re.match(r"[0-7]{1,3}", text[i + 1:])
            assert match is not None
            result.append(chr(int(match.group(0), 8)))
            i += 1 + len(match.group(0))
        else:
            result.append(nxt)
            i += 2
    return "".join(result)


def parse_sql_value(token: str) -> Any:
    token = token.strip()
    if token.casefold() in {"null", "null::text", "null::json", "null::jsonb"}:
        return None
    if token.casefold() == "true":
        return True
    if token.casefold() == "false":
        return False
    if re.fullmatch(r"[-+]?\d+", token):
        try:
            return int(token)
        except ValueError:
            pass
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?", token):
        try:
            return float(token)
        except ValueError:
            pass

    escaped = False
    if len(token) >= 3 and token[0] in "eE" and token[1] == "'":
        escaped = True
        token = token[1:]
    if len(token) >= 2 and token[0] == "'" and token[-1] == "'":
        inner = token[1:-1]
        chars: list[str] = []
        i = 0
        while i < len(inner):
            if inner[i] == "'" and i + 1 < len(inner) and inner[i + 1] == "'":
                chars.append("'")
                i += 2
            else:
                chars.append(inner[i])
                i += 1
        value = "".join(chars)
        return _decode_escape(value) if escaped else value
    # The snapshot must not invent a SQL evaluator.  Preserve unknown
    # expressions as text so a reviewer can block them rather than execute it.
    return token


def _parse_parenthesized(text: str, start: int) -> tuple[str, int]:
    if start >= len(text) or text[start] != "(":
        raise ExtractionError("expected_parentheses")
    depth = 0
    quote: str | None = None
    i = start
    while i < len(text):
        char = text[i]
        if quote == "'":
            if char == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            elif char == "\\" and i + 1 < len(text):
                i += 2
                continue
        elif quote == '"':
            if char == '"':
                if i + 1 < len(text) and text[i + 1] == '"':
                    i += 2
                    continue
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    raise ExtractionError("malformed_sql_parentheses")


def _parse_insert_header(statement: str) -> tuple[str, str, list[str], str]:
    match = re.match(r"^\s*INSERT\s+INTO\s+", statement, re.IGNORECASE)
    if not match:
        raise ExtractionError("not_insert_statement")
    cursor = match.end()
    identifiers: list[str] = []
    for _ in range(2):
        id_match = re.match(r'(?:(?:"(?:[^"]|"")+")|[A-Za-z_][A-Za-z0-9_]*)', statement[cursor:])
        if not id_match:
            break
        identifiers.append(_unquote_identifier(id_match.group(0)))
        cursor += len(id_match.group(0))
        if cursor < len(statement) and statement[cursor] == ".":
            cursor += 1
            continue
        break
    if not identifiers:
        raise ExtractionError("missing_insert_table")
    schema, table = (identifiers[0], identifiers[1]) if len(identifiers) == 2 else ("public", identifiers[0])
    while cursor < len(statement) and statement[cursor].isspace():
        cursor += 1
    columns: list[str] = []
    if cursor < len(statement) and statement[cursor] == "(":
        raw_columns, cursor = _parse_parenthesized(statement, cursor)
        columns = [_unquote_identifier(item) for item in _split_top_level(raw_columns)]
    values_match = re.match(r"\s*VALUES\s+", statement[cursor:], re.IGNORECASE)
    if not values_match:
        raise ExtractionError("insert_values_required")
    cursor += values_match.end()
    return schema, table, columns, statement[cursor:].strip()


def _iter_sql_statements(text: str) -> Iterable[str]:
    start = 0
    quote: str | None = None
    dollar_tag: str | None = None
    line_comment = False
    block_comment = False
    i = 0
    while i < len(text):
        char = text[i]
        if line_comment:
            if char in "\r\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if text.startswith("*/", i):
                block_comment = False
                i += 2
            else:
                i += 1
            continue
        if dollar_tag is not None:
            if text.startswith(dollar_tag, i):
                i += len(dollar_tag)
                dollar_tag = None
            else:
                i += 1
            continue
        if quote == "'":
            if char == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            elif char == "\\" and i + 1 < len(text):
                i += 2
                continue
            i += 1
            continue
        if quote == '"':
            if char == '"':
                if i + 1 < len(text) and text[i + 1] == '"':
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if text.startswith("--", i):
            line_comment = True
            i += 2
            continue
        if text.startswith("/*", i):
            block_comment = True
            i += 2
            continue
        if char in "'\"":
            quote = char
            i += 1
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                i += len(dollar_tag)
                continue
        if char == ";":
            statement = text[start:i].strip()
            if statement:
                yield statement
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        yield tail


def parse_insert_rows(text: str, *, expected_table: str | None = None) -> list[dict[str, Any]]:
    """Parse column-qualified INSERT statements into safe row dictionaries."""
    rows: list[dict[str, Any]] = []
    for statement in _iter_sql_statements(text):
        if not re.match(r"^\s*INSERT\s+INTO\s+", statement, re.IGNORECASE):
            continue
        schema, table, columns, values_text = _parse_insert_header(statement)
        if expected_table is not None and table != expected_table:
            raise ExtractionError("unexpected_insert_table")
        if not columns:
            raise ExtractionError("insert_columns_required")
        for tuple_text in _split_top_level(values_text):
            tuple_text = tuple_text.strip()
            if not tuple_text.startswith("("):
                raise ExtractionError("insert_tuple_required")
            inner, end = _parse_parenthesized(tuple_text, 0)
            if tuple_text[end:].strip():
                raise ExtractionError("unexpected_insert_tail")
            values = [parse_sql_value(item) for item in _split_top_level(inner)]
            if len(values) != len(columns):
                raise ExtractionError("insert_column_value_mismatch")
            rows.append({"schema": schema, "table": table, "row": dict(zip(columns, values))})
    return rows


def _decode_copy_field(value: str) -> Any:
    if value == r"\N":
        return None
    return _decode_escape(value)


def parse_copy_rows(text: str, *, expected_table: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    lines = text.splitlines()
    i = 0
    header_re = re.compile(r"^COPY\s+(?:(\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_]*)\.)?(\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s+FROM\s+stdin;$", re.IGNORECASE)
    while i < len(lines):
        match = header_re.match(lines[i].strip())
        if not match:
            i += 1
            continue
        schema = _unquote_identifier(match.group(1) or "public")
        table = _unquote_identifier(match.group(2))
        if expected_table is not None and table != expected_table:
            raise ExtractionError("unexpected_copy_table")
        columns = [_unquote_identifier(item) for item in _split_top_level(match.group(3))]
        i += 1
        while i < len(lines) and lines[i] != r"\.":
            values = [_decode_copy_field(item) for item in lines[i].split("\t")]
            if len(values) != len(columns):
                raise ExtractionError("copy_column_value_mismatch")
            rows.append({"schema": schema, "table": table, "row": dict(zip(columns, values))})
            i += 1
        if i >= len(lines):
            raise ExtractionError("copy_terminator_missing")
        i += 1
    return rows


def parse_restore_text(text: str, *, expected_table: str) -> tuple[list[dict[str, Any]], str]:
    insert_rows = parse_insert_rows(text, expected_table=expected_table)
    if insert_rows:
        return insert_rows, "insert"
    copy_rows = parse_copy_rows(text, expected_table=expected_table)
    if copy_rows:
        return copy_rows, "copy"
    # Empty tables still have a COPY header.  Parse once more to distinguish
    # an empty valid table from output for a missing/incorrect table.
    if re.search(r"^COPY\s+", text, re.MULTILINE | re.IGNORECASE):
        copy_rows = parse_copy_rows(text, expected_table=expected_table)
        return copy_rows, "copy"
    if re.search(r"^INSERT\s+INTO\s+", text, re.MULTILINE | re.IGNORECASE):
        return insert_rows, "insert"
    raise ExtractionError("table_data_not_found")


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    # Keep the values usable by core_entity_merge.  COPY returns all fields as
    # text, so convert only the conventional integer id and foreign-key fields.
    normalized = dict(row)
    for key in ("id", "user_id", "group_id", "proxy_id", "account_id", "channel_id"):
        value = normalized.get(key)
        if isinstance(value, str) and re.fullmatch(r"\d+", value):
            normalized[key] = int(value)
    return normalized


def _summary(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "format": report["format"],
        "source": report["source"],
        "dump_sha256": report["dump_sha256"],
        "bytes": report["bytes"],
        "tables": report["tables"],
        "extraction_modes": report["extraction_modes"],
        "warnings": report["warnings"],
        "dry_run": report["dry_run"],
    }


def build_snapshot(
    spec: DumpSpec,
    *,
    pg_restore: str | None = None,
    timeout: int = 300,
    dry_run: bool = False,
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    size, digest = sha256_file(spec.path)
    executable = pg_restore or _check_pg_restore()
    available = _list_dump_tables(spec, pg_restore=executable, timeout=timeout, runner=runner)
    missing = [table for table in CORE_TABLES if ("public", table) not in available]
    if missing:
        _fail("required_table_missing", ",".join(missing))

    report: dict[str, Any] = {
        "format": TOOL_FORMAT,
        "snapshot_format": SNAPSHOT_FORMAT,
        "source": spec.label,
        "dump_path": str(spec.path),
        "dump_sha256": digest,
        "bytes": size,
        "tables": {table: 0 for table in CORE_TABLES},
        "entities": {table: [] for table in CORE_TABLES},
        "extraction_modes": {},
        "warnings": [],
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    for table in CORE_TABLES:
        text, command_mode, warnings = _restore_table_text(
            spec, table, pg_restore=executable, timeout=timeout, runner=runner
        )
        rows, parser_mode = parse_restore_text(text, expected_table=table)
        normalized = [_normalize_row(item["row"]) for item in rows]
        report["tables"][table] = len(normalized)
        report["entities"][table] = normalized
        report["extraction_modes"][table] = f"{command_mode}:{parser_mode}"
        report["warnings"].extend(warnings)
    report["warnings"] = sorted(set(report["warnings"]))
    return report


def write_snapshot(report: Mapping[str, Any], path: Path) -> None:
    if path.exists() or path.is_symlink():
        _fail("output_exists")
    if path.resolve() == Path(report["dump_path"]).resolve():
        _fail("output_overwrites_dump")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    if len(raw) > MAX_OUTPUT_BYTES:
        _fail("output_too_large")
    try:
        with path.open("xb") as handle:
            handle.write(raw)
        path.chmod(0o600)
    except OSError as exc:
        raise ExtractionError("output_unwritable") from exc


def write_jsonl(report: Mapping[str, Any], directory: Path) -> list[str]:
    if directory.exists() and not directory.is_dir():
        _fail("jsonl_dir_not_directory")
    directory.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for table in CORE_TABLES:
        path = directory / f"{report['source']}-{table}.jsonl"
        if path.exists() or path.is_symlink():
            _fail("jsonl_output_exists")
        with path.open("x", encoding="utf-8") as handle:
            for row in report["entities"][table]:
                # Include the table name so these JSONL files can be consumed
                # directly by the offline migration planners.  The full JSON
                # snapshot keeps the compact entity->rows shape.
                handle.write(json.dumps({"table": table, "row": row}, ensure_ascii=False, sort_keys=True) + "\n")
        path.chmod(0o600)
        written.append(str(path))
    return written


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", required=True, metavar="legacy=/path/to.dump")
    parser.add_argument("--output", type=Path, help="local JSON snapshot output")
    parser.add_argument("--jsonl-dir", type=Path, help="optional local per-table JSONL directory")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=int, default=300)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.timeout <= 0:
            _fail("invalid_timeout")
        spec = parse_dump_spec(args.dump)
        if args.output is None and args.jsonl_dir is None and not args.dry_run:
            _fail("output_required")
        report = build_snapshot(spec, timeout=args.timeout, dry_run=args.dry_run)
        if args.output is not None and not args.dry_run:
            write_snapshot(report, args.output.expanduser().resolve())
        if args.jsonl_dir is not None and not args.dry_run:
            report["jsonl_files"] = write_jsonl(report, args.jsonl_dir.expanduser().resolve())
        sys.stdout.write(json.dumps(_summary(report), ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0
    except ExtractionError as error:
        sys.stderr.write(error.code + (f": {error.detail}" if error.detail else "") + "\n")
        return 2
    except (OSError, TypeError, ValueError):
        sys.stderr.write("tool_failure\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
