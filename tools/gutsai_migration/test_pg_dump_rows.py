import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_dump_rows as pdr


class PgDumpRowsTests(unittest.TestCase):
    def test_insert_parser_handles_null_quotes_escapes_commas_and_parentheses(self):
        sql = r'''INSERT INTO public.accounts (id, name, credentials, extra, deleted_at)
VALUES (7, 'A, (test)', E'{"token":"a\\nb"}', NULL, NULL),
       (8, 'it''s fine', 'literal \\ slash', '{}', NULL);'''
        rows = pdr.parse_insert_rows(sql, expected_table="accounts")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["row"]["id"], 7)
        self.assertEqual(rows[0]["row"]["name"], "A, (test)")
        self.assertEqual(rows[0]["row"]["credentials"], '{"token":"a\\nb"}')
        self.assertIsNone(rows[0]["row"]["extra"])
        self.assertEqual(rows[1]["row"]["name"], "it's fine")
        self.assertEqual(rows[1]["row"]["credentials"], "literal \\\\ slash")

    def test_insert_parser_supports_multiline_statement_and_quoted_identifiers(self):
        sql = 'INSERT INTO "public"."groups" ("id", "name") VALUES\n(1, \'A\'), (2, \'B\');'
        rows = pdr.parse_insert_rows(sql, expected_table="groups")
        self.assertEqual([item["row"] for item in rows], [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}])

    def test_copy_parser_handles_postgres_text_escaping_and_null(self):
        text = r'''COPY public.users (id, username, email, note) FROM stdin;
1	alice	alice@example.test	line\nnext
2	\N	bob@example.test	comma, tab\t value
\.
'''
        rows = pdr.parse_copy_rows(text, expected_table="users")
        self.assertEqual(rows[0]["row"]["id"], "1")
        self.assertEqual(rows[0]["row"]["note"], "line\nnext")
        self.assertIsNone(rows[1]["row"]["username"])
        self.assertEqual(rows[1]["row"]["note"], "comma, tab\t value")

    def test_restore_text_accepts_insert_and_empty_copy(self):
        insert = "INSERT INTO public.channels (id, name) VALUES (1, 'x');"
        rows, mode = pdr.parse_restore_text(insert, expected_table="channels")
        self.assertEqual(mode, "insert")
        self.assertEqual(rows[0]["row"]["name"], "x")
        empty = "COPY public.channels (id, name) FROM stdin;\n\\.\n"
        rows, mode = pdr.parse_restore_text(empty, expected_table="channels")
        self.assertEqual(mode, "copy")
        self.assertEqual(rows, [])

    def _dump(self, directory: str) -> Path:
        path = Path(directory) / "source.dump"
        path.write_bytes(b"custom dump fixture")
        return path

    def _runner(self, calls):
        def run(command, **kwargs):
            calls.append(list(command))
            if command[1] == "--list":
                toc = "\n".join(
                    f"{index}; 1259 {index + 100} TABLE public {table} owner"
                    for index, table in enumerate(pdr.CORE_TABLES, 1)
                )
                return subprocess.CompletedProcess(command, 0, stdout=toc, stderr="")
            if "--column-inserts" in command:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="pg_restore: unrecognized option `--column-inserts'")
            table = next(table for table in pdr.CORE_TABLES if f"--table={table}" in command)
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=f"COPY public.{table} (id, name) FROM stdin;\n1\t{table}\n\\.\n",
                stderr="",
            )
        return run

    def test_snapshot_fallback_sha_and_core_counts_without_database(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = self._dump(directory)
            calls = []
            report = pdr.build_snapshot(
                pdr.DumpSpec("legacy", dump),
                pg_restore="/local/pg_restore",
                runner=self._runner(calls),
            )
            self.assertEqual(report["snapshot_format"], pdr.SNAPSHOT_FORMAT)
            self.assertEqual(report["tables"], {table: 1 for table in pdr.CORE_TABLES})
            self.assertEqual(report["entities"]["accounts"][0]["id"], 1)
            self.assertTrue(all(mode == "copy-fallback:copy" for mode in report["extraction_modes"].values()))
            self.assertEqual(report["dump_sha256"], hashlib.sha256(dump.read_bytes()).hexdigest())
            self.assertEqual(len(calls), 1 + len(pdr.CORE_TABLES) * 2)
            self.assertTrue(all("--dbname" not in call and "--host" not in call for call in calls))

    def test_missing_core_table_blocks_before_data_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = self._dump(directory)
            calls = []

            def runner(command, **kwargs):
                calls.append(list(command))
                if command[1] == "--list":
                    return subprocess.CompletedProcess(command, 0, stdout="1; 1259 2 TABLE public users owner\n", stderr="")
                self.fail("data extraction must not run")

            with self.assertRaises(pdr.ExtractionError) as raised:
                pdr.build_snapshot(pdr.DumpSpec("lite", dump), pg_restore="pg_restore", runner=runner)
            self.assertEqual(raised.exception.code, "required_table_missing")
            self.assertEqual(len(calls), 1)

    def test_dry_run_does_not_extract_or_write_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = self._dump(directory)
            calls = []
            report = pdr.build_snapshot(
                pdr.DumpSpec("legacy", dump),
                pg_restore="pg_restore",
                dry_run=True,
                runner=self._runner(calls),
            )
            self.assertTrue(report["dry_run"])
            self.assertTrue(all(count == 0 for count in report["tables"].values()))
            self.assertEqual(len(calls), 1)

    def test_summary_never_prints_sensitive_row_values(self):
        secret = "TOP_SECRET_SHOULD_NOT_BE_LOGGED"
        report = {
            "format": pdr.TOOL_FORMAT,
            "source": "legacy",
            "dump_sha256": "a" * 64,
            "bytes": 1,
            "tables": {table: 1 for table in pdr.CORE_TABLES},
            "entities": {table: [{"credentials": secret}] for table in pdr.CORE_TABLES},
            "extraction_modes": {table: "copy-fallback:copy" for table in pdr.CORE_TABLES},
            "warnings": [],
            "dry_run": False,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print(json.dumps(pdr._summary(report), sort_keys=True))
        self.assertNotIn(secret, output.getvalue())

    def test_output_and_jsonl_are_private_and_refuse_existing_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = self._dump(directory)
            report = {
                "format": pdr.TOOL_FORMAT,
                "source": "legacy",
                "dump_path": str(dump),
                "entities": {table: [{"id": 1}] for table in pdr.CORE_TABLES},
            }
            output = Path(directory) / "snapshot.json"
            pdr.write_snapshot(report, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(pdr.ExtractionError) as raised:
                pdr.write_snapshot(report, output)
            self.assertEqual(raised.exception.code, "output_exists")

    def test_jsonl_rows_include_table_context_without_printing_values(self):
        with tempfile.TemporaryDirectory() as directory:
            report = {
                "source": "lite",
                "entities": {table: [{"id": 1, "name": table}] for table in pdr.CORE_TABLES},
            }
            target = Path(directory) / "jsonl"
            files = pdr.write_jsonl(report, target)
            self.assertEqual(len(files), len(pdr.CORE_TABLES))
            first = json.loads(Path(files[0]).read_text(encoding="utf-8").splitlines()[0])
            self.assertIn(first["table"], pdr.CORE_SET)
            self.assertEqual(first["row"]["id"], 1)


if __name__ == "__main__":
    unittest.main()
