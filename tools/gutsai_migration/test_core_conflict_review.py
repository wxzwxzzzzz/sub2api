"""Tests for the read-only, secret-safe core group conflict report."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOL = HERE / "core_conflict_review.py"
sys.path.insert(0, str(HERE))
import core_conflict_review as review  # noqa: E402
import core_entity_merge as planner  # noqa: E402


def row(ident: int, **changes):
    value = {"id": ident}
    value.update(changes)
    return value


def snapshot(*, target=None, legacy=None, lite=None):
    empty = {entity: [] for entity in planner.ENTITIES}
    return {
        "format": planner.SNAPSHOT_FORMAT,
        "target": target if target is not None else {entity: list(rows) for entity, rows in empty.items()},
        "sources": [
            {"prefix": "legacy", "entities": legacy if legacy is not None else {entity: [] for entity in planner.ENTITIES}},
            {"prefix": "lite", "entities": lite if lite is not None else {entity: [] for entity in planner.ENTITIES}},
        ],
    }


class CoreConflictReviewTests(unittest.TestCase):
    def test_same_name_report_is_blocked_and_contains_only_stable_summaries(self):
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="Stable Group", description="legacy")]
        lite["groups"] = [row(7, name=" stable   group ", description="lite")]
        legacy["api_keys"] = [row(20, id_token="DO_NOT_PRINT", group_id=2), row(21, key="sk-super-secret", group_id=2)]
        lite["api_keys"] = [row(30, key="sk-lite-secret", group_id=7)]
        legacy["accounts"] = [row(40, group_id=2)]
        lite["channels"] = [row(50, group_id=7)]

        report = review.build_report(snapshot(legacy=legacy, lite=lite))
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["automatic_merge"])
        self.assertEqual(report["summary"]["conflicts_total"], 1)
        conflict = report["conflicts"][0]
        self.assertEqual(conflict["conflict_kind"], "same_name")
        self.assertEqual(conflict["name"], "stable group")
        self.assertEqual(conflict["source_record_count"], 2)
        self.assertEqual(conflict["source_counts"], {"legacy": 1, "lite": 1})
        self.assertEqual(conflict["associated_totals"], {"accounts": 1, "api_keys": 3, "channels": 1})
        self.assertEqual(conflict["recommendation"], "保留为独立分组")
        self.assertEqual(conflict["resolution"], {"action": None, "status": "blocked"})
        serialized = json.dumps(report, ensure_ascii=False)
        for secret in ("DO_NOT_PRINT", "sk-super-secret", "sk-lite-secret"):
            self.assertNotIn(secret, serialized)
        for record in conflict["records"]:
            self.assertNotIn("row", record)
            self.assertRegex(record["record_sha256"], r"^[0-9a-f]{64}$")

    def test_same_hash_conflict_is_reported_when_names_differ(self):
        common = {"description": "same", "status": "active", "rate_multiplier": "1.0"}
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="First", **common)]
        lite["groups"] = [row(7, name="Second", **common)]
        report = review.build_report(snapshot(legacy=legacy, lite=lite))
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["summary"]["conflicts_total"], 1)
        self.assertEqual(report["summary"]["conflict_kinds"]["same_hash"], 1)
        conflict = report["conflicts"][0]
        self.assertEqual(conflict["conflict_kind"], "same_hash")
        self.assertEqual(conflict["source_record_count"], 2)
        self.assertRegex(conflict["conflict_digest"], r"^[0-9a-f]{64}$")

    def test_explicit_keep_distinct_and_skip_resolve_without_merging(self):
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="same")]
        lite["groups"] = [row(7, name="SAME")]
        blocked = review.build_report(snapshot(legacy=legacy, lite=lite))
        conflict_id = blocked["conflicts"][0]["conflict_id"]
        resolved = review.build_report(snapshot(legacy=legacy, lite=lite), {
            "format": review.RESOLUTION_FORMAT,
            "resolutions": [{"conflict_id": conflict_id, "action": "keep_distinct"}],
        })
        self.assertEqual(resolved["status"], "ready")
        self.assertEqual(resolved["conflicts"][0]["resolution"]["action"], "keep_distinct")
        self.assertFalse(resolved["automatic_merge"])

        skipped = review.build_report(snapshot(legacy=legacy, lite=lite), {
            conflict_id: "skip",
        })
        self.assertEqual(skipped["status"], "ready")
        self.assertEqual(skipped["conflicts"][0]["resolution"]["action"], "skip")

    def test_merge_requires_target_and_complete_evidence(self):
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="same")]
        lite["groups"] = [row(7, name="SAME")]
        base = review.build_report(snapshot(legacy=legacy, lite=lite))
        conflict = base["conflicts"][0]
        conflict_id = conflict["conflict_id"]
        with self.assertRaisesRegex(review.ReviewError, "merge_evidence_required"):
            review.build_report(snapshot(legacy=legacy, lite=lite), {
                "resolutions": [{
                    "conflict_id": conflict_id,
                    "action": "merge_into",
                    "target": {"source_prefix": "legacy", "old_id": 2},
                }],
            })
        evidence = {
            "basis": "operator verified identical business group",
            "reviewed_by": "operator",
            "record_hashes": sorted(record["record_sha256"] for record in conflict["records"]),
        }
        accepted = review.build_report(snapshot(legacy=legacy, lite=lite), {
            "resolutions": [{
                "conflict_id": conflict_id,
                "action": "merge_into",
                "target": {"source_prefix": "legacy", "old_id": 2},
                "evidence": evidence,
            }],
        })
        self.assertEqual(accepted["status"], "ready")
        self.assertEqual(accepted["conflicts"][0]["resolution"]["target"], {"source_prefix": "legacy", "old_id": 2})
        self.assertFalse(accepted["automatic_merge"])

    def test_cli_default_snapshot_exit_code_is_blocked_and_report_file_is_deterministic(self):
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="same")]
        lite["groups"] = [row(7, name="SAME")]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot_path = root / "snapshot.json"
            report_path = root / "report.json"
            snapshot_path.write_text(json.dumps(snapshot(legacy=legacy, lite=lite)), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-IB", str(TOOL), "--snapshot", str(snapshot_path), "--report", str(report_path)],
                cwd=HERE, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            self.assertEqual(json.loads(proc.stdout), json.loads(report_path.read_text(encoding="utf-8")))
            self.assertEqual(json.loads(proc.stdout)["status"], "blocked")
            self.assertEqual(report_path.read_bytes(), report_path.read_bytes())

    def test_invalid_or_unknown_resolution_is_rejected(self):
        legacy = {entity: [] for entity in planner.ENTITIES}
        lite = {entity: [] for entity in planner.ENTITIES}
        legacy["groups"] = [row(2, name="same")]
        lite["groups"] = [row(7, name="SAME")]
        with self.assertRaisesRegex(review.ReviewError, "unknown_conflict_id"):
            review.build_report(snapshot(legacy=legacy, lite=lite), {"unknown": "keep_distinct"})
        with self.assertRaisesRegex(review.ReviewError, "invalid_resolution_action"):
            report = review.build_report(snapshot(legacy=legacy, lite=lite))
            review.build_report(snapshot(legacy=legacy, lite=lite), {
                report["conflicts"][0]["conflict_id"]: "automatic_merge",
            })


if __name__ == "__main__":
    unittest.main()
