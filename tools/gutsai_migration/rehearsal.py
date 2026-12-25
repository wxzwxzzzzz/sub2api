#!/usr/bin/env python3
"""Synthetic, in-memory migration rehearsal. No user data or database input."""

import argparse
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import re
import sqlite3


class Refused(Exception):
    """A fixed diagnostic for an unsafe rehearsal step."""


@dataclass(frozen=True)
class LegacyGroup:
    group_id: int
    resources: tuple[int, ...]
    channels: tuple[tuple[int, int], ...]  # channel, resource
    history: tuple[tuple[int, int, int, int], ...]  # channel, YYYYMM, requests, units
    watermark: int = 0  # exclusive YYYYMM high-water mark
    settlement_status: str = "SETTLED"


@dataclass(frozen=True)
class Mapping:
    group_id: int
    resources: tuple[tuple[int, int], ...]  # source, destination
    channels: tuple[tuple[int, int], ...]


# IDs intentionally overlap between entity types. No external fixture is accepted.
SAMPLE = LegacyGroup(
    7, (11, 12), ((11, 12), (15, 11)),
    ((11, 202401, 3, 800), (11, 202402, 2, 300), (15, 202402, 5, 600)), 202403,
)
MAPPING = Mapping(31, ((11, 41), (12, 42)), ((11, 51), (15, 52)))
SECOND = LegacyGroup(8, (13,), ((16, 13),), ((16, 202403, 2, 40),), 202404)
SECOND_MAPPING = Mapping(32, ((13, 43),), ((16, 53),))


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def positive_id(value: int) -> bool:
    return type(value) is int and 0 < value < 2**63


def id_map(ids, pairs) -> dict[int, int]:
    entries = dict(pairs)
    if (not ids or len(set(ids)) != len(ids) or len(entries) != len(pairs)
            or len(set(entries.values())) != len(pairs) or set(entries) != set(ids)
            or not all(positive_id(item) for item in ids)
            or not all(positive_id(item) for pair in pairs for item in pair)):
        raise Refused("invalid_id_mapping")
    return entries


def make_plan(source: LegacyGroup, mapping: Mapping) -> dict:
    """Resolve identities by type. The history contains integer units, never wallet postings."""
    if not positive_id(source.group_id) or not positive_id(mapping.group_id):
        raise Refused("invalid_group")
    if (not positive_id(source.watermark) or not 100001 <= source.watermark <= 999912
            or not 1 <= source.watermark % 100 <= 12):
        raise Refused("invalid_watermark")
    if source.settlement_status != "SETTLED":
        raise Refused("unresolved_settlement")
    resources = id_map(source.resources, mapping.resources)
    channels = id_map([c for c, _ in source.channels], mapping.channels)
    routes = []
    for channel, resource in sorted(source.channels):
        if not positive_id(resource) or resource not in resources:
            raise Refused("unknown_resource")
        routes.append({"source_id": channel, "id": channels[channel], "resource_id": resources[resource]})

    history, seen = [], set()
    for channel, month, requests, units in sorted(source.history):
        if not positive_id(channel) or channel not in channels:
            raise Refused("unknown_channel")
        if (not positive_id(month) or not 100001 <= month <= 999912 or not 1 <= month % 100 <= 12
                or not positive_id(requests) or type(units) is not int or not 0 <= units < 2**63):
            raise Refused("invalid_aggregate")
        if month >= source.watermark:
            raise Refused("event_after_watermark")
        if (channel, month) in seen:
            raise Refused("duplicate_aggregate")
        seen.add((channel, month))
        history.append({
            "source_channel_id": channel,
            "channel_id": channels[channel],
            "month": month,
            "requests": requests,
            "units": units,
        })

    normalized = {key: sorted(val) if isinstance(val, tuple) else val for key, val in asdict(source).items()}
    return {
        "format": "synthetic-group-v1",
        "source_sha256": digest(normalized),
        "source_watermark": source.watermark,
        "settlement_status": source.settlement_status,
        "group": {"source_id": source.group_id, "id": mapping.group_id},
        "resources": [{"source_id": old, "id": new} for old, new in sorted(resources.items())],
        "channels": routes,
        "quota_history": history,
    }


# The rehearsal treats a changed set of names under a shared number as unresolved.
# No SQL from these illustrative source catalogs is executed.
BASE_CATALOG = (("001_base.sql", "SELECT 1;"), ("002_routes.sql", "SELECT 2;"))


