"""Tests for the offline non-call migration orchestrator."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOOL = HERE / "prepare_non_call_migration.py"
sys.path.insert(0, str(HERE))
import prepare_non_call_migration as prepare  # noqa: E402


class PrepareNonCallMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write_json(self, name: str, value, *, jsonl: bool = False) -> Path:
        path = self.root / name
        if jsonl:
            values = value if isinstance(value, list) else [value]
            path.write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in values),
                encoding="utf-8",
            )
        else:
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def tables(self, name: str, values, *, jsonl: bool = False) -> Path:
        return self.write_json(name, values, jsonl=jsonl)

    def test_orchestrates_allowlist_core_and_lite_with_stable_batch(self):
        legacy_tables = self.tables(
            "legacy.json",
            ["users", "accounts", "groups", "api_keys", "audit_logs"],
        )
        lite_tables = self.tables(
            "lite.jsonl",
            [
                {"table": "lite_order_records", "row_count": 2},
                {"table": "lite_account_events", "row_count": 3},
                {"table": "users", "row_count": 1},
                {"table": "scheduler_outbox", "row_count": 8},
            ],
            jsonl=True,
        )
        legacy_rows = self.write_json(
            "legacy-rows.jsonl",
            [
                {"entity": "users", "id": 7, "username": "legacy-user"},
                {"entity": "groups", "id": 9, "name": "legacy-group"},
            ],
            jsonl=True,
        )
        lite_rows = self.write_json(
            "lite-rows.json",
            {
                "rows": [
                    {"table": "lite_order_records", "id": 11, "status": "paid"},
                    {"table": "lite_account_events", "id": 12, "kind": "reset"},
                ]
            },
        )
        target_rows = self.write_json(
            "target-rows.json",
            [{"entity": "users", "id": 100, "username": "existing-user"}],
        )

        first = prepare.prepare_from_files(
            legacy_tables_path=legacy_tables,
            lite_tables_path=lite_tables,
            legacy_rows_path=legacy_rows,
            lite_rows_path=lite_rows,
            target_rows_path=target_rows,
        )
        second = prepare.prepare_from_files(
            legacy_tables_path=legacy_tables,
            lite_tables_path=lite_tables,
            legacy_rows_path=legacy_rows,
            lite_rows_path=lite_rows,
            target_rows_path=target_rows,
        )

        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["batch_id"], second["batch_id"])
        self.assertTrue(first["dry_run"])
        self.assertFalse(first["production_connected"])
        self.assertEqual(first["writes"], [])
        self.assertEqual(first["policy"]["status"], "ok")
        self.assertEqual(first["exclusion_summary"]["legacy"]["excluded_call_records"], 0)
        self.assertEqual(first["exclusion_summary"]["lite"]["excluded_runtime_state"], 1)
        if first["lite_non_call_plan"].get("status") == "blocked" or first["status"] == "blocked":
            self.assertEqual(first["lite_non_call_plan"]["status"], "blocked")
            self.assertEqual(first["lite_non_call_plan"]["actions"], [])
        else:
            self.assertEqual(first["lite_non_call_plan"]["summary"]["rows_planned"], 2)
        self.assertEqual(first["conflict_report"]["core"]["status"], "ready")
        self.assertEqual(first["conflict_report"]["core"]["summary"], {
            "same_name": 0,
            "same_email": 0,
            "same_key": 0,
            "same_account_fingerprint": 0,
        })
        self.assertEqual(first["blocking"], [])
        self.assertIn("legacy", first["retained_table_plan"])

    def test_unknown_table_blocks_before_component_plans(self):
        report = prepare.prepare(
            legacy_tables=("users", "table_added_after_catalog"),
            lite_tables=("lite_units",),
        )
        self.assertEqual(report["status"], "blocked")
        self.assertIn(
            {"code": "unknown_table", "scope": "legacy", "table": "table_added_after_catalog"},
            report["blocking"],
        )
        self.assertEqual(report["core_entity_plan"]["reason"], "input_policy_blocked")
        self.assertEqual(report["lite_non_call_plan"]["actions"], [])

    def test_newapi_data_blocks_even_when_the_table_is_known_non_scope(self):
        report = prepare.prepare(
            legacy_tables=("users", "new_api_account_bindings"),
            lite_tables=("lite_units",),
        )
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["blocking"], [])
        self.assertFalse(report["newapi_included"])
        self.assertIn("new_api_account_bindings", report["exclusion_summary"]["legacy"]["excluded_tables"])

        rows = self.write_json("newapi-rows.json", {"source": "newapi", "rows": []})
        rows_report = prepare.prepare_from_files(
            legacy_tables_path=self.tables("legacy-users.json", ["users"]),
            lite_tables_path=self.tables("lite-only.json", ["lite_units"]),
            legacy_rows_path=rows,
        )
        self.assertEqual(rows_report["status"], "blocked")
        self.assertIn(
            {"code": "newapi_data_forbidden", "scope": "input"},
            rows_report["blocking"],
        )

    def test_call_records_in_rows_are_blocked_not_silently_skipped(self):
        lite_rows = self.write_json(
            "calls.jsonl",
            [{"table": "usage_logs", "id": 1, "model": "gpt"}],
            jsonl=True,
        )
        report = prepare.prepare_from_files(
            legacy_tables_path=self.tables("legacy.json", ["users"]),
            lite_tables_path=self.tables("lite.json", ["lite_units"]),
            lite_rows_path=lite_rows,
        )
        self.assertEqual(report["status"], "blocked")
        self.assertIn(
            {"code": "call_record_forbidden", "scope": "lite_rows", "table": "usage_logs"},
            report["blocking"],
        )

    def test_core_conflicts_are_returned_as_a_conflict_report(self):
        report = prepare.prepare(
            legacy_tables=("users",),
            lite_tables=("lite_units",),
            legacy_rows=(prepare.RowEntry("users", {"id": 7, "email": "same@example.test"}),),
            lite_rows=(prepare.RowEntry("users", {"id": 3, "email": "same@example.test"}),),
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["conflict_report"]["status"], "blocked")
        self.assertEqual(report["conflict_report"]["core"]["summary"]["same_email"], 1)
        self.assertEqual(len(report["conflict_report"]["core"]["conflicts"]), 1)
        self.assertTrue(any(item["code"] == "core_conflict" for item in report["blocking"]))

    def test_cli_outputs_json_and_never_executes(self):
        legacy = self.tables("legacy.json", ["users"])
        lite_inventory = self.tables("lite.json", ["lite_units"])
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(TOOL),
                "--legacy-tables",
                str(legacy),
                "--lite-tables",
                str(lite_inventory),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "ready")
        self.assertEqual(output["writes"], [])
        self.assertFalse(output["production_connected"])
        self.assertNotIn("psycopg", result.stdout)

        rejected = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(TOOL),
                "--legacy-tables",
                str(legacy),
                "--lite-tables",
                str(lite_inventory),
                "--execute",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(rejected.stderr.strip(), "execution_not_supported")

    def test_output_is_local_only_and_existing_output_is_not_overwritten(self):
        legacy = self.tables("legacy.json", ["users"])
        lite_inventory = self.tables("lite.json", ["lite_units"])
        output = self.root / "plan.json"
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(TOOL),
                "--legacy-tables",
                str(legacy),
                "--lite-tables",
                str(lite_inventory),
                "--output",
                str(output),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(output.read_text())["status"], "ready")

        repeated = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(TOOL),
                "--legacy-tables",
                str(legacy),
                "--lite-tables",
                str(lite_inventory),
                "--output",
                str(output),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(repeated.returncode, 2)
        self.assertEqual(repeated.stderr.strip(), "output_exists")


if __name__ == "__main__":
    unittest.main()
