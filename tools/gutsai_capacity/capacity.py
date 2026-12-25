"""Bounded, in-memory blue/green regression. No service or network client."""

import argparse
import asyncio
import json
import math
import time
from collections import Counter
from contextlib import aclosing
from dataclasses import dataclass, field, fields


def bounded(name, value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


@dataclass(frozen=True)
class Window:
    cpu_p95_pct: float
    min_available_mib: int
    candidate_limit_mib: int
    extra_mib: int
    db_peak_pct: float
    db_blocked: int
    old_sse: int
    old_ws: int


def capacity_gate(sample):
    """Advisory thresholds only. An open stream never grants permission to stop."""
    for key in ("cpu_p95_pct", "db_peak_pct"):
        value = getattr(sample, key)
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise ValueError(f"{key} must be a finite percentage in [0, 100]")
    for key in ("min_available_mib", "candidate_limit_mib", "extra_mib"):
        bounded(key, getattr(sample, key), int(key == "candidate_limit_mib"), 1 << 24)
    for key in ("db_blocked", "old_sse", "old_ws"):
        bounded(key, getattr(sample, key), 0, 1_000_000)
    required = sample.candidate_limit_mib + sample.extra_mib + 1536
    pressure = []
    if sample.cpu_p95_pct > 50:
        pressure.append("cpu_p95")
    if sample.min_available_mib < required:
        pressure.append("physical_memory")
    if sample.db_peak_pct >= 70:
        pressure.append("db_connections")
    if sample.db_blocked:
        pressure.append("db_blocked")
    active = []
    if sample.old_sse:
        active.append("old_sse")
    if sample.old_ws:
        active.append("old_ws")
    return {
        "required_available_mib": required,
        "resource_blockers": pressure,
        "drain_blockers": active,
        "decision": "preload_only" if pressure else "wait_for_drain" if active else "within_limits",
    }


def percentiles(values_ns):
    """Nearest rank, from monotonic timestamps, in milliseconds."""
    ordered = sorted(values_ns)
    return {
        f"p{p}": round(ordered[math.ceil(p * len(ordered) / 100) - 1] / 1e6, 4)
        if ordered else None
        for p in (50, 95, 99)
    }


@dataclass
class Ledger:
    starts: Counter = field(default_factory=Counter)
    ends: Counter = field(default_factory=Counter)
    cancelled: Counter = field(default_factory=Counter)
    routes: Counter = field(default_factory=Counter)
    active: Counter = field(default_factory=Counter)
    peak: int = 0
    protocols: Counter = field(default_factory=Counter)
    protocol_ends: Counter = field(default_factory=Counter)
    protocol_cancels: Counter = field(default_factory=Counter)
    first_ns: list = field(default_factory=list)
    completed_ns: list = field(default_factory=list)
    cancel_ns: list = field(default_factory=list)
    bad_streams: int = 0
    wrong_owner: int = 0
    overlap: int = 0
    old_retained: Counter = field(default_factory=Counter)

    def summary(self, expected, cancelled):
        wanted = expected - cancelled
        completed = {key for key in wanted if self.ends[key] == 1}
        errors = {
            "missing_starts": len(expected - self.starts.keys()),
            "extra_starts": len(self.starts.keys() - expected),
            "duplicate_executions": sum(n - 1 for n in self.starts.values() if n > 1),
            "duplicate_terminals": sum(n - 1 for n in self.ends.values() if n > 1),
            "unexpected_terminals": len(self.ends.keys() - wanted),
            "missing_terminals": len(wanted - completed),
            "cancellation_mismatch": int(self.cancelled != Counter(cancelled)),
            "first_delta_mismatch": int(len(self.first_ns) != len(expected)),
            "invalid_streams": self.bad_streams,
            "wrong_owner": self.wrong_owner,
            "unreleased": sum(abs(n) for n in self.active.values()),
        }
        return {
            "ok": not any(errors.values()),
            "requests": len(expected),
            "executions": self.starts.total(),
            "completed": len(completed),
            "expected_completions": len(wanted),
            "completion_pct": round(100 * len(completed) / len(wanted), 4) if wanted else None,
            "cancelled_after_first": self.cancelled.total(),
            "first_delta_count": len(self.first_ns),
            "by_protocol": {
                name: {
                    "started": self.protocols[name],
                    "completed": self.protocol_ends[name],
                    "cancelled": self.protocol_cancels[name],
                }
                for name in ("sse", "ws")
            },
            "peak_in_flight": self.peak,
            "starts_by_owner": dict(sorted(self.routes.items())),
            "both_versions_active_rounds": self.overlap,
            "retained_at_switch": dict(sorted(self.old_retained.items())),
            "first_delta_ms": percentiles(self.first_ns),
            "completion_ms": percentiles(self.completed_ns),
            "cancel_release_ms": percentiles(self.cancel_ns),
            "errors": errors,
        }


class Version:
    """One synthetic executor. A request remains on the version that started it."""

    def __init__(self, name, ledger, delay):
        self.name = name
        self.ledger = ledger
        self.delay = delay

    async def stream(self, key, protocol):
        ledger = self.ledger
        slot = (self.name, protocol)
        ledger.starts[key] += 1
        ledger.protocols[protocol] += 1
        ledger.routes[self.name] += 1
        ledger.active[slot] += 1
        ledger.peak = max(ledger.peak, ledger.active.total())
        try:
            tail = b"[DONE]" if protocol == "sse" else b"turn.end"
            for part in (b"first", b"second", tail):
                await asyncio.sleep(self.delay)
                yield self.name, part
        finally:
            ledger.active[slot] -= 1


async def consume(version, key, protocol, expected_owner, first, release, started):
    ledger = version.ledger
    received = []
    try:
        async with aclosing(version.stream(key, protocol)) as stream:
            async for owner, part in stream:
                if owner != expected_owner:
                    ledger.wrong_owner += 1
                received.append(part)
                if len(received) == 1:
                    if part == b"first":
                        ledger.first_ns.append(time.perf_counter_ns() - started)
                    first.set()
                    # Keep old streams live while the router changes owners.
                    await release.wait()
        terminal = b"[DONE]" if protocol == "sse" else b"turn.end"
        if received == [b"first", b"second", terminal]:
            ledger.ends[key] += 1
            ledger.protocol_ends[protocol] += 1
            ledger.completed_ns.append(time.perf_counter_ns() - started)
        else:
            ledger.bad_streams += 1
    except asyncio.CancelledError:
        if received != [b"first"]:
            ledger.bad_streams += 1
        ledger.cancelled[key] += 1
        ledger.protocol_cancels[protocol] += 1
        raise
    finally:
        # Incomplete streams also unblock the harness so they can be counted.
        first.set()


async def _run_case(source, destination, concurrency, repeats, delay_ms):
    ledger = Ledger()
    versions = {name: Version(name, ledger, delay_ms / 1000) for name in ("blue", "green")}
    expected, cancelled = set(), set()
    half = concurrency // 2
    for iteration in range(repeats):
        current = versions[source]
        release = asyncio.Event()
        tasks = []
        async with asyncio.TaskGroup() as group:
            for cohort, size in enumerate((half, concurrency - half)):
                if cohort:
                    current = versions[destination]
                wanted = destination if cohort else source
                first_events = []
                for index in range(size):
                    key = (iteration, cohort, index)
                    expected.add(key)
                    protocol = "sse" if index % 2 == 0 else "ws"
                    first = asyncio.Event()
                    first_events.append(first)
                    started = time.perf_counter_ns()
                    task = group.create_task(
                        consume(current, key, protocol, wanted, first, release, started)
                    )
                    tasks.append((key, task))
                for event in first_events:
                    await event.wait()
                if not cohort and source != destination:
                    for protocol in ("sse", "ws"):
                        ledger.old_retained[protocol] += ledger.active[source, protocol]
            if source != destination:
                ledger.overlap += int(all(
                    ledger.active[name, protocol] > 0
                    for name in (source, destination) for protocol in ("sse", "ws")
                ))
            # Alternate cohorts and protocols. Every round has one genuine
            # client cancellation after the first chunk but before its tail.
            offset = half if iteration % 2 else 0
            key, task = tasks[offset + (iteration // 2) % 2]
            cancelled.add(key)
            start = time.perf_counter_ns()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if task.cancelled():
                ledger.cancel_ns.append(time.perf_counter_ns() - start)
            release.set()
    result = ledger.summary(expected, cancelled)
    result["ok"] = (
        result["ok"]
        and ledger.peak == concurrency
        and len(ledger.cancel_ns) == repeats
        and (source == destination or ledger.overlap == repeats)
    )
    return result


async def benchmark(concurrency=8, repeats=4, delay_ms=4):
    bounded("concurrency", concurrency, 4, 64)
    bounded("repeats", repeats, 1, 10)
    bounded("delay_ms", delay_ms, 1, 50)
    runs = {}
    async with asyncio.timeout(20):
        for label, source, target in (
            ("baseline", "blue", "blue"),
            ("switch", "blue", "green"),
            ("rollback", "green", "blue"),
        ):
            runs[label] = await _run_case(source, target, concurrency, repeats, delay_ms)
    base = runs["baseline"]["first_delta_ms"]["p95"]
    advisory = []
    for label, result in runs.items():
        value = result["first_delta_ms"]["p95"]
        result["p95_delta_pct_vs_baseline"] = (
            round(100 * (value / base - 1), 2) if base and value is not None else None
        )
        if label != "baseline" and base and value is not None and value > base * 1.2:
            advisory.append(label)
    totals = {
        key: sum(case[key] for case in runs.values())
        for key in ("requests", "executions", "completed", "expected_completions", "cancelled_after_first")
    }
    totals["duplicate_executions"] = sum(case["errors"]["duplicate_executions"] for case in runs.values())
    totals["completion_pct"] = round(100 * totals["completed"] / totals["expected_completions"], 4)
    return {
        "synthetic": True,
        "transport": "in_memory",
        "concurrency": concurrency,
        "repeats": repeats,
        "frame_delay_ms": delay_ms,
        "scenarios": runs,
        "totals": totals,
        "first_delta_p95_over_120pct_of_baseline": advisory,
        "integrity_ok": all(case["ok"] for case in runs.values()),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="command", required=True)
    bench = commands.add_parser("bench", allow_abbrev=False, help="run synthetic streams")
    bench.add_argument("--concurrency", type=int, default=8)
    bench.add_argument("--repeats", type=int, default=4)
    bench.add_argument("--delay-ms", type=int, default=4)
    gate = commands.add_parser("gate", allow_abbrev=False, help="evaluate synthetic aggregate inputs")
    for item in fields(Window):
        gate.add_argument("--" + item.name.replace("_", "-"), type=item.type, required=True)
    args = vars(cli.parse_args(argv))
    command = args.pop("command")
    try:
        if command == "gate":
            report = {"synthetic": True, **capacity_gate(Window(**args))}
            passed = report["decision"] == "within_limits"
        else:
            report = asyncio.run(benchmark(**args))
            passed = report["integrity_ok"]
    except ValueError as exc:
        cli.error(str(exc))
    except TimeoutError:
        report = {"synthetic": True, "integrity_ok": False, "error": "deadline_exceeded"}
        passed = False
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
