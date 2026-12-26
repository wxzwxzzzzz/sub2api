"""Offline tests for the Lite non-call custom-dump row extractor."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pg_dump_non_call_rows as extractor  # noqa: E402


class FakeRunner:
    def __init__(self, outputs: dict[str, str] | None = None):
        self.outputs = outputs or {}
        self.commands: list[list[str]] = []

    def __call__(self, command, **kwargs):
        command = list(command)
        self.commands.append(command)
        if "--list" in command:
            stdout = (
                "1; 1259 100 TABLE public lite_order_records owner\n"
                "2; 1259 101 TABLE public lite_units owner\n"
                "3; 1259 102 TABLE public usage_logs owner\n"
                "4; 1259 103 TABLE public audit_logs owner\n"
            )
        elif "--help" in command:
            stdout = "  --column-inserts        dump data as INSERT commands with column names\n"
        else:
            table_arg = next(value for value in command if value.startswith("--table="))
            table = table_arg.split("=", 1)[1].split(".")[-1]
            stdout = self.outputs.get(
                table,
                f"INSERT INTO public.{table} (id, name, active, note) VALUES (1, 'A''s', TRUE, NULL);\n",
            )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")


class PgDumpNonCallRowsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.dump = self.root / "lite.dump"
        self.dump.write_bytes(b"not-a-real-dump-for-mocked-pg-restore")
        self.addCleanup(self.temp.cleanup)

    def test_parser_handles_column_inserts_without_evaluating_sql(self):
        sql = (
            "SET standard_conforming_strings = on;\n"
            "INSERT INTO public.lite_units (id, name, active, count, note) "
            "VALUES (7, E'line\\nnext', FALSE, 1.25, NULL);\n"
            "SELECT pg_catalog.setval('lite_units_id_seq', 7, true);\n"
        )
        rows = extractor.parse_insert_rows(sql, expected_table="lite_units")
        self.assertEqual(rows, [{
            "table": "lite_units",
            "row": {"id": 7, "name": "line\nnext", "active": False, "count": 1.25, "note": None},
        }])

    def test_default_dry_run_skips_call_and_runtime_tables(self):
        runner = FakeRunner()
        manifest = extractor.extract_rows(self.dump, dry_run=True, pg_restore="pg_restore", runner=runner)
        self.assertEqual(manifest["status"], "dry_run")
        self.assertEqual(manifest["selected_tables"], ["lite_order_records", "lite_units"])
        skipped = {(item["table"], item["category"]) for item in manifest["skipped_tables"]}
        self.assertIn(("usage_logs", "exclude_call_records"), skipped)
        self.assertIn(("audit_logs", "exclude_runtime_state"), skipped)
        self.assertEqual(len(runner.commands), 1)
        self.assertIn("--list", runner.commands[0])

    def test_explicit_whitelist_rejects_excluded_table(self):
        with self.assertRaisesRegex(extractor.DumpRowsError, "table_not_migratable"):
            extractor.extract_rows(
                self.dump,
                tables=["usage_logs"],
                dry_run=True,
                pg_restore="pg_restore",
                runner=FakeRunner(),
            )

    def test_unknown_table_in_dump_blocks_even_without_whitelist(self):
        runner = FakeRunner()
        runner.outputs = {}

        def unknown_list(command, **kwargs):
            runner.commands.append(list(command))
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="1; 1259 100 TABLE public table_added_after_catalog owner\n",
                stderr="",
            )

        with self.assertRaisesRegex(extractor.DumpRowsError, "unknown_table"):
            extractor.extract_rows(self.dump, dry_run=True, pg_restore="pg_restore", runner=unknown_list)

    def test_extracts_jsonl_and_manifest_with_global_row_limit(self):
        runner = FakeRunner(
            {
                "lite_order_records": (
                    "INSERT INTO public.lite_order_records (id, status) VALUES (1, 'paid');\n"
                    "INSERT INTO public.lite_order_records (id, status) VALUES (2, 'paid');\n"
                ),
                "lite_units": "INSERT INTO public.lite_units (id, name) VALUES (9, 'unit');\n",
            }
        )
        output = self.root / "rows.jsonl"
        manifest_path = self.root / "manifest.json"
        report = extractor.extract_rows(
            self.dump,
            tables=["lite_order_records", "lite_units"],
            row_limit=2,
            output=output,
            manifest=manifest_path,
            pg_restore="pg_restore",
            runner=runner,
        )
        records = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["row"]["id"], 1)
        self.assertEqual(report["rows_seen"], 2)
        self.assertEqual(report["rows_written"], 2)
        self.assertEqual(json.loads(manifest_path.read_text())["rows_written"], 2)
        extract_commands = [command for command in runner.commands if "--data-only" in command]
        self.assertEqual(len(extract_commands), 1)
        self.assertNotIn("--dbname", " ".join(extract_commands[0]))
        self.assertIn("--column-inserts", extract_commands[0])

    def test_pg17_copy_fallback_is_still_offline_and_jsonl_compatible(self):
        runner = FakeRunner()

        def copy_runner(command, **kwargs):
            command = list(command)
            runner.commands.append(command)
            if "--list" in command:
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="1; 1259 100 TABLE public lite_units owner\n",
                    stderr="",
                )
            if "--help" in command:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    "COPY public.lite_units (id, name, active) FROM stdin;\n"
                    "7\tunit\\tname\tt\n"
                    "\\N\tsecond\tf\n"
                    "\\.\n"
                ),
                stderr="",
            )

        output = self.root / "copy-rows.jsonl"
        report = extractor.extract_rows(
            self.dump,
            tables=["lite_units"],
            output=output,
            pg_restore="pg_restore",
            runner=copy_runner,
        )
        records = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(report["restore_output_format"], "copy_text_fallback")
        self.assertEqual(records[0]["row"], {"id": "7", "name": "unit\tname", "active": True})
        self.assertEqual(records[1]["row"], {"id": None, "name": "second", "active": False})

    def test_dry_run_does_not_create_output_or_connect(self):
        output = self.root / "not-created.jsonl"
        manifest_path = self.root / "manifest.json"
        report = extractor.extract_rows(
            self.dump,
            dry_run=True,
            output=output,
            manifest=manifest_path,
            pg_restore="pg_restore",
            runner=FakeRunner(),
        )
        self.assertFalse(output.exists())
        self.assertTrue(manifest_path.exists())
        self.assertFalse(report["database_connected"])
        self.assertFalse(report["dump_modified"])

    def test_cli_requires_an_output_for_non_dry_run(self):
        result = subprocess.run(
            [sys.executable, "-IB", str(HERE / "pg_dump_non_call_rows.py"), "--dump", str(self.dump)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("output_required", result.stderr)


if __name__ == "__main__":
    unittest.main()
