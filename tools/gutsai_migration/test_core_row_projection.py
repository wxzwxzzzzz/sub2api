"""Tests for the fail-closed core row projection tool."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOOL = HERE / "core_row_projection.py"
sys.path.insert(0, str(HERE))
import core_row_projection as projection  # noqa: E402


def column(name, type_name="text", *, nullable=True, default=None):
    return {"name": name, "type": type_name, "nullable": nullable, "default": default}


def audit_report(*, source_columns, target_columns, differences=None, source="legacy", table="users"):
    comparison = {
        "source_columns": source_columns,
        "target_columns": target_columns,
        "differences": differences or [],
        "source_only": sorted(set(item["name"] for item in source_columns) - set(item["name"] for item in target_columns)),
        "target_only": sorted(set(item["name"] for item in target_columns) - set(item["name"] for item in source_columns)),
    }
    tables = {}
    for name in projection.CORE_TABLES:
        empty = {"source_columns": [], "target_columns": [], "differences": []}
        tables[name] = {"legacy": dict(empty), "lite": dict(empty)}
    # Keep the synthetic schema usable for either source.  The test that
    # exercises a source-specific report can still pass a distinct report or
    # inspect the selected source entry directly.
    tables[table]["legacy"] = dict(comparison)
    tables[table]["lite"] = dict(comparison)
    # The tool requires all core tables but only uses the selected source/table.
    return {"format": projection.AUDIT_FORMAT, "tables": tables}


class CoreRowProjectionTests(unittest.TestCase):
    def test_copies_only_target_columns_and_audits_source_only_fields(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("email"), column("legacy_flag", "boolean")],
            target_columns=[column("id", "int8", nullable=False), column("email")],
        )
        result = projection.project_row(
            {"id": 7, "email": "a@example.test", "legacy_flag": True},
            source="legacy", table="users", audit_report=report,
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["projected_row"], {"email": "a@example.test", "id": 7})
        item = next(item for item in result["audit"] if item["column"] == "legacy_flag")
        self.assertEqual(item["code"], "source_column_dropped")
        self.assertTrue(item["value_present"])
        self.assertNotIn("a@example.test", json.dumps(result["audit"]))

    def test_default_difference_requires_explicit_policy(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("platform", default="'openai'")],
            target_columns=[column("id", "int8", nullable=False), column("platform", default="'anthropic'")],
            differences=[{"column": "platform", "differences": {"default": {"source": "'openai'", "target": "'anthropic'"}}}],
            table="groups",
        )
        blocked = projection.project_row(
            {"id": 1, "platform": "openai"}, source="lite", table="groups", audit_report=report,
        )
        self.assertEqual(blocked["status"], "blocked")
        self.assertIsNone(blocked["projected_row"])
        self.assertEqual(blocked["blocking"][0]["code"], "default_difference_requires_policy")

        preserved = projection.project_row(
            {"id": 1, "platform": "openai"}, source="lite", table="groups", audit_report=report,
            default_policies={"groups.platform": "preserve_source"},
        )
        self.assertEqual(preserved["status"], "ready")
        self.assertEqual(preserved["projected_row"]["platform"], "openai")

        target_default = projection.project_row(
            {"id": 1, "platform": "openai"}, source="lite", table="groups", audit_report=report,
            default_policies={"groups.platform": "target_default"},
        )
        self.assertEqual(target_default["status"], "ready")
        self.assertNotIn("platform", target_default["projected_row"])
        self.assertTrue(any(item["policy"] == "target_default" for item in target_default["audit"]))

    def test_missing_source_value_cannot_claim_to_preserve_source_default(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("totp_secret_encrypted", default=None)],
            target_columns=[column("id", "int8", nullable=False), column("totp_secret_encrypted", default="''")],
            differences=[{"column": "totp_secret_encrypted", "differences": {"default": {"source": None, "target": "''"}}}],
            table="users",
        )
        result = projection.project_row(
            {"id": 1}, source="legacy", table="users", audit_report=report,
            default_policies={"users.totp_secret_encrypted": "preserve_source"},
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["blocking"][0]["code"], "source_default_unmaterialized")

    def test_overlong_api_key_fails_closed_without_truncation(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("key", "varchar(128)", nullable=False)],
            target_columns=[column("id", "int8", nullable=False), column("key", "varchar(64)", nullable=False)],
            table="api_keys",
        )
        secret = "x" * 65
        result = projection.project_row(
            {"id": 2, "key": secret}, source="legacy", table="api_keys", audit_report=report,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["projected_row"])
        self.assertEqual(result["blocking"][0]["code"], "api_key_exceeds_target_length")
        self.assertEqual(result["blocking"][0]["actual_length"], 65)
        self.assertNotIn(secret, json.dumps(result))

    def test_batch_is_fail_closed_and_newapi_is_forbidden(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("key", "varchar(128)", nullable=False)],
            target_columns=[column("id", "int8", nullable=False), column("key", "varchar(64)", nullable=False)],
            table="api_keys",
        )
        result = projection.project_rows(
            [{"id": 1, "key": "ok"}, {"id": 2, "key": "z" * 65}],
            source="legacy", table="api_keys", audit_report=report,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["blocking_row_count"], 1)

        bad = dict(report)
        bad["origin"] = "New API"
        with self.assertRaisesRegex(projection.ProjectionError, "newapi_data_forbidden"):
            projection.project_row({"id": 1, "key": "ok"}, source="legacy", table="api_keys", audit_report=bad)

    def test_current_audit_report_accepts_known_fields_and_blocks_long_key(self):
        path = Path("/private/tmp/gutsai-schema-mapping-audit.json")
        if not path.exists():
            self.skipTest("current local audit report is not available")
        report = projection.load_audit_report(path)
        user = projection.project_row(
            {
                "id": 1,
                "email": "user@example.test",
                "password_hash": "hash",
                "totp_enabled_at": None,
                "totp_secret_encrypted": None,
                "unknown_legacy_field": True,
            },
            source="legacy", table="users", audit_report=report,
            default_policies={
                "users.totp_enabled_at": "preserve_source",
                "users.totp_secret_encrypted": "preserve_source",
            },
        )
        self.assertEqual(user["status"], "ready")
        self.assertIn("email", user["projected_row"])
        key = projection.project_row(
            {"id": 2, "key": "k" * 65}, source="legacy", table="api_keys", audit_report=report,
            default_policies={"api_keys.ip_blacklist": "target_default", "api_keys.ip_whitelist": "target_default"},
        )
        self.assertEqual(key["status"], "blocked")

    def test_cli_writes_json_report_and_returns_blocked_status(self):
        report = audit_report(
            source_columns=[column("id", "int8", nullable=False), column("key", "varchar(128)", nullable=False)],
            target_columns=[column("id", "int8", nullable=False), column("key", "varchar(64)", nullable=False)],
            table="api_keys",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audit_path = root / "audit.json"
            rows_path = root / "rows.json"
            out_path = root / "projection.json"
            audit_path.write_text(json.dumps(report), encoding="utf-8")
            rows_path.write_text(json.dumps([{"id": 1, "key": "q" * 65}]), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-IB", str(TOOL), "--audit-report", str(audit_path), "--source", "legacy",
                 "--table", "api_keys", "--rows", str(rows_path), "--report", str(out_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(out_path.read_text(encoding="utf-8"))["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
