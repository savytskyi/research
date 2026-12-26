-- system.sqlite: lightweight operational state (SQLite: many small concurrent writes from many processes).
-- Observation data never lives here; per-database ingest checkpoints are the truth for progress, and
-- storage.system.reconcile() rebuilds source_status from them after an interruption.
CREATE TABLE sync_runs (
    run_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    dataset TEXT NOT NULL,
    database_name TEXT,
    mode TEXT NOT NULL DEFAULT 'incremental',
    status TEXT NOT NULL CHECK (status IN ('running','success','partial','failed','interrupted','skipped')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    rows_before INTEGER,
    rows_after INTEGER,
    new_rows INTEGER NOT NULL DEFAULT 0,
    revised_rows INTEGER NOT NULL DEFAULT 0,
    batches INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    error TEXT,
    pid INTEGER,
    host TEXT
);
CREATE INDEX sync_runs_source ON sync_runs(source, dataset, started_at);
CREATE INDEX sync_runs_status ON sync_runs(status);

CREATE TABLE source_status (
    source TEXT NOT NULL,
    dataset TEXT NOT NULL,
    database_name TEXT,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_status TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    rows_committed INTEGER,
    checkpoint TEXT,                 -- JSON copy of the database checkpoint cursor (reconciled)
    checkpoint_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, dataset)
);

CREATE TABLE job_history (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    tier TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    exit_code INTEGER,
    detail TEXT
);
CREATE INDEX job_history_job ON job_history(job, started_at);

-- Collector run log (formerly logs/sync_runs.csv): one row per collector dataset update (lib.common.append_run_log).
CREATE TABLE run_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    synced_at_utc TEXT NOT NULL,
    source TEXT,
    dataset TEXT,
    status TEXT,
    rows_before INTEGER,
    rows_after INTEGER,
    new_rows INTEGER,
    revised_rows INTEGER,
    note TEXT
);
CREATE INDEX run_log_source ON run_log(source, dataset, synced_at_utc);
