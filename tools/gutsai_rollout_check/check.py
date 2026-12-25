#!/usr/bin/env python3
"""Read-only, local Unix-socket Docker engine preflight. Standard library only."""

import argparse
import json
import math
import os
import posixpath
import re
import subprocess
import sys


DEFAULT_TIMEOUT = 5.0
MAX_ATTEMPTS = 2
MAX_OUTPUT = 1024 * 1024
CONTEXT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}\Z")
STAGES = ("docker_cli", "context", "endpoint", "daemon")
NEXT_STEPS = (
    "人工确认该 Unix socket 对应一次性隔离引擎，未转发到远端，且未承载生产工作负载。",
    "按 deploy/gutsai/rehearsal.md 单独核验 Compose 配置，显式使用空环境文件，避免读取 .env。",
    "确认 Linux 目标架构和本地 Go 缓存，准备独立临时 fixture、唯一项目名和未占用的测试镜像名。",
    "另行执行文档中的隔离演练，核对 TestComposeSlots 实际运行、通过记录及明确的零退出码。",
    "只清理该次隔离项目并保留证据，另行核验真实切流、WS、迁移和扣账；生产上线仍需明确授权。",
)


class Unavailable(Exception):
    def __init__(self, stage, reason):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason


class InvalidArguments(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Do not echo arbitrary argument values into a machine-readable report.
        raise InvalidArguments()


def report_template():
    return {
        "schema_version": 1,
        "status": "unavailable",
        "read_only": True,
        "local_engine_available": False,
        "production_ready": False,
        "reason": None,
        "checks": {stage: {"status": "not_checked"} for stage in STAGES},
        "attempts": [],
        "next_steps": list(NEXT_STEPS),
        "not_verified": [
            "engine_isolation", "compose_configuration", "fixture_build",
            "synthetic_dual_slot_rehearsal", "real_proxy_cutover",
            "websocket_migration", "database_migration", "billing",
            "production_readiness",
        ],
    }


def local_socket(endpoint):
    """Accept only an unambiguous, absolute Unix socket URI without authority."""
    if not isinstance(endpoint, str) or not endpoint.startswith("unix:///"):
        return False
    if len(endpoint) > 4096 or any(
        not char.isprintable() or char.isspace() or char in "%?#\\"
        for char in endpoint
    ):
        return False
    path = endpoint[len("unix://"):]
    return (
        path != "/" and not path.startswith("//")
        and path == posixpath.normpath(path)
    )


def daemon_environment(environ):
    """Pin transport independently of context changes and inherited overrides."""
    proxies = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    return {
        key: value for key, value in environ.items()
        if (not key.startswith("DOCKER_") or key == "DOCKER_CONFIG")
        and key.lower() not in proxies
    }


class Probe:
    def __init__(self, report, timeout, environ):
        self.report = report
        self.timeout = timeout
        self.environ = environ

    def run(self, stage, *arguments, env=None):
        """Only a missing exit code is retried, once, with an identical command."""
        command = ["docker", *arguments]
        for attempt in range(1, MAX_ATTEMPTS + 1):
            evidence = {"stage": stage, "attempt": attempt, "returncode": None}
            self.report["attempts"].append(evidence)
            try:
                result = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="strict",
                    timeout=self.timeout,
                    check=False,
                    shell=False,
                    env=self.environ if env is None else env,
                )
            except FileNotFoundError:
                evidence["outcome"] = "docker_not_found"
                raise Unavailable(stage, "docker_not_found") from None
            except subprocess.TimeoutExpired:
                evidence["outcome"] = "timeout"
                raise Unavailable(stage, "timeout") from None
            except UnicodeError:
                evidence["outcome"] = "invalid_output"
                raise Unavailable(stage, "invalid_output") from None
            except OSError:
                evidence["outcome"] = "execution_error"
                raise Unavailable(stage, "execution_error") from None

            returncode = getattr(result, "returncode", None)
            if returncode is None:
                evidence["outcome"] = "missing_exit_code"
                if attempt < MAX_ATTEMPTS:
                    continue
                raise Unavailable(stage, "missing_exit_code")
            if type(returncode) is not int:
                evidence["outcome"] = "invalid_exit_code"
                raise Unavailable(stage, "invalid_exit_code")
            evidence["returncode"] = returncode
            if returncode != 0:
                evidence["outcome"] = "command_failed"
                raise Unavailable(stage, "command_failed")
            stdout = getattr(result, "stdout", None)
            if not isinstance(stdout, str) or len(stdout) > MAX_OUTPUT:
                evidence["outcome"] = "invalid_output"
                raise Unavailable(stage, "invalid_output")
            evidence["outcome"] = "completed"
            return stdout


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("non-finite JSON number")


