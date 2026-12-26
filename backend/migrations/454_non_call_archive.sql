-- Keep approved non-call rows that are not yet represented by an active
-- business table in the Core profile. This is a continuity/archive layer,
-- not a billing or request-log table.
CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_batches (
    batch_id text PRIMARY KEY,
    plan_sha256 text NOT NULL,
    source_fingerprints jsonb NOT NULL DEFAULT '{}'::jsonb,
    row_counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL CHECK (status IN ('running', 'committed')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz
);

CREATE TABLE IF NOT EXISTS gutsai_non_call_archive_rows (
    batch_id text NOT NULL REFERENCES gutsai_non_call_archive_batches(batch_id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('legacy', 'lite')),
    source_table text NOT NULL,
    source_id text NOT NULL,
    row_sha256 text NOT NULL,
    row_data jsonb NOT NULL,
    storage_mode text NOT NULL DEFAULT 'archive'
        CHECK (storage_mode IN ('archive', 'active_core_snapshot')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (batch_id, source, source_table, source_id)
);

CREATE INDEX IF NOT EXISTS gutsai_non_call_archive_rows_lookup
    ON gutsai_non_call_archive_rows (source, source_table, source_id);

CREATE INDEX IF NOT EXISTS gutsai_non_call_archive_rows_table_time
    ON gutsai_non_call_archive_rows (source_table, created_at);
