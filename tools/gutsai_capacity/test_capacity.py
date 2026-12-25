import asyncio
import contextlib
import io
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

if __package__:
    from . import capacity
else:
    import capacity


class CapacityGateTests(unittest.TestCase):
    sample = capacity.Window(
        cpu_p95_pct=50, min_available_mib=3072, candidate_limit_mib=1280,
        extra_mib=256, db_peak_pct=69.9, db_blocked=0, old_sse=0, old_ws=0,
    )

    def test_thresholds(self):
        passed = capacity.capacity_gate(self.sample)
        self.assertEqual(passed["required_available_mib"], 3072)
        self.assertEqual(passed["decision"], "within_limits")
        for kwargs, reason in (
            ({"cpu_p95_pct": 50.1}, "cpu_p95"),
            ({"min_available_mib": 3071}, "physical_memory"),
            ({"candidate_limit_mib": 1536}, "physical_memory"),
            ({"db_peak_pct": 70}, "db_connections"),
            ({"db_blocked": 1}, "db_blocked"),
        ):
            with self.subTest(kwargs=kwargs):
                result = capacity.capacity_gate(replace(self.sample, **kwargs))
                self.assertEqual(result["resource_blockers"], [reason])
                self.assertEqual(result["decision"], "preload_only")

    def test_drain_requires_both_protocols_idle(self):
        for key in ("old_sse", "old_ws"):
            with self.subTest(key=key):
                result = capacity.capacity_gate(replace(self.sample, **{key: 1}))
                self.assertEqual(result["decision"], "wait_for_drain")
                self.assertEqual(result["drain_blockers"], [key])

    def test_pressure_takes_priority_without_hiding_open_streams(self):
        sample = replace(self.sample, cpu_p95_pct=89, db_peak_pct=90, old_sse=2, old_ws=1)
        result = capacity.capacity_gate(sample)
        self.assertEqual(result["decision"], "preload_only")
        self.assertEqual(result["resource_blockers"], ["cpu_p95", "db_connections"])
        self.assertEqual(result["drain_blockers"], ["old_sse", "old_ws"])

    def test_invalid_measurements_do_not_pass(self):
        for key, value in (
            ("cpu_p95_pct", float("nan")), ("db_peak_pct", float("inf")),
            ("db_peak_pct", 101), ("candidate_limit_mib", 0), ("min_available_mib", -1),
            ("extra_mib", 1 << 25), ("db_blocked", False), ("old_ws", -1),
            ("old_sse", 0.0),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                capacity.capacity_gate(replace(self.sample, **{key: value}))


class SyntheticStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_switch_and_rollback_use_matching_load_and_pin_in_flight(self):
        report = await capacity.benchmark(concurrency=9, repeats=4, delay_ms=1)
        self.assertTrue(report["synthetic"])
        self.assertTrue(report["integrity_ok"])
        self.assertEqual(report["totals"]["requests"], 108)
        self.assertEqual(report["totals"]["cancelled_after_first"], 12)
        self.assertEqual(report["totals"]["completed"], 96)
        self.assertEqual(report["totals"]["duplicate_executions"], 0)
        cases = report["scenarios"]
        for label, split in (
            ("baseline", {"blue": 36}),
            ("switch", {"blue": 16, "green": 20}),
            ("rollback", {"green": 16, "blue": 20}),
        ):
            with self.subTest(label=label):
                result = cases[label]
                self.assertEqual(result["starts_by_owner"], split)
                self.assertEqual(result["peak_in_flight"], 9)
                self.assertEqual(result["executions"], 36)
                self.assertEqual(result["first_delta_count"], 36)
                self.assertEqual(result["completed"], 32)
                self.assertEqual(result["cancelled_after_first"], 4)
                self.assertEqual(result["completion_pct"], 100)
                for protocol, count in (("sse", 20), ("ws", 16)):
                    self.assertEqual(result["by_protocol"][protocol],
                                     {"started": count, "completed": count-2, "cancelled": 2})
                self.assertFalse(any(result["errors"].values()))
                self.assertGreaterEqual(result["cancel_release_ms"]["p50"], 0)
                self.assertGreater(result["first_delta_ms"]["p95"], 0)
                self.assertEqual(result["both_versions_active_rounds"], 0 if label == "baseline" else 4)
                self.assertEqual(result["retained_at_switch"],
                                 {} if label == "baseline" else {"sse": 8, "ws": 8})

    async def test_lower_bound_keeps_both_protocols_live(self):
        report = await capacity.benchmark(concurrency=4, repeats=1, delay_ms=1)
        self.assertTrue(report["integrity_ok"])
        self.assertEqual(report["scenarios"]["switch"]["retained_at_switch"], {"sse": 1, "ws": 1})

    async def test_no_tail_fails_even_when_first_delta_arrived(self):
        original = capacity.Version.stream

        async def truncated(self, key, protocol):
            async with contextlib.aclosing(original(self, key, protocol)) as frames:
                async for item in frames:
                    if item[1] not in (b"turn.end", b"[DONE]"):
                        yield item

        with patch.object(capacity.Version, "stream", truncated):
            report = await capacity.benchmark(4, 1, 1)
        self.assertFalse(report["integrity_ok"])
        switch = report["scenarios"]["switch"]
        self.assertEqual(switch["first_delta_count"], 4)
        self.assertEqual(switch["completion_pct"], 0)
        self.assertEqual(switch["errors"]["missing_terminals"], 3)
        self.assertEqual(switch["errors"]["unreleased"], 0)

    async def test_ledger_detects_duplicates_and_late_cancel_completion(self):
        ledger = capacity.Ledger()
        ledger.starts.update(["a", "b", "a"])
        ledger.ends.update(["a", "a", "b"])
        ledger.cancelled.update(["b"])
        ledger.first_ns.extend([1, 1])
        report = ledger.summary({"a", "b"}, {"b"})
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"]["duplicate_executions"], 1)
        self.assertEqual(report["errors"]["duplicate_terminals"], 1)
        self.assertEqual(report["errors"]["unexpected_terminals"], 1)

    async def test_owner_change_mid_stream_fails_integrity(self):
        original = capacity.Version.stream

        async def moved(self, key, protocol):
            async with contextlib.aclosing(original(self, key, protocol)) as frames:
                async for owner, part in frames:
                    yield ("other" if part == b"second" else owner), part

        with patch.object(capacity.Version, "stream", moved):
            result = await capacity.benchmark(4, 1, 1)
        self.assertFalse(result["integrity_ok"])
        self.assertEqual(result["scenarios"]["switch"]["errors"]["wrong_owner"], 3)

    async def test_work_bounds_before_starting_any_task(self):
        with patch.object(capacity, "_run_case") as run:
            for values in ((3, 1, 1), (65, 1, 1), (4, 0, 1), (4, 11, 1),
                           (4, 1, 0), (4, 1, 51), (4, True, 1)):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    await capacity.benchmark(*values)
            run.assert_not_called()

    async def test_cancellation_releases_live_stream(self):
        ready = asyncio.Event()
        pending = asyncio.Event()
        ledger = capacity.Ledger()
        version = capacity.Version("blue", ledger, 0.001)
        task = asyncio.create_task(capacity.consume(
            version, 1, "ws", "blue", ready, pending, capacity.time.perf_counter_ns()
        ))
        await asyncio.wait_for(ready.wait(), timeout=2)
        self.assertEqual(ledger.active.total(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(ledger.active.total(), 0)
        self.assertFalse(ledger.ends)


class CLITests(unittest.TestCase):
    def test_only_bounded_local_arguments(self):
        for args in (["bench", "--url", "invalid"], ["bench", "--concurrency", "0"],
                     ["gate", "--cpu-p95-pct", "30"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    capacity.main(args)
                self.assertEqual(caught.exception.code, 2)

    def test_gate_exit_code_and_json(self):
        args = ["gate", "--cpu-p95-pct", "45.5", "--min-available-mib", "3072",
                "--candidate-limit-mib", "1280", "--extra-mib", "256", "--db-peak-pct", "55",
                "--db-blocked", "0", "--old-sse", "0", "--old-ws"]
        for count, code in ((0, 0), (1, 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(capacity.main(args + [str(count)]), code)
            self.assertTrue(json.loads(out.getvalue())["synthetic"])

    def test_nearest_rank_and_empty_series(self):
        ms = capacity.percentiles([n * 1_000_000 for n in range(100, 0, -1)])
        self.assertEqual(ms, {"p50": 50, "p95": 95, "p99": 99})
        self.assertIsNone(capacity.percentiles([])["p95"])


if __name__ == "__main__":
    unittest.main()
