-- Reconstructed signal research (trading_signals/research_store.py), formerly data/trading_signals/research.sqlite3.
-- Kept apart from the live history in its own DuckDB schema `signal_research` (both former databases had a
-- `registries` table with different columns); SQLite table and column names unchanged:
--   registries, runs, daily_states, snapshots, events, artifacts.
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, BLOB -> BLOB (gzip JSON), WITHOUT ROWID tables -> ordinary tables with
-- the same primary keys, runs.id INTEGER PRIMARY KEY AUTOINCREMENT -> BIGINT DEFAULT nextval(...).
-- runs.registry_digest REFERENCES registries(digest) is kept in code (DuckDB forbids updating referenced parents).
CREATE SCHEMA IF NOT EXISTS signal_research;

CREATE TABLE signal_research.registries (
    digest VARCHAR PRIMARY KEY,
    registry VARCHAR NOT NULL
);

CREATE SEQUENCE signal_research.runs_id_seq START 1;

CREATE TABLE signal_research.runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('signal_research.runs_id_seq'),
    created_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    mode VARCHAR NOT NULL CHECK (mode = 'research'),
    engine_version VARCHAR NOT NULL,
    registry_digest VARCHAR NOT NULL,          -- REFERENCES registries(digest)
    start_day VARCHAR NOT NULL,
    end_day VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    params VARCHAR NOT NULL,
    summary VARCHAR
);

CREATE TABLE signal_research.daily_states (
    run_id BIGINT NOT NULL,
    signal_id VARCHAR NOT NULL,
    day VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    strength DOUBLE,
    PRIMARY KEY (run_id, signal_id, day)
);

CREATE TABLE signal_research.snapshots (
    run_id BIGINT NOT NULL,
    day VARCHAR NOT NULL,
    evaluated_at VARCHAR NOT NULL,
    result_digest VARCHAR NOT NULL,
    snapshot BLOB NOT NULL,
    previous VARCHAR NOT NULL,
    PRIMARY KEY (run_id, day)
);

CREATE TABLE signal_research.events (
    run_id BIGINT NOT NULL,
    signal_id VARCHAR NOT NULL,
    day VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    transition VARCHAR,
    record BLOB NOT NULL,
    PRIMARY KEY (run_id, signal_id, day)
);

CREATE TABLE signal_research.artifacts (
    run_id BIGINT NOT NULL,
    name VARCHAR NOT NULL,
    body BLOB NOT NULL,
    PRIMARY KEY (run_id, name)
);
