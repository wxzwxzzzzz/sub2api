"""Tests for the offline Lite non-call merge plan generator."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOL = HERE / "lite_non_call_merge.py"
sys.path.insert(0, str(HERE))
import lite_non_call_merge as merge  # noqa: E402


class LiteNonCallMergeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write_json(self, name: str, value, *, jsonl: bool = False) -> Path:
        path = self.root / name
        if jsonl:
            values = value if isinstance(value, list) else [value]
            path.write_text("".join(json.dumps(item) + "\n" for item in values), encoding="utf-8")
        else:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_inventory_keeps_lite_history_and_excludes_call_runtime_tables(self):
        inventory = merge.parse_table_inventory(
            {
                "tables": [
                    {"name": "lite_account_events", "row_count": 22444},
                    {"name": "lite_quota_samples", "row_count": 19430},
                    {"name": "lite_delivery_items", "row_count": 7},
                    {"name": "procurement_prices", "row_count": 135036},
                    "lite_order_records",
                    "lite_units",
                    "usage_logs",
                    "request_call_logs",
                    "queue_jobs",
                    "runtime_state",
                    "user_sessions",
                    "users",
                ]
            }
        )
        plan = merge.build_plan(inventory=inventory)
        retained = {item["target_table"] for item in plan["table_actions"]}
        self.assertEqual(
            retained,
            {
                "lite_account_events",
                "lite_delivery_items",
                "lite_order_records",
                "lite_quota_samples",
                "lite_units",
                "procurement_prices",
            },
        )
        skipped = {(item["table"], item["reason"]) for item in plan["skipped"]}
        self.assertIn(("usage_logs", "default_non_call_exclusion"), skipped)
        self.assertIn(("request_call_logs", "default_non_call_exclusion"), skipped)
        self.assertIn(("users", "not_lite_specific"), skipped)
        self.assertEqual(plan["writes"], [])
        self.assertTrue(plan["dry_run"])
        self.assertFalse(plan["production_connected"])

    def test_rows_generate_stable_upserts_and_mappings(self):
        rows = merge.parse_rows(
            [
                {"table": "lite_order_records", "id": 7, "status": "paid", "amount": "100"},
                {"table": "lite_order_records", "row": {"id": 7, "status": "paid", "amount": "100"}},
                {"table": "lite_account_events", "row": {"event_id": "evt-1", "kind": "reset"}},
            ]
        )
        plan = merge.build_plan(rows=rows)
        self.assertEqual(plan["summary"]["rows_seen"], 3)
        self.assertEqual(plan["summary"]["rows_planned"], 2)
        self.assertEqual(plan["summary"]["rows_deduplicated"], 1)
        actions = plan["row_actions"]
        self.assertEqual(actions[0]["target_table"], "lite_account_events")
        self.assertEqual(actions[1]["match"]["source_id"], "id=7")
        self.assertEqual(actions[1]["on_conflict"], "update_if_hash_diff")
        self.assertEqual(len(plan["mappings"]), 2)
        self.assertEqual(actions, sorted(actions, key=lambda item: item["idempotency_key"]))

    def test_unknown_and_excluded_rows_are_not_planned(self):
        rows = merge.parse_rows(
            [
                {"table": "usage_logs", "id": 1, "amount": "3"},
                {"table": "users", "id": 2, "username": "not imported here"},
                {"table": "lite_delivery_items", "id": 3, "sku": "A"},
            ]
        )
        plan = merge.build_plan(rows=rows)
        self.assertEqual(plan["summary"]["rows_planned"], 1)
        self.assertEqual(plan["row_actions"][0]["target_table"], "lite_delivery_items")
        self.assertEqual(plan["summary"]["tables_excluded"], 1)

    def test_conflicting_duplicate_identity_fails_closed(self):
        rows = merge.parse_rows(
            [
                {"table": "lite_order_records", "id": 7, "status": "paid"},
                {"table": "lite_order_records", "id": 7, "status": "refunded"},
            ]
        )
        with self.assertRaisesRegex(merge.LiteMergeError, "conflicting_duplicate_row"):
            merge.build_plan(rows=rows)

    def test_hash_fallback_is_deterministic_for_rows_without_id(self):
        left = merge.parse_rows([{"table": "lite_activity", "kind": "login", "at": "2026-01-01"}])
        right = merge.parse_rows([{"table": "lite_activity", "at": "2026-01-01", "kind": "login"}])
        plan_left = merge.build_plan(rows=left)
        plan_right = merge.build_plan(rows=right)
        self.assertEqual(plan_left["row_actions"], plan_right["row_actions"])
        self.assertTrue(plan_left["row_actions"][0]["match"]["source_id"].startswith("sha256="))

    def test_input_loaders_accept_inventory_jsonl_and_rows_json(self):
        inventory_path = self.write_json(
            "inventory.jsonl",
            [
                {"table": "procurement_storefronts", "row_count": 3},
                {"table": "lite_authorizations", "row_count": 2},
            ],
            jsonl=True,
        )
        rows_path = self.write_json(
            "rows.json",
            {"rows": [{"table": "lite_authorizations", "id": 9, "scope": "account"}]},
        )
        plan = merge.plan_from_files(inventory_path=inventory_path, rows_path=rows_path)
        self.assertEqual(plan["summary"]["tables_retained"], 2)
        self.assertEqual(plan["summary"]["rows_planned"], 1)

    def test_cli_is_offline_and_execute_is_explicitly_rejected(self):
        inventory_path = self.write_json("inventory.json", ["lite_units", "usage_logs"])
        result = subprocess.run(
            [sys.executable, "-IB", str(TOOL), "--inventory", str(inventory_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertEqual(output["writes"], [])
        self.assertTrue(output["read_only"])
        self.assertNotIn("psycopg", result.stdout)

        rejected = subprocess.run(
            [sys.executable, "-IB", str(TOOL), "--inventory", str(inventory_path), "--execute"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(rejected.stderr.strip(), "execution_not_supported")

    def test_cli_can_write_only_a_local_plan_file(self):
        inventory_path = self.write_json("inventory.json", ["lite_units"])
        output_path = self.root / "plan.json"
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(TOOL),
                "--inventory",
                str(inventory_path),
                "--output",
                str(output_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(output_path.read_text())["summary"]["tables_retained"], 1)


if __name__ == "__main__":
    unittest.main()
