#!/usr/bin/env python3
"""Build and inspect a local, immutable, de-identified dual-source history archive."""

import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile


FORMAT = "dual-history-v1"
SOURCES = ("legacy", "lite")
DIMENSIONS = ("subject", "key_ref", "account", "group", "channel")
FACTS = ("usage", "payment")
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
COSTS = ("total_cost_e10", "actual_cost_e10")
AMOUNTS = ("amount_e2", "pay_amount_e2", "bonus_amount_e2", "refund_amount_e2")
CURRENCIES = ("CNY", "USD")
ORDER_STATES = {
    "PENDING", "PAID", "RECHARGING", "COMPLETED", "EXPIRED", "CANCELLED", "FAILED",
    "REFUND_REQUESTED", "REFUNDING", "REFUND_PENDING", "PARTIALLY_REFUNDED",
    "REFUNDED", "REFUND_FAILED",
}
HEX64 = re.compile(r"[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
MAX_LINE = 8192
MAX_MANIFEST = 32 * 1024 * 1024
MAX_ID = (1 << 63) - 1
APP_ID = 0x47484131  # GHA1. Never adopt an existing application database.
MANIFEST_FIELDS = {"format", "classification", "start", "end", "sources", "links", "canonical_days"}
ATTESTATION_FIELDS = {
    "source_snapshot_verified",
    "original_ids_verified",
    "time_watermarks_verified",
    "amount_usage_reconciled",
    "settlements_resolved",
    "watermarks",
}


class Rejected(Exception):
    """Fixed codes only. Do not copy input values or filesystem paths to diagnostics."""


def check(ok, code):
    if not ok:
        raise Rejected(code)


def exact(obj, fields):
    check(type(obj) is dict and obj.keys() == set(fields), "unexpected_fields")


def number(value, minimum=0, maximum=MAX_ID):
    check(type(value) is int and minimum <= value <= maximum, "invalid_integer")


def identity(value):
    check(isinstance(value, str) and HEX64.fullmatch(value) and value != "0" * 64, "invalid_identity")


def unique_object(items):
    result = {}
    for key, value in items:
        check(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def parse(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise Rejected("invalid_json") from None


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def local_input(path):
    check(stat.S_ISREG(path.lstat().st_mode), "not_regular_file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        check(stat.S_ISREG(os.fstat(handle.fileno()).st_mode), "not_regular_file")
        yield handle


def stamp(value):
    check(isinstance(value, str) and TIMESTAMP.fullmatch(value), "invalid_utc_timestamp")
    try:
        seconds, _, fraction = value[:-1].partition(".")
        parsed = datetime.fromisoformat(seconds + "." + fraction.ljust(6, "0"))
        return parsed.isoformat(timespec="microseconds") + "Z"
    except ValueError:
        raise Rejected("invalid_utc_timestamp") from None


def bounds(obj):
    start, end = stamp(obj["start"]), stamp(obj["end"])
    check(start < end, "invalid_range")
    return start, end


def day_template(day):
    return {
        "day": day,
        "usage": dict.fromkeys(("count", *TOKENS, *COSTS), 0),
        "payment": {},
    }


def validate_days(days, interval):
    first = date.fromisoformat(interval[0][:10])
    last = (datetime.fromisoformat(interval[1][:-1]) - timedelta(microseconds=1)).date()
    check(type(days) is list and len(days) == (last - first).days + 1, "day_gap")
    for index, item in enumerate(days):
        exact(item, ("day", "usage", "payment"))
        check(item["day"] == (first + timedelta(days=index)).isoformat(), "day_gap")
        exact(item["usage"], ("count", *TOKENS, *COSTS))
        check(type(item["payment"]) is dict, "invalid_currency")
        for currency, bucket in item["payment"].items():
            check(currency in CURRENCIES, "invalid_currency")
            exact(bucket, ("count", *AMOUNTS))
        for bucket in (item["usage"], *item["payment"].values()):
            for count in bucket.values():
                number(count, maximum=10**40 - 1)


def load_manifest(path):
    with local_input(path) as handle:
        raw = handle.read(MAX_MANIFEST + 1)
    check(len(raw) <= MAX_MANIFEST, "manifest_too_large")
    m = parse(raw)
    check(type(m) is dict and {"format", "classification"} <= m.keys(), "unexpected_fields")
    classification = m["classification"]
    allowed = MANIFEST_FIELDS | ({"attestation"} if classification == "redacted" else set())
    check(m.keys() == allowed, "unexpected_fields")
    check(m["format"] == FORMAT and classification in ("synthetic", "redacted"), "wrong_format")
    exact(m["sources"], SOURCES)
    start, end = bounds(m)
    windows = {}
    for source in SOURCES:
        spec = m["sources"][source]
        exact(spec, ("version", "start", "end", "sha256", "inventory", "days"))
        if source == "legacy":
            check(spec["version"] == "2.30.2", "wrong_source_version")
        else:
            revision = spec["version"]
            check(isinstance(revision, str) and REVISION.fullmatch(revision) and revision != "0" * 40,
                  "wrong_source_version")
        identity(spec["sha256"])
        exact(spec["inventory"], DIMENSIONS)
        for count in spec["inventory"].values():
            number(count)
        windows[source] = bounds(spec)
        validate_days(spec["days"], windows[source])
    old, new = windows["legacy"], windows["lite"]
    check(old[0] == start and new[1] == end and start <= new[0] <= old[1] <= end, "coverage_gap")
    if classification == "redacted":
        attestation = m.get("attestation")
        check(type(attestation) is dict and attestation.keys() == ATTESTATION_FIELDS,
              "missing_source_attestation")
        for key in ATTESTATION_FIELDS - {"watermarks"}:
            check(type(attestation[key]) is bool, "invalid_source_attestation")
        check(type(attestation["watermarks"]) is dict and set(attestation["watermarks"]) == set(SOURCES),
              "invalid_source_watermarks")
        for source in SOURCES:
            check(stamp(attestation["watermarks"][source]) == windows[source][1],
                  "watermark_mismatch")
        if not attestation["source_snapshot_verified"]:
            raise Rejected("source_not_connected")
        if not attestation["original_ids_verified"]:
            raise Rejected("original_ids_unverified")
        if not attestation["time_watermarks_verified"]:
            raise Rejected("time_watermarks_unverified")
        if not attestation["amount_usage_reconciled"]:
            raise Rejected("amount_usage_unverified")
        if not attestation["settlements_resolved"]:
            raise Rejected("unresolved_settlements")
    validate_days(m["canonical_days"], (start, end))
    check(type(m["links"]) is list, "invalid_links")
    ids = set()
    keys = set()
    for item in m["links"]:
        exact(item, ("kind", "legacy_id", "lite_id", "event_key"))
        check(item["kind"] in FACTS, "invalid_link_kind")
        identity(item["event_key"])
        key = item["kind"], item["event_key"]
        check(key not in keys, "duplicate_link")
        keys.add(key)
        for source in SOURCES:
            old_id = item[source + "_id"]
            number(old_id, 1)
            triple = (source, item["kind"], old_id)
            check(triple not in ids, "duplicate_link")
            ids.add(triple)
    return m, digest(raw)


def validate_row(row, source, window):
    check(type(row) is dict and row.get("source") == source, "wrong_source")
    kind = row.get("kind")
    check(kind in (*DIMENSIONS, *FACTS), "unsupported_kind")
    required = {"source", "kind", "old_id"}
    if kind in DIMENSIONS:
        required.add("ref")
        if kind == "key_ref":
            required.add("subject_id")
    else:
        required.update(("at", "event_key", "subject_id"))
        if kind == "usage":
            required.update(("key_ref_id", "group_id", "account_id", "channel_id", "model_ref", *TOKENS, *COSTS))
        else:
            required.update(("status", "currency", *AMOUNTS))
    exact(row, required)
    for key in required:
        if key.endswith("_id"):
            number(row[key], 1)
    marker = row["ref"] if kind in DIMENSIONS else row["event_key"]
    identity(marker)
    at = ""
    if kind in FACTS:
        at = stamp(row["at"])
        check(window[0] <= at < window[1], "event_outside_source_range")
        if kind == "usage":
            identity(row["model_ref"])
            for key in TOKENS:
                number(row[key])
            for key in COSTS:
                number(row[key], maximum=10**20 - 1)
        else:
            check(isinstance(row["status"], str) and row["status"] in ORDER_STATES, "invalid_order_status")
            check(row["currency"] in CURRENCIES, "invalid_currency")
            for key in AMOUNTS:
                number(row[key], maximum=10**20 - 1)
    return kind, row["old_id"], marker, at


def add_day(totals, row):
    day = row["at"][:10]
    if day not in totals:
        totals[day] = day_template(day)
    if row["kind"] == "usage":
        bucket = totals[day]["usage"]
        fields = (*TOKENS, *COSTS)
    else:
        bucket = totals[day]["payment"].setdefault(
            row["currency"], dict.fromkeys(("count", *AMOUNTS), 0)
        )
        fields = AMOUNTS
    bucket["count"] += 1
    for name in fields:
        bucket[name] += row[name]


def reconcile_days(actual, expected, error):
    check(all(actual.get(d["day"], day_template(d["day"])) == d for d in expected), error)


# Preserve original line bytes to recompute the independent source file hash.
# Indexed identifiers are derived from the line and rechecked during verification.
SCHEMA = (
    "CREATE TABLE seal (manifest_sha256 TEXT NOT NULL)",
    """CREATE TABLE entries (
        source TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL, old_id INTEGER NOT NULL,
        marker TEXT NOT NULL, at TEXT NOT NULL, raw BLOB NOT NULL,
        PRIMARY KEY (source, kind, old_id),
        UNIQUE (source, seq), UNIQUE (source, kind, marker)
    )""",
    "CREATE INDEX page_order ON entries(kind, at, source, old_id)",
)


def populate(db, source, path, window):
    with local_input(path) as stream:
        seq = 0
        while line := stream.readline(MAX_LINE + 1):
            check(len(line) <= MAX_LINE, "line_too_large")
            row = parse(line)
            fields = validate_row(row, source, window)
            seq += 1
            try:
                db.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?)", (source, seq, *fields, line))
            except sqlite3.IntegrityError:
                raise Rejected("duplicate_identity_or_event") from None
    check(seq, "missing_source_data")


def mapped_fact(row, refs, owners):
    source = row["source"]
    if row["kind"] == "usage":
        check(owners.get((source, row["key_ref_id"])) == row["subject_id"], "key_owner_mismatch")
    normalized = {"at": stamp(row["at"])}
    for key, value in row.items():
        if key in ("source", "old_id", "at"):
            continue
        if key.endswith("_id"):
            target = source, key[:-3], value
            check(target in refs, "unmapped_reference")
            value = refs[target]
        normalized[key] = value
    return normalized


def audit(db, manifest, pin, *, include_days=False):
    check(db.execute("SELECT * FROM seal").fetchall() == [(pin,)], "manifest_changed")
    check(db.execute("SELECT 1 FROM entries WHERE source NOT IN ('legacy','lite') LIMIT 1").fetchone()
          is None, "wrong_source")
    refs, owners = {}, {}
    source_counts = {}
    fact_event_keys = set()
    for source in SOURCES:
        spec = manifest["sources"][source]
        window = bounds(spec)
        sha = hashlib.sha256()
        inventory, totals = Counter(), {}
        rows = db.execute(
            "SELECT seq,kind,old_id,marker,at,raw FROM entries WHERE source=? ORDER BY seq", (source,)
        )
        for index, (seq, kind, old_id, marker, at, raw) in enumerate(rows, 1):
            check(isinstance(raw, bytes) and len(raw) <= MAX_LINE, "invalid_archived_line")
            sha.update(raw)
            row = parse(raw)
            check(seq == index and (kind, old_id, marker, at) == validate_row(row, source, window),
                  "archive_index_mismatch")
            if kind in DIMENSIONS:
                inventory[kind] += 1
                refs[(source, kind, old_id)] = marker
                if kind == "key_ref":
                    owners[(source, old_id)] = row["subject_id"]
            else:
                event_key = (source, marker)
                check(event_key not in fact_event_keys, "duplicate_event_key")
                fact_event_keys.add(event_key)
                add_day(totals, row)
        check(totals, "missing_source_data")
        check(sha.hexdigest() == spec["sha256"], "source_hash_mismatch")
        check(all(inventory[k] == n for k, n in spec["inventory"].items()), "inventory_mismatch")
        reconcile_days(totals, spec["days"], "source_day_mismatch")
        source_counts[source] = sum(
            item["usage"]["count"] + sum(b["count"] for b in item["payment"].values())
            for item in totals.values()
        )
    for (source, _), subject in owners.items():
        check((source, "subject", subject) in refs, "unmapped_reference")

    links = {(item["kind"], item["event_key"]): (item["legacy_id"], item["lite_id"])
             for item in manifest["links"]}
    canonical = {}
    linked = 0
    rows = db.execute("""
        SELECT e.source,e.kind,e.marker,e.old_id,e.raw,other.old_id,other.raw
        FROM entries e LEFT JOIN entries other
            ON other.source=CASE e.source WHEN 'legacy' THEN 'lite' ELSE 'legacy' END
            AND other.kind=e.kind AND other.marker=e.marker
        WHERE e.kind IN ('usage','payment')
    """)
    for source, kind, marker, old_id, raw, other_id, other_raw in rows:
        if other_id is not None and source == "lite":
            continue
        row = parse(raw)
        normalized = mapped_fact(row, refs, owners)
        if other_id is not None:
            check(links.pop((kind, marker), None) == (old_id, other_id), "unverified_overlap")
            check(normalized == mapped_fact(parse(other_raw), refs, owners), "linked_fact_conflict")
            linked += 1
        add_day(canonical, row)
    check(not links, "unmatched_link")
    reconcile_days(canonical, manifest["canonical_days"], "canonical_day_mismatch")
    report = {
        "source_events": source_counts,
        "linked_events": linked,
        "canonical_events": sum(source_counts.values()) - linked,
        "manifest_sha256": pin,
    }
    if include_days:
        report["canonical_days"] = [
            canonical.get(d["day"], day_template(d["day"])) for d in manifest["canonical_days"]
        ]
    return report


def install(db, manifest, pin, sources):
    """One transaction for the entire, independently checked pair of source files."""
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA journal_mode=MEMORY")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"PRAGMA application_id={APP_ID}")
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO seal VALUES (?)", (pin,))
        for source in SOURCES:
            populate(db, source, sources[source], bounds(manifest["sources"][source]))
        result = audit(db, manifest, pin)
    return result


@contextmanager
def read_archive(path):
    with local_input(path) as file:
        header = file.read(100)
        check(header.startswith(b"SQLite format 3\0") and int.from_bytes(header[68:72], "big") == APP_ID,
              "not_history_archive")
    uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        schema = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY rowid").fetchall()
        check(schema == [(s,) for s in SCHEMA], "unexpected_archive_schema")
        check(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "archive_corrupt")
        yield db


def build(output, manifest, pin, sources):
    # An existing path is never opened for writing. Rebuild to a private staging file
    # so even an idempotent retry validates the two supplied source files again.
    fd, name = tempfile.mkstemp(prefix=".dual-history-", dir=output.parent)
    os.close(fd)
    stage = Path(name)
    try:
        with closing(sqlite3.connect(stage)) as db:
            result = install(db, manifest, pin, sources)
        with read_archive(stage) as db:
            check(audit(db, manifest, pin) == result, "readback_mismatch")
        try:
            os.link(stage, output)
        except FileExistsError:
            with read_archive(output) as db:
                check(audit(db, manifest, pin) == result, "existing_archive_mismatch")
            return {"result": "unchanged", **result}
        return {"result": "created", **result}
    finally:
        stage.unlink(missing_ok=True)


def archive_id(source, kind, old_id):
    return f"{source}/{kind}/{old_id}"


def query(db, args):
    check(1 <= args.limit <= 100 and 0 <= args.offset <= MAX_ID, "invalid_page")
    check(args.kind in (*DIMENSIONS, *FACTS), "unsupported_kind")
    check(args.source is None or args.source in SOURCES, "wrong_source")
    clauses = ["e.kind=?"]
    params = [args.kind]
    if args.source is not None:
        clauses.append("e.source=?")
        params.append(args.source)
    elif args.kind in FACTS:
        clauses.append("(e.source='legacy' OR peer.old_id IS NULL)")
    if args.old_id is not None:
        check(args.source is not None, "source_required")
        number(args.old_id, 1)
        clauses.append("e.old_id=?")
        params.append(args.old_id)
    for bound, op in ((args.start, ">="), (args.end, "<")):
        if bound is not None:
            check(args.kind in FACTS, "time_filter_requires_event")
            clauses.append(f"e.at{op}?")
            params.append(stamp(bound))
    if args.start and args.end:
        check(stamp(args.start) < stamp(args.end), "invalid_range")
    sql = """
        SELECT e.raw,peer.old_id FROM entries e
        LEFT JOIN entries peer
          ON peer.source=CASE e.source WHEN 'legacy' THEN 'lite' ELSE 'legacy' END
          AND peer.marker=e.marker AND peer.kind=e.kind
        WHERE """ + " AND ".join(clauses) + " ORDER BY e.at,e.source,e.old_id LIMIT ? OFFSET ?"
    pages = db.execute(sql, (*params, args.limit + 1, args.offset)).fetchall()
    results = []
    for raw, peer in pages[:args.limit]:
        row = parse(raw)
        source, kind = row["source"], row["kind"]
        item = {
            "archive_id": archive_id(source, kind, row["old_id"]),
            "record": row,
            "references": {
                k[:-3]: archive_id(source, k[:-3], value)
                for k, value in row.items() if k.endswith("_id") and k != "old_id"
            },
        }
        if kind in FACTS and peer is not None:
            other = "legacy" if source == "lite" else "lite"
            item["linked_archive_id"] = archive_id(other, kind, peer)
        results.append(item)
    return {
        "view": "canonical" if args.kind in FACTS and args.source is None else "source",
        "items": results,
        "next_offset": args.offset + args.limit if len(pages) > args.limit else None,
    }


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("invalid_arguments")


def execute(argv):
    parser = Arguments(prog="dual_history.py", description=__doc__, allow_abbrev=False)
    cmds = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "verify", "query"):
        sub = cmds.add_parser(command, allow_abbrev=False)
        sub.add_argument("--archive", type=Path, required=True)
        sub.add_argument("--manifest", type=Path, required=True)
        if command == "build":
            sub.add_argument("--legacy", type=Path, required=True)
            sub.add_argument("--lite", type=Path, required=True)
            sub.add_argument("--lite-revision", required=True)
        if command == "query":
            sub.add_argument("--kind", required=True)
            sub.add_argument("--source")
            sub.add_argument("--old-id", type=int)
            sub.add_argument("--limit", type=int, default=20)
            sub.add_argument("--offset", type=int, default=0)
        if command in ("build", "query"):
            sub.add_argument("--start", required=command == "build")
            sub.add_argument("--end", required=command == "build")
    args = parser.parse_args(argv)
    manifest, pin = load_manifest(args.manifest)
    if args.command == "build":
        check((stamp(args.start), stamp(args.end)) == bounds(manifest), "expected_range_mismatch")
        check(args.lite_revision == manifest["sources"]["lite"]["version"], "wrong_source_version")
        return build(args.archive, manifest, pin, {"legacy": args.legacy, "lite": args.lite})
    with read_archive(args.archive) as db:
        result = audit(db, manifest, pin, include_days=args.command == "verify")
        if args.command == "query":
            return {"manifest_sha256": pin, **query(db, args)}
        return {"result": "verified", **result}


def main():
    report = {"format": FORMAT, "history_only": True, "migration_ready": False}
    try:
        report.update(execute(sys.argv[1:]))
        code = 0
    except Rejected as exc:
        report.update(result="blocked", reason=str(exc))
        code = 1
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        report.update(result="blocked", reason="invalid_or_unreadable_input")
        code = 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
