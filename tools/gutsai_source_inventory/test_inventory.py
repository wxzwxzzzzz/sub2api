import json
from pathlib import Path
import tempfile
import unittest

import inventory


HERE = Path(__file__).resolve().parent
REFS = {name: (name[0] * 64) for name in ("user", "account", "group", "channel", "proxy", "model", "event", "product")}


def row(domain, ident, **changes):
    base = {
        "domain": domain, "id": ident, "ref": f"{ident:064x}",
        "state": "active", "observed_at": "2026-01-01T01:00:00Z",
    }
    base.update(changes)
    return base


def fixture():
    domains = {domain: "empty" for domain in inventory.DOMAINS}
    rows = [
        row("users", 1),
        row("proxies", 2, region="us-west", protocol="https"),
        row("groups", 3, rate_multiplier="1.0000", account_refs=[]),
        row("accounts", 4, plan="plus", group_ref=f"{3:064x}", proxy_ref=f"{2:064x}"),
        row("channels", 5, group_ref=f"{3:064x}"),
        row("api_keys", 6, owner_ref=f"{1:064x}"),
        row("usage_logs", 7, event_ref=f"{7:064x}", subject_ref=f"{1:064x}", account_ref=f"{4:064x}", group_ref=f"{3:064x}", channel_ref=f"{5:064x}", model_ref=f"{8:064x}", input_tokens=10, output_tokens=3, cache_read_tokens=2, cache_write_tokens=1, amount="0.12", currency="USD"),
        row("pricing", 8, model_ref=f"{8:064x}", effective_at="2026-01-01T00:00:00Z", input_rate="0.001", output_rate="0.002", cache_read_rate="0.0001", cache_write_rate="0.0002", currency="USD"),
        row("quota_samples", 9, subject_ref=f"{1:064x}", account_ref=f"{4:064x}", window_start="2026-01-01T00:00:00Z", window_end="2026-01-02T00:00:00Z", limit=100, used=20),
    ]
    for item in rows:
        domains[item["domain"]] = "present"
    header = {
        "format": inventory.FORMAT, "classification": "synthetic", "source": "lite",
        "version": "a" * 40, "start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z",
        "exported_at": "2026-01-02T00:00:00Z", "domain_status": domains,
    }
    return header, rows


class InventoryTests(unittest.TestCase):
    def write(self, header, rows):
        handle = tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False, encoding="utf-8")
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        for item in [header, *rows]:
            handle.write(json.dumps(item, separators=(",", ":")) + "\n")
        handle.close()
        return Path(handle.name)

    def test_complete_inventory_is_read_only_and_not_migration_ready(self):
        header, rows = fixture()
        path = self.write(header, rows)
        with tempfile.TemporaryDirectory() as target:
            manifest, data = inventory.run(path, Path(target) / "out")
            self.assertEqual(manifest["record_count"], len(rows))
            self.assertTrue(manifest["read_only"])
            self.assertFalse(manifest["production_connected"])
            self.assertFalse(manifest["migration_ready"])
            self.assertEqual(json.loads((Path(target) / "out" / "inventory.json").read_text())["record_count"], len(rows))
            self.assertEqual(len(data.splitlines()), len(rows))

    def test_every_domain_status_is_required_and_not_available_is_preserved(self):
        header, rows = fixture()
        header["domain_status"]["payment_orders"] = "not_available"
        path = self.write(header, rows)
        with tempfile.TemporaryDirectory() as target:
            manifest, _ = inventory.run(path, Path(target) / "out")
        self.assertEqual(manifest["unavailable_domains"], ["payment_orders"])
        self.assertFalse(manifest["migration_ready"])

    def test_secret_or_pii_field_is_rejected(self):
        header, rows = fixture()
        rows[0]["email"] = "must-not-be-exported"
        path = self.write(header, rows)
        with self.assertRaises(inventory.Rejected) as error:
            inventory.run(path, None)
        self.assertEqual(str(error.exception), "forbidden_field")

    def test_cross_source_reference_must_be_present(self):
        header, rows = fixture()
        rows[6]["account_ref"] = "f" * 64
        path = self.write(header, rows)
        with self.assertRaises(inventory.Rejected) as error:
            inventory.run(path, None)
        self.assertEqual(str(error.exception), "unmapped_reference")

    def test_present_empty_and_not_available_are_not_interchangeable(self):
        header, rows = fixture()
        header["domain_status"]["users"] = "empty"
        path = self.write(header, rows)
        with self.assertRaises(inventory.Rejected) as error:
            inventory.run(path, None)
        self.assertEqual(str(error.exception), "domain_count_mismatch")

    def test_redacted_requires_attestation(self):
        header, rows = fixture()
        header["classification"] = "redacted"
        path = self.write(header, rows)
        with self.assertRaises(inventory.Rejected) as error:
            inventory.run(path, None)
        self.assertEqual(str(error.exception), "unexpected_fields")
