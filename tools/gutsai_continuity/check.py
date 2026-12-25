#!/usr/bin/env python3
"""Check two anonymous history inventories against an independent offline plan."""

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


SOURCES = ("legacy", "lite")
# Pricing channels are distinct from scheduling groups. There is no legacy
# market time series in the model price catalog. An independently confirmed
# absence is declared by both inventories, never inferred from missing evidence.
COMMON = {
    "proxies": "proxies", "channels": "channels", "groups": "groups", "accounts": "accounts",
    "ops_logs": "ops_system_logs", "usage": "usage_logs", "payment": "payment_orders",
}
TABLES = {
    "legacy": {**COMMON, "quota_samples": "channel_monitor_histories",
               "market": "independent_market_archive"},
    "lite": {**COMMON, "quota_samples": "lite_quota_samples", "market": "procurement_prices"},
}
DOMAINS = tuple(TABLES["legacy"])
# References are stable anonymous keys, never current account or group names.
REFERENCES = {
    "accounts": {"proxy": "proxies"}, "quota_samples": {"account": "accounts"},
    "ops_logs": {"account": "accounts"},
    "usage": {"account": "accounts", "channel": "channels", "group": "groups",
              "subject": "subject", "key_ref": "key_ref"},
    "payment": {"subject": "subject"},
}
LIMIT = 16 * 1024 * 1024
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")


class Blocked(Exception):
    """Only fixed codes and locations constructed from known schema names."""

    def __init__(self, reason, where="input"):
        self.reason = reason
        self.where = where


def need(condition, reason, where):
    if not condition:
        raise Blocked(reason, where)


def fields(obj, required, where, missing="missing_field"):
    need(type(obj) is dict, "invalid_object", where)
    required = set(required)
    for name in sorted(required - obj.keys()):
        reason = "missing_time" if name in ("start", "end", "at") else missing
        if name == "table":
            reason = "missing_table"
        raise Blocked(reason, where + "." + name)
    need(obj.keys() == required, "unexpected_field", where)


def array(value, where):
    need(type(value) is list, "invalid_list", where)
    return value


def positive(value, where):
    need(type(value) is int and 0 < value < 2**63, "invalid_positive_integer", where)


def nonnegative(value, where):
    need(type(value) is int and 0 <= value < 2**63, "invalid_nonnegative_integer", where)


def token(value, where, size=64):
    need(type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value)
         and value != "0" * size, "invalid_marker", where)


def timestamp(value, where):
    need(type(value) is str and UTC.fullmatch(value), "invalid_time", where)
    seconds, _, fraction = value[:-1].partition(".")
    try:
        return datetime.fromisoformat(seconds + "." + fraction.ljust(6, "0"))
    except ValueError:
        raise Blocked("invalid_time", where) from None


def interval(obj, where):
    lo, hi = (timestamp(obj[name], where + "." + name) for name in ("start", "end"))
    need(lo < hi, "empty_or_reversed_interval", where)
    return lo, hi


def fingerprint(rows):
    """Order-independent digest of an exact segment, including an empty array."""
    data = sorted(rows, key=lambda row: row["id"])
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def owners(items, where):
    subjects, keys = set(), {}
    for row in array(items, where):
        fields(row, ("subject", "keys"), where)
        subject = row["subject"]
        token(subject, where)
        need(subject not in subjects, "duplicate_subject", where)
        subjects.add(subject)
        for key in array(row["keys"], where):
            token(key, where)
            need(key not in keys, "duplicate_key_owner", where)
            keys[key] = subject
    return subjects, keys


def check_row(row, domain, bounds, ids, index, where):
    fields(row, ("id", "at", "key", "digest", "refs"), where)
    positive(row["id"], where)
    token(row["key"], where)
    token(row["digest"], where)
    at = timestamp(row["at"], where + ".at")
    need(bounds[0] <= at < bounds[1], "outside_segment", where)
    need(row["id"] not in ids, "duplicate_source_id", where)
    need(row["key"] not in index, "duplicate_source_key", where)
    fields(row["refs"], REFERENCES.get(domain, {}), where + ".refs", "missing_reference")
    for name, ref in row["refs"].items():
        if ref is None and domain in ("accounts", "ops_logs"):
            continue  # Explicit direct connection or an account-independent log.
        token(ref, where + ".refs." + name)
    ids.add(row["id"])
    index[row["key"]] = (at, row["digest"], row["refs"])


def domain_inventory(source, domain, planned, actual, window):
    where = source + "." + domain
    for item in (planned, actual):
        fields(item, ("table", "segments"), where)
        array(item["segments"], where)
    if source == "legacy" and domain == "market" and (
            planned["table"] is None or actual["table"] is None):
        need(planned["table"] is actual["table"] is None, "table_presence_mismatch", where)
        need(not planned["segments"] and not actual["segments"], "unexpected_segments", where)
        return {}, "not_present"
    for item in (planned, actual):
        need(item["table"] == TABLES[source][domain], "wrong_table", where)
        need(item["segments"], "missing_segments", where)
    expected, observed = planned["segments"], actual["segments"]
    need(len(observed) == len(expected), "segment_count_mismatch", where)
    ids, index = set(), {}
    cursor = window[0]
    for i, (control, part) in enumerate(zip(expected, observed)):
        loc = f"{where}.segments[{i}]"
        fields(control, ("start", "end", "count", "sha256"), loc)
        fields(part, ("start", "end", "rows"), loc)
        span = interval(part, loc)
        need(span[0] <= cursor, "time_gap", loc)
        need(span[0] >= cursor, "overlapping_segments", loc)
        need(span == interval(control, loc), "segment_range_mismatch", loc)
        need(span[1] <= window[1], "outside_source_range", loc)
        cursor = span[1]
        rows = array(part["rows"], loc)
        nonnegative(control["count"], loc)
        need(len(rows) == control["count"], "count_mismatch", loc)
        for j, row in enumerate(rows):
            check_row(row, domain, span, ids, index, f"{loc}.rows[{j}]")
        token(control["sha256"], loc)
        need(fingerprint(rows) == control["sha256"], "segment_digest_mismatch", loc)
    need(cursor == window[1], "incomplete_coverage", where)
    return index, "present" if index else "empty"


