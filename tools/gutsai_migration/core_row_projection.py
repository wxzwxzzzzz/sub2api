#!/usr/bin/env python3
"""Fail-closed row projection for the six Sub2API core tables.

This module is intentionally an offline data-shaping tool.  It consumes the
JSON report produced by :mod:`schema_mapping_audit` and plain source rows; it
does not connect to PostgreSQL, read New API data, or write a database.

The projection contract is deliberately small:

* only columns present in the target schema are copied;
* every source-only column is reported, including columns not populated by a
  particular row;
* a source/target default difference needs an explicit policy;
* an ``api_keys.key`` value longer than the target ``varchar(64)`` is a hard
  error.  It is never truncated or returned as an import candidate.

``project_row`` returns a reviewable result instead of silently repairing a
row.  A result with ``status == "blocked"`` has ``projected_row is None``.
``project_rows`` is fail-closed for a batch: if one row is blocked, no rows are
returned as importable.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
import sys
from typing import Any


FORMAT = "gutsai-core-row-projection-v1"
AUDIT_FORMAT = "gutsai-schema-mapping-audit-v1"
CORE_TABLES = ("users", "accounts", "groups", "proxies", "api_keys", "channels")
ALLOWED_SOURCES = ("legacy", "lite")
POLICY_MODES = frozenset({"manual_review", "preserve_source", "target_default"})

# These are the known default drifts in the current audit.  The implementation
# handles any default drift, while this list makes the review surface explicit
# for callers and documentation/tests.
KNOWN_DEFAULT_DIFFERENCES = frozenset(
    {
        "channels.billing_model_source",
        "api_keys.ip_blacklist",
        "api_keys.ip_whitelist",
        "groups.platform",
        "users.totp_enabled_at",
        "users.totp_secret_encrypted",
    }
)


class ProjectionError(ValueError):
    """Stable error code used for invalid inputs and forbidden provenance."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fail(code: str) -> None:
    raise ProjectionError(code)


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
    except ProjectionError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        _fail("invalid_json")


def _load_json(value: Any) -> Any:
    if isinstance(value, (str, Path)):
        path = Path(value).expanduser()
        try:
            raw = path.read_bytes()
        except OSError:
            _fail("input_unreadable")
        return _strict_json(raw)
    return value


# Only provenance-bearing fields are guarded here.  The schema audit itself
# legitimately contains table names such as ``new_api_site_authorizations``
# and migration filenames containing ``new_api``; those are not New API rows.
_PROVENANCE_KEYS = frozenset(
    {
        "source",
        "source_system",
        "system",
        "database",
        "repository",
        "origin",
        "dataset",
        "prefix",
    }
)


def _has_newapi(value: Any, *, marker_key: bool = False) -> bool:
    """Reject explicit New API provenance, not ordinary user text.

    A user note may contain the word ``newapi``.  Only values attached to a
    provenance/table marker are treated as a source marker, matching the
    guardrail in ``core_entity_merge.py``.
    """

    if isinstance(value, str):
        normalized = value.casefold().replace(" ", "").replace("_", "").replace("-", "")
        return marker_key and "newapi" in normalized
    if isinstance(value, Mapping):
        return any(
            _has_newapi(item, marker_key=str(key).casefold() in _PROVENANCE_KEYS)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_newapi(item, marker_key=marker_key) for item in value)
    return False


def load_audit_report(value: Mapping[str, Any] | str | Path) -> dict[str, Any]:
    """Validate and return a schema-mapping audit report.

    The report is the only schema authority accepted by this tool.  This
    prevents a caller from accidentally projecting against a guessed target
    schema or mixing in a New API dataset.
    """

    report = _load_json(value)
    if not isinstance(report, Mapping) or report.get("format") != AUDIT_FORMAT:
        _fail("invalid_audit_report_format")
    if _has_newapi(report):
        _fail("newapi_data_forbidden")
    tables = report.get("tables")
    if not isinstance(tables, Mapping):
        _fail("invalid_audit_report_tables")
    missing = set(CORE_TABLES) - set(tables)
    if missing:
        _fail("audit_core_table_missing")
    return dict(report)


def _validate_source_table(source: str, table: str) -> None:
    if source not in ALLOWED_SOURCES:
        _fail("unsupported_source")
    if table not in CORE_TABLES:
        _fail("unsupported_core_table")


