"""A disposable, socket-only PostgreSQL cluster for synthetic rehearsals."""

import os
from pathlib import Path
import re
import signal
import shutil
import stat
import subprocess
import tempfile
import time


class LabError(RuntimeError):
    """Only fixed diagnostic codes are exposed, never SQL, paths or source rows."""


class Postgres:
    """Own one fresh cluster. There is deliberately no DSN or host argument."""

    def __init__(self):
        self.server = None

    def __enter__(self):
        executable = shutil.which("initdb")
        if not executable:
            raise LabError("initdb_required")
        self.bin = Path(executable).resolve().parent
        if any(not (self.bin / name).is_file() for name in ("postgres", "psql")):
            raise LabError("matching_postgres_and_psql_required")
        self.private = tempfile.TemporaryDirectory(prefix="history-pg-")
        self.root = Path(self.private.name).resolve()
        self.data = self.root / "data"
        self.socket = self.root / "s"
        self.env = {"PATH": os.defpath, "LC_ALL": "C", "HOME": str(self.root),
                    "TMPDIR": str(self.root), "TZ": "UTC"}
        try:
            self.socket.mkdir(mode=0o700)
            if len(os.fsencode(self.socket)) > 86 or stat.S_IMODE(self.root.stat().st_mode) != 0o700:
                raise LabError("short_private_temp_directory_required")
            self._start()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _start(self):
        setup = subprocess.run(
            [self.bin / "initdb", "-D", self.data, "-U", "fixture_owner", "--locale=C",
             "--encoding=UTF8", "--auth-local=trust", "--auth-host=reject", "--no-sync"],
            cwd=self.root, env=self.env, capture_output=True, timeout=30,
        )
        if setup.returncode:
            raise LabError("initdb_failed")
        self.server = subprocess.Popen(
            [self.bin / "postgres", "-D", self.data, "-h", "", "-k", self.socket,
             "-p", "5432", "-c", "unix_socket_permissions=0700", "-c", "shared_buffers=16MB",
             "-c", "max_connections=10", "-c", "work_mem=2MB", "-c", "jit=off",
             "-c", "cluster_name=synthetic_history", "-c", "log_min_messages=panic",
             "-c", "log_min_error_statement=panic", "-c", "autovacuum=off"],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self.server.poll() is not None:
                raise LabError("postgres_stopped")
            if (self.socket / ".s.PGSQL.5432").is_socket():
                try:
                    paths = self._execute(
                        "SELECT current_setting('data_directory'), current_setting('unix_socket_directories'),"
                        " current_setting('listen_addresses')='', inet_server_addr() IS NULL,"
                        " current_setting('server_version_num');", "postgres"
                    ).split("|")
                except LabError:
                    time.sleep(0.05)
                    continue
                if paths[:4] != [str(self.data), str(self.socket), "t", "t"] or len(paths) != 5:
                    raise LabError("unexpected_cluster_identity")
                self.version = int(paths[4])
                self._execute("CREATE DATABASE history_fixture;", "postgres")
                self.sql(Path(__file__).with_name("archive.sql").read_text(encoding="utf-8"))
                return
            time.sleep(0.05)
        raise LabError("postgres_start_timeout")

    def _execute(self, statement, database):
        if (self.server is None or self.server.poll() is not None
                or not (self.socket / ".s.PGSQL.5432").is_socket()
                or database not in ("postgres", "history_fixture")):
            raise LabError("no_owned_cluster")
        proc = subprocess.run(
            [self.bin / "psql", "-XAtqw", "-h", self.socket, "-p", "5432", "-U", "fixture_owner",
             "-d", database, "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose"],
            cwd=self.root, env=self.env, input=statement, text=True, capture_output=True, timeout=15,
        )
        if proc.returncode:
            match = re.search(r"ERROR:\s+([A-Z0-9]{5}):", proc.stderr)
            raise LabError("sql_" + (match[1] if match else "unavailable"))
        return proc.stdout.strip()

    def sql(self, statement):
        return self._execute(statement, "history_fixture")

    def __exit__(self, *_):
        if self.server is not None and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                # Never use pg_ctl, a port or a PID file to select another server.
                self.server.send_signal(signal.SIGINT)  # PostgreSQL fast shutdown
                self.server.wait(timeout=8)
        self.private.cleanup()
