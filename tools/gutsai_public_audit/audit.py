#!/usr/bin/env python3
"""Audit changed and untracked files before publishing a repository branch."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import subprocess
import sys


PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net", "example.invalid"}
PLACEHOLDER_EMAIL_SUFFIXES = tuple("@" + domain for domain in PLACEHOLDER_DOMAINS)
IMAGE_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
LOG_SUFFIXES = {".log", ".out", ".trace"}
PUBLIC_DEPENDENCY_DOMAINS = {"github.com", "golang.org", "npmjs.com"}
BLOCKING_CATEGORIES = {"bearer_token", "credential_token"}
MAX_FILE_BYTES = 2 * 1024 * 1024

URL_RE = re.compile(r"(?i)\bhttps?://[^\s\])>(}\"']+")
PUBLIC_SUFFIXES = (
    "ai", "app", "au", "biz", "ca", "cc", "cn", "co", "cloud", "com", "de",
    "dev", "edu", "fr", "gg", "gov", "hk", "in", "info", "io", "jp", "kr",
    "ly", "me", "net", "online", "org", "pro", "ru", "sg", "shop", "site",
    "store", "tech", "to", "top", "tv", "tw", "uk", "us", "vip", "wang", "xyz",
)
DOMAIN_RE = re.compile(
    r"(?i)\b(?:[a-z0-9-]+\.)+(?:" + "|".join(PUBLIC_SUFFIXES) + r")\b"
)
LOCAL_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    + "/(?:"
    + "|".join(("Users", "home", "root", "private", "var", "tmp"))
    + r")/[^\s\"'`()<>\]]+"
)
IP_RE = re.compile(r"(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}")
TOKEN_RE = re.compile(
    r"(?i)\b(?:sk|pk|rk)-[A-Za-z0-9]{12,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[0-9A-Za-z-]{12,}"
)
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"private[_-]?key|password)\b\s*[:=]\s*([\"']?)([^\s\"',}]+)"
)


@dataclass(frozen=True)
class Finding:
    category: str
    path: str
    line: int | None
    detail: str


def audit_result(findings: list[Finding]) -> str:
    if any(finding.category in BLOCKING_CATEGORIES for finding in findings):
        return "blocked"
    return "review" if findings else "clear"


def run_git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )
    return result.stdout


def changed_paths(root: Path) -> tuple[list[str], list[str]]:
    tracked: set[str] = set()
    for extra in ((), ("--cached",)):
        tracked.update(
            line
            for line in run_git(
                root, "diff", *extra, "--name-only", "--diff-filter=ACMRTUXB"
            ).splitlines()
            if line
        )
    untracked = [
        line
        for line in run_git(root, "ls-files", "--others", "--exclude-standard").splitlines()
        if line
    ]
    return sorted(tracked), sorted(untracked)


def added_lines(root: Path, path: str, cached: bool) -> list[tuple[int, str]]:
    args = ["diff"]
    if cached:
        args.append("--cached")
    args.extend(("--no-ext-diff", "--no-color", "--unified=0", "--", path))
    diff = run_git(root, *args)
    current_line = None
    result: list[tuple[int, str]] = []
    for line in diff.splitlines():
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))?", line)
            current_line = int(match.group(1)) if match else None
            continue
        if current_line is None or line.startswith("+++"):
            continue
        if line.startswith("+"):
            result.append((current_line, line[1:]))
            current_line += 1
        elif not line.startswith("-"):
            current_line += 1
    return result


def is_placeholder_email(value: str) -> bool:
    value = value.lower()
    return value.endswith(PLACEHOLDER_EMAIL_SUFFIXES)


def is_placeholder_secret(value: str) -> bool:
    value = value.strip("\"'").lower()
    return value in {"", "redacted", "placeholder", "changeme", "example", "none", "null"} \
        or value.startswith("${") \
        or value.startswith("os.getenv(") \
        or value.startswith("process.env.")


def scan_line(path: str, line_no: int | None, line: str) -> list[Finding]:
    findings: list[Finding] = []
    check_bare_domains = Path(path).suffix.lower() in {
        ".conf", ".env", ".ini", ".json", ".md", ".txt", ".toml", ".yaml", ".yml"
    }

    def add(category: str, match: str) -> None:
        detail = match
        if category in {"bearer_token", "credential_token", "secret_assignment"}:
            detail = "[masked]"
        findings.append(Finding(category, path, line_no, detail))

    for match in URL_RE.findall(line):
        add("real_url", match)
    if check_bare_domains:
        for match_obj in DOMAIN_RE.finditer(line):
            match = match_obj.group(0)
            host = match.lower()
            if host in PLACEHOLDER_DOMAINS or host in PUBLIC_DEPENDENCY_DOMAINS:
                continue
            before = line[:match_obj.start()]
            after = line[match_obj.end():]
            before_char = before[-1:] if before else ""
            after_char = after[:1]
            if before_char == ".":
                continue
            if before_char in {"", " ", "\t", "`", "\"", "'", "(", "[", ":"} or after_char in {
                "", " ", "\t", "`", "\"", "'", ")", "]", ",", ":", "/"
            }:
                add("real_domain", match)
    for match in LOCAL_PATH_RE.findall(line):
        add("absolute_local_path", match)
    for match in IP_RE.findall(line):
        octets = match.split(".")
        if all(0 <= int(octet) <= 255 for octet in octets):
            add("ip_address", match)
    for match in EMAIL_RE.findall(line):
        if not is_placeholder_email(match):
            add("customer_email", match)
    for match in BEARER_RE.findall(line):
        add("bearer_token", match)
    for match in TOKEN_RE.findall(line):
        add("credential_token", match)
    for match in SECRET_ASSIGNMENT_RE.finditer(line):
        if not is_placeholder_secret(match.group(2)):
            add("secret_assignment", match.group(0))
    return findings


def scan_file(root: Path, path: str, lines: list[tuple[int, str]] | None) -> list[Finding]:
    full_path = root / path
    findings: list[Finding] = []
    suffix = full_path.suffix.lower()
    if full_path.is_symlink():
        return [Finding("symlink", path, None, "target was not read")]
    if suffix in IMAGE_SUFFIXES:
        findings.append(Finding("image_artifact", path, None, "review before publishing"))
    if suffix in LOG_SUFFIXES or "/logs/" in path.lower() or path.lower().endswith("/logs"):
        findings.append(Finding("sensitive_log_artifact", path, None, "review before publishing"))
    if "__pycache__/" in path or suffix == ".pyc":
        findings.append(Finding("generated_artifact", path, None, "remove before publishing"))
    if not full_path.is_file():
        return findings
    with full_path.open("rb") as handle:
        raw = handle.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        findings.append(Finding("large_artifact", path, None, "content was not scanned"))
        return findings
    if b"\0" in raw:
        if suffix not in IMAGE_SUFFIXES and suffix != ".pyc":
            findings.append(Finding("binary_artifact", path, None, "review before publishing"))
        return findings
    if lines is None:
        lines = list(enumerate(raw.decode("utf-8", "replace").splitlines(), 1))
    for line_no, line in lines:
        findings.extend(scan_line(path, line_no, line))
    return findings


def collect_findings(root: Path) -> tuple[list[Finding], dict[str, int]]:
    tracked, untracked = changed_paths(root)
    findings: list[Finding] = []
    for path in tracked:
        additions = added_lines(root, path, False) + added_lines(root, path, True)
        findings.extend(scan_file(root, path, additions))
    for path in untracked:
        findings.extend(scan_file(root, path, None))
    scope = {"tracked_changed": len(tracked), "untracked": len(untracked)}
    return findings, scope


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--root", type=Path, help="repository root, defaults to git top-level")
    args = parser.parse_args(argv)
    root = args.root.resolve() if args.root else Path(run_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    findings, scope = collect_findings(root)
    payload = {
        "scope": scope,
        "findings": [asdict(finding) for finding in findings],
        "result": audit_result(findings),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"public-audit result={payload['result']} "
            f"tracked_changed={scope['tracked_changed']} untracked={scope['untracked']} "
            f"findings={len(findings)}"
        )
        for finding in findings:
            location = finding.path
            if finding.line is not None:
                location += f":{finding.line}"
            print(f"{finding.category} {location} {finding.detail}")
    return 1 if payload["result"] == "blocked" else 0


if __name__ == "__main__":
    sys.exit(main())
