# GutsAi PostgreSQL restore rehearsal

`restore_rehearsal.py` is a **local-only rehearsal tool** for the two source
`pg_dump -Fc` files used by the Sub2API data merge. It is deliberately not a
production migration tool and it does not import into New API or any existing
database.

## Safety guarantees

- Only `localhost`, `127.0.0.1`, `::1`, or an explicit Unix socket path are
  accepted. Public/private remote hosts, `hostaddr`, `service`, and multi-host
  libpq targets are rejected.
- The tool creates new, generated database names and never uses `DROP` on an
  existing target except the generated rehearsal names.
- It uses local `pg_restore` and `psql` first. Docker is not required, so it
  also works on macOS when Docker Desktop has no running daemon.
- Successful rehearsals drop their temporary databases by default. A failed
  run attempts the same cleanup and prints manual `DROP DATABASE` statements if
  cleanup itself fails.
- `--dry-run` validates each custom-format dump with `pg_restore --list` and
  prints the plan. It creates no database and runs no restore.
- Execute mode performs a read-only preflight before creating anything. It
  checks whether local `psql` can run `SELECT 1`, reports Docker CLI/daemon
  availability as an optional fallback, and gives a macOS-specific advisory
  when shared-memory errors may be kernel limits rather than disk exhaustion.
  A failed PostgreSQL probe blocks execution; Docker being unavailable does
  not, because Docker is not required by this tool.

The local PostgreSQL instance still must be a disposable/local rehearsal
instance. Do not point `PGHOST`, `PGHOSTADDR`, or `--admin-dsn` at a production
machine. The script rejects remote endpoints, but it cannot know whether a
local PostgreSQL instance contains unrelated production data.

## Prerequisites

Install PostgreSQL client tools so these commands are available:

```bash
which pg_restore psql
```

The caller must have permission to create/drop databases on the local
maintenance instance. Credentials are taken from normal libpq environment
variables (`PGUSER`, `PGPASSWORD`, `PGPORT`, and so on); passwords are not
accepted as command-line arguments by this tool.

## Dry-run first

```bash
python3 tools/gutsai_migration/restore_rehearsal.py \
  --dry-run \
  --dump old=/absolute/path/sub2api-2.30.2.dump \
  --dump lite=/absolute/path/sub2api-lite.dump
```

The output is JSON and includes the dump TOC entry count, the generated target
database names, the local-only connection decision, and `writes: []`.

To include a read-only environment report in the dry-run:

```bash
python3 tools/gutsai_migration/restore_rehearsal.py \
  --dry-run --diagnose-env \
  --dump old=/absolute/path/sub2api-2.30.2.dump \
  --dump lite=/absolute/path/sub2api-lite.dump
```

The report does not claim a restore is possible when PostgreSQL is offline.
On macOS, `could not create shared memory segment` followed by `No space left
on device` is explicitly surfaced as a shared-memory diagnostic; it is not
silently relabeled as a successful disk check. Docker daemon failures are also
reported with a remediation hint and never trigger a remote connection.

## Execute a disposable local rehearsal

```bash
PGHOST=/tmp/postgres \
PGUSER=postgres \
python3 tools/gutsai_migration/restore_rehearsal.py \
  --dump old=/absolute/path/sub2api-2.30.2.dump \
  --dump lite=/absolute/path/sub2api-lite.dump \
  --prefix gutsai_rehearsal
```

Or use an explicit local TCP URI:

```bash
python3 tools/gutsai_migration/restore_rehearsal.py \
  --admin-dsn 'postgresql://localhost/postgres' \
  --dump old=/absolute/path/sub2api-2.30.2.dump \
  --dump lite=/absolute/path/sub2api-lite.dump
```

Each dump is restored into its own generated database. The report contains:

- restored database name per source;
- schema names;
- every restored table and its exact `count(*)`;
- whether the schema/table/count validation completed;
- cleanup result and elapsed time.

Use `--keep` only when you need to inspect the restored databases manually.
Use `--keep-on-failure` only for debugging; otherwise the tool attempts cleanup
after a failed restore. If cleanup fails, the JSON error includes executable
`DROP DATABASE IF EXISTS ...;` statements for the generated names.

## What this tool does not do

It does not merge IDs, reconcile balances, replay payment callbacks, import
usage logs into a target, run application migrations, build a Docker image,
write production data, or switch a service. Those are separate, reviewed steps
after both source restores and their table-count reports are accepted.

## Offline non-call migration workflow

The current migration preparation is deliberately split into read-only steps:

```bash
# 1. Inventory both custom-format dumps
python3 -IB tools/gutsai_migration/dump_inventory.py \
  --dump legacy=/absolute/path/legacy.dump \
  --dump lite=/absolute/path/lite.dump \
  --analysis-report /private/tmp/gutsai-agent-dump-analysis/report.json \
  --output /private/tmp/gutsai-dump-inventory.json

# 2. Extract the six core tables to local snapshots
python3 -IB tools/gutsai_migration/pg_dump_rows.py \
  --dump legacy=/absolute/path/legacy.dump \
  --output /private/tmp/legacy-core.json
python3 -IB tools/gutsai_migration/pg_dump_rows.py \
  --dump lite=/absolute/path/lite.dump \
  --output /private/tmp/lite-core.json

# 3. Generate a strict non-call table policy report
python3 -IB tools/gutsai_migration/non_call_allowlist.py --format text

# 4. Extract retained rows; this never connects to PostgreSQL
python3 -IB tools/gutsai_migration/pg_dump_non_call_rows.py \
  --source legacy --dump /absolute/path/legacy.dump \
  --output /private/tmp/legacy-non-call.jsonl \
  --manifest /private/tmp/legacy-non-call.json
python3 -IB tools/gutsai_migration/pg_dump_non_call_rows.py \
  --source lite --dump /absolute/path/lite.dump \
  --output /private/tmp/lite-non-call.jsonl \
  --manifest /private/tmp/lite-non-call.json

# 5. Produce an offline, reviewable prepare plan
python3 -IB tools/gutsai_migration/prepare_non_call_migration.py \
  --legacy-tables /absolute/path/legacy-tables.json \
  --lite-tables /absolute/path/lite-tables.json \
  --output /private/tmp/non-call-prepare.json
```

Known call logs, usage aggregates, queues, runtime state, and unknown tables are
not silently imported. New API customers and wallets remain outside this
workflow. The plan is not an importer: database writes require a separate
reviewed runner after field projection, conflict review, target backup, and
rollback rehearsal pass.

## Non-call continuity archive

The Core profile writes the six operational entities (`users`, `accounts`,
`groups`, `proxies`, `api_keys`, and `channels`) through the plan-driven ID
merge. Lite-only tables are not guessed into unrelated Core tables. After the
Core rehearsal, approved non-call rows can be stored in the target's explicit
continuity archive:

```bash
python3 -IB tools/gutsai_migration/pg_non_call_archive.py \
  --rows legacy=/private/tmp/gutsai-legacy-non-call-rows.jsonl \
  --rows lite=/private/tmp/gutsai-lite-non-call-rows.jsonl \
  --target-dsn 'postgresql://localhost:55434/gutsai_target' \
  --batch-id gutsai-non-call-v1 \
  --dry-run
```

The archive runner is local-only and fail-closed. It accepts only rows in the
non-call allowlist, rejects `usage_logs` and runtime tables, marks core rows as
`active_core_snapshot`, and stores other approved rows as JSONB in
`gutsai_non_call_archive_rows`. It never imports New API data, replays orders,
or changes balances. A write requires an explicit `--execute`; repeating the
same batch and plan returns `unchanged`.
