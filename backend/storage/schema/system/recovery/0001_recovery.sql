-- Recovery tasks, their event log and manual uploads (recovery/store.py), formerly data/recovery/recovery.sqlite3.
-- Operational state: stays SQLite, now in system.sqlite (storage.for_root(root).write('system')).
-- Tables, columns and indexes unchanged from the former SQLite schema (CREATE ... IF NOT EXISTS dropped: the
-- migration runs once).
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY,
  task_key TEXT NOT NULL,
  source TEXT NOT NULL,
  source_name TEXT NOT NULL,
  report TEXT NOT NULL,
  report_name TEXT NOT NULL,
  period TEXT NOT NULL,
  origin TEXT NOT NULL,              -- collector | source_status | manual
  upload_supported INTEGER NOT NULL,
  official_url TEXT,
  download_url TEXT,
  status TEXT NOT NULL,
  stage TEXT,
  reason TEXT,
  detail TEXT,
  http_status INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  first_failed_at TEXT,
  last_attempted_at TEXT,
  link_opened_at TEXT,
  retry_requested_at TEXT,
  resolved_at TEXT,
  resolution TEXT,                   -- automatic | manual_upload
  reopened INTEGER NOT NULL DEFAULT 0,
  note TEXT
);
CREATE UNIQUE INDEX tasks_open_key ON tasks(task_key) WHERE status != 'completed';
CREATE INDEX tasks_status ON tasks(status, updated_at);
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  at TEXT NOT NULL,
  kind TEXT NOT NULL,                -- failure | success | created | retry_requested | link_opened | upload | processing | reopened | resolved
  stage TEXT,
  reason TEXT,
  message TEXT,
  data TEXT
);
CREATE INDEX events_task ON events(task_id, id);
CREATE TABLE uploads (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  filename TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  file_type TEXT,
  stored_path TEXT,
  allow_revision INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,              -- rejected | queued | processing | completed | failed
  stage TEXT,
  reason TEXT,
  error TEXT,
  warnings TEXT,
  result TEXT,
  pid INTEGER,
  uploaded_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX uploads_task ON uploads(task_id, id);
CREATE INDEX uploads_sha ON uploads(sha256);
