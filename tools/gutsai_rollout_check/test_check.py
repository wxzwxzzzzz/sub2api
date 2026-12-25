"""No Docker is used. Every subprocess call is mocked, including CLI tests."""

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "gutsai_rollout_check", Path(__file__).with_name("check.py"),
)
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

SOCKET = "unix:///var/run/docker.sock"
CONTEXT = "rehearsal-local"
DETAIL = {"Name": CONTEXT, "Endpoints": {"docker": {"Host": SOCKET}}}
INFO = {"ServerVersion": "29.1.3", "OSType": "linux", "Architecture": "aarch64"}
PRIVATE = "PRIVATE_CREDENTIAL_SHOULD_NOT_APPEAR"


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


def sequence(detail=None, info=None):
    return [
        completed("Docker version 29.1.3, build abcdef\n"),
        completed(CONTEXT + "\n"),
        completed(json.dumps(DETAIL if detail is None else detail)),
        completed(json.dumps(INFO if info is None else info)),
    ]


class CheckTests(unittest.TestCase):
    def setUp(self):
        # A forgotten fixture fails without falling through to a real subprocess.
        patcher = patch.object(check.subprocess, "run", side_effect=AssertionError("unmocked Docker"))
        self.run = patcher.start()
        self.addCleanup(patcher.stop)

    def probe(self, results=None, environ=None, timeout=check.DEFAULT_TIMEOUT):
        self.run.side_effect = sequence() if results is None else results
        report = check.check(environ={} if environ is None else environ, timeout=timeout)
        self.assertIs(report["production_ready"], False)
        self.assertIs(report["read_only"], True)
        self.assertIn("synthetic_dual_slot_rehearsal", report["not_verified"])
        self.assertIn("production_readiness", report["not_verified"])
        self.assertGreaterEqual(len(report["next_steps"]), 4)
        self.assertNotIn(PRIVATE, json.dumps(report))
        return report

    def unavailable(self, results, reason, stage, calls, environ=None):
        self.run.reset_mock()
        report = self.probe(results, environ=environ)
        self.assertEqual(report["status"], "unavailable")
        self.assertIs(report["local_engine_available"], False)
        self.assertEqual(report["reason"], reason)
        self.assertEqual(report["checks"][stage], {"status": "unavailable", "reason": reason})
        self.assertEqual(self.run.call_count, calls)
        return report

    def assert_no_daemon(self):
        for call in self.run.call_args_list:
            self.assertNotIn("--host", call.args[0])

    def test_local_engine_uses_only_four_read_only_commands(self):
        report = self.probe()
        self.assertEqual(report["status"], "local_engine_available")
        self.assertIs(report["local_engine_available"], True)
        self.assertIsNone(report["reason"])
        self.assertEqual(report["checks"]["endpoint"]["uri"], SOCKET)
        self.assertEqual(report["checks"]["daemon"]["architecture"], "aarch64")
        self.assertEqual([call.args[0] for call in self.run.call_args_list], [
            ["docker", "--version"],
            ["docker", "context", "show"],
            ["docker", "context", "inspect", "--format", "{{json .}}", CONTEXT],
            ["docker", "--host", SOCKET, "info", "--format", "{{json .}}"],
        ])
        for call in self.run.call_args_list:
            self.assertIs(call.kwargs["shell"], False)
            self.assertIs(call.kwargs["check"], False)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["timeout"], 5.0)
            self.assertTrue(call.kwargs["capture_output"])
        self.assertTrue(all(item["returncode"] == 0 for item in report["attempts"]))

    def test_desktop_rootless_and_running_colima_socket_paths_are_allowed(self):
        for socket in (
            "unix:///Users/example/.docker/run/docker.sock",
            "unix:///run/user/1000/docker.sock",
            "unix:///Users/example/.colima/default/docker.sock",
        ):
            with self.subTest(socket=socket):
                detail = copy.deepcopy(DETAIL)
                detail["Endpoints"]["docker"]["Host"] = socket
                report = self.probe(sequence(detail=detail))
                self.assertTrue(report["local_engine_available"])
                self.assertEqual(self.run.call_args.args[0][2], socket)

    def test_remote_and_ambiguous_context_endpoints_never_reach_daemon(self):
        for endpoint in (
            "tcp://127.0.0.1:2375", "tcp://production.example:2376",
            "ssh://user:PRIVATE_CREDENTIAL_SHOULD_NOT_APPEAR@host",
            "npipe:////./pipe/docker_engine", "http://localhost:2375",
            "https://host:2376", "fd://3", "/var/run/docker.sock", "",
            "unix://localhost/var/run/docker.sock", "unix://relative",
            "unix:////host/docker.sock", "unix:///", "unix:///tmp/../docker.sock",
            "unix:///tmp/./docker.sock", "unix:///tmp//docker.sock",
            "unix:///tmp/docker.sock?host=remote", "unix:///tmp/docker.sock#remote",
            "unix:///tmp/%2e%2e/docker.sock", "unix:///tmp/docker.sock\n",
            "unix:///tmp/a b.sock", "unix:///tmp/\\host.sock",
            "unix:///tmp/docker\x00.sock", "UNIX:///var/run/docker.sock",
            "unix:///tmp/" + "a" * 4096, None, 1, [], {},
        ):
            with self.subTest(endpoint=endpoint):
                detail = copy.deepcopy(DETAIL)
                detail["Endpoints"]["docker"]["Host"] = endpoint
                report = self.unavailable(
                    sequence(detail=detail), "unsafe_context_endpoint", "endpoint", 3,
                )
                self.assertEqual(report["checks"]["daemon"]["status"], "not_checked")
                self.assert_no_daemon()

    def test_remote_docker_host_is_rejected_even_with_local_context_override(self):
        for host in ("tcp://localhost:2375", "ssh://prod", "npipe:////pipe/docker_engine"):
            with self.subTest(host=host):
                self.unavailable(
                    sequence(), "unsafe_docker_host", "endpoint", 1,
                    {"DOCKER_HOST": host, "DOCKER_CONTEXT": CONTEXT},
                )
                self.assert_no_daemon()

    def test_conflicting_local_host_override_is_not_silently_ignored(self):
        self.unavailable(
            sequence(), "endpoint_override_mismatch", "endpoint", 3,
            {"DOCKER_HOST": "unix:///tmp/other.sock"},
        )
        self.assert_no_daemon()

    def test_matching_host_is_pinned_and_transport_environment_is_cleaned(self):
        environ = {
            "PATH": "/trusted/bin", "HOME": "/home/example",
            "DOCKER_HOST": SOCKET, "DOCKER_CONTEXT": CONTEXT,
            "DOCKER_TLS_VERIFY": "1", "DOCKER_CERT_PATH": "/unused/cert",
            "DOCKER_TLS": "1", "DOCKER_API_VERSION": "0.0",
            "DOCKER_CUSTOM_HEADERS": PRIVATE, "DOCKER_CONFIG": "/local/docker-config",
            "HTTPS_PROXY": "http://prod", "all_proxy": "http://prod",
            "HTTP_PROXY": "http://prod", "NO_PROXY": "localhost",
        }
        before = dict(environ)
        report = self.probe(environ=environ)
        self.assertTrue(report["local_engine_available"])
        self.assertEqual(environ, before)
        self.assertEqual(self.run.call_args.kwargs["env"], {
            "PATH": "/trusted/bin", "HOME": "/home/example",
            "DOCKER_CONFIG": "/local/docker-config",
        })

    def test_missing_docker_permission_error_and_disappearing_binary(self):
        for error, reason in (
            (FileNotFoundError(PRIVATE), "docker_not_found"),
            (PermissionError(PRIVATE), "execution_error"),
            (OSError(PRIVATE), "execution_error"),
        ):
            with self.subTest(error=type(error).__name__):
                self.unavailable([error], reason, "docker_cli", 1)
                self.assert_no_daemon()
        self.unavailable(sequence()[:3] + [FileNotFoundError(PRIVATE)], "docker_not_found", "daemon", 4)

    def test_timeout_at_every_subprocess_is_unavailable_without_retry(self):
        for index, stage in enumerate(("docker_cli", "context", "context", "daemon")):
            with self.subTest(index=index):
                error = subprocess.TimeoutExpired("docker", 1, output=PRIVATE, stderr=PRIVATE)
                self.unavailable(sequence()[:index] + [error], "timeout", stage, index + 1)

    def test_nonzero_and_signal_exit_never_accept_valid_looking_output(self):
        for index, stage in enumerate(("docker_cli", "context", "context", "daemon")):
            for returncode in (1, 125, -9):
                with self.subTest(index=index, returncode=returncode):
                    results = sequence()
                    results[index].returncode = returncode
                    results[index].stderr = PRIVATE
                    report = self.unavailable(results, "command_failed", stage, index + 1)
                    self.assertEqual(report["attempts"][-1]["returncode"], returncode)

    def test_missing_exit_code_retries_identical_command_once_at_every_stage(self):
        for index in range(4):
            for missing in (None, "absent"):
                with self.subTest(index=index, missing=missing):
                    self.run.reset_mock()
                    results = sequence()
                    first = SimpleNamespace(stdout=PRIVATE, stderr=PRIVATE)
                    if missing is None:
                        first.returncode = None
                    results.insert(index, first)
                    report = self.probe(results)
                    self.assertEqual(report["status"], "local_engine_available")
                    self.assertEqual(self.run.call_count, 5)
                    self.assertEqual(self.run.call_args_list[index], self.run.call_args_list[index + 1])
                    self.assertIsNone(report["attempts"][index]["returncode"])
                    self.assertEqual(report["attempts"][index]["outcome"], "missing_exit_code")

    def test_repeated_missing_exit_code_does_not_parse_or_assume_success(self):
        for index, stage in enumerate(("docker_cli", "context", "context", "daemon")):
            with self.subTest(index=index):
                results = sequence()
                missing = SimpleNamespace(stdout=results[index].stdout, returncode=None)
                report = self.unavailable(
                    results[:index] + [missing, missing], "missing_exit_code", stage, index + 2,
                )
                self.assertEqual([row["returncode"] for row in report["attempts"][-2:]], [None, None])

    def test_retry_followed_by_failure_or_timeout_stays_unavailable(self):
        for result, reason in (
            (completed(json.dumps(INFO), 1, PRIVATE), "command_failed"),
            (subprocess.TimeoutExpired("docker", 1), "timeout"),
        ):
            with self.subTest(reason=reason):
                self.unavailable(
                    sequence()[:3] + [completed(json.dumps(INFO), None), result],
                    reason, "daemon", 5,
                )

    def test_non_integer_exit_code_is_not_zero(self):
        for returncode in (False, True, "0", 0.0):
            with self.subTest(returncode=returncode):
                self.unavailable([completed("Docker version test", returncode)], "invalid_exit_code", "docker_cli", 1)

    def test_invalid_daemon_json_fails_closed_without_echo(self):
        for stdout in (
            PRIVATE, "", "{", "{} trailing", '{"ServerVersion":NaN}',
            '{"ServerVersion":"old","ServerVersion":"new"}',
        ):
            with self.subTest(stdout=stdout[:30]):
                self.unavailable(sequence()[:3] + [completed(stdout)], "invalid_json", "daemon", 4)

    def test_json_recursion_error_is_unavailable_at_context_and_daemon(self):
        # Interpreter recursion limits vary. Simulate the decoder exception.
        with patch.object(check.json, "loads", side_effect=RecursionError):
            self.unavailable(sequence(), "invalid_json", "context", 3)
        results = sequence()
        original = check.json.loads

        def decode(text, **kwargs):
            if text == results[-1].stdout:
                raise RecursionError()
            return original(text, **kwargs)

        with patch.object(check.json, "loads", side_effect=decode):
            self.unavailable(results, "invalid_json", "daemon", 4)

    def test_daemon_json_requires_object_and_service_fields(self):
        for payload in (None, [], "text", True, 0):
            with self.subTest(payload=payload):
                self.unavailable(
                    sequence()[:3] + [completed(json.dumps(payload))],
                    "invalid_json_shape", "daemon", 4,
                )
        for payload in ({}, {"ClientInfo": {"Version": "29.1.3"}}):
            with self.subTest(payload=payload):
                self.unavailable(sequence(info=payload), "invalid_daemon_info", "daemon", 4)
        for field in INFO:
            for value in (None, "", " ", 1, [], "bad\nvalue", "x" * 129):
                with self.subTest(field=field, value=value):
                    payload = dict(INFO, **{field: value})
                    self.unavailable(sequence(info=payload), "invalid_daemon_info", "daemon", 4)

    def test_daemon_reported_errors_override_successful_exit_code(self):
        self.unavailable(
            sequence(info=dict(INFO, ServerErrors=[PRIVATE])),
            "daemon_reported_errors", "daemon", 4,
        )

    def test_no_stale_success_is_reused_on_another_run(self):
        self.assertTrue(self.probe()["local_engine_available"])
        self.unavailable([FileNotFoundError()], "docker_not_found", "docker_cli", 1)

    def test_context_inspection_requires_valid_json_matching_name_and_endpoint(self):
        self.unavailable(
            sequence()[:2] + [completed(PRIVATE)], "invalid_json", "context", 3,
        )
        self.unavailable(
            sequence()[:2] + [completed("[]")], "invalid_json_shape", "context", 3,
        )
        for detail in ({}, dict(DETAIL, Name="other")):
            with self.subTest(detail=detail):
                self.unavailable(sequence(detail=detail), "context_mismatch", "context", 3)
                self.assert_no_daemon()
        for endpoints in (None, {}, [], {"docker": None}, {"docker": {}}, {"docker": "bad"}):
            with self.subTest(endpoints=endpoints):
                self.unavailable(
                    sequence(detail=dict(DETAIL, Endpoints=endpoints)),
                    "unsafe_context_endpoint", "endpoint", 3,
                )
                self.assert_no_daemon()

    def test_context_name_cannot_inject_flags_or_shell(self):
        for name in ("", "--help", "local;docker pull image", "local\nremote", "x" * 129):
            with self.subTest(name=name):
                self.unavailable(
                    sequence()[:1] + [completed(name)], "invalid_context_name", "context", 2,
                )
                self.assert_no_daemon()
        self.unavailable(
            sequence(), "invalid_context_name", "context", 1, {"DOCKER_CONTEXT": "--help"},
        )
        self.unavailable(
            sequence(), "context_mismatch", "context", 2, {"DOCKER_CONTEXT": "another-local"},
        )

    def test_invalid_cli_output_never_reaches_context_or_daemon(self):
        for text in ("", PRIVATE, "Docker version test\nextra", "Docker version " + "x" * 260):
            with self.subTest(text=text):
                self.unavailable([completed(text)], "invalid_cli_output", "docker_cli", 1)

    def test_invalid_stdout_and_decoding_error_are_unavailable(self):
        for stdout in (None, b"Docker version test", "x" * (check.MAX_OUTPUT + 1)):
            with self.subTest(kind=type(stdout).__name__):
                self.unavailable([completed(stdout)], "invalid_output", "docker_cli", 1)
        self.unavailable(
            sequence()[:3] + [UnicodeDecodeError("utf-8", b"\xff", 0, 1, PRIVATE)],
            "invalid_output", "daemon", 4,
        )

    def test_full_daemon_metadata_and_stderr_are_not_echoed(self):
        payload = dict(INFO, Labels=[PRIVATE], RegistryConfig={"secret": PRIVATE})
        results = sequence(info=payload)
        for result in results:
            result.stderr = PRIVATE
        self.assertTrue(self.probe(results)["local_engine_available"])

    def test_custom_timeout_reaches_all_read_only_subprocesses(self):
        self.probe(timeout=0.25)
        self.assertTrue(all(call.kwargs["timeout"] == 0.25 for call in self.run.call_args_list))

    def test_no_application_files_or_dotenv_are_read(self):
        with patch("builtins.open", side_effect=AssertionError("file read")), \
             patch.object(Path, "read_text", side_effect=AssertionError("file read")), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("file read")):
            self.assertTrue(self.probe()["local_engine_available"])

    def invoke(self, argv, results=None):
        self.run.reset_mock()
        self.run.side_effect = sequence() if results is None else results
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {}, clear=True), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = check.main(argv)
        self.assertEqual(stderr.getvalue(), "")
        report = json.loads(stdout.getvalue())
        self.assertIs(report["production_ready"], False)
        self.assertNotIn(PRIVATE, stdout.getvalue())
        return exit_code, report

    def test_cli_exit_codes_success_and_unavailable(self):
        code, report = self.invoke([])
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "local_engine_available")
        for results in (
            [FileNotFoundError()],
            sequence()[:3] + [subprocess.TimeoutExpired("docker", 5)],
            sequence()[:3] + [completed(PRIVATE)],
            sequence()[:3] + [completed(json.dumps(INFO), None)] * 2,
        ):
            with self.subTest(failure=type(results[-1]).__name__):
                code, report = self.invoke([], results)
                self.assertEqual(code, 1)
                self.assertEqual(report["status"], "unavailable")

    def test_cli_invalid_arguments_are_json_and_never_run_docker(self):
        for argv in (
            ["--timeout", "0"], ["--timeout", "-1"], ["--timeout", "31"],
            ["--timeout", "nan"], ["--timeout", "inf"], ["--timeout", "bad"],
            ["--timeout"], ["--build"], ["--context", PRIVATE],
            ["--env-file", ".env"], ["--time", "1"], [PRIVATE],
        ):
            with self.subTest(argv=argv):
                code, report = self.invoke(argv)
                self.assertEqual(code, 2)
                self.assertEqual(report["status"], "unavailable")
                self.assertEqual(report["reason"], "invalid_arguments")
                self.run.assert_not_called()

    def test_invalid_api_timeout_is_rejected_without_docker(self):
        for timeout in (None, False, "1", float("nan"), float("inf"), 0, -1, 31):
            with self.subTest(timeout=timeout):
                self.run.reset_mock()
                report = self.probe(timeout=timeout)
                self.assertEqual(report["reason"], "invalid_arguments")
                self.run.assert_not_called()

    def test_help_does_not_run_docker(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            check.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
