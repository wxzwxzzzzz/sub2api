"""Black-box tests for the offline, stdout-only migration report."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
CLI = HERE / "preflight.py"
FIXTURES = HERE / "fixtures"


class PreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lite, self.core = self.root / "lite", self.root / "core"
        self.lite.mkdir()
        self.core.mkdir()
        for folder in (self.lite, self.core):
            (folder / "001_base.sql").write_bytes(b"SELECT 1;\n")
        self.snapshot = self.root / "aggregate.json"
        self.valid = json.loads((FIXTURES / "synthetic.json").read_bytes())

    def invoke(self, code, *args):
        result = subprocess.run(
            [sys.executable, "-IB", str(CLI), *map(str, args)],
            cwd=self.root,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, code, result.stderr[:100])
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(str(self.root).encode(), result.stdout)
        self.assertNotIn(b"PRIVATE_FIXTURE", result.stdout)
        data = json.loads(result.stdout)
        self.assertIs(data["static_only"], True)
        self.assertIs(data["migration_ready"], False)
        return data

    def check_dirs(self, code, *args):
        return self.invoke(code, "--lite", self.lite, "--core", self.core, *args)

    def check_snapshot(self, code, **values):
        requested_attestation = values.pop("attestation", {})
        data = {**self.valid, **values}
        if data["kind"] == "redacted":
            data["attestation"] = {
                "source_snapshot_verified": True,
                "original_ids_verified": True,
                "time_watermarks_verified": True,
                "amount_usage_reconciled": True,
                "settlements_resolved": True,
            }
            data["attestation"].update(requested_attestation)
        self.snapshot.write_text(json.dumps(data), encoding="utf-8")
        return self.check_dirs(code, "--snapshot", self.snapshot)

    def test_same_catalog_without_snapshot_is_static_only_and_deterministic(self):
        (self.lite / "README.md").write_text("ignored", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        report = self.check_dirs(0)
        self.assertEqual(report, self.check_dirs(0))
        self.assertEqual(report["snapshot"], "not_provided")
        self.assertEqual(report["status"], "no_static_findings")
        self.assertEqual(report["reasons"], [])
        self.assertEqual(report["counts"]["identical"], 1)
        self.assertEqual(report["catalog_sha256"]["lite"], report["catalog_sha256"]["core"])
        self.assertEqual(
            report["files"]["identical"][0]["sha256"],
            hashlib.sha256(b"SELECT 1;\n").hexdigest(),
        )
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_same_filename_different_raw_bytes_block_even_with_good_summary(self):
        (self.core / "001_base.sql").write_bytes(b"SELECT 1;\r\n")
        result = self.check_snapshot(1)
        self.assertEqual(result["reasons"], ["different"])
        row = result["files"]["different"][0]
        self.assertEqual(row["filename"], "001_base.sql")
        self.assertNotEqual(row["lite_sha256"], row["core_sha256"])
        self.assertEqual(result["counts"]["identical"], 0)

    def test_reused_number_never_merges_names_or_changes_the_counts(self):
        for name in ("001_extra.sql", "001b_index_notx.sql", "005a_history.sql"):
            (self.lite / name).write_bytes(b"-- PRIVATE_FIXTURE\nSELECT 2;")
        (self.core / "001_other.sql").write_bytes(b"SELECT 3;")
        (self.core / "006_only.sql").write_bytes(b"SELECT 4;")
        data = self.check_dirs(1)
        counts = data["counts"]
        self.assertEqual((counts["lite"], counts["core"]), (4, 3))
        self.assertEqual((counts["identical"], counts["different"]), (1, 0))
        self.assertEqual((counts["lite_only"], counts["core_only"]), (3, 2))
        self.assertEqual(counts["same_number_different_names"], 1)
        self.assertEqual(counts["both_have_unmatched_names"], 1)
        hint = data["files"]["same_number_different_names"][0]
        self.assertEqual(hint["lite"], ["001_base.sql", "001_extra.sql", "001b_index_notx.sql"])
        self.assertEqual(hint["core"], ["001_base.sql", "001_other.sql"])
        self.assertEqual(set(data["reasons"]), {"lite_only", "core_only"})

    def test_multiple_identical_names_for_one_number_are_not_conflicts(self):
        for folder in (self.lite, self.core):
            (folder / "001_second.sql").write_bytes(b"SELECT 2;")
        data = self.check_dirs(0)
        self.assertEqual(data["counts"]["identical"], 2)
        self.assertEqual(data["files"]["same_number_different_names"], [])

    def test_equal_bytes_under_new_names_do_not_authorize_a_rename(self):
        (self.lite / "002_old.sql").write_bytes(b"SELECT 2;")
        for name in ("004_new.sql", "005_another.sql"):
            (self.core / name).write_bytes(b"SELECT 2;")
        report = self.check_dirs(1)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["counts"]["possible_renames"], 1)
        self.assertEqual(
            report["files"]["possible_renames"][0]["core"],
            ["004_new.sql", "005_another.sql"],
        )
        self.assertEqual(report["counts"]["core_only"], 2)

    def test_public_examples_block_on_catalog_difference_even_in_summary_mode(self):
        result = self.invoke(
            1, "--lite", FIXTURES / "lite", "--core", FIXTURES / "core",
            "--snapshot", FIXTURES / "synthetic.json", "--summary",
        )
        self.assertEqual(result["counts"]["both_have_unmatched_names"], 1)
        self.assertEqual(result["snapshot"], "checked")
        self.assertNotIn("files", result)

    def test_clean_aggregate_is_still_not_approval(self):
        for kind in ("synthetic", "redacted"):
            report = self.check_snapshot(0, kind=kind, lite_writers=0, core_writers=1)
            self.assertEqual(report["reasons"], [])
            self.assertEqual(report["snapshot"], "checked")

    def test_aggregate_findings_all_survive_a_sql_difference(self):
        (self.lite / "002_private.sql").write_bytes(b"SELECT 2;")
        result = self.check_snapshot(
            1, distinct_billing_events=3, fingerprint_conflicts=1,
            pending_settlements=1, core_writers=1, writer_fencing_verified=False,
            rollback_read_verified=False, rollback_write_verified=False,
        )
        self.assertEqual(
            set(result["reasons"]),
            {"lite_only", "duplicate_billing_events", "billing_fingerprint_conflicts",
             "unresolved_settlements", "multiple_writers", "writer_fencing_unverified",
             "rollback_read_unverified", "rollback_write_unverified"},
        )

    def test_empty_sample_and_missing_or_duplicate_writers_are_not_clean(self):
        for fields, reason in (
            ({"billing_events": 0, "distinct_billing_events": 0}, "no_billing_sample"),
            ({"lite_writers": 0}, "no_active_writer"),
            ({"lite_writers": 2}, "multiple_writers"),
            ({"core_writers": 1}, "multiple_writers"),
            ({"rollback_read_verified": False}, "rollback_read_unverified"),
            ({"rollback_write_verified": False}, "rollback_write_unverified"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.check_snapshot(1, **fields)["reasons"], [reason])

    def test_rejects_unknown_fields_bad_types_and_impossible_counts_without_echo(self):
        for values in (
            {"kind": "PRIVATE_FIXTURE"}, {"schema_version": True}, {"schema_version": 2},
            {"extra": "PRIVATE_FIXTURE"}, {"lite_writers": True}, {"core_writers": -1},
            {"pending_settlements": 1.5}, {"pending_settlements": 1 << 63},
            {"rollback_read_verified": 1}, {"distinct_billing_events": 5},
        ):
            with self.subTest(field=next(iter(values))):
                data = self.check_snapshot(2, **values)
                self.assertEqual(data["status"], "invalid_input")
                self.assertNotIn("files", data)

    def test_bad_json_duplicate_missing_and_oversized_fields_fail_closed(self):
        for body in (
            b"PRIVATE_FIXTURE", b"[]", b"{}", b'{"kind":"synthetic","kind":"redacted"}',
            b" " * 16385, b"\xff", b'{"PRIVATE_FIXTURE":"PRIVATE_FIXTURE"}',
        ):
            self.snapshot.write_bytes(body)
            self.assertEqual(self.check_dirs(2, "--snapshot", self.snapshot)["status"], "invalid_input")

    def test_rejects_missing_directory_blank_sql_and_empty_catalog(self):
        self.invoke(2, "--lite", self.root / "PRIVATE_FIXTURE", "--core", self.core)
        path = self.lite / "001_base.sql"
        path.write_bytes(b"\n \t")
        self.assertEqual(self.check_dirs(2)["reasons"], ["empty_sql_file"])
        path.unlink()
        self.assertEqual(self.check_dirs(2)["reasons"], ["empty_sql_directory"])

    def test_rejects_symlinks_and_non_regular_inputs(self):
        alias = self.lite / "002_alias.sql"
        try:
            alias.symlink_to(self.core / "001_base.sql")
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not supported on this host")
        self.assertEqual(self.check_dirs(2)["reasons"], ["not_regular_file"])
        alias.unlink()
        alias.mkdir()
        self.assertEqual(self.check_dirs(2)["reasons"], ["not_regular_file"])
        self.snapshot.symlink_to(FIXTURES / "synthetic.json")
        alias.rmdir()
        self.assertEqual(self.check_dirs(2, "--snapshot", self.snapshot)["reasons"], ["not_regular_file"])

    def test_usage_error_does_not_echo_arguments(self):
        self.assertEqual(self.invoke(2, "--PRIVATE_FIXTURE")["reasons"], ["invalid_arguments"])

    def test_catalog_only_result_remains_static_and_reports_missing_snapshot(self):
        report = self.check_dirs(0)
        self.assertEqual(report["status"], "no_static_findings")
        self.assertEqual(report["reasons"], [])
        self.assertEqual(report["snapshot"], "not_provided")
        self.assertIs(report["migration_ready"], False)

    def test_redacted_snapshot_requires_verified_source_contract(self):
        for field, reason in (
            ("source_snapshot_verified", "source_not_connected"),
            ("original_ids_verified", "original_ids_unverified"),
            ("time_watermarks_verified", "time_watermarks_unverified"),
            ("amount_usage_reconciled", "amount_usage_unverified"),
            ("settlements_resolved", "unresolved_settlements"),
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    self.check_snapshot(1, kind="redacted", **{
                        "attestation": {field: False},
                    })["reasons"],
                    [reason],
                )


if __name__ == "__main__":
    unittest.main()
