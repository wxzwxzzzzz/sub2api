import unittest
from unittest.mock import patch

import pg_non_call_archive as archive


class NonCallArchiveTests(unittest.TestCase):
    def test_plan_keeps_core_snapshot_and_lite_business_rows(self):
        plan = archive.build_plan(
            source_rows={
                "legacy": [("accounts", {"id": "1", "name": "a"}), ("settings", {"key": "x"})],
                "lite": [("accounts", {"id": "2", "name": "b"}), ("procurement_prices", {"product": "plus"})],
            },
            batch_id="archive-test",
        )
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["summary"]["active_core_snapshot_rows"], 2)
        self.assertEqual(plan["summary"]["archive_rows"], 2)
        self.assertFalse(plan["call_records_migrated"])

    def test_excluded_call_table_is_blocked(self):
        with self.assertRaises(archive.ArchiveError) as error:
            archive.build_plan(
                source_rows={"legacy": [("usage_logs", {"id": "1"})], "lite": []},
                batch_id="archive-test",
            )
        self.assertEqual(error.exception.code, "non_call_policy_blocked")

    def test_duplicate_rows_are_deduplicated_and_conflicts_block(self):
        plan = archive.build_plan(
            source_rows={
                "legacy": [("settings", {"key": "x"}), ("settings", {"key": "x"})],
                "lite": [],
            },
            batch_id="archive-test",
        )
        self.assertEqual(plan["summary"]["archive_rows"], 1)
        with self.assertRaises(archive.ArchiveError) as error:
            archive.build_plan(
                source_rows={
                    "legacy": [("settings", {"id": "1", "value": "a"}), ("settings", {"id": "1", "value": "b"})],
                    "lite": [],
                },
                batch_id="archive-test",
            )
        self.assertEqual(error.exception.code, "conflicting_duplicate_row")

    def test_copy_block_escapes_control_characters(self):
        block = archive._copy_block([{
            "batch_id": "b", "source": "lite", "source_table": "settings", "source_id": "id=1",
            "row_sha256": "a" * 64, "row_data": '{"v":"a\tb\nc"}', "storage_mode": "archive",
        }])
        self.assertIn("\\t", block)
        self.assertIn("\\n", block)

    def test_execute_plan_emits_one_atomic_copy_and_commit(self):
        plan = archive.build_plan(
            source_rows={
                "legacy": [("settings", {"key": "x"})],
                "lite": [("procurement_prices", {"product": "plus"})],
            },
            batch_id="archive-test",
        )

        class FakePsql:
            instances = []

            def __init__(self, _dsn):
                self.calls = []
                FakePsql.instances.append(self)

            def run(self, sql, *, write=False, timeout=120):
                self.calls.append((sql, write, timeout))
                return ""

            def rows(self, _sql):
                return []

        with patch.object(archive, "LocalPsql", FakePsql):
            result = archive.execute_plan(plan, "postgresql://localhost/postgres", dry_run=False)

        self.assertEqual(result["status"], "committed")
        self.assertEqual(len(FakePsql.instances), 1)
        statements = "\n".join(call[0] for call in FakePsql.instances[0].calls)
        self.assertIn("BEGIN;", statements)
        self.assertIn("COPY \"public\".\"gutsai_non_call_archive_rows\"", statements)
        self.assertIn("COMMIT;", statements)


if __name__ == "__main__":
    unittest.main()
