"""Only the anonymous two-source fixture and locally constructed failures."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import check


HERE = Path(__file__).resolve().parent
PLAN = HERE / "fixtures" / "plan.json"
EVIDENCE = HERE / "fixtures" / "evidence.json"
START, END, REV = "2024-02-01T00:00:00Z", "2024-02-04T00:00:00Z", "a" * 40
EMPTY_SHA256 = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
DOMAINS = {"accounts", "channels", "groups", "proxies", "quota_samples",
           "market", "ops_logs", "usage", "payment"}


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.plan = check.load(PLAN)
        self.data = check.load(EVIDENCE)

    def blocked(self, reason, location="", start=START, end=END, revision=REV):
        with self.assertRaises(check.Blocked) as error:
            check.check(self.plan, self.data, start, end, revision)
        self.assertEqual(error.exception.reason, reason)
        self.assertIn(location, error.exception.where)

    def parts(self, source="lite", domain="usage"):
        return tuple(d["sources"][source]["domains"][domain]["segments"]
                     for d in (self.plan, self.data))

    def update_digest(self, source="lite", domain="usage", segment=0):
        # Simulate matching counts and digests to test the independent relationship checks.
        planned, observed = self.parts(source, domain)
        planned[segment]["sha256"] = check.fingerprint(observed[segment]["rows"])

    def empty_segment(self, source, domain, segment):
        # Synthetic independent controls use the known SHA-256 of the ASCII bytes [].
        planned, observed = self.parts(source, domain)
        planned[segment]["count"] = 0
        planned[segment]["sha256"] = EMPTY_SHA256
        observed[segment]["rows"] = []

    def insert_empty_segment(self, source="lite", domain="usage"):
        planned, observed = self.parts(source, domain)
        midpoint = planned[0]["start"].replace("T00:", "T12:")
        bounds = {"start": midpoint, "end": planned[0]["end"]}
        planned[0]["end"] = observed[0]["end"] = midpoint
        planned.insert(1, {**bounds, "count": 0, "sha256": EMPTY_SHA256})
        observed.insert(1, {**bounds, "rows": []})

    def declare_market_absent(self):
        for doc in (self.plan, self.data):
            doc["sources"]["legacy"]["domains"]["market"] = {"table": None, "segments": []}
        self.plan["cross_source"]["market"] = {"links": [], "distinct": 2}

    def test_all_domains_and_different_events_at_one_instant(self):
        original = deepcopy(self.data)
        result = check.check(self.plan, self.data, START, END, REV)
        self.assertEqual(self.data, original)
        self.assertEqual(set(result["domains"]), DOMAINS)
        for domain in DOMAINS:
            extra = int(domain == "usage")
            self.assertEqual(result["domains"][domain],
                             {"legacy": 2, "lite": 2 + extra, "linked": 1, "distinct": 3 + extra,
                              "status": {"legacy": "present", "lite": "present"}})
        self.parts()[1][0]["rows"].reverse()
        self.assertEqual(check.check(self.plan, self.data, START, END, REV), result)

    def test_each_source_and_domain_is_mandatory(self):
        for doc in (self.plan, self.data):
            for source in ("legacy", "lite"):
                obj = doc["sources"].pop(source)
                self.blocked("missing_source", source)
                doc["sources"][source] = obj
                for domain in DOMAINS:
                    with self.subTest(source=source, domain=domain):
                        table = obj["domains"].pop(domain)
                        self.blocked("missing_domain", source + "." + domain)
                        obj["domains"][domain] = table
                        name = table.pop("table")
                        self.blocked("missing_table", source + "." + domain)
                        table["table"] = name

    def test_table_identity_cannot_be_relaxed_by_both_documents(self):
        for doc in (self.plan, self.data):
            doc["sources"]["legacy"]["domains"]["market"]["table"] = "global_price_catalog"
        self.blocked("wrong_table", "legacy.market")

    def test_empty_fingerprint_is_sha256_of_empty_json_array(self):
        self.assertEqual(check.fingerprint([]), EMPTY_SHA256)

    def test_continuous_empty_segments_are_valid_for_every_source_and_domain(self):
        expected = check.check(self.plan, self.data, START, END, REV)
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                self.insert_empty_segment(source, domain)
        self.assertEqual(check.check(self.plan, self.data, START, END, REV), expected)

    def test_empty_sources_and_genuine_zero_distinct_are_valid(self):
        original_plan, original_data = deepcopy(self.plan), deepcopy(self.data)
        for empty_sources in (("legacy",), ("lite",), ("legacy", "lite")):
            with self.subTest(empty_sources=empty_sources):
                self.plan, self.data = deepcopy(original_plan), deepcopy(original_data)
                for source in empty_sources:
                    self.plan["sources"][source]["subjects"] = []
                    for domain in DOMAINS:
                        for segment in range(len(self.parts(source, domain)[0])):
                            self.empty_segment(source, domain, segment)
                for domain in DOMAINS:
                    counts = {source: 0 if source in empty_sources else 2 + int(
                        source == "lite" and domain == "usage") for source in ("legacy", "lite")}
                    self.plan["cross_source"][domain] = {"links": [], "distinct": sum(counts.values())}
                before = deepcopy((self.plan, self.data))
                result = check.check(self.plan, self.data, START, END, REV)
                self.assertEqual((self.plan, self.data), before)
                for domain, actual in result["domains"].items():
                    counts = {source: 0 if source in empty_sources else 2 + int(
                        source == "lite" and domain == "usage") for source in ("legacy", "lite")}
                    self.assertEqual(actual, {**counts, "linked": 0, "distinct": sum(counts.values()),
                                             "status": {s: "empty" if s in empty_sources else "present"
                                                        for s in ("legacy", "lite")}})

    def test_undeclared_or_incorrect_empty_evidence_is_rejected(self):
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                with self.subTest(source=source, domain=domain):
                    planned, observed = self.parts(source, domain)
                    count, rows = planned[0]["count"], observed[0]["rows"]
                    observed[0]["rows"] = []
                    self.blocked("count_mismatch", source + "." + domain)
                    planned[0]["count"] = 0
                    self.blocked("segment_digest_mismatch", source + "." + domain)
                    observed[0]["rows"] = rows
                    self.blocked("count_mismatch", source + "." + domain)
                    planned[0]["count"], observed[0]["rows"] = count, rows

    def test_zero_segments_still_require_count_and_correct_digest(self):
        self.empty_segment("legacy", "market", 0)
        planned, observed = self.parts("legacy", "market")
        for field in ("count", "sha256"):
            value = planned[0].pop(field)
            self.blocked("missing_field", "." + field)
            planned[0][field] = value
        for digest, reason in (("b" * 64, "segment_digest_mismatch"),
                               ("0" * 64, "invalid_marker"), (None, "invalid_marker")):
            planned[0]["sha256"] = digest
            self.blocked(reason, "legacy.market")
        planned[0]["sha256"] = EMPTY_SHA256
        for rows in (None, {}):
            observed[0]["rows"] = rows
            self.blocked("invalid_list", "legacy.market")
        del observed[0]["rows"]
        self.blocked("missing_field", ".rows")

    def test_legacy_market_can_be_explicitly_not_present(self):
        self.declare_market_absent()
        result = check.check(self.plan, self.data, START, END, REV)
        self.assertEqual(result["domains"]["market"], {
            "legacy": 0, "lite": 2, "linked": 0, "distinct": 2,
            "status": {"legacy": "not_present", "lite": "present"},
        })
        for segment in range(len(self.parts("lite", "market")[0])):
            self.empty_segment("lite", "market", segment)
        self.plan["cross_source"]["market"]["distinct"] = 0
        result = check.check(self.plan, self.data, START, END, REV)
        self.assertEqual(result["domains"]["market"], {
            "legacy": 0, "lite": 0, "linked": 0, "distinct": 0,
            "status": {"legacy": "not_present", "lite": "empty"},
        })

    def test_market_absence_requires_both_explicit_declarations(self):
        for doc in (self.plan, self.data):
            with self.subTest(document=doc["format"]):
                domains = doc["sources"]["legacy"]["domains"]
                original = domains["market"]
                domains["market"] = {"table": None, "segments": []}
                self.blocked("table_presence_mismatch", "legacy.market")
                domains["market"] = original
        self.declare_market_absent()
        for doc in (self.plan, self.data):
            market = doc["sources"]["legacy"]["domains"]["market"]
            for field, reason in (("table", "missing_table"), ("segments", "missing_field")):
                value = market.pop(field)
                self.blocked(reason, "legacy.market." + field)
                market[field] = value

    def test_absent_market_must_have_empty_segment_arrays_in_both_documents(self):
        original = [deepcopy(doc["sources"]["legacy"]["domains"]["market"]["segments"])
                    for doc in (self.plan, self.data)]
        self.declare_market_absent()
        for doc, segments in zip((self.plan, self.data), original):
            market = doc["sources"]["legacy"]["domains"]["market"]
            market["segments"] = segments
            self.blocked("unexpected_segments", "legacy.market")
            for value in (None, {}):
                market["segments"] = value
                self.blocked("invalid_list", "legacy.market")
            market["segments"] = []

    def test_null_table_is_only_allowed_for_legacy_market(self):
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                if (source, domain) == ("legacy", "market"):
                    continue
                with self.subTest(source=source, domain=domain):
                    inventories = [doc["sources"][source]["domains"] for doc in (self.plan, self.data)]
                    originals = [inventory[domain] for inventory in inventories]
                    for inventory in inventories:
                        inventory[domain] = {"table": None, "segments": []}
                    self.blocked("wrong_table", source + "." + domain)
                    for inventory, original in zip(inventories, originals):
                        inventory[domain] = original

    def test_wrong_table_names_are_rejected_for_every_source_and_domain(self):
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                with self.subTest(source=source, domain=domain):
                    for doc in (self.plan, self.data):
                        doc["sources"][source]["domains"][domain]["table"] = "misspelled_table"
                    self.blocked("wrong_table", source + "." + domain)
                    for doc in (self.plan, self.data):
                        doc["sources"][source]["domains"][domain]["table"] = check.TABLES[source][domain]

    def test_absent_market_still_requires_exact_links_and_distinct_count(self):
        self.declare_market_absent()
        market = self.plan["cross_source"]["market"]
        market["links"] = ["f" * 64]
        self.blocked("unmatched_link", "cross_source.market")
        market["links"] = []
        market["distinct"] = 0
        self.blocked("distinct_count_mismatch", "cross_source.market")
        del self.plan["cross_source"]["market"]
        self.blocked("missing_domain", "cross_source.market")

    def test_segment_count_digest_and_integer_types(self):
        planned, observed = self.parts("legacy", "proxies")
        planned[0]["count"] = True
        self.blocked("invalid_nonnegative_integer")
        planned[0]["count"] = 2
        self.blocked("count_mismatch")
        planned[0]["count"] = 1
        original = observed[0]["rows"][0]["digest"]
        observed[0]["rows"][0]["digest"] = "b" * 64
        self.blocked("segment_digest_mismatch")
        observed[0]["rows"][0]["digest"] = original
        observed.pop()
        self.blocked("segment_count_mismatch")
        planned.pop()
        self.blocked("incomplete_coverage")

    def test_counts_require_nonnegative_integers_and_ids_remain_positive(self):
        planned, observed = self.parts("legacy", "proxies")
        cross_source = self.plan["cross_source"]["proxies"]
        for bad in (True, False, -1, 0.0, "0", None, 2**63):
            with self.subTest(value=bad):
                planned[0]["count"] = bad
                self.blocked("invalid_nonnegative_integer", "legacy.proxies")
                planned[0]["count"] = 1
                cross_source["distinct"] = bad
                self.blocked("invalid_nonnegative_integer", "cross_source.proxies")
                cross_source["distinct"] = 3
        cross_source["distinct"] = 0
        self.blocked("distinct_count_mismatch", "cross_source.proxies")
        cross_source["distinct"] = 3
        observed[0]["rows"][0]["id"] = 0
        self.blocked("invalid_positive_integer", "legacy.proxies")

    def test_time_gap_overlap_and_missing_time(self):
        planned, observed = self.parts("lite", "quota_samples")
        observed[1]["start"] = "2024-02-03T00:00:00.000001Z"
        self.blocked("time_gap", "lite.quota_samples.segments[1]")
        observed[1]["start"] = "2024-02-02T23:59:59.999999Z"
        self.blocked("overlapping_segments")
        observed[1]["start"] = planned[1]["start"]
        row = observed[1]["rows"][0]
        row["at"] = observed[1]["end"]
        self.blocked("outside_segment")
        for bad in ("2024-02-30T00:00:00Z", "2024-02-03", "2024-02-03T00:00:00.0000001Z", None):
            row["at"] = bad
            self.blocked("invalid_time")
        del row["at"]
        self.blocked("missing_time", ".at")
        del planned[0]["end"]
        self.blocked("missing_time", ".end")

    def test_empty_segments_still_require_continuous_full_coverage(self):
        original_plan, original_data = deepcopy(self.plan), deepcopy(self.data)
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                self.plan, self.data = deepcopy(original_plan), deepcopy(original_data)
                for segment in range(len(self.parts(source, domain)[0])):
                    self.empty_segment(source, domain, segment)
                planned, observed = self.parts(source, domain)
                with self.subTest(source=source, domain=domain):
                    original_start = observed[1]["start"]
                    observed[1]["start"] = original_start.replace("00:00:00Z", "00:00:00.000001Z")
                    self.blocked("time_gap", source + "." + domain)
                    observed[1]["start"] = observed[0]["start"]
                    self.blocked("overlapping_segments", source + "." + domain)
                    observed[1]["start"] = original_start
                    last = observed.pop()
                    self.blocked("segment_count_mismatch", source + "." + domain)
                    control = planned.pop()
                    self.blocked("incomplete_coverage", source + "." + domain)
                    observed.append(last)
                    planned.append(control)
                    first = observed.pop(0)
                    control = planned.pop(0)
                    self.blocked("time_gap", source + "." + domain)
                    observed.insert(0, first)
                    planned.insert(0, control)
                    for segments in (planned, observed):
                        saved = segments[:]
                        segments.clear()
                        self.blocked("missing_segments", source + "." + domain)
                        segments[:] = saved
                    planned.clear()
                    observed.clear()
                    self.blocked("missing_segments", source + "." + domain)

    def test_external_version_and_bounds_and_between_source_gap(self):
        self.blocked("range_mismatch", start="2024-02-01T00:00:00.000001Z")
        self.blocked("wrong_source_version", revision="b" * 40)
        self.plan["sources"]["lite"]["start"] = "2024-02-03T00:00:00.000001Z"
        self.blocked("source_coverage_gap")

    def test_references_are_source_local_and_typed(self):
        for domain, field in (("accounts", "proxy"), ("quota_samples", "account"),
                              ("ops_logs", "account"), ("payment", "subject"),
                              ("usage", "key_ref"), ("usage", "channel"), ("usage", "group")):
            with self.subTest(domain=domain, field=field):
                _, observed = self.parts(domain=domain)
                refs = observed[0]["rows"][0]["refs"]
                original = refs.pop(field)
                self.blocked("missing_reference", field)
                refs[field] = self.parts("legacy", "accounts")[1][0]["rows"][0]["key"]
                self.update_digest(domain=domain)
                self.blocked("unmapped_reference", field)
                refs[field] = original
                self.update_digest(domain=domain)

    def test_empty_reference_targets_do_not_bypass_reference_checks(self):
        for source in ("legacy", "lite"):
            for domain, referrer in (("proxies", "accounts.proxy"),
                                     ("accounts", "ops_logs.account"),
                                     ("channels", "usage.channel"), ("groups", "usage.group")):
                with self.subTest(source=source, domain=domain):
                    self.plan, self.data = check.load(PLAN), check.load(EVIDENCE)
                    self.declare_market_absent()
                    for segment in range(len(self.parts(source, domain)[0])):
                        self.empty_segment(source, domain, segment)
                    self.blocked("unmapped_reference", source + "." + referrer)

    def test_key_owner_and_duplicate_reference(self):
        subjects = self.plan["sources"]["lite"]["subjects"]
        subjects.append({"subject": "e" * 64, "keys": list(subjects[0]["keys"])})
        self.blocked("duplicate_key_owner")
        subjects[0]["keys"].clear()
        self.blocked("key_owner_mismatch")

    def test_within_source_duplicates_across_segments(self):
        _, actual = self.parts()
        first, last = (part["rows"][0] for part in actual)
        last["id"] = first["id"]
        self.blocked("duplicate_source_id")
        last["id"] = 2
        last["key"] = first["key"]
        self.blocked("duplicate_source_key")

    def test_within_source_duplicates_across_empty_segments(self):
        self.insert_empty_segment()
        _, actual = self.parts()
        first, last = actual[0]["rows"][0], actual[-1]["rows"][0]
        last["id"] = first["id"]
        self.blocked("duplicate_source_id")
        last["id"] = 2
        last["key"] = first["key"]
        self.blocked("duplicate_source_key")

    def test_explicit_cross_source_proof_and_counts_for_each_domain(self):
        for source in ("legacy", "lite"):
            for domain in DOMAINS:
                self.insert_empty_segment(source, domain)
        for domain, item in self.plan["cross_source"].items():
            with self.subTest(domain=domain):
                key = item["links"].pop()
                self.blocked("unapproved_overlap", domain)
                item["links"].extend([key, key])
                self.blocked("duplicate_link", domain)
                item["links"][1] = "f" * 64
                self.blocked("unmatched_link", domain)
                item["links"].pop()
                item["distinct"] += 1
                self.blocked("distinct_count_mismatch", domain)
                item["distinct"] -= 1

    def test_conflicts_even_if_source_digest_matches(self):
        self.insert_empty_segment()
        _, actual = self.parts()
        row = actual[0]["rows"][0]
        for key, value in (("at", "2024-02-02T00:00:00.000001Z"), ("digest", "b" * 64),
                           ("refs", {**row["refs"], "account": actual[-1]["rows"][0]["refs"]["account"]})):
            with self.subTest(field=key):
                old = row[key]
                row[key] = value
                self.update_digest()
                self.blocked("overlap_conflict", "cross_source.usage")
                row[key] = old

    def cli(self, path, expected, plan=PLAN):
        result = subprocess.run(
            [sys.executable, "-IB", HERE / "check.py", "--plan", plan, "--evidence", path,
             "--start", START, "--end", END, "--lite-revision", REV],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stdout)
        self.assertEqual(result.stderr, "")
        for forbidden in ("SYNTHETIC_PRIVATE", str(HERE), self.data["sources"]["lite"]["version"]):
            self.assertNotIn(forbidden, result.stdout)
        output = json.loads(result.stdout)
        self.assertTrue(output["manifest_only"])
        self.assertFalse(output["migration_ready"])
        self.assertFalse(output["deployment_authorized"])
        return output

    def test_cli_distinguishes_not_present_from_verified_empty(self):
        self.declare_market_absent()
        for source, domain in (("lite", "market"), ("legacy", "payment"), ("lite", "payment")):
            for segment in range(len(self.parts(source, domain)[0])):
                self.empty_segment(source, domain, segment)
            self.plan["cross_source"][domain] = {"links": [], "distinct": 0}
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            plan, evidence = Path(tmp) / "plan.json", Path(tmp) / "evidence.json"
            plan.write_text(json.dumps(self.plan), encoding="utf-8")
            evidence.write_text(json.dumps(self.data), encoding="utf-8")
            result = self.cli(evidence, 0, plan)
        self.assertEqual(result["domains"]["market"], {
            "legacy": 0, "lite": 0, "linked": 0, "distinct": 0,
            "status": {"legacy": "not_present", "lite": "empty"},
        })
        self.assertEqual(result["domains"]["payment"], {
            "legacy": 0, "lite": 0, "linked": 0, "distinct": 0,
            "status": {"legacy": "empty", "lite": "empty"},
        })

    def test_cli_never_prints_rows_paths_or_unknown_fields(self):
        data = self.cli(EVIDENCE, 0)
        self.assertEqual(data["classification"], "synthetic")
        self.assertNotIn("refs", json.dumps(data))
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            path = Path(tmp) / "SYNTHETIC_PRIVATE.json"
            row = self.parts()[1][0]["rows"][0]
            row["SYNTHETIC_PRIVATE"] = {"password": "SYNTHETIC_PRIVATE"}
            path.write_text(json.dumps(self.data), encoding="utf-8")
            self.assertEqual(self.cli(path, 1)["reason"], "unexpected_field")
            path.write_text('{"sources":0,"sources":1}', encoding="utf-8")
            self.assertEqual(self.cli(path, 1)["reason"], "duplicate_json_key")
            path.write_bytes(b"\xff")
            self.cli(path, 2)
            path.unlink()
            path.symlink_to(EVIDENCE)
            self.assertEqual(self.cli(path, 1)["reason"], "invalid_local_file")


if __name__ == "__main__":
    unittest.main()