def verify_catalog(target):
    seen = dict(target)
    if len(seen) != len(target):
        raise Refused("duplicate_filename")
    for filename, sql in BASE_CATALOG:
        if filename in seen and sha256(seen[filename].encode()).digest() != sha256(sql.encode()).digest():
            raise Refused("changed_sql")
        number = int(filename.split("_")[0])
        if any(
            name != filename and (match := re.match(r"[0-9]+", name)) and int(match[0]) == number
            for name in seen
        ):
            raise Refused("same_number_different_meaning")
        if filename not in seen:
            raise Refused("missing_migration")


SCHEMA = """
PRAGMA foreign_keys = ON;
PRAGMA temp_store = MEMORY;
CREATE TABLE receipts (
    run TEXT PRIMARY KEY NOT NULL, source_id INTEGER UNIQUE NOT NULL,
    plan_hash TEXT NOT NULL, after_hash TEXT NOT NULL, rolled_back INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE groups (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL UNIQUE,
    owner TEXT NOT NULL UNIQUE REFERENCES receipts(run)
);
CREATE TABLE resources (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL UNIQUE,
    group_id INTEGER NOT NULL REFERENCES groups(id), UNIQUE (group_id, id)
);
CREATE TABLE channels (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL UNIQUE,
    group_id INTEGER NOT NULL, resource_id INTEGER NOT NULL,
    FOREIGN KEY (group_id, resource_id) REFERENCES resources(group_id, id)
);
CREATE TABLE quota_history (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    source_channel_id INTEGER NOT NULL, channel_id INTEGER NOT NULL REFERENCES channels(id),
    month INTEGER NOT NULL,
    requests INTEGER NOT NULL CHECK (requests > 0), units INTEGER NOT NULL CHECK (units >= 0),
    UNIQUE (channel_id, month), UNIQUE (source_channel_id, month)
);
"""


class Rehearsal:
    def __init__(self, catalog=BASE_CATALOG):
        verify_catalog(catalog)
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def _state_hash(self, run):
        """Fingerprint the entire owned group, including any subsequently added rows."""
        queries = (
            "SELECT id, source_id, owner FROM groups WHERE owner=?",
            """SELECT r.id, r.source_id, r.group_id FROM resources r
               JOIN groups g ON g.id=r.group_id WHERE g.owner=? ORDER BY r.id""",
            """SELECT c.id, c.source_id, c.group_id, c.resource_id FROM channels c
               JOIN groups g ON g.id=c.group_id WHERE g.owner=? ORDER BY c.id""",
            """SELECT h.revision, h.source_channel_id, h.channel_id, h.month, h.requests, h.units
               FROM quota_history h
               JOIN channels c ON c.id=h.channel_id JOIN groups g ON g.id=c.group_id
               WHERE g.owner=? ORDER BY h.channel_id,h.month""",
        )
        return digest([self.db.execute(sql, (run,)).fetchall() for sql in queries])

    def apply(self, run: str, source: LegacyGroup, mapping: Mapping, expected_hash: str) -> str:
        plan = make_plan(source, mapping)
        if digest(plan) != expected_hash:
            raise Refused("plan_changed")
        try:
            with self.db as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute(
                    "SELECT run, plan_hash, after_hash, rolled_back FROM receipts WHERE run=? OR source_id=?",
                    (run, source.group_id),
                ).fetchall()
                if previous:
                    if len(previous) != 1 or previous[0][1] != expected_hash:
                        raise Refused("source_or_mapping_changed")
                    owner, _, after_hash, rolled_back = previous[0]
                    if rolled_back:
                        raise Refused("already_rolled_back")
                    if self._state_hash(owner) != after_hash:
                        raise Refused("destination_changed")
                    return "unchanged"

                db.execute(
                    "INSERT INTO receipts (run,source_id,plan_hash,after_hash) VALUES (?,?,?,?)",
                    (run, source.group_id, expected_hash, ""),
                )
                group = plan["group"]
                db.execute("INSERT INTO groups VALUES (?,?,?)", (group["id"], group["source_id"], run))
                db.executemany(
                    "INSERT INTO resources VALUES (?,?,?)",
                    [(r["id"], r["source_id"], group["id"]) for r in plan["resources"]],
                )
                db.executemany(
                    "INSERT INTO channels VALUES (?,?,?,?)",
                    [(c["id"], c["source_id"], group["id"], c["resource_id"]) for c in plan["channels"]],
                )
                db.executemany(
                    "INSERT INTO quota_history (source_channel_id,channel_id,month,requests,units) VALUES (?,?,?,?,?)",
                    [(h["source_channel_id"], h["channel_id"], h["month"], h["requests"], h["units"])
                     for h in plan["quota_history"]],
                )
                db.execute("UPDATE receipts SET after_hash=? WHERE run=?", (self._state_hash(run), run))
        except sqlite3.IntegrityError:
            raise Refused("target_conflict") from None
        return "imported"

    def rollback(self, run: str) -> str:
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT after_hash, rolled_back FROM receipts WHERE run=?", (run,)).fetchone()
            if row is None:
                raise Refused("unknown_run")
            if row[1]:
                return "already_rolled_back"
            if self._state_hash(run) != row[0]:
                raise Refused("destination_changed")
            group_id, = db.execute("SELECT id FROM groups WHERE owner=?", (run,)).fetchone()
            db.execute(
                "DELETE FROM quota_history WHERE channel_id IN (SELECT id FROM channels WHERE group_id=?)",
                (group_id,),
            )
            db.execute("DELETE FROM channels WHERE group_id=?", (group_id,))
            db.execute("DELETE FROM resources WHERE group_id=?", (group_id,))
            db.execute("DELETE FROM groups WHERE owner=?", (run,))
            db.execute("UPDATE receipts SET rolled_back=1 WHERE run=?", (run,))
        return "rolled_back"

    def counts(self):
        return dict(zip(
            ("groups", "resources", "channels", "history_rows", "requests", "units"),
            self.db.execute("""
                SELECT (SELECT count(*) FROM groups), (SELECT count(*) FROM resources),
                       (SELECT count(*) FROM channels), count(*), coalesce(sum(requests),0),
                       coalesce(sum(units),0) FROM quota_history
            """).fetchone(),
        ))


