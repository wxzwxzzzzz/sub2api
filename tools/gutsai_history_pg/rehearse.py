"""Run only the pinned synthetic dual-history-v1 pair in a disposable PostgreSQL."""

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
MIGRATION = HERE.parent / "gutsai_migration"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(MIGRATION))
import dual_history as contract
from isolated_pg import LabError, Postgres


FIXTURES = MIGRATION / "fixtures/dual"
APPROVED = "9353fa82db29da941e486b30aa3c4520ca852e2cabfc22dcd9b82db41ff86d69"
FIXTURE_START = "2024-01-01T00:00:00Z"
FIXTURE_END = "2024-01-05T00:00:00Z"
FIXTURE_REVISION = "a" * 40


@dataclass(frozen=True)
class Plan:
    manifest: bytes
    sources: dict
    seal: str
    start: str
    end: str


def fixture():
    def read(name):
        with contract.local_input(FIXTURES / name) as stream:
            return stream.read(1_048_577)

    return Plan(read("manifest.json"), {src: read(src + ".jsonl") for src in contract.SOURCES},
                APPROVED, FIXTURE_START, FIXTURE_END)


def checked(plan):
    contract.check(len(plan.manifest) <= 1_048_576 and
                   contract.digest(plan.manifest) == plan.seal, "approval_mismatch")
    contract.exact(plan.sources, contract.SOURCES)
    # Use the shared manifest validator, including zero-day coverage, without
    # creating or reading a SQLite archive.
    with tempfile.TemporaryDirectory(prefix="history-manifest-") as folder:
        path = Path(folder) / "synthetic.json"
        path.write_bytes(plan.manifest)
        manifest, digest = contract.load_manifest(path)
    contract.check(digest == plan.seal and manifest["classification"] == "synthetic",
                   "synthetic_only")
    contract.check(manifest["sources"]["lite"]["version"] == FIXTURE_REVISION,
                   "wrong_source_version")
    contract.check(contract.bounds(manifest) == (contract.stamp(plan.start), contract.stamp(plan.end)),
                   "wrong_window")
    records = []
    for source in contract.SOURCES:
        raw = plan.sources[source]
        spec = manifest["sources"][source]
        contract.check(0 < len(raw) <= 1_048_576 and contract.digest(raw) == spec["sha256"],
                       "source_hash_mismatch")
        window = contract.bounds(spec)
        for line in raw.splitlines(keepends=True):
            contract.check(len(records) < 4096 and len(line) <= contract.MAX_LINE, "fixture_size")
            row = contract.parse(line)
            contract.validate_row(row, source, window)
            records.append(row)
    return manifest, records


def document(value):
    # Encode validated values only. No raw JSON is interpolated into psql.
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode().hex()
    return f"convert_from(decode('{data}','hex'),'UTF8')::jsonb"


def install(db, plan):
    manifest, records = checked(plan)
    contract.identity(plan.seal)
    return db.sql(f"""
        BEGIN;
        SET LOCAL statement_timeout = '8s';
        SET LOCAL lock_timeout = '3s';
        SELECT history.import_pair('{plan.seal}',{document(manifest)},{document(records)});
        COMMIT;
    """)


def withdraw(db, seal):
    contract.identity(seal)
    return db.sql(f"BEGIN; SELECT history.withdraw('{seal}'); COMMIT;")


def counts(db):
    return json.loads(db.sql("""
        BEGIN READ ONLY;
        SET LOCAL ROLE history_reader;
        SELECT json_build_object(
            'source_rows',(SELECT count(*) FROM history.source_facts),
            'linked',(SELECT count(*) FROM history.events WHERE legacy_id IS NOT NULL AND lite_id IS NOT NULL),
            'events',(SELECT count(*) FROM history.events),
            'usage',(SELECT count(*) FROM history.events WHERE kind='usage'),
            'payments',(SELECT count(*) FROM history.events WHERE kind='payment')
        );
        COMMIT;
    """))


def run():
    plan = fixture()
    with Postgres() as db:
        first = install(db, plan)
        retry = install(db, plan)
        result = counts(db)
        contract.check((first, retry) == ("imported", "unchanged"), "unexpected_retry")
        contract.check(result == {"source_rows": 8, "linked": 2, "events": 6,
                                  "usage": 4, "payments": 2}, "projection_mismatch")
        contract.check(withdraw(db, plan.seal) == "withdrawn", "rollback_failed")
        contract.check(not any(counts(db).values()), "residual_visible_rows")
        contract.check(withdraw(db, plan.seal) == "already_withdrawn", "repeated_rollback")
        try:
            install(db, plan)
        except LabError as error:
            contract.check(str(error) == "sql_P0001", "unexpected_rejection")
        else:
            raise LabError("stale_retry_reopened_history")
    contract.check(not db.root.exists(), "cluster_cleanup_failed")
    return {"result": "passed", "postgres_version_num": db.version, "transport": "private_unix_socket",
            "format": contract.FORMAT, "synthetic_only": True, "history_only": True,
            "migration_ready": False, "visible_before_withdraw": result,
            "retry": retry, "withdrawal": "tombstone_preserved", "cluster_removed": True}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(2)
    try:
        print(json.dumps(run(), indent=2))
    except (LabError, contract.Rejected) as exc:
        print(json.dumps({"result": "blocked", "reason": str(exc), "migration_ready": False}))
        raise SystemExit(1)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"result": "blocked", "reason": "local_fixture_error", "migration_ready": False}))
        raise SystemExit(1)
