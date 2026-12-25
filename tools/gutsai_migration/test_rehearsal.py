"""Isolated tests for the built-in, synthetic-only group rehearsal."""

from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

from rehearsal import (
    BASE_CATALOG,
    MAPPING,
    SAMPLE,
    SECOND,
    SECOND_MAPPING,
    Refused,
    Rehearsal,
    digest,
    make_plan,
)


FIRST_HASH = digest(make_plan(SAMPLE, MAPPING))
SECOND_HASH = digest(make_plan(SECOND, SECOND_MAPPING))
CLI = Path(__file__).with_name("rehearsal.py")


class GroupRehearsalTests(unittest.TestCase):
    def setUp(self):
        self.lab = Rehearsal()
        self.addCleanup(self.lab.close)
        self.db = self.lab.db

    def rows(self):
        return {
            table: self.db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("receipts", "groups", "resources", "channels", "quota_history")
        }

    def import_first(self):
        return self.lab.apply("A", SAMPLE, MAPPING, FIRST_HASH)

    def test_typed_ids_preserve_channel_resource_edges_and_integer_totals(self):
        self.assertEqual(self.import_first(), "imported")
        self.assertEqual(self.rows()["groups"], [(31, 7, "A")])
        self.assertEqual(self.rows()["resources"], [(41, 11, 31), (42, 12, 31)])
        self.assertEqual(self.rows()["channels"], [(51, 11, 31, 42), (52, 15, 31, 41)])
        self.assertEqual(
            self.db.execute(
                "SELECT source_channel_id,channel_id,month,requests,units FROM quota_history ORDER BY 2,3"
            ).fetchall(),
            [(11, 51, 202401, 3, 800), (11, 51, 202402, 2, 300), (15, 52, 202402, 5, 600)],
        )
        self.assertEqual(
            self.lab.counts(),
            dict(groups=1, resources=2, channels=2, history_rows=3, requests=10, units=1700),
        )
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_last_insert_failure_undoes_all_rows_including_receipt_and_can_retry(self):
        self.db.execute("""
            CREATE TRIGGER stop_last BEFORE INSERT ON quota_history
            WHEN NEW.channel_id=52
            BEGIN SELECT RAISE(ABORT, 'synthetic last-row conflict'); END
        """)
        before = self.rows()
        with self.assertRaisesRegex(Refused, "^target_conflict$"):
            self.import_first()
        self.assertEqual(self.rows(), before)
        self.db.execute("DROP TRIGGER stop_last")
        self.assertEqual(self.import_first(), "imported")

    def test_existing_target_id_with_different_meaning_fails_without_overwrite(self):
        self.import_first()
        before = self.rows()
        collision = replace(SECOND_MAPPING, channels=((16, 51),))
        with self.assertRaisesRegex(Refused, "^target_conflict$"):
            self.lab.apply("B", SECOND, collision, digest(make_plan(SECOND, collision)))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.lab.apply("B", SECOND, SECOND_MAPPING, SECOND_HASH), "imported")

    def test_catalog_conflict_refuses_matching_digits_with_different_names_or_bytes(self):
        for target, reason in (
            ((BASE_CATALOG[0], ("002_history.sql", "SELECT 3;")), "same_number_different_meaning"),
            (BASE_CATALOG + (("2b_history.sql", "SELECT 2;"),), "same_number_different_meaning"),
            ((BASE_CATALOG[0], ("002_routes.sql", "SELECT 9;")), "changed_sql"),
            (BASE_CATALOG[:1], "missing_migration"),
            (BASE_CATALOG * 2, "duplicate_filename"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(Refused, f"^{reason}$"):
                Rehearsal(target)

    def test_replay_with_new_run_or_reordered_source_does_not_duplicate_any_row(self):
        self.import_first()
        before = self.rows()
        self.assertEqual(self.import_first(), "unchanged")
        reordered = replace(SAMPLE, resources=SAMPLE.resources[::-1], history=SAMPLE.history[::-1])
        self.assertEqual(self.lab.apply("retry", reordered, MAPPING, FIRST_HASH), "unchanged")
        self.assertEqual(self.rows(), before)
        with self.assertRaisesRegex(Refused, "^unknown_run$"):
            self.lab.rollback("retry")
        self.assertEqual(self.rows(), before)

    def test_changed_source_or_mapping_rejected_before_write_and_if_repinned(self):
        changed = replace(SAMPLE, history=((11, 202401, 3, 799),) + SAMPLE.history[1:])
        other_mapping = replace(MAPPING, channels=((11, 61), (15, 62)))
        for source, mapping in ((changed, MAPPING), (SAMPLE, other_mapping)):
            with self.assertRaisesRegex(Refused, "^plan_changed$"):
                self.lab.apply("A", source, mapping, FIRST_HASH)
        self.assertFalse(any(self.rows().values()))
        self.import_first()
        before = self.rows()
        for source, mapping in ((changed, MAPPING), (SAMPLE, other_mapping), (SECOND, SECOND_MAPPING)):
            with self.assertRaisesRegex(Refused, "^source_or_mapping_changed$"):
                self.lab.apply("A", source, mapping, digest(make_plan(source, mapping)))
        with self.assertRaisesRegex(Refused, "^source_or_mapping_changed$"):
            self.lab.apply("B", changed, MAPPING, digest(make_plan(changed, MAPPING)))
        self.assertEqual(self.rows(), before)

    def test_bad_mapping_dangling_reference_and_duplicate_history_rejected(self):
        for source, mapping, reason in (
            (SAMPLE, replace(MAPPING, resources=((11, 41),)), "invalid_id_mapping"),
            (SAMPLE, replace(MAPPING, channels=((11, 51), (15, 51))), "invalid_id_mapping"),
            (SAMPLE, replace(MAPPING, resources=((11, 41), (11, 42))), "invalid_id_mapping"),
            (replace(SAMPLE, channels=((11, 99), (15, 11))), MAPPING, "unknown_resource"),
            (replace(SAMPLE, history=((99, 202401, 1, 0),)), MAPPING, "unknown_channel"),
            (replace(SAMPLE, history=SAMPLE.history * 2), MAPPING, "duplicate_aggregate"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(Refused, f"^{reason}$"):
                make_plan(source, mapping)

    def test_invalid_month_or_non_integer_out_of_range_units_rejected(self):
        for month, units in ((202400, 1), (202413, 1), (202401, -1), (202401, 1.2),
                             (202401, True), (202401, 2**63)):
            with self.subTest(month=month, units=units), self.assertRaisesRegex(Refused, "^invalid_aggregate$"):
                make_plan(replace(SAMPLE, history=((11, month, 1, units),)), MAPPING)

    def test_rollback_only_undoes_its_run_and_late_retry_cannot_resurrect_data(self):
        self.import_first()
        self.lab.apply("B", SECOND, SECOND_MAPPING, SECOND_HASH)
        self.assertEqual(self.lab.rollback("A"), "rolled_back")
        self.assertEqual(self.rows()["groups"], [(32, 8, "B")])
        self.assertEqual(self.rows()["channels"], [(53, 16, 32, 43)])
        self.assertEqual(self.lab.counts()["units"], 40)
        before = self.rows()
        self.assertEqual(self.lab.rollback("A"), "already_rolled_back")
        with self.assertRaisesRegex(Refused, "^already_rolled_back$"):
            self.import_first()
        self.assertEqual(self.rows(), before)

    def test_later_append_retained_and_reimport_refused(self):
        self.import_first()
        with self.db as db:
            db.execute(
                "INSERT INTO quota_history (source_channel_id,channel_id,month,requests,units) "
                "VALUES (11,51,202404,1,25)"
            )
        before = self.rows()
        with self.assertRaisesRegex(Refused, "^destination_changed$"):
            self.lab.rollback("A")
        with self.assertRaisesRegex(Refused, "^destination_changed$"):
            self.import_first()
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.lab.counts()["units"], 1725)

    def test_equal_aggregate_totals_do_not_hide_changed_rows(self):
        self.import_first()
        with self.db as db:
            db.execute("UPDATE quota_history SET units=units+1 WHERE month=202401")
            db.execute("UPDATE quota_history SET units=units-1 WHERE channel_id=51 AND month=202402")
        before = self.rows()
        self.assertEqual(self.lab.counts()["units"], 1700)
        with self.assertRaisesRegex(Refused, "^destination_changed$"):
            self.lab.rollback("A")
        self.assertEqual(self.rows(), before)

    def test_replacement_history_row_with_same_values_is_preserved(self):
        self.import_first()
        with self.db as db:
            db.execute("DELETE FROM quota_history WHERE month=202401")
            db.execute(
                "INSERT INTO quota_history (source_channel_id,channel_id,month,requests,units) "
                "VALUES (11,51,202401,3,800)"
            )
        before = self.rows()
        with self.assertRaisesRegex(Refused, "^destination_changed$"):
            self.lab.rollback("A")
        self.assertEqual(self.rows(), before)

    def test_rollback_itself_is_atomic_when_a_delete_fails(self):
        self.import_first()
        self.db.execute("""
            CREATE TRIGGER stop_group_delete BEFORE DELETE ON groups
            BEGIN SELECT RAISE(ABORT, 'synthetic conflict during rollback'); END
        """)
        before = self.rows()
        with self.assertRaises(sqlite3.IntegrityError):
            self.lab.rollback("A")
        self.assertEqual(self.rows(), before)

    def test_cli_plan_matches_demo_and_never_accepts_external_input(self):
        def run(*argv):
            return subprocess.run(
                [sys.executable, "-IB", str(CLI), *argv],
                capture_output=True, text=True, timeout=10,
            )

        plan, demo = run("--show-plan"), run()
        self.assertEqual((plan.returncode, demo.returncode), (0, 0))
        frozen, result = json.loads(plan.stdout), json.loads(demo.stdout)
        self.assertEqual(frozen["plan"]["format"], "synthetic-group-v1")
        self.assertEqual(frozen["plan_sha256"], result["plan_sha256"])
        self.assertEqual(result["rollback_after_append"], "destination_changed")
        self.assertEqual(result["preserved_totals"]["units"], 65)
        for report in (frozen, result):
            self.assertIs(report["synthetic_only"], True)
            self.assertIs(report["migration_ready"], False)
        denied = run("--database", "PRIVATE_FIXTURE")
        self.assertEqual(denied.returncode, 2)
        self.assertNotIn("PRIVATE_FIXTURE", denied.stderr + denied.stdout)


if __name__ == "__main__":
    unittest.main()
