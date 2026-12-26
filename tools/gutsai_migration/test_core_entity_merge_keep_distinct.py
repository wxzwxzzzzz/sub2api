import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_entity_merge as merge


class CoreEntityMergeKeepDistinctTests(unittest.TestCase):
    def test_keep_distinct_review_unblocks_same_name_groups_only(self):
        snapshot = {
            "format": merge.SNAPSHOT_FORMAT,
            "target": {entity: [] for entity in merge.ENTITIES},
            "sources": [
                {"prefix": "legacy", "entities": {**{entity: [] for entity in merge.ENTITIES}, "groups": [{"id": 1, "name": "same"}]}},
                {"prefix": "lite", "entities": {**{entity: [] for entity in merge.ENTITIES}, "groups": [{"id": 2, "name": "same"}]}},
            ],
        }
        loaded = merge.load_snapshot(snapshot)
        base = merge.build_plan(loaded)
        self.assertEqual(base["status"], "blocked")
        conflict = base["conflicts"][0]
        review = {
            "format": "gutsai-core-conflict-review-v1",
            "snapshot_fingerprint": loaded.source_fingerprint,
            "status": "ready",
            "conflicts": [{
                "entity": "groups",
                "conflict_kind": "same_name",
                "conflict_digest": conflict["value_sha256"],
                "resolution": {"status": "accepted", "action": "keep_distinct"},
                "records": [
                    {"source_prefix": "legacy", "old_id": 1},
                    {"source_prefix": "lite", "old_id": 2},
                ],
            }],
        }
        plan = merge.build_plan(loaded, conflict_review=review)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(len([x for x in plan["id_mappings"] if x["action"] == "insert"]), 2)
        self.assertEqual(plan["conflicts"][0]["resolution"], "keep_distinct")

    def test_review_must_match_snapshot_and_only_keep_distinct_is_supported(self):
        snapshot = {
            "format": merge.SNAPSHOT_FORMAT,
            "target": {entity: [] for entity in merge.ENTITIES},
            "sources": [
                {"prefix": "legacy", "entities": {**{entity: [] for entity in merge.ENTITIES}, "groups": [{"id": 1, "name": "same"}]}},
                {"prefix": "lite", "entities": {**{entity: [] for entity in merge.ENTITIES}, "groups": [{"id": 2, "name": "other"}]}},
            ],
        }
        loaded = merge.load_snapshot(snapshot)
        with self.assertRaisesRegex(merge.PlannerError, "conflict_review_snapshot_mismatch"):
            merge.build_plan(loaded, conflict_review={"format": "gutsai-core-conflict-review-v1", "snapshot_fingerprint": "x", "status": "ready", "conflicts": []})


if __name__ == "__main__":
    unittest.main()
