-- Live trading-signal history (trading_signals/store.py), formerly data/trading_signals/history.sqlite3.
-- research.duckdb is shared by several components, so the tables live in their own DuckDB schema
-- `trading_signals` with the SQLite table and column names unchanged:
--   registries, evaluations, signal_states (+ indexes signal_states_signal, signal_states_transition).
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, BLOB -> BLOB (gzip JSON snapshot),
-- evaluations.id INTEGER PRIMARY KEY AUTOINCREMENT -> BIGINT DEFAULT nextval('trading_signals.evaluations_id_seq').
-- Foreign keys (evaluations.registry_digest -> registries, signal_states.evaluation_id -> evaluations) are kept in
-- code: DuckDB forbids updating a referenced parent (evaluations.last_confirmed_at moves forward).
-- New column: signal_states.position, the result order within an evaluation (SQLite read it back by rowid).
CREATE SCHEMA IF NOT EXISTS trading_signals;

CREATE TABLE trading_signals.registries (
    digest VARCHAR PRIMARY KEY,
    engine_version VARCHAR NOT NULL,
    registry VARCHAR NOT NULL,
    first_used_at VARCHAR NOT NULL
);

CREATE SEQUENCE trading_signals.evaluations_id_seq START 1;

CREATE TABLE trading_signals.evaluations (
    id BIGINT PRIMARY KEY DEFAULT nextval('trading_signals.evaluations_id_seq'),
    evaluated_at VARCHAR NOT NULL,
    last_confirmed_at VARCHAR NOT NULL,
    captured_at VARCHAR NOT NULL,
    mode VARCHAR NOT NULL CHECK (mode = 'live'),
    engine_version VARCHAR NOT NULL,
    registry_digest VARCHAR NOT NULL,          -- REFERENCES registries(digest)
    snapshot_digest VARCHAR NOT NULL,
    result_digest VARCHAR NOT NULL,
    snapshot BLOB NOT NULL,
    previous VARCHAR NOT NULL,
    providers VARCHAR NOT NULL,
    summary VARCHAR NOT NULL
);

CREATE TABLE trading_signals.signal_states (
    evaluation_id BIGINT NOT NULL,             -- REFERENCES evaluations(id)
    signal_id VARCHAR NOT NULL,
    position INTEGER NOT NULL,
    state VARCHAR NOT NULL,
    previous_state VARCHAR,
    transition VARCHAR,
    classification VARCHAR NOT NULL,
    strength DOUBLE,
    confidence DOUBLE,
    activated_at VARCHAR,
    active_since VARCHAR,
    observed_through VARCHAR,
    record VARCHAR NOT NULL,
    PRIMARY KEY (evaluation_id, signal_id)
);
CREATE INDEX signal_states_signal ON trading_signals.signal_states (signal_id, evaluation_id);
CREATE INDEX signal_states_transition ON trading_signals.signal_states (transition, evaluation_id);
