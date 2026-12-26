"""Tests for the core Sub2API entity merge planner."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOOL = HERE / "core_entity_merge.py"
sys.path.insert(0, str(HERE))
import core_entity_merge as planner  # noqa: E402


def row(ident: int, **changes):
    value = {"id": ident}
    value.update(changes)
    return value


def snapshot(*, target=None, legacy=None, lite=None, foreign_keys=None):
    entities = {entity: [] for entity in planner.ENTITIES}
    target = target or {entity: list(rows) for entity, rows in entities.items()}
    legacy = legacy or {entity: list(rows) for entity, rows in entities.items()}
    lite = lite or {entity: list(rows) for entity, rows in entities.items()}
    result = {
        "format": planner.SNAPSHOT_FORMAT,
        "target": target,
        "sources": [
            {"prefix": "legacy", "entities": legacy},
            {"prefix": "lite", "entities": lite},
        ],
    }
    if foreign_keys is not None:
        result["foreign_keys"] = foreign_keys
    return result


class CoreEntityMergeTests(unittest.TestCase):
    def test_safe_rows_get_source_prefixed_old_to_new_mapping_and_batch_is_stable(self):
        value = snapshot(
            target={"users": [row(10)], **{entity: [] for entity in planner.ENTITIES if entity != "users"}},
            legacy={"users": [row(7)], **{entity: [] for entity in planner.ENTITIES if entity != "users"}},
            lite={"users": [row(3)], **{entity: [] for entity in planner.ENTITIES if entity != "users"}},
        )
        first = planner.plan_from_value(value)
        second = planner.plan_from_value(value)
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["batch_id"], second["batch_id"])
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        mappings = {(item["source_prefix"], item["entity"], item["old_id"]): item["new_id"] for item in first["id_mappings"]}
        self.assertEqual(mappings[("legacy", "users", 7)], 11)
        self.assertEqual(mappings[("lite", "users", 3)], 12)
        self.assertFalse(first["automatic_merge"])
        self.assertFalse(first["newapi_included"])

    def test_same_name_email_key_and_account_fingerprint_are_reported_without_guessing(self):
        value = snapshot(
            target={
                "users": [row(1, name="Alice", email="alice@example.test")],
                "api_keys": [row(2, name="key-a", key="secret-key")],
                "accounts": [row(3, name="acct", fingerprint="fingerprint-a")],
                **{entity: [] for entity in ("groups", "proxies", "channels")},
            },
            legacy={
                "users": [row(7, name="Alice", email="alice@example.test")],
                "api_keys": [row(8, name="different", key="secret-key")],
                "accounts": [row(9, name="other", fingerprint="fingerprint-a")],
                **{entity: [] for entity in ("groups", "proxies", "channels")},
            },
            lite={entity: [] for entity in planner.ENTITIES},
        )
        report = planner.plan_from_value(value, batch_id="core-review-1")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["conflict_summary"]["same_name"], 1)
        self.assertEqual(report["conflict_summary"]["same_email"], 1)
        self.assertEqual(report["conflict_summary"]["same_key"], 1)
        self.assertEqual(report["conflict_summary"]["same_account_fingerprint"], 1)
        self.assertTrue(all(item["automatic_merge"] is False for item in report["conflicts"]))
        blocked = [item for item in report["id_mappings"] if item["new_id"] is None]
        self.assertEqual(len(blocked), 3)
        self.assertTrue(all(item["action"] == "manual_review" for item in blocked))
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("alice@example.test", serialized)
        self.assertNotIn("secret-key", serialized)
        self.assertNotIn("fingerprint-a", serialized)

    def test_fk_remaps_use_parent_mapping_and_children_stop_when_parent_conflicts(self):
        base_empty = {entity: [] for entity in planner.ENTITIES}
        legacy = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="stable-group")]
        legacy["accounts"] = [row(3, name="stable-account", group_id=2)]
        legacy["api_keys"] = [row(4, key="stable-key", user_id=5)]
        legacy["users"] = [row(5, name="stable-user")]
        report = planner.plan_from_value(snapshot(
            target=base_empty, legacy=legacy, lite=base_empty,
            foreign_keys={"accounts": {"group_id": "groups"}, "api_keys": {"user_id": "users"}},
        ))
        self.assertEqual(report["status"], "ready")
        remap = {(item["entity"], item["old_id"]): item for item in report["foreign_key_remaps"]}
        group_id = next(item["new_id"] for item in report["id_mappings"] if item["entity"] == "groups")
        account_fk = remap[("accounts", 3)]["foreign_keys"][0]
        self.assertEqual(account_fk["target_entity"], "groups")
        self.assertEqual(account_fk["new_id"], group_id)
        self.assertEqual(account_fk["status"], "planned")

        legacy["groups"][0]["name"] = "duplicate-group"
        target = {entity: [] for entity in planner.ENTITIES}
        target["groups"] = [row(20, name="duplicate-group")]
        blocked = planner.plan_from_value(snapshot(
            target=target, legacy=legacy, lite=base_empty,
            foreign_keys={"accounts": {"group_id": "groups"}, "api_keys": {"user_id": "users"}},
        ))
        self.assertEqual(blocked["status"], "blocked")
        account = next(item for item in blocked["id_mappings"] if item["entity"] == "accounts")
        self.assertEqual(account["action"], "manual_review")
        self.assertEqual(account["reason"], "foreign_key_parent_unresolved")

    def test_newapi_and_unknown_entities_are_rejected(self):
        value = snapshot()
        value["sources"][0]["prefix"] = "other"
        with self.assertRaisesRegex(planner.PlannerError, "source_set_mismatch"):
            planner.plan_from_value(value)
        value = snapshot()
        value["sources"][0]["prefix"] = "newapi"
        with self.assertRaisesRegex(planner.PlannerError, "newapi_data_forbidden"):
            planner.plan_from_value(value)
        value = snapshot()
        value["target"]["usage_logs"] = []
        with self.assertRaisesRegex(planner.PlannerError, "unsupported_entity"):
            planner.plan_from_value(value)
        value = snapshot()
        value["target"]["users"] = [row(1, source="newapi")]
        with self.assertRaisesRegex(planner.PlannerError, "newapi_data_forbidden"):
            planner.plan_from_value(value)
        value = snapshot()
        value["target"]["users"] = [row(1, note="newapi migration")]
        self.assertEqual(planner.plan_from_value(value)["status"], "ready")

    def test_duplicate_source_ids_and_bad_fk_are_rejected_or_blocked(self):
        value = snapshot()
        value["sources"][0]["entities"]["users"] = [row(1), row(1)]
        with self.assertRaisesRegex(planner.PlannerError, "duplicate_source_id"):
            planner.plan_from_value(value)

        empty = {entity: [] for entity in planner.ENTITIES}
        empty["users"] = [row(1)]
        empty["api_keys"] = [row(2, key="k", user_id="not-an-id")]
        report = planner.plan_from_value(snapshot(target={entity: [] for entity in planner.ENTITIES}, legacy=empty, lite={entity: [] for entity in planner.ENTITIES}))
        self.assertEqual(report["status"], "blocked")
        key = next(item for item in report["id_mappings"] if item["entity"] == "api_keys")
        self.assertEqual(key["reason"], "invalid_foreign_key")

    def test_display_names_on_accounts_and_keys_are_not_unique_identity(self):
        empty = {entity: [] for entity in planner.ENTITIES}
        legacy = {entity: [] for entity in planner.ENTITIES}
        legacy["accounts"] = [row(1, name="shared-account"), row(2, name="shared-account")]
        legacy["api_keys"] = [row(3, name="shared-key"), row(4, name="shared-key")]
        report = planner.plan_from_value(snapshot(target=empty, legacy=legacy, lite=empty))
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["conflict_summary"]["same_name"], 0)

    def test_cli_writes_report_and_returns_blocked_status_without_db_access(self):
        value = snapshot()
        value["sources"][0]["entities"]["users"] = [row(1, name="same")]
        value["sources"][1]["entities"]["users"] = [row(2, name="same")]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "snapshot.json"
            report_path = Path(directory) / "report.json"
            source.write_text(json.dumps(value), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-IB", str(TOOL), "--snapshot", str(source), "--report", str(report_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["status"], "blocked")
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["batch_id"], json.loads(result.stdout)["batch_id"])


if __name__ == "__main__":
    unittest.main()
