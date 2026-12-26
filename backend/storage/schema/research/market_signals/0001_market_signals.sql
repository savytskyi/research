-- Market signal records (market_signals/, MARKET_SIGNALS.md), formerly data/market_signals/signals.sqlite3.
-- research.duckdb is shared by several components, so the tables live in the DuckDB schema `market_signals` with the
-- SQLite table and column names unchanged (market_signals/store.py sets search_path, queries stay unqualified).
-- Derived and rebuildable from the energy catalog, except external_points / pricing observation_changes, which hold
-- first-seen evidence for prepared pricing files.
--
-- Mapping from market_signals/schema.sql (schema_version 1):
--   TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT (ids, watermarks, counts) / INTEGER (0/1 flags).
--   runs.id / observation_changes.id INTEGER PRIMARY KEY -> BIGINT DEFAULT nextval(...) (RETURNING id).
--   changes_catalog_revision: partial UNIQUE (revision_id) WHERE revision_id IS NOT NULL -> plain UNIQUE (NULLs are
--   distinct in DuckDB, so pricing rows without a revision id stay unlimited).
--   Non-unique indexes (changes_by_series, changes_by_time, signals_series, signals_latest) are not recreated.
--   schema_version table dropped (storage._schema_migrations versions this component).
CREATE SCHEMA IF NOT EXISTS market_signals;

CREATE SEQUENCE market_signals.runs_id_seq START 1;
CREATE TABLE market_signals.runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_signals.runs_id_seq'),
    mode VARCHAR NOT NULL CHECK (mode IN ('incremental', 'full')),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,
    engine_version VARCHAR NOT NULL,
    config_digest VARCHAR NOT NULL,
    catalog_watermark BIGINT,
    previous_watermark BIGINT,
    pricing_digest VARCHAR,
    series_evaluated BIGINT DEFAULT 0,
    records_written BIGINT DEFAULT 0,
    changes_detected BIGINT DEFAULT 0,
    disagreements_flagged BIGINT DEFAULT 0,
    detail VARCHAR
);

-- Every eligible series and the assignment it was evaluated with.
CREATE TABLE market_signals.series_state (
    series_key VARCHAR PRIMARY KEY,
    origin VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    profile VARCHAR NOT NULL,
    relevance DOUBLE NOT NULL,
    market VARCHAR NOT NULL,
    last_period VARCHAR,
    computed_run_id BIGINT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    meta VARCHAR NOT NULL
);

-- Detected publication events per observation: new_period, backfill, revision, withdrawal, restoration.
CREATE SEQUENCE market_signals.observation_changes_id_seq START 1;
CREATE TABLE market_signals.observation_changes (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_signals.observation_changes_id_seq'),
    run_id BIGINT NOT NULL,
    origin VARCHAR NOT NULL,
    series_key VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    value DOUBLE,
    previous_value DOUBLE,
    revision_abs DOUBLE,
    revision_pct DOUBLE,
    revision_sigma DOUBLE,
    material INTEGER NOT NULL DEFAULT 0,
    revision_id BIGINT,
    superseded_revision_id BIGINT,
    catalog_run_id BIGINT,
    detected_at VARCHAR NOT NULL
);
CREATE UNIQUE INDEX changes_catalog_revision ON market_signals.observation_changes (revision_id);

-- Full evidence records for the latest detail_periods observations of every eligible series.
CREATE TABLE market_signals.signals (
    id VARCHAR PRIMARY KEY,
    series_key VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    run_id BIGINT NOT NULL,
    is_latest INTEGER NOT NULL,
    statistical_score DOUBLE,
    impact_score DOUBLE,
    significance DOUBLE,
    direction VARCHAR NOT NULL,
    development_status VARCHAR NOT NULL,
    detected_at VARCHAR,
    market VARCHAR NOT NULL,
    profile VARCHAR NOT NULL,
    record VARCHAR NOT NULL,
    input_hash VARCHAR NOT NULL
);

-- Compact statistics for every observation since history_start (full historical recomputation).
CREATE TABLE market_signals.signal_history (
    series_key VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    value DOUBLE,
    change DOUBLE,
    pct_change DOUBLE,
    yoy_change DOUBLE,
    seasonal_deviation DOUBLE,
    percentile DOUBLE,
    anomaly_z DOUBLE,
    statistical_score DOUBLE,
    direction VARCHAR,
    PRIMARY KEY (series_key, period)
);

CREATE TABLE market_signals.disagreements (
    id VARCHAR PRIMARY KEY,
    run_id BIGINT NOT NULL,
    group_key VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    flagged INTEGER NOT NULL,
    score DOUBLE,
    record VARCHAR NOT NULL
);

-- Last-seen values of prepared pricing series, for new-period/revision detection.
CREATE TABLE market_signals.external_points (
    series_key VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    value DOUBLE,
    first_seen_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (series_key, period)
);