def json_object(text, stage):
    try:
        result = json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
        )
    except (ValueError, RecursionError):
        raise Unavailable(stage, "invalid_json") from None
    if not isinstance(result, dict):
        raise Unavailable(stage, "invalid_json_shape")
    return result


def summary_string(value):
    return (
        isinstance(value, str) and 0 < len(value) <= 128
        and value == value.strip()
        and all(char.isprintable() for char in value)
    )


def check(timeout=DEFAULT_TIMEOUT, environ=None):
    report = report_template()
    if (
        isinstance(timeout, bool) or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout) or not 0 < timeout <= 30
    ):
        report["reason"] = "invalid_arguments"
        return report
    environ = dict(os.environ if environ is None else environ)
    probe = Probe(report, timeout, environ)
    checks = report["checks"]
    try:
        version = probe.run("docker_cli", "--version").strip()
        if (
            not version.startswith("Docker version ") or len(version) > 256
            or not version.isprintable()
        ):
            raise Unavailable("docker_cli", "invalid_cli_output")
        checks["docker_cli"] = {"status": "available", "version": version}

        # Refuse remote DOCKER_HOST even if another override would hide it.
        host_override = environ.get("DOCKER_HOST", "")
        if host_override and not local_socket(host_override):
            raise Unavailable("endpoint", "unsafe_docker_host")
        context_override = environ.get("DOCKER_CONTEXT", "")
        if context_override and not CONTEXT_NAME.fullmatch(context_override):
            raise Unavailable("context", "invalid_context_name")
        context = probe.run("context", "context", "show").strip()
        if not CONTEXT_NAME.fullmatch(context):
            raise Unavailable("context", "invalid_context_name")
        if context_override and context != context_override:
            raise Unavailable("context", "context_mismatch")
        detail = json_object(
            probe.run("context", "context", "inspect", "--format", "{{json .}}", context),
            "context",
        )
        if detail.get("Name") != context:
            raise Unavailable("context", "context_mismatch")
        checks["context"] = {"status": "available", "name": context}
        endpoints = detail.get("Endpoints")
        docker = endpoints.get("docker") if isinstance(endpoints, dict) else None
        endpoint = docker.get("Host") if isinstance(docker, dict) else None
        if not local_socket(endpoint):
            raise Unavailable("endpoint", "unsafe_context_endpoint")
        if host_override and host_override != endpoint:
            raise Unavailable("endpoint", "endpoint_override_mismatch")
        checks["endpoint"] = {"status": "local_unix_socket", "uri": endpoint}

        # Never let a later context switch or DOCKER_CONTEXT redirect this query.
        info = json_object(
            probe.run(
                "daemon", "--host", endpoint, "info", "--format", "{{json .}}",
                env=daemon_environment(environ),
            ),
            "daemon",
        )
        if info.get("ServerErrors") not in (None, []):
            raise Unavailable("daemon", "daemon_reported_errors")
        fields = {"server_version": "ServerVersion", "os_type": "OSType", "architecture": "Architecture"}
        if not all(summary_string(info.get(field)) for field in fields.values()):
            raise Unavailable("daemon", "invalid_daemon_info")
        checks["daemon"] = {
            "status": "available",
            **{label: info[field] for label, field in fields.items()},
        }
    except Unavailable as error:
        checks[error.stage] = {"status": "unavailable", "reason": error.reason}
        report["reason"] = error.reason
        return report

    report["status"] = "local_engine_available"
    report["local_engine_available"] = True
    return report


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT,
        help="per-command timeout in seconds, greater than zero and at most 30 (default 5)",
    )
    try:
        arguments = parser.parse_args(argv)
        report = check(timeout=arguments.timeout)
    except InvalidArguments:
        report = report_template()
        report["reason"] = "invalid_arguments"
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False))
    if report["reason"] == "invalid_arguments":
        return 2
    return 0 if report["local_engine_available"] else 1


if __name__ == "__main__":
    sys.exit(main())
