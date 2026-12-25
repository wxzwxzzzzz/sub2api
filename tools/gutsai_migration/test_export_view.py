"""Export only synthetic fixtures from temporary, independently validated archives."""

from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import dual_history
import export_view


HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "dual"
FIELDS = set("kind at sources model input output cache_read cache_write amount currency status".split())


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.db = self.work / "history.sqlite"
        self.manifest = self.work / "manifest.json"
        for name in ("manifest.json", "legacy.jsonl", "lite.jsonl"):
            shutil.copyfile(FIXTURES / name, self.work / name)

    def build(self):
        manifest, pin = dual_history.load_manifest(self.manifest)
        sources = {s: self.work / f"{s}.jsonl" for s in ("legacy", "lite")}
        with closing(sqlite3.connect(self.db)) as db:
            return dual_history.install(db, manifest, pin, sources)

    def run_cli(self, *args, code=0):
        proc = subprocess.run(
            [sys.executable, "-IB", str(HERE / "export_view.py"), *args],
            cwd=self.work, capture_output=True, timeout=40,
        )
        self.assertEqual(proc.returncode, code, proc.stderr[:150])
        self.assertNotIn(str(self.work).encode(), proc.stdout + proc.stderr)
        self.assertNotIn(b"PRIVATE_FIXTURE", proc.stdout + proc.stderr)
        if code:
            self.assertEqual(proc.stdout, b"")
            self.assertRegex(proc.stderr.decode(), r"^[a-z_]+\n$")
        else:
            self.assertEqual(proc.stderr, b"")
        return proc

    def test_allowlist_dedup_and_source_membership(self):
        self.build()
        before = {p.name: p.read_bytes() for p in self.work.iterdir()}
        payload = self.run_cli().stdout
        self.assertEqual(payload, self.run_cli().stdout)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.work.iterdir()})
        self.assertNotRegex(payload.decode(), r"[a-f0-9]{40}")
        result = json.loads(payload)
        self.assertEqual(set(result), {"schema", "items"})
        self.assertEqual(result["schema"], "gutsai-history-view-v1")
        items = result["items"]
        self.assertEqual(len(items), 6)
        self.assertEqual(Counter(row["kind"] for row in items), {"usage": 4, "payment": 2})
        self.assertEqual(
            Counter(tuple(row["sources"]) for row in items),
            {("legacy",): 2, ("lite",): 2, ("legacy", "lite"): 2},
        )
        self.assertEqual(sum("legacy" in row["sources"] for row in items), 4)
        self.assertEqual(sum("lite" in row["sources"] for row in items), 4)
        self.assertEqual(items, sorted(items, key=lambda entry: entry["at"], reverse=True))
        for row in items:
            self.assertEqual(set(row), FIELDS)
            self.assertEqual(row["model"], "")
            self.assertRegex(row["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
            for field in FIELDS - {"sources"}:
                self.assertIsInstance(row[field], str)
        # Same timestamp and counters do not establish event identity.
        self.assertEqual(sum(row["at"] == "2024-01-02T06:00:00.123456Z" for row in items), 2)

    def test_charge_and_payment_have_different_scales_and_no_fake_zeroes(self):
        self.build()
        items = json.loads(self.run_cli().stdout)["items"]
        usage = [row for row in items if row["kind"] == "usage"]
        payment = [row for row in items if row["kind"] == "payment"]
        self.assertEqual([row["amount"] for row in usage],
                         ["0.0000007", "0.0000009", "0.0000009", "0.0000004"])
        self.assertTrue(all(row["status"] == "" and row["currency"] == "USD" for row in usage))
        self.assertEqual(usage[-1]["cache_read"], "0")
        self.assertEqual(usage[-1]["cache_write"], "0")
        self.assertEqual(usage[1]["cache_write"], "1")
        self.assertEqual(usage[1]["cache_read"], "2")
        self.assertEqual([(row["amount"], row["currency"], row["status"]) for row in payment],
                         [("141", "CNY", "COMPLETED"), ("10", "USD", "COMPLETED")])
        for row in payment:
            for key in ("input", "output", "cache_read", "cache_write"):
                self.assertEqual(row[key], "")

    def test_decimal_keeps_original_precision_without_float_rounding(self):
        for units, scale, expected in (
            (0, 2, "0"), (0, 10, "0"), (1, 10, "0.0000000001"), (1, 2, "0.01"),
            (10**20 - 1, 10, "9999999999.9999999999"),
            (10**20 - 1, 2, "999999999999999999.99"),
        ):
            self.assertEqual(export_view.decimal_string(units, scale), expected)

    def test_no_untrusted_path_or_filter_can_limit_the_audit(self):
        self.build()
        for args in (("--archive", "PRIVATE_FIXTURE"), ("--source", "lite"), ("--page", "1"),
                     ("--manifest", "PRIVATE_FIXTURE"), ("PRIVATE_FIXTURE",)):
            self.assertEqual(self.run_cli(*args, code=2).stderr, b"unexpected_arguments\n")

    def test_unrelated_dimension_tampering_blocks_the_entire_export(self):
        self.build()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE entries SET old_id=77 WHERE source='lite' AND kind='account'")
        self.assertEqual(self.run_cli(code=1).stderr, b"archive_index_mismatch\n")

    def test_mismatched_canonical_day_blocks_before_any_output(self):
        self.build()
        data = json.loads(self.manifest.read_bytes())
        data["canonical_days"][-1]["usage"]["actual_cost_e10"] += 1
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        # Even a new manifest pin cannot substitute for matching ledger totals.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE seal SET manifest_sha256=?", (sha256(self.manifest.read_bytes()).hexdigest(),))
        self.assertEqual(self.run_cli(code=1).stderr, b"canonical_day_mismatch\n")

    def test_missing_source_rejects_even_if_other_records_are_valid(self):
        self.build()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM entries WHERE source='legacy'")
        self.assertEqual(self.run_cli(code=1).stderr, b"missing_source_data\n")

    def test_unaudited_pair_and_non_archive_never_emit_items(self):
        self.run_cli(code=2)
        self.db.write_bytes(b"PRIVATE_FIXTURE")
        self.assertEqual(self.run_cli(code=1).stderr, b"not_history_archive\n")
        self.db.unlink()
        self.build()
        self.manifest.write_bytes(self.manifest.read_bytes() + b"\n")
        self.assertEqual(self.run_cli(code=1).stderr, b"manifest_changed\n")

    def test_byte_limit_counts_utf8_and_final_line_feed(self):
        item = {"model": "例"}
        pad = 4 * 1024 * 1024 - len(export_view.encode([item]))
        item["model"] += "x" * pad
        self.assertEqual(len(export_view.encode([item])), 4 * 1024 * 1024)
        item["model"] += "x"
        with self.assertRaisesRegex(export_view.history.Rejected, "^byte_limit_exceeded$"):
            export_view.encode([item])

    def add_distinct_events(self, count):
        path = self.work / "lite.jsonl"
        data = json.loads(self.manifest.read_bytes())
        # The extra facts deliberately have identical PUBLIC fields. Distinct verified
        # event keys must remain distinct even when they cross internal page boundaries.
        row = json.loads(path.read_bytes().splitlines()[3])
        with path.open("ab") as out:
            for index in range(count):
                row["old_id"] = index + 100
                row["event_key"] = sha256(f"synthetic-event-{index}".encode()).hexdigest()
                out.write(json.dumps(row).encode() + b"\n")
        data["sources"]["lite"]["sha256"] = sha256(path.read_bytes()).hexdigest()
        for days in (data["sources"]["lite"]["days"], data["canonical_days"]):
            for name, total in days[-1]["usage"].items():
                days[-1]["usage"][name] = total * (count + 1)
        self.manifest.write_text(json.dumps(data), encoding="utf-8")

    def test_exact_event_limit_exports_every_page_and_both_sources(self):
        self.add_distinct_events(9994)
        self.assertEqual(self.build()["canonical_events"], 10000)
        view = json.loads(self.run_cli().stdout)
        self.assertEqual(len(view["items"]), 10000)
        self.assertEqual(sum(item["kind"] == "payment" for item in view["items"]), 2)
        self.assertEqual(sum("legacy" in item["sources"] for item in view["items"]), 4)

    def test_over_event_limit_rejects_without_a_truncated_prefix(self):
        self.add_distinct_events(9995)
        self.assertEqual(self.build()["canonical_events"], 10001)
        self.assertEqual(self.run_cli(code=1).stderr, b"event_limit_exceeded\n")


if __name__ == "__main__":
    unittest.main()
