"""Dual-source acceptance tests. Only bundled synthetic rows and isolated test files."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import dual_history as history


HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "fixtures" / "dual"
CLI = HERE / "dual_history.py"
START = "2024-01-01T00:00:00Z"
END = "2024-01-05T00:00:00Z"
REVISION = "a" * 40


class DualHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "history.sqlite"
        self.manifest_file = self.root / "manifest.json"
        self.manifest = json.loads((SAMPLES / "manifest.json").read_bytes())
        self.paths = {}
        for name in ("legacy", "lite"):
            path = self.root / f"{name}.jsonl"
            path.write_bytes((SAMPLES / path.name).read_bytes())
            self.paths[name] = path

    def rows(self, source):
        return [json.loads(line) for line in self.paths[source].read_bytes().splitlines()]

    def write_rows(self, source, rows):
        body = b"".join(
            (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode()
            for row in rows
        )
        self.paths[source].write_bytes(body)
        self.manifest["sources"][source]["sha256"] = sha256(body).hexdigest()

    def arguments(self, action, *args):
        self.manifest_file.write_text(json.dumps(self.manifest, sort_keys=True), encoding="utf-8")
        return [
            action, "--archive", str(self.archive), "--manifest", str(self.manifest_file), *args,
        ]

    def build_args(self, start=START, end=END, revision=REVISION):
        return self.arguments(
            "build", "--legacy", str(self.paths["legacy"]), "--lite", str(self.paths["lite"]),
            "--lite-revision", revision, "--start", start, "--end", end,
        )

    def build(self, **options):
        return history.execute(self.build_args(**options))

    def query(self, kind, *args):
        return history.execute(self.arguments("query", "--kind", kind, *args))

    def rejected(self, reason):
        with self.assertRaisesRegex(history.Rejected, f"^{reason}$"):
            self.build()
        self.assertFalse(self.archive.exists())
        self.assertEqual(list(self.root.glob(".dual-history-*")), [])

    def cli(self, args, code=0):
        proc = subprocess.run(
            [sys.executable, "-IB", str(CLI), *args],
            capture_output=True, cwd=self.root, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, code)
        self.assertNotIn(str(self.root), proc.stdout + proc.stderr)
        self.assertNotIn("PRIVATE_FIXTURE", proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertIs(data["history_only"], True)
        self.assertIs(data["migration_ready"], False)
        return data

    def test_real_cli_build_verify_and_read_only_repeat(self):
        result = self.cli(self.build_args())
        self.assertEqual(result["result"], "created")
        self.assertEqual(result["source_events"], {"legacy": 4, "lite": 4})
        self.assertEqual((result["linked_events"], result["canonical_events"]), (2, 6))
        original = self.archive.read_bytes()
        self.assertEqual(self.cli(self.build_args())["result"], "unchanged")
        verified = self.cli(self.arguments("verify"))
        self.assertEqual(verified["canonical_days"], self.manifest["canonical_days"])
        self.assertEqual(verified["canonical_days"][2]["usage"]["count"], 0)
        self.assertEqual(verified["canonical_days"][1]["payment"]["CNY"]["pay_amount_e2"], 14100)
        self.assertEqual(verified["canonical_days"][0]["payment"]["USD"]["pay_amount_e2"], 1000)
        result = self.cli(self.arguments("query", "--kind", "payment"))
        self.assertEqual([item["archive_id"] for item in result["items"]],
                         ["legacy/payment/2", "legacy/payment/1"])
        self.assertEqual(self.archive.read_bytes(), original)
        with closing(sqlite3.connect(self.archive)) as db:
            tables = db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name").fetchall()
            self.assertEqual(tables, [("entries",), ("seal",)])

    def test_equal_id_is_scoped_and_only_proven_overlap_collapses(self):
        self.build()
        page = self.query("usage", "--limit", "2")
        self.assertEqual(page["view"], "canonical")
        self.assertEqual(page["next_offset"], 2)
        next_page = self.query("usage", "--limit", "2", "--offset", "2")
        self.assertIsNone(next_page["next_offset"])
        both = page["items"] + next_page["items"]
        self.assertEqual([row["archive_id"] for row in both], [
            "legacy/usage/2", "legacy/usage/1", "lite/usage/1", "lite/usage/2",
        ])
        # Equal event time AND equal cost, metrics and references. A distinct event key survives.
        self.assertEqual(both[1]["record"]["at"], both[2]["record"]["at"])
        self.assertNotEqual(both[1]["record"]["event_key"], both[2]["record"]["event_key"])
        self.assertEqual(both[1]["linked_archive_id"], "lite/usage/9")
        self.assertEqual(both[1]["references"]["group"], "legacy/group/1")
        self.assertEqual(both[2]["references"]["account"], "lite/account/7")
        source = self.query("usage", "--source", "lite", "--old-id", "9")
        self.assertEqual(source["view"], "source")
        self.assertEqual(source["items"][0]["linked_archive_id"], "legacy/usage/1")
        self.assertEqual(self.query("group", "--source", "lite", "--old-id", "7")["items"][0]["archive_id"],
                         "lite/group/7")
        self.assertEqual(self.query("usage", "--offset", "100")["items"], [])

    def test_half_open_query_range_uses_microseconds(self):
        self.build()
        start = "2024-01-02T06:00:00.123456Z"
        items = self.query("usage", "--start", start, "--end", "2024-01-02T06:00:00.123457Z")
        self.assertEqual(len(items["items"]), 2)
        self.assertEqual(len(self.query("usage", "--end", start)["items"]), 1)

    def test_query_rejects_ambiguous_or_out_of_bounds_filters(self):
        self.build()
        for argv in (("--old-id", "1"), ("--limit", "0"), ("--limit", "101"),
                     ("--source", "other"), ("--offset", "-1"), ("--start", END, "--end", START)):
            with self.subTest(argv=argv), self.assertRaises(history.Rejected):
                self.query("usage", *argv)

    def test_missing_source_or_day_is_not_silently_empty(self):
        self.manifest["sources"]["lite"]["days"].pop(1)
        self.rejected("day_gap")
        del self.manifest["sources"]["legacy"]
        self.rejected("unexpected_fields")

    def test_empty_source_rejected_even_if_its_inventory_is_present(self):
        self.write_rows("lite", [r for r in self.rows("lite") if r["kind"] not in history.FACTS])
        self.rejected("missing_source_data")

    def test_sub_day_hole_blocks_even_when_day_buckets_are_present(self):
        self.manifest["sources"]["legacy"]["end"] = "2024-01-02T03:59:59.999999Z"
        self.manifest["sources"]["lite"]["start"] = "2024-01-02T04:00:00Z"
        self.rejected("coverage_gap")

    def test_time_boundary_and_version_are_pinned_independently(self):
        for kwargs, reason in (
            ({"start": "2024-01-01T01:00:00Z"}, "expected_range_mismatch"),
            ({"end": "2024-01-06T00:00:00Z"}, "expected_range_mismatch"),
            ({"revision": "b" * 40}, "wrong_source_version"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(history.Rejected, reason):
                self.build(**kwargs)
        self.manifest["sources"]["legacy"]["version"] = "unknown"
        self.rejected("wrong_source_version")

    def test_event_at_exclusive_end_rejected_without_publishing(self):
        rows = self.rows("lite")
        rows[3]["at"] = END
        self.write_rows("lite", rows)
        self.rejected("event_outside_source_range")

    def test_changed_hash_and_unmapped_associations_block(self):
        rows = self.rows("lite")
        self.paths["lite"].write_bytes(self.paths["lite"].read_bytes() + b" ")
        self.rejected("invalid_json")
        self.write_rows("lite", rows)
        self.manifest["sources"]["lite"]["sha256"] = "f" * 64
        self.rejected("source_hash_mismatch")
        rows[3]["account_id"] = 1  # only the OTHER source has this resource
        self.write_rows("lite", rows)
        self.rejected("unmapped_reference")
        rows[3]["subject_id"] = 1
        self.write_rows("lite", rows)
        self.rejected("key_owner_mismatch")

    def test_duplicate_source_primary_key_and_duplicate_event_key_are_not_counted(self):
        original = self.rows("legacy")
        for replacement in ({}, {"old_id": 333}, {"event_key": "b" * 64}):
            self.write_rows("legacy", [*original, {**original[0], **replacement}])
            self.rejected("duplicate_identity_or_event")

    def test_cross_source_claim_requires_exact_bilateral_link(self):
        original = deepcopy(self.manifest["links"])
        self.manifest["links"].pop()
        self.rejected("unverified_overlap")
        self.manifest["links"] = deepcopy(original)
        self.manifest["links"][0]["lite_id"] = 1
        self.rejected("unverified_overlap")
        self.manifest["links"] = original + [dict(original[0])]
        self.rejected("duplicate_link")
        self.manifest["links"] = original + [
            {"kind": "usage", "event_key": "d" * 64, "legacy_id": 30, "lite_id": 30}
        ]
        self.rejected("unmatched_link")

    def test_matching_link_with_disagreeing_model_time_or_identity_is_a_conflict(self):
        original = self.rows("lite")
        for index, key, value in (
            (0, "model_ref", "c" * 64),
            (0, "at", "2024-01-02T06:00:00.123457Z"),
            (0, "input_tokens", 9),
            (0, "actual_cost_e10", 9001),
            (1, "status", "REFUNDED"),
            (1, "pay_amount_e2", 14101),
            (4, "ref", "d" * 64),
        ):
            with self.subTest(field=key):
                changed = deepcopy(original)
                changed[index][key] = value
                tally_bucket = None
                if key in history.TOKENS or key in history.COSTS:
                    tally_bucket = ("usage", key)
                elif key in history.AMOUNTS:
                    tally_bucket = ("payment", changed[index]["currency"], key)
                if tally_bucket:
                    day = changed[index]["at"][:10]
                    for target in (
                        next(item for item in self.manifest["sources"]["lite"]["days"]
                             if item["day"] == day),
                        next(item for item in self.manifest["canonical_days"] if item["day"] == day),
                    ):
                        if tally_bucket[0] == "usage":
                            target["usage"][tally_bucket[1]] += 1
                        else:
                            target["payment"][tally_bucket[1]][tally_bucket[2]] += 1
                self.write_rows("lite", changed)
                self.rejected("linked_fact_conflict")
                if tally_bucket:
                    for target in (
                        next(item for item in self.manifest["sources"]["lite"]["days"]
                             if item["day"] == day),
                        next(item for item in self.manifest["canonical_days"] if item["day"] == day),
                    ):
                        if tally_bucket[0] == "usage":
                            target["usage"][tally_bucket[1]] -= 1
                        else:
                            target["payment"][tally_bucket[1]][tally_bucket[2]] -= 1

    def test_pending_historical_orders_are_preserved_without_replay(self):
        originals = {source: self.rows(source) for source in ("legacy", "lite")}
        for status in ("PENDING", "RECHARGING", "REFUND_REQUESTED", "REFUNDING", "REFUND_PENDING"):
            with self.subTest(status=status):
                for source, original in originals.items():
                    rows = deepcopy(original)
                    for row in rows:
                        if row["kind"] == "payment":
                            row["status"] = status
                    self.write_rows(source, rows)
                self.assertEqual(self.build()["result"], "created")
                records = self.query("payment")["items"]
                self.assertEqual(len(records), 2)
                self.assertTrue(all(row["record"]["status"] == status for row in records))
                self.assertEqual(self.build()["result"], "unchanged")
                self.archive.unlink()

    def test_source_event_key_cannot_be_reused_across_fact_types(self):
        rows = self.rows("legacy")
        rows[1]["event_key"] = rows[0]["event_key"]
        self.write_rows("legacy", rows)
        self.rejected("duplicate_event_key")

    def test_redacted_manifest_requires_source_identity_watermarks_and_settlement_attestation(self):
        self.manifest["classification"] = "redacted"
        self.manifest["attestation"] = {
            "source_snapshot_verified": True,
            "original_ids_verified": True,
            "time_watermarks_verified": True,
            "amount_usage_reconciled": True,
            "settlements_resolved": True,
            "watermarks": {
                "legacy": self.manifest["sources"]["legacy"]["end"],
                "lite": self.manifest["sources"]["lite"]["end"],
            },
        }
        self.assertEqual(self.build()["result"], "created")

        self.archive.unlink()
        self.manifest["attestation"]["time_watermarks_verified"] = False
        self.rejected("time_watermarks_unverified")

        self.manifest["attestation"]["time_watermarks_verified"] = True
        self.manifest["attestation"]["watermarks"]["lite"] = "2024-01-04T00:00:00Z"
        self.rejected("watermark_mismatch")

    def test_daily_tallies_detect_same_count_different_cost_or_unexpected_inventory(self):
        old = self.manifest["sources"]["legacy"]
        old["days"][0]["usage"]["actual_cost_e10"] += 1
        self.rejected("source_day_mismatch")
        old["days"][0]["usage"]["actual_cost_e10"] -= 1
        old["inventory"]["account"] += 1
        self.rejected("inventory_mismatch")
        old["inventory"]["account"] -= 1
        self.manifest["canonical_days"][1]["usage"]["count"] += 1
        self.rejected("canonical_day_mismatch")

    def test_late_canonical_mismatch_rolls_back_both_sources_and_seal(self):
        self.manifest["canonical_days"][-1]["usage"]["count"] = 0
        self.build_args()
        manifest, pin = history.load_manifest(self.manifest_file)
        with closing(sqlite3.connect(":memory:")) as db:
            with self.assertRaisesRegex(history.Rejected, "canonical_day_mismatch"):
                history.install(db, manifest, pin, self.paths)
            self.assertFalse(db.in_transaction)
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [])
        self.rejected("canonical_day_mismatch")

    def test_changed_source_and_even_fully_repinned_manifest_never_overwrite(self):
        self.build()
        original = self.archive.read_bytes()
        items = self.rows("lite")
        items[3]["actual_cost_e10"] += 1
        self.write_rows("lite", items)
        with self.assertRaisesRegex(history.Rejected, "source_day_mismatch"):
            self.build()
        self.manifest["canonical_days"][-1]["usage"]["actual_cost_e10"] += 1
        self.manifest["sources"]["lite"]["days"][-1]["usage"]["actual_cost_e10"] += 1
        with self.assertRaisesRegex(history.Rejected, "manifest_changed"):
            self.build()
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".dual-history-*")))

    def test_verifier_and_query_block_if_index_rewritten(self):
        self.build()
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("UPDATE entries SET old_id=234 WHERE kind='usage' AND source='lite' AND old_id=2")
        for action in ("verify", "query"):
            with self.subTest(action=action), self.assertRaisesRegex(history.Rejected, "archive_index_mismatch"):
                history.execute(self.arguments(action, *(("--kind", "usage") if action == "query" else ())))

    def test_private_fields_never_appear_in_a_result_or_published_archive(self):
        rows = self.rows("legacy")
        rows[0]["private_note"] = "PRIVATE_FIXTURE"
        self.write_rows("legacy", rows)
        report = self.cli(self.build_args(), 1)
        self.assertEqual(report["reason"], "unexpected_fields")
        self.assertFalse(self.archive.exists())
        self.assertFalse(list(self.root.glob(".dual-history-*")))
        self.cli(["build", "--dsn", "PRIVATE_FIXTURE"], 1)

    def test_rejects_malformed_and_duplicate_json_keys_and_non_exact_quantities(self):
        original = self.rows("legacy")
        self.paths["legacy"].write_bytes(b'{"old_id":1,"old_id":2}\n')
        self.rejected("duplicate_json_key")
        for value in (-1, False, 4.5, "4", 10**20):
            with self.subTest(value=value):
                rows = deepcopy(original)
                rows[0]["actual_cost_e10"] = value
                self.write_rows("legacy", rows)
                self.rejected("invalid_integer")

    def test_full_decimal_precision_not_limited_by_sqlite_integer_storage(self):
        amount = 10**20 - 1
        rows = self.rows("lite")
        rows[3]["actual_cost_e10"] = amount
        self.write_rows("lite", rows)
        self.manifest["canonical_days"][-1]["usage"]["actual_cost_e10"] = amount
        self.manifest["sources"]["lite"]["days"][-1]["usage"]["actual_cost_e10"] = amount
        self.build()
        result = self.query("usage", "--source", "lite", "--old-id", "2")
        self.assertEqual(result["items"][0]["record"]["actual_cost_e10"], amount)

    def test_equal_instant_with_alternate_fraction_is_normalized(self):
        rows = self.rows("lite")
        rows[1]["at"] = "2024-01-02T11:00:00.0Z"
        self.write_rows("lite", rows)
        self.assertEqual(self.build()["linked_events"], 2)

    def test_paid_order_totals_are_checked_in_each_currency(self):
        self.manifest["sources"]["legacy"]["days"][0]["payment"]["USD"]["refund_amount_e2"] += 1
        self.rejected("source_day_mismatch")
        self.manifest["sources"]["legacy"]["days"][0]["payment"]["USD"]["refund_amount_e2"] -= 1
        self.manifest["canonical_days"][1]["payment"]["CNY"]["pay_amount_e2"] -= 1
        self.rejected("canonical_day_mismatch")

    def test_bad_redaction_and_unknown_manifest_fields_are_rejected(self):
        self.manifest["classification"] = "unredacted"
        self.rejected("wrong_format")
        self.manifest["classification"] = "redacted"
        self.manifest["links"][0]["note"] = "PRIVATE_FIXTURE"
        self.assertEqual(self.cli(self.build_args(), 1)["reason"], "unexpected_fields")
        self.assertFalse(self.archive.exists())

    def test_manifest_and_source_must_both_be_present_at_readback(self):
        self.build()
        self.manifest["sources"]["legacy"]["sha256"] = "f" * 64
        with self.assertRaisesRegex(history.Rejected, "manifest_changed"):
            history.execute(self.arguments("verify"))
        self.manifest["sources"]["legacy"]["sha256"] = sha256(
            self.paths["legacy"].read_bytes()
        ).hexdigest()
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("DELETE FROM entries WHERE source='legacy'")
        with self.assertRaisesRegex(history.Rejected, "missing_source_data"):
            self.query("payment")

    def test_foreign_file_symlink_and_absent_input_are_not_accepted(self):
        self.archive.write_bytes(b"PRIVATE_FIXTURE")
        self.cli(self.build_args(), 1)
        self.assertEqual(self.archive.read_bytes(), b"PRIVATE_FIXTURE")
        self.archive.unlink()
        self.paths["lite"].unlink()
        self.cli(self.build_args(), 2)
        self.assertFalse(self.archive.exists())
        try:
            self.paths["lite"].symlink_to(SAMPLES / "lite.jsonl")
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links unavailable")
        self.rejected("not_regular_file")


if __name__ == "__main__":
    unittest.main()
