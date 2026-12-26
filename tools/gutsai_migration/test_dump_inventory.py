import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Support both ``python test_dump_inventory.py`` and repository-root unittest
# discovery, where this directory is not automatically placed on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dump_inventory as di


class DumpInventoryTests(unittest.TestCase):
    def make_dumps(self, directory: str) -> tuple[Path, Path]:
        root = Path(directory)
        old = root / "old.dump"
        lite = root / "lite.dump"
        old.write_bytes(b"old dump")
        lite.write_bytes(b"lite dump")
        return old, lite

    def test_parse_toc_and_data_area(self):
        output = """;
; header
2; 3079 17277 EXTENSION - pg_trgm
231; 1259 16495 TABLE public accounts sub2api
232; 1259 16496 TABLE DATA public accounts sub2api
"""
        entries = di.parse_toc(output)
        self.assertEqual(len(entries), 3)
        self.assertEqual(di._table_names_from_toc(entries), [("public", "accounts")])
        self.assertEqual(di._data_kinds(entries), ["TABLE DATA"])

    def test_schema_table_parser_supports_quoted_identifiers(self):
        schema = """
CREATE TABLE public.accounts (
);
CREATE TABLE \"billing\".\"two words\" (
);
CREATE TABLE ONLY public.not_a_match (
);
"""
        self.assertEqual(
            di.parse_schema_tables(schema),
            [("billing", "two words"), ("public", "accounts")],
        )

    def test_analysis_rows_are_loaded_for_legacy_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "analysis.json"
            report.write_text(
                json.dumps({"legacy": {"tables": [{"table": "accounts", "rows": 84}]}, "lite": {"tables": []}}),
                encoding="utf-8",
            )
            counts = di.load_row_counts(report, ["old", "lite"])
            self.assertEqual(counts["old"][("public", "accounts")], 84)
            self.assertEqual(counts["lite"], {})

    def test_inventory_calls_list_and_schema_only_without_database(self):
        with tempfile.TemporaryDirectory() as directory:
            old, lite = self.make_dumps(directory)
            calls = []

            def runner(command, **kwargs):
                calls.append(command)
                if command[1] == "--list":
                    stdout = "1; 1259 10 TABLE public accounts owner\n2; 0 0 TABLE DATA public accounts owner\n"
                else:
                    stdout = "CREATE TABLE public.accounts (\n);\n"
                return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

            report = di.build_report(
                [di.DumpSpec("lite", lite), di.DumpSpec("old", old)],
                pg_restore="/usr/bin/pg_restore",
                runner=runner,
            )
            self.assertEqual(report["dump_count"], 2)
            self.assertEqual(report["dumps"][0]["label"], "lite")
            self.assertTrue(report["dumps"][0]["data_area_exists"])
            self.assertEqual(len(calls), 4)
            self.assertTrue(all("-d" not in call and "--dbname" not in call for call in calls))
            self.assertEqual(calls[0][1:3], ["--list", str(lite)])
            self.assertEqual(calls[1][1:4], ["--schema-only", "--no-owner", "--file=-"])

    def test_sha256_and_render_are_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            old, lite = self.make_dumps(directory)
            expected = hashlib.sha256(lite.read_bytes()).hexdigest()

            def runner(command, **kwargs):
                if command[1] == "--list":
                    stdout = "1; 1259 10 TABLE public accounts owner\n"
                else:
                    stdout = "CREATE TABLE public.accounts (\n);\n"
                return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

            report1 = di.build_report(
                [di.DumpSpec("old", old), di.DumpSpec("lite", lite)],
                pg_restore="pg_restore",
                runner=runner,
            )
            report2 = di.build_report(
                [di.DumpSpec("lite", lite), di.DumpSpec("old", old)],
                pg_restore="pg_restore",
                runner=runner,
            )
            self.assertEqual(report1, report2)
            self.assertEqual(report1["dumps"][0]["sha256"], expected)
            self.assertEqual(di.render_report(report1), di.render_report(report2))

    def test_exactly_two_dumps_and_no_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            old, lite = self.make_dumps(directory)
            with self.assertRaises(di.InventoryError):
                di.parse_dump_specs([f"old={old}"])
            link = Path(directory) / "link.dump"
            link.symlink_to(old)
            with self.assertRaises(di.InventoryError):
                di.parse_dump_specs([f"old={link}", f"lite={lite}"])


if __name__ == "__main__":
    unittest.main()
