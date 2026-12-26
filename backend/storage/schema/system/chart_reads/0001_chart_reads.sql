-- Chart read tracking (orchestration/chart_reads.py): the change dots' read state, formerly three tables in
-- data/recovery/recovery.sqlite3. Operational state: stays SQLite, now in system.sqlite. Tables and columns unchanged.
CREATE TABLE chart_reads (
  chart_key TEXT PRIMARY KEY,
  page TEXT NOT NULL,
  seen TEXT NOT NULL,                -- JSON {source id: revision viewed}
  read_at TEXT NOT NULL
);
CREATE TABLE chart_pages (
  page TEXT NOT NULL,
  chart_key TEXT NOT NULL,
  sources TEXT NOT NULL,             -- JSON [source id, ...]
  updated_at TEXT NOT NULL,
  PRIMARY KEY (page, chart_key)
);
CREATE TABLE chart_read_baseline (
  source TEXT PRIMARY KEY,
  revision INTEGER NOT NULL,
  at TEXT NOT NULL
);
