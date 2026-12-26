import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import non_call_allowlist as policy


class NonCallAllowlistTests(unittest.TestCase):
    def test_required_domains_are_retained(self):
        retained = {
            "users",
            "accounts",
            "auth_identities",
            "openai_siwc_credentials",
            "proxies",
            "api_keys",
            "groups",
            "channels",
            "upstream_channels",
            "lite_quota_samples",
            "lite_order_records",
            "lite_delivery_items",
            "procurement_prices",
        }
        for table in retained:
            with self.subTest(table=table):
                self.assertEqual(policy.classify_table(table), "retain")
                self.assertTrue(policy.is_migratable(table))

    def test_call_records_and_runtime_state_are_never_migratable(self):
        for table in (
            "usage_logs",
            "usage_billing_dedup",
            "usage_dashboard_daily",
            "video_tasks",
        ):
            with self.subTest(table=table):
                self.assertEqual(policy.classify_table(table), "exclude_call_records")
                self.assertFalse(policy.is_migratable(table))
        for table in (
            "audit_logs",
            "scheduler_outbox",
            "channel_monitor_v2_metrics_1m",
            "openai_session_export_tasks",
        ):
            with self.subTest(table=table):
                self.assertEqual(policy.classify_table(table), "exclude_runtime_state")
                self.assertFalse(policy.is_migratable(table))

    def test_real_source_catalog_has_no_unknown_tables(self):
        report = policy.build_report()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(set(report["sources"]), {"legacy", "lite"})
        for source, item in report["sources"].items():
            self.assertEqual(item["unknown_tables"], [], source)
            self.assertEqual(sum(item["counts"].values()), len(item["observed_tables"]))
        self.assertEqual(len(report["sources"]["legacy"]["observed_tables"]), 326)
        self.assertEqual(len(report["sources"]["lite"]["observed_tables"]), 139)

    def test_target_gap_is_reported_without_changing_decision(self):
        report = policy.build_report(
            {"legacy": ["public.users", "public.usage_logs"], "lite": ["lite_quota_samples"]},
            target_tables=["users", "usage_logs"],
        )
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["sources"]["legacy"]["retained_missing_from_target"], [])
        self.assertEqual(
            report["sources"]["lite"]["retained_missing_from_target"],
            ["lite_quota_samples"],
        )

    def test_unknown_table_blocks_report(self):
        report = policy.build_report({"legacy": ["users", "table_added_after_catalog"]})
        self.assertEqual(report["status"], "blocked_unknown_tables")
        self.assertEqual(report["sources"]["legacy"]["unknown_tables"], ["table_added_after_catalog"])
        self.assertFalse(policy.is_migratable("table_added_after_catalog"))

    def test_table_file_parser_accepts_inventory_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tables.tsv"
            path.write_text("3\npublic.users\t49\naccounts\t15\n# ignored\n", encoding="utf-8")
            self.assertEqual(policy.parse_table_file(path), ("accounts", "users"))

    def test_report_is_json_serialisable_and_text_rendered(self):
        report = policy.build_report({"legacy": ["users", "usage_logs"]})
        encoded = json.dumps(report, ensure_ascii=False)
        self.assertIn('"exclude_call_records"', encoded)
        text = policy.render_text(report)
        self.assertIn("format: gutsai-non-call-allowlist-v1", text)
        self.assertIn("exclude_call_records: 1", text)
        self.assertIn("usage_logs_retained: false", text)

    def test_cli_json_and_text_output(self):
        for output_format in ("json", "text"):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = policy.main(["--format", output_format])
            self.assertEqual(result, 0)
            if output_format == "json":
                self.assertEqual(json.loads(output.getvalue())["status"], "ok")
            else:
                self.assertIn("status: ok", output.getvalue())


if __name__ == "__main__":
    unittest.main()
