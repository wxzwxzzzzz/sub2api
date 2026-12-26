#!/usr/bin/env python3
"""Inventory PostgreSQL custom-format dumps without connecting to a database.

The inventory is intentionally read-only.  It invokes the local ``pg_restore``
binary with ``--list`` and ``--schema-only --file=-`` for each dump, then emits
a deterministic JSON document.  It never invokes ``psql``, passes ``-d`` to
``pg_restore``, writes to a dump, or restores any object.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence


FORMAT = "gutsai-dump-inventory-v1"
LABEL_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MAX_DUMP_BYTES = 512 * 1024 * 1024 * 1024


class InventoryError(RuntimeError):
    """A fixed, user-facing inventory error."""


@dataclass(frozen=True)
class DumpSpec:
    label: str
    path: Path


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _regular_file(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise InventoryError(f"dump does not exist: {path}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise InventoryError(f"dump is not a regular file: {path}")
    if info.st_size > MAX_DUMP_BYTES:
        raise InventoryError(f"dump is too large: {path}")


def _sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise InventoryError(f"cannot read dump: {path}") from exc
    return size, digest.hexdigest()


def parse_dump_specs(values: Iterable[str]) -> list[DumpSpec]:
    specs: list[DumpSpec] = []
    seen: set[str] = set()
    for raw in values:
        if "=" not in raw:
            raise InventoryError("--dump must be LABEL=/path/to/dump")
        label, raw_path = raw.split("=", 1)
        label = label.strip().lower()
        if not LABEL_RE.fullmatch(label):
            raise InventoryError(f"invalid dump label: {label!r}")
        if label in seen:
            raise InventoryError(f"duplicate dump label: {label}")
        candidate = Path(raw_path).expanduser()
        _regular_file(candidate)
        path = candidate.resolve()
        seen.add(label)
        specs.append(DumpSpec(label, path))
    if len(specs) != 2:
        raise InventoryError("provide exactly two dumps with --dump LABEL=PATH")
    return sorted(specs, key=lambda item: item.label)


def _check_pg_restore() -> str:
    path = shutil.which("pg_restore")
    if not path:
        raise InventoryError("required local PostgreSQL tool not found: pg_restore")
    return path


def _run(
    command: Sequence[str],
    *,
    timeout: int,
    runner: Runner = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    try:
        result = runner(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise InventoryError(f"required local tool not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise InventoryError(f"pg_restore timed out: {command[1] if len(command) > 1 else 'command'}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "pg_restore failed").strip().splitlines()[-1]
        raise InventoryError(f"pg_restore failed ({result.returncode}): {detail}")
    return result


def _parse_positive_int(value: str, field: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise InventoryError(f"invalid {field}") from exc
    if parsed < 0:
        raise InventoryError(f"invalid {field}")
    return parsed


def _parse_toc_line(line: str) -> dict[str, Any] | None:
    """Parse one data line from ``pg_restore --list``.

    The descriptor is retained as a single normalized string because the
    grammar for functions, comments, and extension objects differs.  Table
    entries additionally expose schema and name, which is all the inventory
    needs for the table list.
    """

    if not line or line.lstrip().startswith(";") or ";" not in line:
        return None
    item_id, rest = line.split(";", 1)
    try:
        dump_id = _parse_positive_int(item_id.strip(), "TOC id")
    except InventoryError:
        return None
    parts = rest.strip().split(None, 2)
    if len(parts) < 3:
        return None
    try:
        catalog_id = _parse_positive_int(parts[0], "TOC catalog id")
        object_id = _parse_positive_int(parts[1], "TOC object id")
    except InventoryError:
        return None
    payload = parts[2].strip()
    kind = ""
    descriptor = ""
    for multi_word_kind in ("TABLE DATA", "BLOB DATA", "SEQUENCE SET"):
        if payload == multi_word_kind:
            kind = multi_word_kind
            break
        if payload.startswith(multi_word_kind + " "):
            kind = multi_word_kind
            descriptor = payload[len(multi_word_kind):].strip()
            break
    if not kind:
        kind, separator, descriptor = payload.partition(" ")
        if not separator:
            descriptor = ""
    entry: dict[str, Any] = {
        "dump_id": dump_id,
        "catalog_id": catalog_id,
        "object_id": object_id,
        "kind": kind,
        "descriptor": descriptor,
    }
    if kind == "TABLE":
        table_parts = descriptor.split()
        if len(table_parts) >= 3:
            entry["schema"] = table_parts[0]
            entry["name"] = " ".join(table_parts[1:-1])
            entry["owner"] = table_parts[-1]
        elif len(table_parts) == 2:
            entry["schema"] = table_parts[0]
            entry["name"] = table_parts[1]
            entry["owner"] = None
    return entry


def parse_toc(output: str) -> list[dict[str, Any]]:
    entries = [_parse_toc_line(line) for line in output.splitlines()]
    parsed = [entry for entry in entries if entry is not None]
    return sorted(parsed, key=lambda entry: (entry["dump_id"], entry["kind"], entry["descriptor"]))


def _parse_sql_identifier(text: str, start: int) -> tuple[str, int]:
    if start >= len(text):
        raise ValueError("missing identifier")
    if text[start] == '"':
        end = start + 1
        value: list[str] = []
        while end < len(text):
            if text[end] == '"':
                if end + 1 < len(text) and text[end + 1] == '"':
                    value.append('"')
                    end += 2
                    continue
                return "".join(value), end + 1
            value.append(text[end])
            end += 1
        raise ValueError("unterminated quoted identifier")
    match = re.match(r"[A-Za-z_][A-Za-z0-9_$]*", text[start:])
    if not match:
        raise ValueError("invalid identifier")
    return match.group(0), start + len(match.group(0))


def _parse_qualified_table(text: str) -> tuple[str, str] | None:
    cursor = 0
    try:
        schema, cursor = _parse_sql_identifier(text, cursor)
        if cursor >= len(text) or text[cursor] != ".":
            return None
        table, cursor = _parse_sql_identifier(text, cursor + 1)
    except ValueError:
        return None
    return schema, table


def parse_schema_tables(output: str) -> list[tuple[str, str]]:
    tables: set[tuple[str, str]] = set()
    pattern = re.compile(r"^CREATE TABLE(?: IF NOT EXISTS)?\s+(.+?)\s*\($", re.IGNORECASE)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        match = pattern.match(line)
        if not match:
            continue
        table = _parse_qualified_table(match.group(1))
        if table is not None:
            tables.add(table)
    return sorted(tables)


def _table_names_from_toc(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    names = {
        (entry["schema"], entry["name"])
        for entry in entries
        if entry.get("kind") == "TABLE" and "schema" in entry and "name" in entry
    }
    return sorted(names)


def _data_kinds(entries: list[dict[str, Any]]) -> list[str]:
    kinds = {
        entry["kind"]
        for entry in entries
        if entry["kind"] in {"TABLE DATA", "BLOB", "BLOB DATA", "SEQUENCE SET"}
    }
    return sorted(kinds)


def _analysis_source(data: Any, label: str) -> Mapping[str, Any] | None:
    if not isinstance(data, dict):
        raise InventoryError("analysis report must be a JSON object")
    aliases = {
        "old": "legacy",
        "legacy-sub2api": "legacy",
        "sub2api": "legacy",
        "sub2api-lite": "lite",
    }
    candidates = [label, aliases.get(label, label)]
    for candidate in candidates:
        value = data.get(candidate)
        if isinstance(value, dict):
            return value
    return None


def load_row_counts(path: Path | None, labels: Iterable[str]) -> dict[str, dict[tuple[str, str], int]]:
    if path is None:
        return {label: {} for label in labels}
    _regular_file(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InventoryError(f"invalid analysis report: {path}") from exc
    result: dict[str, dict[tuple[str, str], int]] = {}
    for label in labels:
        source = _analysis_source(data, label)
        rows: dict[tuple[str, str], int] = {}
        if source is not None:
            raw_tables = source.get("tables", [])
            if not isinstance(raw_tables, list):
                raise InventoryError(f"analysis report tables must be a list: {label}")
            for item in raw_tables:
                if not isinstance(item, dict) or not isinstance(item.get("table"), str):
                    raise InventoryError(f"invalid analysis table row: {label}")
                name = item["table"]
                if "." in name:
                    schema, table = name.split(".", 1)
                else:
                    schema, table = "public", name
                raw_rows = item.get("rows", item.get("row_count"))
                if isinstance(raw_rows, bool) or not isinstance(raw_rows, int) or raw_rows < 0:
                    raise InventoryError(f"invalid row count for {label}.{name}")
                key = (schema, table)
                if key in rows and rows[key] != raw_rows:
                    raise InventoryError(f"conflicting row counts for {label}.{name}")
                rows[key] = raw_rows
        result[label] = rows
    return result


def inventory_dump(
    spec: DumpSpec,
    row_counts: Mapping[tuple[str, str], int] | None = None,
    *,
    pg_restore: str | None = None,
    timeout: int = 300,
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    _regular_file(spec.path)
    size, digest = _sha256(spec.path)
    executable = pg_restore or _check_pg_restore()
    list_result = _run([executable, "--list", str(spec.path)], timeout=timeout, runner=runner)
    schema_result = _run(
        [executable, "--schema-only", "--no-owner", "--file=-", str(spec.path)],
        timeout=timeout,
        runner=runner,
    )
    toc_entries = parse_toc(list_result.stdout)
    toc_table_names = _table_names_from_toc(toc_entries)
    schema_table_names = parse_schema_tables(schema_result.stdout)
    if schema_table_names and schema_table_names != toc_table_names:
        raise InventoryError(f"schema/table mismatch for dump: {spec.label}")
    table_names = schema_table_names or toc_table_names
    row_counts = row_counts or {}
    tables = [
        {
            "schema": schema,
            "name": name,
            "row_count": row_counts.get((schema, name)),
        }
        for schema, name in table_names
    ]
    data_kinds = _data_kinds(toc_entries)
    return {
        "label": spec.label,
        "sha256": digest,
        "bytes": size,
        "table_count": len(table_names),
        "table_names": [
            {"schema": schema, "name": name}
            for schema, name in table_names
        ],
        "tables": tables,
        "toc_entry_count": len(toc_entries),
        "toc_entries": toc_entries,
        "data_area_exists": bool(data_kinds),
        "data_entry_count": sum(1 for entry in toc_entries if entry["kind"] in {"TABLE DATA", "BLOB", "BLOB DATA", "SEQUENCE SET"}),
        "data_entry_kinds": data_kinds,
        "schema_only_table_count": len(schema_table_names),
    }


def build_report(
    specs: Iterable[DumpSpec],
    *,
    analysis_report: Path | None = None,
    pg_restore: str | None = None,
    timeout: int = 300,
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    ordered_specs = sorted(specs, key=lambda item: item.label)
    counts = load_row_counts(analysis_report, [item.label for item in ordered_specs])
    inventories = [
        inventory_dump(
            spec,
            counts[spec.label],
            pg_restore=pg_restore,
            timeout=timeout,
            runner=runner,
        )
        for spec in ordered_specs
    ]
    return {
        "format": FORMAT,
        "dump_count": len(inventories),
        "dumps": inventories,
    }


def render_report(report: Mapping[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InventoryError("invalid arguments")


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dump", action="append", required=True, metavar="LABEL=PATH")
    parser.add_argument("--analysis-report", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        raise InventoryError("timeout must be positive")
    specs = parse_dump_specs(args.dump)
    if args.output is not None:
        output = args.output.expanduser().resolve()
        if any(output == spec.path for spec in specs):
            raise InventoryError("output must not overwrite a dump")
    report = build_report(specs, analysis_report=args.analysis_report, timeout=args.timeout)
    rendered = render_report(report)
    if args.output is None:
        sys.stdout.write(rendered)
    else:
        args.output.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except InventoryError as exc:
        print(f"dump_inventory: {exc}", file=sys.stderr)
        raise SystemExit(2)