def expect_refusal(expected, operation, *args):
    try:
        operation(*args)
    except Refused as exc:
        if str(exc) == expected:
            return expected
    raise RuntimeError("unexpected_rehearsal_result")


def demo():
    plan = make_plan(SAMPLE, MAPPING)
    sha = digest(plan)
    report = {"synthetic_only": True, "migration_ready": False, "plan_sha256": sha}
    report["catalog_conflict"] = expect_refusal(
        "same_number_different_meaning", verify_catalog, (BASE_CATALOG[0], ("002_history.sql", "SELECT 3;")),
    )
    lab = Rehearsal()
    try:
        report["first"] = lab.apply("first", SAMPLE, MAPPING, sha)
        report["initial_totals"] = lab.counts()
        report["repeat"] = lab.apply("retry", SAMPLE, MAPPING, sha)
        report["changed_source"] = expect_refusal(
            "plan_changed", lab.apply, "first", replace(SAMPLE, history=SAMPLE.history[:1]), MAPPING, sha,
        )
        # The destination channel is already claimed. Group and resource inserts must roll back.
        collision = replace(SECOND_MAPPING, channels=((16, 51),))
        report["conflicting_channel"] = expect_refusal(
            "target_conflict", lab.apply, "second", SECOND, collision, digest(make_plan(SECOND, collision)),
        )
        if lab.counts() != report["initial_totals"]:
            raise RuntimeError("partial_or_duplicate_group")
        report["second"] = lab.apply("second", SECOND, SECOND_MAPPING, digest(make_plan(SECOND, SECOND_MAPPING)))
        report["rollback_first"] = lab.rollback("first")
        report["remaining_totals"] = lab.counts()
        with lab.db as db:
            db.execute(
                "INSERT INTO quota_history (source_channel_id,channel_id,month,requests,units) "
                "VALUES (16,53,202404,1,25)"
            )
        report["rollback_after_append"] = expect_refusal("destination_changed", lab.rollback, "second")
        report["preserved_totals"] = lab.counts()
        if report["remaining_totals"]["units"] != 40 or report["preserved_totals"]["units"] != 65:
            raise RuntimeError("rollback_changed_later_data")
        return report
    finally:
        lab.close()


class DemoArguments(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Only --show-plan or --help is supported. No external inputs are accepted.\n")


def main():
    parser = DemoArguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--show-plan", action="store_true", help="print only the synthetic intermediate format")
    args = parser.parse_args()
    if args.show_plan:
        plan = make_plan(SAMPLE, MAPPING)
        report = {"synthetic_only": True, "migration_ready": False, "plan": plan, "plan_sha256": digest(plan)}
    else:
        report = demo()
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
