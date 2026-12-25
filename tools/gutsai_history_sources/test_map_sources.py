"""Offline tests using only anonymous, fixed synthetic examples."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import map_sources as mapper


HERE = Path(__file__).resolve().parent
V1 = HERE.parent / "gutsai_migration"
REFERENCE = V1 / "fixtures" / "dual"
START = "2024-01-01T00:00:00Z"
END = "2024-01-05T00:00:00Z"
RANGE = ["--lite-revision", "a" * 40, "--start", START, "--end", END]
DETAILS = ["--legacy-details-sha256", "d63f19462833da6bbc1826f75c2a55079f73df48626faf9d63ae1e97f8cd6a80",
           "--lite-details-sha256", "4970b20af2e52494d7df050ff6e730fd0315610ef613ed5255f05180056bb7c1"]


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


class SourceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.out = self.root / "projected"
        self.paths = {}
        for src in ("legacy", "lite"):
            name = f"{src}.source.jsonl"
            self.paths[src] = self.root / name
            self.paths[src].write_bytes((HERE / "fixtures" / name).read_bytes())
        self.manifest = self.root / "manifest.json"
        self.manifest.write_bytes((REFERENCE / "manifest.json").read_bytes())

    def command(self, output=True):
        args = ["--legacy", self.paths["legacy"], "--lite", self.paths["lite"],
                "--manifest", self.manifest, *RANGE]
        if output:
            args.extend(["--out", self.out])
        return args

    def cli(self, program, args, code=0):
        proc = subprocess.run(
            [sys.executable, "-IB", program, *args], cwd=self.root,
            capture_output=True, text=True, timeout=12,
        )
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(str(self.root), proc.stdout)
        self.assertNotIn("PRIVATE_SENTINEL", proc.stdout)
        report = json.loads(proc.stdout)
        self.assertTrue(report["history_only"])
        self.assertFalse(report["migration_ready"])
        return report

    def reject(self, reason, code=1):
        report = self.cli(HERE / "map_sources.py", self.command(), code)
        self.assertEqual(report["result"], "blocked")
        self.assertIn(reason, report["reason"])
        self.assertFalse(self.out.exists())
        self.assertEqual(set(self.root.iterdir()), {self.manifest, *self.paths.values()})

    def put(self, source, records):
        self.paths[source].write_bytes(b"".join(mapper.encode(row) for row in records))

    def test_real_mapper_and_v1_build_verify_query(self):
        original = {p: p.read_bytes() for p in [self.manifest, *self.paths.values()]}
        report = self.cli(HERE / "map_sources.py", self.command() + DETAILS)
        self.assertEqual(report["result"], "exported")
        self.assertTrue(report["details_pinned"])
        self.assertEqual(report["source_events"], {"legacy": 4, "lite": 4})
        self.assertEqual(self.out.stat().st_mode & 0o077, 0)
        self.assertEqual(len(list(self.out.iterdir())), 4)
        for source, expected in (("legacy", 2), ("lite", 3)):
            main = self.out / f"{source}.jsonl"
            side = self.out / f"{source}.details.jsonl"
            # These files and the manifest are independently supplied by the v1 consumer.
            self.assertEqual(main.read_bytes(), (REFERENCE / main.name).read_bytes())
            self.assertEqual(main.stat().st_mode & 0o077, 0)
            self.assertEqual(side.stat().st_mode & 0o077, 0)
            self.assertEqual(report["sources"][source], {
                "details_sha256": sha256(side.read_bytes()).hexdigest(), "usage_rows": expected,
            })
            ids = [(r["old_id"], r["event_key"]) for r in rows(main) if r["kind"] == "usage"]
            self.assertEqual(ids, [(r["old_id"], r["event_key"]) for r in rows(side)])
        self.assertNotIn("cache_creation_reported", rows(self.out / "legacy.details.jsonl")[0])
        self.assertIsNone(rows(self.out / "lite.details.jsonl")[-1]["cache_creation_reported"])

        archive = self.root / "checked.sqlite"
        common = ["--archive", archive, "--manifest", self.manifest]
        tool = V1 / "dual_history.py"
        built = self.cli(tool, ["build", *common, *RANGE, "--legacy", self.out / "legacy.jsonl",
                                "--lite", self.out / "lite.jsonl"])
        self.assertEqual(built["source_events"], {"legacy": 4, "lite": 4})
        self.assertEqual((built["linked_events"], built["canonical_events"]), (2, 6))
        verified = self.cli(tool, ["verify", *common])
        self.assertEqual(verified["canonical_days"], json.loads(original[self.manifest])["canonical_days"])
        all_usage = self.cli(tool, ["query", *common, "--kind", "usage"])
        self.assertEqual(len(all_usage["items"]), 4)
        by_source = {}
        for source in ("legacy", "lite"):
            for kind in ("usage", "payment"):
                page = self.cli(tool, ["query", *common, "--kind", kind, "--source", source])
                expected = [r for r in rows(REFERENCE / f"{source}.jsonl") if r["kind"] == kind]
                self.assertCountEqual([item["record"] for item in page["items"]], expected)
                by_source[source, kind] = page["items"]
        pair = next(r for r in by_source["lite", "usage"] if r["record"]["old_id"] == 9)
        self.assertEqual(pair["linked_archive_id"], "legacy/usage/1")
        self.assertEqual(pair["references"]["channel"], "lite/channel/7")
        self.assertEqual(original, {p: p.read_bytes() for p in original})

    def test_check_only_and_existing_output(self):
        report = self.cli(HERE / "map_sources.py", self.command(False))
        self.assertEqual(report["result"], "checked")
        self.assertFalse(report["details_pinned"])
        self.assertFalse(self.out.exists())
        self.out.mkdir()
        guard = self.out / "guard"
        guard.write_text("unchanged", encoding="utf-8")
        failed = self.cli(HERE / "map_sources.py", self.command(), 1)
        self.assertEqual(failed["reason"], "invalid_destination")
        self.assertEqual(guard.read_bytes(), b"unchanged")
        self.assertEqual(list(self.out.iterdir()), [guard])

    def test_sidecar_change_cannot_pass_both_pins_even_if_v1_fields_match(self):
        source = rows(self.paths["lite"])
        source[4]["cache_creation_reported"] = False
        self.put("lite", source)
        result = self.cli(HERE / "map_sources.py", self.command() + DETAILS, 1)
        self.assertEqual(result["reason"], "details_hash_mismatch")
        self.assertFalse(self.out.exists())
        self.cli(HERE / "map_sources.py", self.command() + DETAILS[:2], 1)
        self.assertFalse(self.out.exists())

    def test_bad_reference_or_owner_even_with_matching_source_hash(self):
        for field, reason in (("account_id", "unmapped_reference"), ("user_id", "key_owner_mismatch")):
            with self.subTest(field=field):
                source = rows(HERE / "fixtures" / "legacy.source.jsonl")
                target = rows(REFERENCE / "legacy.jsonl")
                source[1][field] = 99
                target[0]["subject_id" if field == "user_id" else field] = 99
                self.put("legacy", source)
                manifest = json.loads((REFERENCE / "manifest.json").read_bytes())
                # A byte-level match alone cannot establish valid foreign keys.
                manifest["sources"]["legacy"]["sha256"] = sha256(
                    b"".join(mapper.encode(row) for row in target)
                ).hexdigest()
                self.manifest.write_bytes(mapper.encode(manifest))
                self.reject(reason)

    def test_usage_without_any_payment_rows(self):
        # Keep the independent fixture's usage sums and remove only its order projection.
        manifest = json.loads(self.manifest.read_bytes())
        manifest["links"] = [link for link in manifest["links"] if link["kind"] == "usage"]
        for day in manifest["canonical_days"]:
            day["payment"] = {}
        for name, spec in manifest["sources"].items():
            self.put(name, [r for r in rows(self.paths[name]) if r.get("table") != "payment_orders"])
            expected = [r for r in rows(REFERENCE / f"{name}.jsonl") if r["kind"] != "payment"]
            spec["sha256"] = sha256(b"".join(mapper.encode(row) for row in expected)).hexdigest()
            for day in spec["days"]:
                day["payment"] = {}
        self.manifest.write_bytes(mapper.encode(manifest))
        report = self.cli(HERE / "map_sources.py", self.command() + DETAILS)
        self.assertEqual(report["source_events"], {"legacy": 2, "lite": 3})
        self.assertEqual(report["linked_events"], 1)

    def test_missing_or_null_required_columns_are_named(self):
        original = rows(self.paths["lite"])
        for field in ("channel_id", "group_id", "account_id", "api_key_id", "event_key",
                      "model_ref", "cache_creation_reported", "input_tokens", "actual_cost"):
            with self.subTest(field=field):
                source = deepcopy(original)
                del source[1][field]
                self.put("lite", source)
                self.reject("lite:2:missing_fields:" + field)
        original[1]["channel_id"] = None
        self.put("lite", original)
        self.reject("lite:2:null_field:channel_id")

    def test_reject_unknown_fields_tables_and_raw_identifiers(self):
        original = rows(self.paths["legacy"])
        for index, field in ((0, "PRIVATE_SENTINEL"), (1, "session_id"), (1, "request_id"),
                             (1, "ip_address"), (1, "cache_creation_reported"),
                             (2, "out_trade_no"), (5, "email"), (6, "credentials"), (-1, "key")):
            with self.subTest(index=index, field=field):
                source = deepcopy(original)
                source[index][field] = "PRIVATE_SENTINEL"
                self.put("legacy", source)
                self.reject("unexpected_field")
        original[2]["table"] = "lite_cash"
        self.put("legacy", original)
        self.reject("unsupported_table")

    def test_decimal_and_bucket_boundaries(self):
        self.assertEqual(mapper.scaled("9999999999.9999999999", 20, 10), 10**20 - 1)
        self.assertEqual(mapper.scaled("0.0000000001", 20, 10), 1)
        self.assertEqual(mapper.scaled("999999999999999999.99", 20, 2), 10**20 - 1)
        for bad in (False, 1, 0.1, "1e-10", "-1", "1.00000000001", "10000000000", "0.", "NaN"):
            with self.subTest(value=bad), self.assertRaises(mapper.v1.Rejected):
                mapper.scaled(bad, 20, 10)
        sample = rows(self.paths["lite"])[1]
        for key, bad in (("user_id", 0), ("id", True), ("id", 2**63), ("input_tokens", 2**31),
                         ("output_tokens", -1), ("cache_creation_1h_tokens", False),
                         ("actual_cost", 0.1), ("cache_ttl_overridden", 0),
                         ("billing_mode", "PRIVATE_SENTINEL"), ("request_type", 6),
                         ("duration_ms", -1), ("billing_type", 2), ("native_compaction_v2", 1),
                         ("event_key", "0" * 64), ("model_ref", "PRIVATE_SENTINEL"),
                         ("cache_creation_reported", 1), ("cache_creation_reported", False)):
            with self.subTest(key=key, value=bad), self.assertRaises(mapper.v1.Rejected):
                mapper.project({**sample, key: bad}, "lite", (START, END))

    def test_preserve_null_zero_and_all_lite_reporting_states(self):
        sample = rows(self.paths["lite"])[4]
        for flag in (True, False, None):
            fact, detail = mapper.project(
                {**sample, "cache_creation_reported": flag, "rate_multiplier": "0",
                 "account_stats_cost": "0.0", "cache_creation_5m_tokens": 17}, "lite", (START, END))
            self.assertIs(detail["cache_creation_reported"], flag)
            self.assertIsNone(detail["account_rate_multiplier_e4"])
            self.assertEqual(detail["rate_multiplier_e4"], 0)
            self.assertEqual(detail["account_stats_cost_e10"], 0)
            self.assertEqual(detail["cache_creation_5m_tokens"], 17)
            self.assertEqual(fact["cache_creation_tokens"], 0)
            self.assertEqual(fact["at"], "2024-01-04T23:59:59.999999Z")

    def test_half_open_utc_boundaries(self):
        sample = rows(self.paths["legacy"])[1]
        window = tuple(map(mapper.v1.stamp, (START, END)))
        fact, _ = mapper.project({**sample, "created_at": "2023-12-31T16:00:00-08:00"},
                                 "legacy", window)
        self.assertEqual(fact["at"], START)
        self.assertEqual(mapper.utc("2024-01-01T08:00:00.1+08:00"), "2024-01-01T00:00:00.100000Z")
        for at in (END, "2023-12-31T23:59:59.999999Z", "2024-01-01", "2024-01-01T00:00:00",
                   "2024-01-02T00:00:00.1234567Z", "2024-01-01T00:00:00-00:00", "2024-02-30T00:00:00Z"):
            with self.subTest(at=at), self.assertRaises(mapper.v1.Rejected):
                mapper.project({**sample, "created_at": at}, "legacy", window)

    def test_fixed_manifest_blocks_undocumented_overlap_gap_or_one_unit_difference(self):
        original = json.loads(self.manifest.read_bytes())
        for fault in ("unverified_overlap", "coverage_gap", "source_day_mismatch",
                      "canonical_day_mismatch", "day_gap", "wrong_source_version"):
            with self.subTest(fault=fault):
                m = deepcopy(original)
                if fault == "unverified_overlap":
                    m["links"].clear()
                elif fault == "coverage_gap":
                    m["sources"]["lite"]["start"] = "2024-01-03T00:00:00.000001Z"
                    m["sources"]["lite"]["days"].pop(0)
                elif fault == "source_day_mismatch":
                    m["sources"]["lite"]["days"][0]["usage"]["total_cost_e10"] += 1
                elif fault == "canonical_day_mismatch":
                    m["canonical_days"][0]["usage"]["cache_read_tokens"] += 1
                elif fault == "day_gap":
                    m["canonical_days"].pop(2)
                else:
                    m["sources"]["lite"]["version"] = "b" * 40
                self.manifest.write_bytes(mapper.encode(m))
                self.reject(fault)

    def test_source_integrity_and_duplicate_rejection(self):
        original = rows(self.paths["lite"])
        for key, value, reason in [
            ("source", "legacy", "wrong_source"), ("id", 9, "duplicate_identity_or_event"),
            ("event_key", original[1]["event_key"], "duplicate_identity_or_event"),
            ("input_tokens", 7, "source_hash_mismatch"),
        ]:
            with self.subTest(field=key):
                source = deepcopy(original)
                source[3][key] = value
                self.put("lite", source)
                self.reject(reason)
        self.put("lite", [original[0], *original[5:]])
        self.reject("missing_source_usage")
        self.put("lite", [{**original[0], "classification": "redacted"}, *original[1:]])
        self.reject("wrong_classification")

    def test_parse_limits_and_symlink_rejection(self):
        target = self.paths["legacy"]
        for raw, reason in [(b'{"source":0,"source":1}', "duplicate_json_key"),
                            (b" " * 8193, "line_too_large"), (b"\xff", "invalid_json")]:
            target.write_bytes(raw)
            self.reject(reason)
        target.unlink()
        target.symlink_to(self.paths["lite"])
        self.reject("invalid_local_input")


if __name__ == "__main__":
    unittest.main()
