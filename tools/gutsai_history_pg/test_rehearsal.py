"""Integration tests against a fresh, private PostgreSQL cluster per test."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rehearse as lab


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def mutate(plan, change):
    """Independently exercise database checks after a syntactically valid re-seal."""
    manifest = json.loads(plan.manifest)
    records = {src: [json.loads(line) for line in data.splitlines()]
               for src, data in plan.sources.items()}
    change(manifest, records)
    sources = {}
    for src, rows in records.items():
        sources[src] = b"".join(encode(row) + b"\n" for row in rows)
        manifest["sources"][src]["sha256"] = lab.contract.digest(sources[src])
    raw = encode(manifest)
    return lab.Plan(raw, sources, lab.contract.digest(raw), manifest["start"], manifest["end"])


def following(plan, shift=4):
    """Another approved synthetic window. Dimensions remain stable."""
    def date_shift(value):
        day = date.fromisoformat(value[:10]) + timedelta(days=shift)
        return day.isoformat() + value[10:]

    def marker(value):
        return lab.contract.digest(("next:" + value).encode())

    def advance(m, records):
        for window in (m, *m["sources"].values()):
            for key in ("start", "end"):
                window[key] = date_shift(window[key])
            days = window["canonical_days"] if window is m else window["days"]
            for item in days:
                item["day"] = date_shift(item["day"])
        for link in m["links"]:
            link["legacy_id"] += 20
            link["lite_id"] += 20
            link["event_key"] = marker(link["event_key"])
        for rows in records.values():
            for row in rows:
                if "at" in row:
                    row["at"] = date_shift(row["at"])
                    row["old_id"] += 20
                    row["event_key"] = marker(row["event_key"])

    return mutate(plan, advance)


class AdmissionTests(unittest.TestCase):
    def test_manifest_and_source_bytes_are_separately_pinned(self):
        plan = lab.fixture()
        lab.checked(plan)
        for trial in (
            replace(plan, sources={"legacy": plan.sources["legacy"]}),
            replace(plan, sources={**plan.sources, "lite": b""}),
            replace(plan, manifest=plan.manifest + b" "),
            replace(plan, start="2023-12-31T23:59:59Z"),
            replace(plan, sources={**plan.sources, "lite": plan.sources["lite"] + b"\n"}),
        ):
            with self.assertRaises(lab.contract.Rejected):
                lab.checked(trial)

    def test_unresolved_fields_and_coverage_fail_closed(self):
        plan = lab.fixture()
        for change in (
            lambda m, r: m.update(classification="redacted"),
            lambda m, r: m["sources"]["legacy"].update(version="unverified"),
            lambda m, r: m["sources"]["lite"].update(version="b" * 40),
            lambda m, r: m["sources"]["lite"]["days"].pop(1),
            lambda m, r: m["sources"]["legacy"].update(end="2024-01-01T23:59:59.999999Z"),
            lambda m, r: m["canonical_days"].pop(2),
            lambda m, r: r["lite"][0].update(subject_id=None),
            lambda m, r: r["legacy"][0].update(input_tokens=-1),
            lambda m, r: r["legacy"][0].update(total_cost_e10=0.5),
            lambda m, r: r["legacy"][0].update(event_key="0" * 64),
            lambda m, r: r["legacy"][0].update(extra_field="not-in-projection"),
            lambda m, r: r["legacy"][1].update(currency="unknown"),
        ):
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(lab.contract.Rejected):
                lab.checked(mutate(plan, change))

    def test_interior_gap_of_one_microsecond(self):
        def disconnect(m, records):
            m["sources"]["legacy"]["end"] = "2024-01-02T06:00:00.123456Z"
            m["sources"]["lite"]["start"] = "2024-01-02T06:00:00.123457Z"

        with self.assertRaisesRegex(lab.contract.Rejected, "coverage_gap"):
            lab.checked(mutate(lab.fixture(), disconnect))

    def test_private_cluster_is_removed_after_an_exception(self):
        with self.assertRaisesRegex(RuntimeError, "test_exit"):
            with lab.Postgres() as db:
                self.assertTrue(db.root.is_dir())
                raise RuntimeError("test_exit")
        self.assertFalse(db.root.exists())
        self.assertIsNotNone(db.server.returncode)


class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.plan = lab.fixture()
        self.db = self.enterContext(lab.Postgres())

    def read(self, query):
        return self.db.sql("BEGIN READ ONLY; SET LOCAL ROLE history_reader; " + query + "; COMMIT;")

    def test_only_owned_socket_and_read_only_grants(self):
        self.assertNotIn("PGHOST", self.db.env)
        self.assertEqual(self.db.sql("""
            SELECT current_database()='history_fixture', inet_server_addr() IS NULL,
                   current_setting('listen_addresses')='', current_setting('unix_socket_permissions');
        """), "t|t|t|0700")
        self.assertEqual(self.db.sql("""
            SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='public';
        """), "0")
        self.assertEqual(lab.install(self.db, self.plan), "imported")
        self.assertEqual(self.read("SELECT count(*) FROM history.references_by_source"), "10")
        for denied in (
            "SELECT * FROM history.fact",
            "UPDATE history.batch SET withdrawn=true",
            "SELECT history.withdraw(repeat('a',64))",
            "SELECT history.import_pair(repeat('a',64),'{}','[]')",
        ):
            with self.subTest(command=denied.split()[0]), self.assertRaisesRegex(lab.LabError, "sql_42501"):
                self.db.sql("BEGIN; SET LOCAL ROLE history_reader; " + denied + "; COMMIT;")
        self.assertEqual(self.read("""
            SELECT count(*) FROM information_schema.views
            WHERE table_schema='history' AND is_updatable='NO' AND is_insertable_into='NO'
        """), "6")

    def test_concurrent_import_replay_and_canonical_views(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: lab.install(self.db, self.plan), range(2)))
        self.assertCountEqual(results, ["imported", "unchanged"])
        self.assertEqual(lab.install(self.db, self.plan), "unchanged")
        self.assertEqual(lab.counts(self.db), {"source_rows": 8, "linked": 2, "events": 6,
                                               "usage": 4, "payments": 2})
        self.assertEqual(self.read("""
            SELECT sum(event_count), sum(input_tokens), sum(output_tokens),
                   sum(cache_read_tokens), sum(cache_creation_tokens), sum(total_cost_e10),
                   sum(actual_cost_e10) FROM history.daily_usage
        """), "4|31|13|5|2|36500|29000")
        self.assertEqual(self.read("""
            SELECT currency,sum(pay_amount_e2) FROM history.daily_payments GROUP BY 1 ORDER BY 1
        """), "CNY|14100\nUSD|1000")
        self.assertEqual(self.read("""
            SELECT count(*), count(DISTINCT event_key) FROM history.events
            WHERE at='2024-01-02T06:00:00.123456Z' AND kind='usage'
        """), "2|2")
        self.assertEqual(self.read("""
            SELECT legacy_id,lite_id FROM history.events WHERE kind='usage' AND lite_id=9
        """), "1|9")
        self.assertEqual(self.read("""
            SELECT expected_usage->>'count' FROM history.approved_days
            WHERE origin='canonical' AND day='2024-01-03'
        """), "0")

    def test_exact_integers_beyond_signed_bigint_for_scaled_costs(self):
        amount = 10**20 - 1

        def costs(m, rows):
            rows["legacy"][2]["total_cost_e10"] = amount
            m["sources"]["legacy"]["days"][0]["usage"]["total_cost_e10"] = amount
            m["canonical_days"][0]["usage"]["total_cost_e10"] = amount

        lab.install(self.db, mutate(self.plan, costs))
        self.assertEqual(self.read("""
            SELECT sum(total_cost_e10) FROM history.daily_usage
        """), str(amount + 31500))

    def test_invalid_links_mapping_and_late_rollup_failure_are_atomic(self):
        for change in (
            lambda m, r: m["links"].clear(),
            lambda m, r: r.update(lite=[item for item in r["lite"] if "at" not in item]),
            lambda m, r: m["links"][0].update(lite_id=1),
            lambda m, r: r["lite"][0].update(input_tokens=17),
            lambda m, r: r["lite"][0].update(account_id=999),
            lambda m, r: r["legacy"][-1].update(subject_id=999),
            lambda m, r: r["lite"][-2].update(ref="1" * 64),
            lambda m, r: r["legacy"].append(dict(r["legacy"][0], old_id=55)),
            lambda m, r: r["lite"].append(dict(r["lite"][0], input_tokens=9)),
            lambda m, r: m["sources"]["legacy"]["inventory"].update(channel=2),
            lambda m, r: m["sources"]["lite"]["days"][0]["usage"].update(count=0),
            lambda m, r: m["canonical_days"][1]["payment"]["CNY"].update(pay_amount_e2=14101),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                with self.assertRaisesRegex(lab.LabError, "sql_(23505|P0001)"):
                    lab.install(self.db, mutate(self.plan, change))
                for table in ("batch", "coverage", "dimension", "fact", "link", "day_proof"):
                    self.assertEqual(self.db.sql(f"SELECT count(*) FROM history.{table};"), "0")

    def test_reused_identity_gap_and_duplicate_business_event_are_rejected(self):
        lab.install(self.db, self.plan)
        other = following(self.plan)
        initial = lab.counts(self.db)
        event = json.loads(self.plan.sources["legacy"].splitlines()[2])["event_key"]
        for trial in (
            following(self.plan, 5), following(self.plan, 3),
            mutate(other, lambda m, r: r["legacy"][2].update(old_id=2)),
            mutate(other, lambda m, r: r["lite"][2].update(event_key=event)),
            mutate(other, lambda m, r: r["legacy"][4].update(ref="c" * 64)),
        ):
            with self.assertRaisesRegex(lab.LabError, "sql_(23505|P0001)"):
                lab.install(self.db, trial)
            self.assertEqual(lab.counts(self.db), initial)

    def test_only_tail_can_be_withdrawn_and_tombstone_blocks_retry(self):
        second = following(self.plan)
        lab.install(self.db, self.plan)
        lab.install(self.db, second)
        with self.assertRaisesRegex(lab.LabError, "sql_P0001"):
            lab.withdraw(self.db, self.plan.seal)
        self.assertEqual(lab.counts(self.db)["events"], 12)
        self.assertEqual(lab.withdraw(self.db, second.seal), "withdrawn")
        self.assertEqual(lab.withdraw(self.db, second.seal), "already_withdrawn")
        self.assertEqual(lab.counts(self.db)["events"], 6)
        self.assertEqual(self.db.sql("SELECT count(*) FROM history.fact;"), "16")
        with self.assertRaisesRegex(lab.LabError, "sql_P0001"):
            lab.install(self.db, second)
        self.assertEqual(lab.install(self.db, self.plan), "unchanged")

    def test_drift_with_unchanged_totals_blocks_withdrawal_and_retry(self):
        lab.install(self.db, self.plan)
        self.db.sql("""
            UPDATE history.fact SET input_tokens=input_tokens+
                CASE WHEN old_id=1 THEN 1 ELSE -1 END
            WHERE source='legacy' AND kind='usage';
        """)
        for operation in (lambda: lab.withdraw(self.db, self.plan.seal),
                          lambda: lab.install(self.db, self.plan)):
            with self.assertRaisesRegex(lab.LabError, "sql_P0001"):
                operation()
        self.assertEqual(lab.counts(self.db)["events"], 6)

    def test_ambient_pg_variables_are_never_used(self):
        with patch.dict(os.environ, {"PGHOST": "invalid", "PGPORT": "invalid",
                                     "PGDATABASE": "invalid", "PGSERVICE": "invalid"}):
            self.assertEqual(self.db.sql("SELECT current_database();"), "history_fixture")
        self.assertEqual(Path(self.db.sql("SHOW data_directory;")), self.db.data)


if __name__ == "__main__":
    unittest.main()