def references(source, indexes, registry):
    subjects, key_owners = owners(registry, source + ".subjects")
    targets = {**indexes, "subject": subjects, "key_ref": key_owners}
    for domain, rows in indexes.items():
        for _, _, refs in rows.values():
            for name, ref in refs.items():
                target = REFERENCES[domain][name]
                need(ref is None or ref in targets[target], "unmapped_reference",
                     source + "." + domain + "." + name)
            if domain == "usage":
                need(key_owners[refs["key_ref"]] == refs["subject"], "key_owner_mismatch",
                     source + ".usage")


def reconcile(expected, domain, old, new):
    loc = "cross_source." + domain
    fields(expected, ("links", "distinct"), loc)
    nonnegative(expected["distinct"], loc)
    approved = set()
    for key in array(expected["links"], loc):
        token(key, loc)
        need(key not in approved, "duplicate_link", loc)
        approved.add(key)
    shared = old.keys() & new.keys()
    need(not shared - approved, "unapproved_overlap", loc)
    need(not approved - shared, "unmatched_link", loc)
    for key in shared:
        need(old[key] == new[key], "overlap_conflict", loc)
    distinct = len(old) + len(new) - len(shared)
    need(distinct == expected["distinct"], "distinct_count_mismatch", loc)
    return {"legacy": len(old), "lite": len(new), "linked": len(shared), "distinct": distinct}


def check(plan, evidence, start, end, lite_revision):
    fields(plan, ("format", "classification", "start", "end", "sources", "cross_source"), "plan")
    fields(evidence, ("format", "classification", "sources"), "evidence")
    need(plan["format"] == "continuity-plan-v1" and evidence["format"] == "continuity-evidence-v1",
         "wrong_format", "input")
    need(plan["classification"] in ("synthetic", "redacted")
         and plan["classification"] == evidence["classification"], "wrong_classification", "input")
    for doc in (plan, evidence):
        fields(doc["sources"], SOURCES, "sources", "missing_source")
    fields(plan["cross_source"], DOMAINS, "cross_source", "missing_domain")
    token(lite_revision, "lite.version", 40)
    windows = {}
    for source in SOURCES:
        expected, actual = plan["sources"][source], evidence["sources"][source]
        fields(expected, ("version", "start", "end", "subjects", "domains"), source)
        fields(actual, ("version", "domains"), source)
        version = "2.30.2" if source == "legacy" else lite_revision
        need(expected["version"] == actual["version"] == version, "wrong_source_version", source)
        for item in (expected, actual):
            fields(item["domains"], DOMAINS, source, "missing_domain")
        windows[source] = interval(expected, source)
    lo, hi = interval(plan, "plan")
    need((lo, hi) == (timestamp(start, "start"), timestamp(end, "end")), "range_mismatch", "plan")
    a, b = windows["legacy"], windows["lite"]
    need(a[0] == lo and b[1] == hi and lo <= b[0] <= a[1] <= hi, "source_coverage_gap", "sources")
    indexes, statuses = {}, {d: {} for d in DOMAINS}
    for source in SOURCES:
        expected, actual = plan["sources"][source], evidence["sources"][source]
        indexes[source] = {}
        for domain in DOMAINS:
            index, status = domain_inventory(
                source, domain, expected["domains"][domain], actual["domains"][domain], windows[source])
            indexes[source][domain] = index
            statuses[domain][source] = status
        references(source, indexes[source], expected["subjects"])
    counts = {d: reconcile(plan["cross_source"][d], d, indexes["legacy"][d], indexes["lite"][d])
              for d in DOMAINS}
    for domain in DOMAINS:
        counts[domain]["status"] = statuses[domain]
    return {"result": "inventories_match", "classification": plan["classification"], "domains": counts}


def unique(pairs):
    obj = {}
    for key, value in pairs:
        need(key not in obj, "duplicate_json_key", "input")
        obj[key] = value
    return obj


def load(path):
    need(path.anchor != "//" and path.suffix == ".json" and path.absolute() == path.resolve()
         and stat.S_ISREG(path.lstat().st_mode), "invalid_local_file", "input")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        need(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "invalid_local_file", "input")
        raw = stream.read(LIMIT + 1)
    need(len(raw) <= LIMIT, "oversized_file", "input")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Blocked("invalid_arguments")


def main():
    parser = Parser(prog="check.py", description=__doc__, allow_abbrev=False)
    for flag in ("plan", "evidence"):
        parser.add_argument("--" + flag, type=Path, required=True)
    for flag in ("start", "end", "lite-revision"):
        parser.add_argument("--" + flag, required=True)
    result = {"manifest_only": True, "migration_ready": False, "deployment_authorized": False}
    try:
        args = parser.parse_args()
        result.update(check(load(args.plan), load(args.evidence), args.start, args.end, args.lite_revision))
        code = 0
    except Blocked as exc:
        result.update(result="blocked", reason=exc.reason, where=exc.where)
        code = 1
    except (OSError, ValueError, RuntimeError, OverflowError):
        result.update(result="blocked", reason="invalid_or_unreadable_input")
        code = 2
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
