import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import restore_rehearsal as rr


class RestoreRehearsalTests(unittest.TestCase):
    def test_local_uri_and_unix_socket_are_allowed(self):
        self.assertEqual(rr.validate_connection_dsn("postgresql://localhost/postgres").host, "localhost")
        self.assertEqual(rr.validate_connection_dsn("postgresql:///postgres?host=/tmp/postgres").socket_path, "/tmp/postgres")
        self.assertIsNone(rr.validate_connection_dsn(None, {}).host)

    def test_remote_targets_are_rejected(self):
        with self.assertRaisesRegex(rr.RehearsalError, "localhost"):
            rr.validate_connection_dsn("postgresql://db.example.com/postgres")
        with self.assertRaises(rr.RehearsalError):
            rr.validate_connection_dsn("host=10.0.0.5 dbname=postgres")
        with self.assertRaises(rr.RehearsalError):
            rr.validate_connection_dsn(None, {"PGSERVICE": "production"})

    def test_dump_specs_require_two_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "old.dump"
            second = Path(directory) / "lite.dump"
            first.write_bytes(b"PGDMP")
            second.write_bytes(b"PGDMP")
            specs = rr.parse_dump_specs([f"old={first}", f"lite={second}"])
            self.assertEqual([item.label for item in specs], ["old", "lite"])
            with self.assertRaises(rr.RehearsalError):
                rr.parse_dump_specs([f"old={first}"])

    def test_uri_database_replacement_does_not_change_host(self):
        spec = rr.validate_connection_dsn("postgresql://localhost/postgres?sslmode=disable")
        self.assertEqual(spec.for_database("gutsai_rehearsal_1"), "postgresql://localhost/gutsai_rehearsal_1?sslmode=disable")
        keyword = rr.validate_connection_dsn("host=/tmp/postgres user=postgres dbname=postgres")
        self.assertIn("dbname=gutsai_rehearsal_1", keyword.for_database("gutsai_rehearsal_1"))

    def test_parse_table_counts(self):
        tables = rr.parse_table_counts("public\tusers\t3\napp\tusage_logs\t0\n")
        self.assertEqual(tables, [
            {"schema": "public", "table": "users", "count": 3},
            {"schema": "app", "table": "usage_logs", "count": 0},
        ])

    def test_dry_run_lists_dumps_without_psql(self):
        with tempfile.TemporaryDirectory() as directory:
            dumps = []
            for label in ("old", "lite"):
                path = Path(directory) / f"{label}.dump"
                path.write_bytes(b"PGDMP")
                dumps.append(f"{label}={path}")
            completed = subprocess.CompletedProcess(["pg_restore"], 0, stdout="1; TABLE public users\n", stderr="")
            with patch.object(rr, "_check_tool", return_value="/bin/pg_restore"), patch.object(rr, "_run", return_value=completed) as run:
                exit_code = rr.main(["--dry-run", "--dump", dumps[0], "--dump", dumps[1]])
            self.assertEqual(exit_code, 0)
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(call.args[0][0] == "/bin/pg_restore" for call in run.call_args_list))

    def test_environment_diagnostic_distinguishes_postgres_and_docker(self):
        connection = rr.validate_connection_dsn("postgresql://localhost/postgres")

        def runner(command, **kwargs):
            if command[0] == "/local/psql":
                return subprocess.CompletedProcess(command, 0, stdout="1\n", stderr="")
            return subprocess.CompletedProcess(
                command,
                1,
                stdout="",
                stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
            )

        report = rr.diagnose_environment(
            connection,
            runner=runner,
            platform_name="darwin",
            tool_finder=lambda name: {"psql": "/local/psql", "docker": "/local/docker"}.get(name),
        )
        self.assertEqual(report["postgresql"]["status"], "available")
        self.assertEqual(report["docker"]["code"], "docker_daemon_unavailable")
        self.assertEqual(report["macos_shared_memory"]["code"], "macos_kernel_shared_memory")
        self.assertEqual(report["execution_readiness"], "ready")

    def test_environment_diagnostic_blocks_when_local_postgres_is_unavailable(self):
        connection = rr.validate_connection_dsn("postgresql://localhost/postgres")

        def runner(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="connection refused")

        report = rr.diagnose_environment(
            connection,
            runner=runner,
            platform_name="darwin",
            tool_finder=lambda name: "/local/psql" if name == "psql" else None,
        )
        self.assertEqual(report["postgresql"]["code"], "postgresql_unavailable")
        self.assertEqual(report["execution_readiness"], "blocked")
        self.assertEqual(report["docker"]["code"], "docker_not_found")

    def test_dry_run_can_include_read_only_environment_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            dumps = []
            for label in ("old", "lite"):
                path = Path(directory) / f"{label}.dump"
                path.write_bytes(b"PGDMP")
                dumps.append(f"{label}={path}")
            completed = subprocess.CompletedProcess(["pg_restore"], 0, stdout="1; TABLE public users\n", stderr="")
            diagnostics = {"execution_readiness": "blocked", "postgresql": {"status": "unavailable"}}
            with patch.object(rr, "_check_tool", return_value="/bin/pg_restore"), patch.object(rr, "_run", return_value=completed), patch.object(rr, "diagnose_environment", return_value=diagnostics) as diagnose:
                exit_code = rr.main(["--dry-run", "--diagnose-env", "--dump", dumps[0], "--dump", dumps[1]])
            self.assertEqual(exit_code, 0)
            diagnose.assert_called_once()


if __name__ == "__main__":
    unittest.main()
