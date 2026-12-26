-- Energy catalog (energy/store.py, ENERGY_ARCHITECTURE.md "Storage and model"), formerly data/energy/catalog.sqlite3
-- (energy/schema.sql, schema_version 1). Main schema of fundamentals.duckdb; table and column names unchanged.
--
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT (ids, counters) / INTEGER (is_deleted flag).
-- * schema_version (the single row 1) is replaced by storage migrations (_schema_migrations).
-- * sync_runs.id, validation_warnings.id, historical_vintages.id: INTEGER PRIMARY KEY rowids -> BIGINT.
--   sync_runs and historical_vintages draw from a sequence (RETURNING id). observation_revisions.id and
--   validation_warnings.id are assigned by Store.ingest as MAX(id) + position, the same values SQLite's rowid
--   allocation gave, so revision ids stay dense and ordered by (series in snapshot order, period).
-- * Foreign keys are kept as comments: DuckDB forbids deleting/updating referenced parents, and the store keeps
--   integrity itself (every write goes through Store.ingest in one transaction per dataset).
-- * dataset_series keeps PRIMARY KEY(source, dataset, series_id) and UNIQUE(series_id).
-- * Indexes: DuckDB uses an ART index for equality filters on one column, not for prefixes of a compound key and
--   not inside joins. revision_history(series_id, period, id) and series_filter(...) are therefore replaced by
--   single-column series_id indexes on observation_revisions, observations, observation_heads and
--   historical_vintages (per-series readers filter each table by series_id); warnings_by_run_series and
--   sync_by_dataset are dropped (publication reads warnings and runs set-based).
-- * New table observation_heads (derived, maintained by Store.ingest in the same transaction): the latest
--   revision of every (series_id, period) ever recorded, withdrawn ones included. It lets a snapshot ingest find
--   current content hashes and restoration predecessors set-based without scanning observation_revisions.
--   Invariant: head.revision_id = MAX(observation_revisions.id) for the key; observations = heads WHERE is_deleted=0.
CREATE TABLE countries (
    iso2 VARCHAR PRIMARY KEY,
    iso3 VARCHAR NOT NULL UNIQUE,
    display_name VARCHAR NOT NULL,
    region VARCHAR NOT NULL,
    metadata VARCHAR NOT NULL
);

CREATE TABLE sources (
    id VARCHAR PRIMARY KEY,
    metadata VARCHAR NOT NULL DEFAULT '{}'
);

CREATE TABLE series (
    id VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,                      -- REFERENCES sources(id)
    source_series_id VARCHAR NOT NULL,
    country VARCHAR,                              -- REFERENCES countries(iso2)
    region VARCHAR,
    commodity VARCHAR NOT NULL,
    product VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    frequency VARCHAR NOT NULL CHECK (frequency IN ('hourly', 'daily', 'weekly', 'monthly', 'quarterly', 'annual')),
    unit VARCHAR NOT NULL,
    origin_country VARCHAR,                       -- REFERENCES countries(iso2)
    destination_country VARCHAR,                  -- REFERENCES countries(iso2)
    facility VARCHAR,
    scope VARCHAR NOT NULL,
    definition VARCHAR NOT NULL                   -- JSON
);

CREATE SEQUENCE sync_runs_id_seq START 1;
CREATE TABLE sync_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('sync_runs_id_seq'),
    source VARCHAR NOT NULL,
    dataset VARCHAR NOT NULL,
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,
    upstream_success_at VARCHAR,
    input_sha256 VARCHAR,
    detail VARCHAR,
    inserted BIGINT DEFAULT 0,
    revised BIGINT DEFAULT 0
);

CREATE TABLE raw_inputs (
    sha256 VARCHAR PRIMARY KEY,
    archive_path VARCHAR NOT NULL,                -- data/energy/raw/<sha256>.bin[.gz], relative to the root
    source_path VARCHAR NOT NULL,
    captured_at VARCHAR NOT NULL
);

