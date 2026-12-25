"""Tests for the public branch audit rules."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from audit import Finding, audit_result, scan_file, scan_line


class AuditTests(unittest.TestCase):
    def test_synthetic_email_is_allowed(self):
        self.assertEqual(scan_line("fixture.json", 1, "demo@example.invalid"), [])

    def test_public_secret_is_masked_and_blocked(self):
        token = "abcdefghijkl" + "mnop"
        findings = scan_line("fixture.txt", 7, "Authorization: Bearer " + token)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].category, "bearer_token")
        self.assertNotIn("abcdefghijklmnop", findings[0].detail)

    def test_local_path_and_ip_are_blocked(self):
        local_path = "/" + "Users/alice/app"
        ip_address = "203" + ".0.113.7"
        findings = scan_line("fixture.txt", 3, local_path + " " + ip_address)
        self.assertEqual({finding.category for finding in findings}, {"absolute_local_path", "ip_address"})

    def test_generated_files_are_blocked(self):
        findings = scan_file(Path("."), "tools/example/__pycache__/audit.cpython-312.pyc", [])
        self.assertEqual([finding.category for finding in findings], ["generated_artifact"])

    def test_public_references_are_reviewable(self):
        findings = scan_line("guide.md", 1, "https://github.com/example/project")
        self.assertEqual(audit_result(findings), "review")
        self.assertEqual(audit_result([]), "clear")

    def test_credentials_take_precedence_over_review_items(self):
        findings = [Finding("image_artifact", "logo.svg", None, "review"),
                    Finding("credential_token", "config", 1, "[masked]")]
        self.assertEqual(audit_result(findings), "blocked")

    def test_symlink_target_is_not_read(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "link.txt").symlink_to(root / "missing")
            findings = scan_file(root, "link.txt", None)
            self.assertEqual([finding.category for finding in findings], ["symlink"])


if __name__ == "__main__":
    unittest.main()
