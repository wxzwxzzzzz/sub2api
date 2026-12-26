"""Tests for the local-only PostgreSQL dual merge skeleton."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOL = HERE / "pg_dual_merge.py"
sys.path.insert(0, str(HERE))
import pg_dual_merge as merge  # noqa: E402


class PgDualMergeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def plan(self, **changes):
        value = {
            "format": merge.FORMAT,
            "schema": "public",
            "sources": [
                {"name": "legacy", "prefix": "legacy"},
                {"name": "lite", "prefix": "lite"},
            ],
            "tables": [
                {"name": "users", "entity": "user", "id_column": "id"},
                {"name": "api_keys", "entity": "key", "id_column": "id",
                 "foreign_keys": {"user_id": "user"}},
            ],
        }
        value.update(changes)
        path = self.root / "plan.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_plan_is_strict_and_parent_must_precede_child(self):
        plan = merge.load_plan(self.plan())
        self.assertEqual(plan.tables[1].foreign_keys[0].entity, "user")
        bad = self.plan(tables=[
            {"name": "api_keys", "entity": "key", "id_column": "id",
             "foreign_keys": {"user_id": "user"}},
            {"name": "users", "entity": "user", "id_column": "id"},
        ])
        with self.assertRaisesRegex(merge.MergeError, "plan_requires_parent_first"):
            merge.load_plan(bad)

    def test_plan_accepts_explicit_row_rewrite(self):
        plan = merge.load_plan(self.plan(rewrites=[{
            "source_prefix": "legacy",
            "entity": "user",
            "old_id": 7,
            "columns": {"name": "renamed"},
        }]))
        self.assertEqual(plan.rewrites[0].columns, (("name", "renamed"),))

        duplicate = self.plan(rewrites=[
            {"source_prefix": "legacy", "entity": "user", "old_id": 7, "columns": {"name": "a"}},
            {"source_prefix": "legacy", "entity": "user", "old_id": 7, "columns": {"name": "b"}},
        ])
        with self.assertRaisesRegex(merge.MergeError, "duplicate_plan_rewrite"):
            merge.load_plan(duplicate)

    def test_remote_dsn_is_rejected_before_psql(self):
        for dsn in (
            "postgresql://user:password@example.com:5432/app",
            "host=10.0.0.8 dbname=app user=me",
        ):
            with self.subTest(dsn=dsn), self.assertRaisesRegex(merge.MergeError, "non_local_dsn_rejected"):
                merge.validate_local_dsn(dsn)

    def test_local_dsn_forms_are_accepted_without_connecting(self):
        for dsn in (
            "postgresql://user:password@127.0.0.1:5432/app",
            "postgresql:///app?host=/private/tmp/pg-socket",
            "host=/private/tmp/pg-socket dbname=app user=me",
        ):
            safe, fingerprint = merge.validate_local_dsn(dsn)
            self.assertTrue(safe)
            self.assertEqual(len(fingerprint), 64)

    def test_keyword_dsn_is_not_misclassified_as_a_dump(self):
        ref = merge.parse_input_ref("legacy=host=/private/tmp/pg-socket dbname=app user=me")
        self.assertEqual(ref.kind, "dsn")
        self.assertNotIn("password=", ref.value)

    def test_dump_is_local_file_only_and_symlink_is_rejected(self):
        dump = self.root / "plain.sql"
        dump.write_text("-- pg_dump\nCREATE TABLE x (id bigint);\n", encoding="utf-8")
        self.assertEqual(len(merge.validate_dump(dump)), 64)
        alias = self.root / "alias.sql"
        try:
            alias.symlink_to(dump)
        except (OSError, NotImplementedError):
            self.skipTest("symlink unsupported")
        with self.assertRaisesRegex(merge.MergeError, "input_not_regular"):
            merge.validate_dump(alias)

    def test_mapping_key_and_payload_are_stable(self):
        self.assertEqual(
            merge.mapping_key("batch-1", "legacy", "user", 7),
            ("batch-1", "legacy", "user", 7),
        )
        payload = merge._payload_sql("public", "users", "id", {"name": "A", "quota": 2}, ["name", "quota"])
        self.assertIn("jsonb_populate_record", payload)
        self.assertIn("decode(", payload)
        self.assertNotIn("\"name\":\"A\"", payload)

    def test_payload_resolves_foreign_keys_only_through_batch_map(self):
        payload = merge._payload_sql(
            "public", "api_keys", "id", {"user_id": 7, "name": "key"},
            ["user_id", "name"], {"user_id": ("batch-1", "legacy", "user", "user_id")},
        )
        self.assertIn("gutsai_merge_id_map", payload)
        self.assertIn("m.old_id=r.\"user_id\"", payload)
        self.assertIn("m.batch_id='batch-1'", payload)

    def test_cli_rejects_remote_before_any_database_call(self):
        plan = self.plan()
        result = subprocess.run(
            [sys.executable, "-IB", str(TOOL), "--plan", str(plan),
             "--source", "legacy=postgresql://u:p@example.com/app",
             "--source", "lite=postgresql://u:p@127.0.0.1/app",
             "--target-dsn", "postgresql://u:p@127.0.0.1/app", "--batch-id", "test-1"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr.strip(), "non_local_dsn_rejected")
        self.assertNotIn("example.com", result.stdout + result.stderr)

    def test_cli_requires_explicit_restore_dsn_for_dump_source(self):
        plan = self.plan()
        dump = self.root / "source.sql"
        dump.write_text("CREATE TABLE users (id bigint);\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-IB", str(TOOL), "--plan", str(plan),
             "--source", f"legacy={dump}",
             "--source", "lite=postgresql://u:p@127.0.0.1/app",
             "--target-dsn", "postgresql://u:p@127.0.0.1/app", "--batch-id", "test-2"],
            capture_output=True, text=True, check=False,
        )
        # The local target is not contacted: the dump restore contract is
        # checked before any source query is attempted.
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr.strip(), "dump_requires_local_restore_dsn")


if __name__ == "__main__":
    unittest.main()