def _table_schema(report: Mapping[str, Any], source: str, table: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    _validate_source_table(source, table)
    try:
        comparison = report["tables"][table][source]
    except (KeyError, TypeError):
        _fail("audit_source_table_missing")
    if not isinstance(comparison, Mapping):
        _fail("invalid_audit_table")
    source_columns = comparison.get("source_columns")
    target_columns = comparison.get("target_columns")
    if not isinstance(source_columns, list) or not isinstance(target_columns, list):
        _fail("invalid_audit_columns")

    def index(items: list[Any]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, Mapping) or not isinstance(item.get("name"), str):
                _fail("invalid_audit_column")
            name = item["name"]
            if name in result:
                _fail("duplicate_audit_column")
            result[name] = dict(item)
        return result

    return index(source_columns), index(target_columns)


def _default_differences(report: Mapping[str, Any], source: str, table: str) -> dict[str, dict[str, Any]]:
    comparison = report["tables"][table][source]
    differences = comparison.get("differences", [])
    if not isinstance(differences, list):
        _fail("invalid_audit_differences")
    result: dict[str, dict[str, Any]] = {}
    for item in differences:
        if not isinstance(item, Mapping) or not isinstance(item.get("column"), str):
            _fail("invalid_audit_difference")
        details = item.get("differences")
        if not isinstance(details, Mapping):
            _fail("invalid_audit_difference")
        default = details.get("default")
        if isinstance(default, Mapping) and "source" in default and "target" in default:
            result[item["column"]] = {
                "source": default["source"],
                "target": default["target"],
            }
    return result


def _policy_value(policies: Mapping[str, Any] | None, table: str, column: str) -> str:
    if policies is None:
        return "manual_review"
    value: Any = None
    dotted = f"{table}.{column}"
    if dotted in policies:
        value = policies[dotted]
    elif (table, column) in policies:  # type: ignore[operator]
        value = policies[(table, column)]  # type: ignore[index]
    else:
        nested = policies.get(table)
        if isinstance(nested, Mapping):
            value = nested.get(column)
    if isinstance(value, Mapping):
        value = value.get("mode")
    if value is None:
        return "manual_review"
    if not isinstance(value, str):
        _fail("invalid_default_policy")
    aliases = {
        "source": "preserve_source",
        "preserve": "preserve_source",
        "target": "target_default",
        "default": "target_default",
        "review": "manual_review",
        "manual": "manual_review",
    }
    value = aliases.get(value, value)
    if value not in POLICY_MODES:
        _fail("invalid_default_policy")
    return value


_VARCHAR_RE = re.compile(r"^varchar\((?P<length>[0-9]+)\)$", re.IGNORECASE)


def _varchar_limit(column: Mapping[str, Any]) -> int | None:
    type_name = column.get("type")
    if not isinstance(type_name, str):
        return None
    match = _VARCHAR_RE.fullmatch(type_name.strip())
    return int(match.group("length")) if match else None


def _audit(code: str, source: str, table: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "source": source, "table": table, **details}


def project_row(
    row: Mapping[str, Any],
    *,
    source: str,
    table: str,
    audit_report: Mapping[str, Any] | str | Path,
    default_policies: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project one legacy/Lite row against the audited target schema.

    The returned object is JSON-safe and contains no raw source values in its
    audit list.  Credentials are only present in ``projected_row`` when the
    row is accepted; a blocked overlong key is never returned.
    """

    if not isinstance(row, Mapping):
        _fail("invalid_row")
    _validate_source_table(source, table)
    report = load_audit_report(audit_report)
    source_columns, target_columns = _table_schema(report, source, table)
    default_diffs = _default_differences(report, source, table)

    # Do not let arbitrary row metadata smuggle a prohibited provenance source.
    if _has_newapi(row):
        _fail("newapi_data_forbidden")

    projected: dict[str, Any] = {}
    audits: list[dict[str, Any]] = []
    blocking: list[dict[str, Any]] = []
    source_only = sorted(set(source_columns) - set(target_columns))
    row_fields = set(row)

    for column in source_only:
        audits.append(
            _audit(
                "source_column_dropped",
                source,
                table,
                column=column,
                value_present=column in row,
                reason="source_column_not_in_target",
            )
        )

    for column in sorted(row_fields - set(source_columns)):
        if column not in target_columns:
            audits.append(
                _audit(
                    "row_field_dropped",
                    source,
                    table,
                    column=column,
                    reason="row_field_not_in_source_or_target_schema",
                )
            )

    for column in sorted(target_columns):
        target_definition = target_columns[column]
        source_has_value = column in row
        has_default_difference = column in default_diffs
        if has_default_difference:
            policy = _policy_value(default_policies, table, column)
            diff = default_diffs[column]
            if policy == "manual_review":
                blocking.append(
                    _audit(
                        "default_difference_requires_policy",
                        source,
                        table,
                        column=column,
                        policy=policy,
                        source_default=diff["source"],
                        target_default=diff["target"],
                    )
                )
                continue
            if policy == "target_default":
                audits.append(
                    _audit(
                        "default_difference_policy_applied",
                        source,
                        table,
                        column=column,
                        policy=policy,
                        source_default=diff["source"],
                        target_default=diff["target"],
                        value_present=source_has_value,
                    )
                )
                # Omitting the value is intentional: the target DB default
                # must be applied.  This is never an implicit choice.
                continue
            if not source_has_value:
                blocking.append(
                    _audit(
                        "source_default_unmaterialized",
                        source,
                        table,
                        column=column,
                        policy=policy,
                        source_default=diff["source"],
                        target_default=diff["target"],
                    )
                )
                continue
            audits.append(
                _audit(
                    "default_difference_policy_applied",
                    source,
                    table,
                    column=column,
                    policy=policy,
                    source_default=diff["source"],
                    target_default=diff["target"],
                    value_present=True,
                )
            )

        if not source_has_value:
            if bool(target_definition.get("nullable", True)):
                continue
            if target_definition.get("default") is not None:
                audits.append(
                    _audit(
                        "target_default_will_apply",
                        source,
                        table,
                        column=column,
                        target_default=target_definition.get("default"),
                    )
                )
                continue
            blocking.append(
                _audit(
                    "required_target_column_missing",
                    source,
                    table,
                    column=column,
                    reason="non_nullable_without_target_default",
                )
            )
            continue

        value = row[column]
        if value is None and not bool(target_definition.get("nullable", True)) and target_definition.get("default") is None:
            blocking.append(
                _audit(
                    "required_target_column_null",
                    source,
                    table,
                    column=column,
                    reason="non_nullable_without_target_default",
                )
            )
            continue

        # The key length check is deliberately independent of default policy.
        # An invalid credential can never be made safe by selecting a default.
        if table == "api_keys" and column == "key" and value is not None:
            limit = _varchar_limit(target_definition)
            if limit is not None:
                if not isinstance(value, str):
                    blocking.append(
                        _audit(
                            "api_key_invalid_type",
                            source,
                            table,
                            column=column,
                            expected="string",
                        )
                    )
                    continue
                if len(value) > limit:
                    blocking.append(
                        _audit(
                            "api_key_exceeds_target_length",
                            source,
                            table,
                            column=column,
                            actual_length=len(value),
                            max_length=limit,
                            action="fail_closed_no_truncation",
                        )
                    )
                    continue
        projected[column] = value

    if blocking:
        return {
            "format": FORMAT,
            "status": "blocked",
            "source": source,
            "table": table,
            "projected_row": None,
            "audit": sorted(audits + blocking, key=lambda item: json.dumps(item, sort_keys=True)),
            "blocking": sorted(blocking, key=lambda item: json.dumps(item, sort_keys=True)),
        }
    return {
        "format": FORMAT,
        "status": "ready",
        "source": source,
        "table": table,
        "projected_row": projected,
        "audit": sorted(audits, key=lambda item: json.dumps(item, sort_keys=True)),
        "blocking": [],
    }


def project_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    source: str,
    table: str,
    audit_report: Mapping[str, Any] | str | Path,
    default_policies: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project a batch and return no importable rows if any row is blocked."""

    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
        _fail("invalid_rows")
    results = [
        project_row(
            row,
            source=source,
            table=table,
            audit_report=audit_report,
            default_policies=default_policies,
        )
        for row in rows
    ]
    blocked = [item for item in results if item["status"] == "blocked"]
    return {
        "format": FORMAT,
        "status": "blocked" if blocked else "ready",
        "source": source,
        "table": table,
        "rows": [] if blocked else [item["projected_row"] for item in results],
        "row_results": results,
        "blocking_row_count": len(blocked),
    }


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-report", required=True, type=Path)
    parser.add_argument("--source", required=True, choices=ALLOWED_SOURCES)
    parser.add_argument("--table", required=True, choices=CORE_TABLES)
    parser.add_argument("--rows", required=True, type=Path, help="JSON array of source rows")
    parser.add_argument("--default-policies", type=Path, help="JSON object of explicit default policies")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    try:
        rows = _load_json(args.rows)
        policies = _load_json(args.default_policies) if args.default_policies else None
        result = project_rows(
            rows,
            source=args.source,
            table=args.table,
            audit_report=args.audit_report,
            default_policies=policies,
        )
    except ProjectionError as error:
        print(json.dumps({"status": "error", "error": error.code}, ensure_ascii=False))
        return 2
    output = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.report:
        args.report.write_text(output, encoding="utf-8")
    print(output, end="")
    return 0 if result["status"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(_main())