CREATE TABLE observation_revisions (
    id BIGINT PRIMARY KEY,                        -- assigned by Store.ingest (MAX(id) + position)
    series_id VARCHAR NOT NULL,                   -- REFERENCES series(id)
    period VARCHAR NOT NULL,
    value DOUBLE,                                 -- NULL = explicitly missing (or withdrawn); 0 stays 0
    original_value DOUBLE,
    original_unit VARCHAR NOT NULL,
    conversion VARCHAR NOT NULL,                  -- JSON conversion contract
    metadata VARCHAR NOT NULL,                    -- JSON native row fields
    source_updated_at VARCHAR,
    recorded_at VARCHAR NOT NULL,                 -- local capture time, not publication time
    content_hash VARCHAR NOT NULL,
    raw_sha256 VARCHAR NOT NULL,                  -- REFERENCES raw_inputs(sha256)
    run_id BIGINT NOT NULL,                       -- REFERENCES sync_runs(id)
    supersedes BIGINT,                            -- REFERENCES observation_revisions(id)
    is_deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX revision_series ON observation_revisions (series_id);

CREATE TABLE observations (
    series_id VARCHAR NOT NULL,                   -- REFERENCES series(id)
    period VARCHAR NOT NULL,
    revision_id BIGINT NOT NULL,                  -- REFERENCES observation_revisions(id)
    PRIMARY KEY (series_id, period)
);
CREATE INDEX observations_series ON observations (series_id);

CREATE TABLE observation_heads (
    series_id VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    revision_id BIGINT NOT NULL,                  -- latest observation_revisions.id of the key
    content_hash VARCHAR NOT NULL,                -- that revision's content_hash
    is_deleted INTEGER NOT NULL,                  -- that revision's is_deleted (1 = currently withdrawn)
    PRIMARY KEY (series_id, period)
);
CREATE INDEX observation_heads_series ON observation_heads (series_id);

CREATE TABLE dataset_series (
    source VARCHAR NOT NULL,
    dataset VARCHAR NOT NULL,
    series_id VARCHAR NOT NULL,                   -- REFERENCES series(id)
    PRIMARY KEY (source, dataset, series_id),
    UNIQUE (series_id)
);

CREATE TABLE validation_warnings (
    id BIGINT PRIMARY KEY,                        -- assigned by Store (MAX(id) + position)
    run_id BIGINT NOT NULL,                       -- REFERENCES sync_runs(id)
    series_id VARCHAR,
    period VARCHAR,
    code VARCHAR NOT NULL,
    detail VARCHAR NOT NULL
);

-- Official vintage evidence is separate from first-seen catalog revisions.
-- Append-only: corrected/closed intervals retain earlier retrieved evidence.
CREATE SEQUENCE historical_vintages_id_seq START 1;
CREATE TABLE historical_vintages (
    id BIGINT PRIMARY KEY DEFAULT nextval('historical_vintages_id_seq'),
    series_id VARCHAR NOT NULL,                   -- REFERENCES series(id)
    period VARCHAR NOT NULL,
    value DOUBLE,
    original_value VARCHAR NOT NULL,
    unit VARCHAR NOT NULL,
    availability_date VARCHAR NOT NULL,
    valid_through_date VARCHAR NOT NULL,
    publication_date VARCHAR,
    revision_date VARCHAR,
    availability_quality VARCHAR NOT NULL,
    source_dataset VARCHAR NOT NULL,
    retrieved_at VARCHAR NOT NULL,
    raw_path VARCHAR NOT NULL,
    raw_sha256 VARCHAR NOT NULL,
    content_hash VARCHAR NOT NULL UNIQUE
);
CREATE INDEX historical_vintages_series ON historical_vintages (series_id);

CREATE TABLE vintage_checks (
    series_id VARCHAR PRIMARY KEY,                -- REFERENCES series(id)
    checked_at VARCHAR NOT NULL,
    realtime_through VARCHAR NOT NULL,
    detail VARCHAR NOT NULL
);
