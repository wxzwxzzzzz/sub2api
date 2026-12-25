#!/usr/bin/env python3
"""Project two strictly anonymized JSONL inputs into the offline dual-history-v1 format."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

# Make the adjacent contract importable in Python isolated mode.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gutsai_migration"))
try:
    import dual_history as v1
finally:
    sys.path.pop(0)


FORMAT = "history-source-v1"
DIMENSIONS = {
    "users": "subject", "api_keys": "key_ref", "accounts": "account",
    "groups": "group", "channels": "channel",
}
FACTS = {"usage_logs": "usage", "payment_orders": "payment"}
HEADER = {"format", "classification", "source", "version", "start", "end"}
COUNTS = (
    "cache_creation_5m_tokens", "cache_creation_1h_tokens",
    "cache_creation_30m_tokens", "cache_creation_12h_tokens",
    "image_input_tokens", "image_output_tokens", "image_count", "video_count",
    "video_duration_seconds", "duration_ms", "first_token_ms",
)
COMPONENTS = (
    "input_cost", "output_cost", "cache_creation_cost", "cache_read_cost",
    "image_input_cost", "image_output_cost", "account_stats_cost",
)
RATES = ("rate_multiplier", "account_rate_multiplier")
FLAGS = ("cache_ttl_overridden", "stream", "openai_ws_mode", "long_context_billing_applied",
         "native_compaction_v2")
NULLABLE = {"account_stats_cost", "account_rate_multiplier", "image_count", "video_duration_seconds",
            "duration_ms", "first_token_ms", "queue_wait_ms", "billing_mode", "cache_creation_reported"}
USAGE = {
    "api_key_id", "account_id", "group_id", "channel_id", "model_ref",
    *v1.TOKENS, "total_cost", "actual_cost", *COUNTS, *COMPONENTS, *RATES,
    *FLAGS, "request_type", "billing_type", "billing_mode",
}
PAYMENT = {"status", "payment_currency", "amount", "pay_amount", "bonus_amount", "refund_amount"}
WHEN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                  r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])")


def require_fields(row, allowed):
    """Only names from our own schema can appear in diagnostics."""
    v1.check(type(row) is dict, "invalid_object")
    v1.check(not row.keys() - allowed, "unexpected_field")
    missing = sorted(allowed - row.keys())
    if missing:
        raise v1.Rejected("missing_fields:" + ",".join(missing))
    for field in sorted(allowed - NULLABLE):
        if row[field] is None:
            raise v1.Rejected("null_field:" + field)


def scaled(value, precision, scale):
    """Parse unsigned PostgreSQL fixed-point text without binary floats or rounding."""
    pattern = rf"(0|[1-9][0-9]{{0,{precision - scale - 1}}})(?:\.([0-9]{{1,{scale}}}))?"
    match = re.fullmatch(pattern, value) if type(value) is str else None
    v1.check(match, "invalid_decimal")
    return int(match[1] + (match[2] or "").ljust(scale, "0"))


def utc(value):
    v1.check(type(value) is str and WHEN.fullmatch(value) and not value.endswith("-00:00"),
             "invalid_created_at")
    try:
        # Python 3.10 accepts only 3 or 6 digits for fractional seconds.
        value = value.replace("Z", "+00:00")
        seconds, _, fraction = value[:-6].partition(".")
        parsed = datetime.fromisoformat(seconds + "." + fraction.ljust(6, "0") + value[-6:])
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise v1.Rejected("invalid_created_at") from None


def usage(row, fact):
    fact.update(key_ref_id=row["api_key_id"])
    for field in ("account_id", "group_id", "channel_id", "model_ref", *v1.TOKENS):
        fact[field] = row[field]
    for field in ("total_cost", "actual_cost"):
        fact[field + "_e10"] = scaled(row[field], 20, 10)

    # These columns cannot be added to a v1 usage record. Keep them keyed separately.
    details = {"source": fact["source"], "old_id": fact["old_id"], "event_key": fact["event_key"]}
    for field in (*v1.TOKENS, *COUNTS):
        if row[field] is not None:
            v1.number(row[field], maximum=2**31 - 1)
    for field in COUNTS:
        details[field] = row[field]
    for fields, precision, places in ((COMPONENTS, 20, 10), (RATES, 10, 4)):
        for field in fields:
            value = row[field]
            details[f"{field}_e{places}"] = None if value is None else scaled(value, precision, places)
    for field in FLAGS:
        v1.check(type(row[field]) is bool, "invalid_flag:" + field)
        details[field] = row[field]
    v1.number(row["request_type"], maximum=5)
    v1.number(row["billing_type"], maximum=1)
    v1.check(row["billing_mode"] in (None, "", "token", "per_request", "image", "video"),
             "invalid_billing_mode")
    for field in ("request_type", "billing_type", "billing_mode"):
        details[field] = row[field]
    if fact["source"] == "lite":
        reported = row["cache_creation_reported"]
        v1.check(reported is None or type(reported) is bool, "invalid_cache_flag")
        v1.check(reported is not False or row["cache_creation_tokens"] == 0, "cache_flag_conflict")
        details["cache_creation_reported"] = reported
    else:
        v1.check(type(row["sla_excluded"]) is bool, "invalid_flag:sla_excluded")
        if row["queue_wait_ms"] is not None:
            v1.number(row["queue_wait_ms"], maximum=2**31 - 1)
        details.update(sla_excluded=row["sla_excluded"], queue_wait_ms=row["queue_wait_ms"])
    return details


def project(row, source, window):
    v1.check(type(row) is dict, "invalid_object")
    table = row.get("table")
    v1.check(type(table) is str and table in (*DIMENSIONS, *FACTS), "unsupported_table")
    fields = {"source", "table", "id"}
    if table in DIMENSIONS:
        fields.add("ref")
    else:
        fields.update(("user_id", "created_at", "event_key"))
        fields.update(USAGE if table == "usage_logs" else PAYMENT)
    if table == "api_keys":
        fields.add("user_id")
    if table == "usage_logs":
        fields.update(("cache_creation_reported",) if source == "lite" else ("queue_wait_ms", "sla_excluded"))
    require_fields(row, fields)
    v1.check(row["source"] == source, "wrong_source")
    result = {"source": source, "kind": DIMENSIONS.get(table) or FACTS[table], "old_id": row["id"]}
    if "user_id" in fields:
        result["subject_id"] = row["user_id"]
    details = None
    if table in DIMENSIONS:
        result["ref"] = row["ref"]
    else:
        result.update(at=utc(row["created_at"]), event_key=row["event_key"])
        if table == "usage_logs":
            details = usage(row, result)
        else:
            result.update(status=row["status"], currency=row["payment_currency"])
            for field in ("amount", "pay_amount", "bonus_amount", "refund_amount"):
                result[field + "_e2"] = scaled(row[field], 20, 2)
    v1.validate_row(result, source, window)
    return result, details


def encode(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def check_header(header, source, manifest):
    require_fields(header, HEADER)
    spec = manifest["sources"][source]
    v1.check(header["format"] == FORMAT, "wrong_format")
    v1.check(header["classification"] == manifest["classification"], "wrong_classification")
    v1.check(header["source"] == source, "wrong_source")
    v1.check(header["version"] == spec["version"], "wrong_source_version")
    v1.check(v1.bounds(header) == v1.bounds(spec), "source_range_mismatch")


def convert(path, source, manifest, stage):
    window = v1.bounds(manifest["sources"][source])
    count, digest = 0, sha256()
    with (v1.local_input(path) as stream,
          (stage / f"{source}.jsonl").open("xb") as main,
          (stage / f"{source}.details.jsonl").open("xb") as side):
        line_no = 0
        while raw := stream.readline(v1.MAX_LINE + 1):
            line_no += 1
            try:
                v1.check(len(raw) <= v1.MAX_LINE, "line_too_large")
                row = v1.parse(raw)
                if line_no == 1:
                    check_header(row, source, manifest)
                    continue
                record, details = project(row, source, window)
                main.write(encode(record))
                if details is not None:
                    encoded = encode(details)
                    side.write(encoded)
                    digest.update(encoded)
                    count += 1
            except v1.Rejected as error:
                raise v1.Rejected(f"{source}:{line_no}:{error}") from None
    v1.check(count > 0, "missing_source_usage")
    return {"usage_rows": count, "details_sha256": digest.hexdigest()}


def publish(stage, output):
    # Only create new private files. Never replace, truncate or adopt an existing directory.
    output.mkdir(mode=0o700)
    created = []
    try:
        for path in sorted(stage.iterdir()):
            path.chmod(0o600)
            target = output / path.name
            os.link(path, target)
            created.append(target)
    except OSError:
        for target in created:
            target.unlink()
        output.rmdir()
        raise


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise v1.Rejected("invalid_arguments")


def execute(argv):
    parser = Arguments(prog="map_sources.py", description=__doc__, allow_abbrev=False)
    for name in ("legacy", "lite", "manifest"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("start", "end", "lite-revision"):
        parser.add_argument("--" + name, required=True)
    for source in v1.SOURCES:
        parser.add_argument("--" + source + "-details-sha256")
    parser.add_argument("--out", type=Path, help="New directory. Omit for validation only.")
    args = parser.parse_args(argv)
    for path, extension in ((args.legacy, ".jsonl"), (args.lite, ".jsonl"), (args.manifest, ".json")):
        v1.check(path.suffix == extension and path.anchor != "//" and path.resolve() == path.absolute(),
                 "invalid_local_input")
    if args.out:
        v1.check(args.out.anchor != "//" and args.out.resolve() == args.out.absolute()
                 and not args.out.exists(), "invalid_destination")
    manifest, pin = v1.load_manifest(args.manifest)
    v1.check(v1.bounds(manifest) == (v1.stamp(args.start), v1.stamp(args.end)), "expected_range_mismatch")
    v1.check(args.lite_revision == manifest["sources"]["lite"]["version"], "wrong_source_version")
    expected = {source: getattr(args, source + "_details_sha256") for source in v1.SOURCES}
    pinned = any(value is not None for value in expected.values())
    if pinned:
        for value in expected.values():
            v1.identity(value)

    with tempfile.TemporaryDirectory(dir=args.out.parent if args.out else None) as name:
        stage = Path(name)
        details = {src: convert(getattr(args, src), src, manifest, stage) for src in v1.SOURCES}
        if pinned:
            for source, digest in expected.items():
                v1.check(details[source]["details_sha256"] == digest, "details_hash_mismatch")
        paths = {src: stage / f"{src}.jsonl" for src in v1.SOURCES}
        # v1 verifies the byte hashes, identities, ownership, explicit links and daily totals.
        # The verifier uses only a fresh memory database. Both source files remain unmerged.
        with closing(sqlite3.connect(":memory:")) as db:
            checked = v1.install(db, manifest, pin, paths)
        if args.out:
            publish(stage, args.out)
    return {"result": "exported" if args.out else "checked", "details_pinned": pinned,
            "source_events": checked["source_events"], "linked_events": checked["linked_events"],
            "manifest_sha256": pin, "sources": details}


def main():
    report = {"format": v1.FORMAT, "history_only": True, "migration_ready": False}
    try:
        report.update(execute(sys.argv[1:]))
        code = 0
    except v1.Rejected as error:
        report.update(result="blocked", reason=str(error))
        code = 1
    except (OSError, ValueError, RuntimeError, OverflowError, sqlite3.Error):
        report.update(result="blocked", reason="invalid_or_unreadable_input")
        code = 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
