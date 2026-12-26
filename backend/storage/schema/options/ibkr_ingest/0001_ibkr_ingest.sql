-- options.duckdb / ibkr_ingest: IBKR snapshots collected on another host and imported over HTTP
-- (options/ingest.py, IBKR_SYNC.md). Rows arrive with the collector host's natural keys; local row ids are never
-- trusted across hosts.
--
-- Mapping from the former SQLite database data/options/options.sqlite3 (table and column names unchanged):
--   migration 010 ibkr_ingest -> ibkr_run_sources, ibkr_row_sources, ibkr_ingest_batches, ibkr_ingest_runs
-- The futures-curve tables of wire schema 2 (migration 011) live in ibkr.duckdb (storage/schema/ibkr/futures).
-- Import progress per collector origin is also recorded in _ingest_checkpoints (dataset 'options.ibkr_ingest',
-- scope = origin) in the same transaction as the imported rows.

CREATE TABLE ibkr_run_sources (
    source_key VARCHAR PRIMARY KEY,               -- '<symbol>|<started_at>'
    run_id BIGINT NOT NULL UNIQUE                 -- option_snapshot_runs(id)
);

CREATE TABLE ibkr_row_sources (
    table_name VARCHAR NOT NULL CHECK (table_name IN ('option_underlying_quotes', 'option_run_events')),
    run_id BIGINT NOT NULL,                       -- option_snapshot_runs(id)
    source_id BIGINT NOT NULL,
    row_id BIGINT NOT NULL,
    PRIMARY KEY (table_name, run_id, source_id),
    UNIQUE (table_name, row_id)
);

CREATE SEQUENCE ibkr_ingest_batches_id_seq;
CREATE TABLE ibkr_ingest_batches (
    id BIGINT PRIMARY KEY DEFAULT nextval('ibkr_ingest_batches_id_seq'),
    received_at VARCHAR NOT NULL,
    origin VARCHAR,
    status VARCHAR NOT NULL CHECK (status IN ('ok', 'rejected', 'error')),
    received BIGINT NOT NULL DEFAULT 0,
    inserted BIGINT NOT NULL DEFAULT 0,
    updated BIGINT NOT NULL DEFAULT 0,
    unchanged BIGINT NOT NULL DEFAULT 0,
    duration_ms BIGINT,
    error VARCHAR
);

CREATE TABLE ibkr_ingest_runs (
    run_id BIGINT PRIMARY KEY,                    -- option_snapshot_runs(id)
    source_key VARCHAR NOT NULL,
    marker VARCHAR NOT NULL,
    completed_at VARCHAR NOT NULL,
    analyzed_at VARCHAR,
    analysis_status VARCHAR,
    analysis_error VARCHAR
);
