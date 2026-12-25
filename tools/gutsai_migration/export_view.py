#!/usr/bin/env python3
"""Emit an audited, identifier-free history view from the fixed local input pair."""

from argparse import Namespace
from collections import Counter
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys


# With -I, load only the reviewed sibling, never a module from the data directory.
_spec = importlib.util.spec_from_file_location(
    "dual_history", Path(__file__).resolve().with_name("dual_history.py")
)
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)

SCHEMA = "gutsai-history-view-v1"
MAX_ITEMS = 10_000
MAX_BYTES = 4 * 1024 * 1024


def decimal_string(units, scale):
    """Keep exact integer precision and never emit exponent notation or negative zero."""
    whole, fraction = divmod(units, 10**scale)
    if not fraction:
        return str(whole)
    return f"{whole}.{fraction:0{scale}d}".rstrip("0")


def project(item):
    row = item["record"]
    # Use an explicit output allowlist. The archive has only an opaque model_ref.
    sources = list(history.SOURCES) if "linked_archive_id" in item else [row["source"]]
    record = {
        "kind": row["kind"], "at": history.stamp(row["at"]), "sources": sources,
        "model": "", "input": "", "output": "", "cache_read": "", "cache_write": "",
        "amount": "", "currency": "", "status": "",
    }
    if row["kind"] == "usage":
        record.update(
            input=str(row["input_tokens"]),
            output=str(row["output_tokens"]),
            cache_read=str(row["cache_read_tokens"]),
            cache_write=str(row["cache_creation_tokens"]),
            amount=decimal_string(row["actual_cost_e10"], 10),
            currency="USD",
        )
    elif row["kind"] == "payment":
        record.update(
            amount=decimal_string(row["pay_amount_e2"], 2),
            currency=row["currency"],
            status=row["status"],
        )
    else:
        raise history.Rejected("unexpected_event_kind")
    return record


def canonical_items(db, audit):
    history.check(audit["canonical_events"] <= MAX_ITEMS, "event_limit_exceeded")
    seen = set()
    sources = Counter()
    linked = 0
    items = []
    for kind in history.FACTS:
        args = Namespace(
            kind=kind, source=None, old_id=None, start=None, end=None, limit=100, offset=0
        )
        while True:
            page = history.query(db, args)
            history.check(page["view"] == "canonical", "unexpected_view")
            for item in page["items"]:
                row = item["record"]
                key = (kind, row["event_key"])
                history.check(row["kind"] == kind and key not in seen, "duplicate_or_wrong_event")
                seen.add(key)
                visible = project(item)
                sources.update(visible["sources"])
                linked += len(visible["sources"]) == 2
                items.append(visible)
                history.check(len(items) <= MAX_ITEMS, "event_limit_exceeded")
            offset = page["next_offset"]
            if offset is None:
                break
            history.check(offset == args.offset + args.limit, "invalid_archive_page")
            args.offset = offset

    history.check(
        len(items) == audit["canonical_events"]
        and linked == audit["linked_events"]
        and set(sources) == set(history.SOURCES)
        and sources == audit["source_events"],
        "incomplete_projection",
    )
    items.sort(key=lambda item: item["at"], reverse=True)
    return items


def encode(items):
    history.check(len(items) <= MAX_ITEMS, "event_limit_exceeded")
    raw = json.dumps(
        {"schema": SCHEMA, "items": items}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8") + b"\n"
    history.check(len(raw) <= MAX_BYTES, "byte_limit_exceeded")
    return raw


def export():
    manifest, pin = history.load_manifest(Path("manifest.json"))
    with history.read_archive(Path("history.sqlite")) as db:
        db.execute("BEGIN")
        report = history.audit(db, manifest, pin)
        return encode(canonical_items(db, report))


def main():
    if len(sys.argv) != 1:
        print("unexpected_arguments", file=sys.stderr)
        return 2
    try:
        payload = export()
    except history.Rejected as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        print("invalid_or_unreadable_archive", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
