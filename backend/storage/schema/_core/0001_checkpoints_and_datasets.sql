-- Applied to every DuckDB database. Ingestion checkpoints live in the same file as the observations they
-- describe and are written in the same transaction, so a committed checkpoint never points past committed data
-- and an interrupted batch leaves both unchanged.
CREATE TABLE _ingest_checkpoints (
    dataset VARCHAR NOT NULL,          -- dataset id, e.g. 'cftc.disaggregated'
    scope VARCHAR NOT NULL,            -- independent progress stream within the dataset ('' = whole dataset)
    cursor JSON,                       -- collector-defined resume position (last period, page token, file id ...)
    rows_committed BIGINT NOT NULL DEFAULT 0,
    batches_committed BIGINT NOT NULL DEFAULT 0,
    mode VARCHAR NOT NULL DEFAULT 'incremental',   -- 'backfill' | 'incremental'
    complete BOOLEAN NOT NULL DEFAULT FALSE,        -- a backfill reached its end
    run_id VARCHAR,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (dataset, scope)
);

-- Tabular datasets (storage.datasets): observations live as typed rows in a table shared by datasets of the same
-- structure (config/storage.json "dataset_tables"), tagged with the dataset id; this registry holds each dataset's
-- own column list, types and revision. A per-dataset view (view_name) exposes its current rows natively.
CREATE TABLE _datasets (
    dataset VARCHAR PRIMARY KEY,       -- e.g. 'clean.fred.brent_daily'
    table_name VARCHAR NOT NULL,       -- shared typed table holding the rows
    view_name VARCHAR NOT NULL,        -- native SQL view of the dataset (typed columns, original names)
    kind VARCHAR NOT NULL CHECK (kind IN ('snapshot', 'editions')),
    legacy_path VARCHAR,               -- root-relative path of the former primary CSV file (optional export target)
    columns JSON NOT NULL,             -- [{"name", "column", "type", "format"}, ...] in writer order
    row_count BIGINT NOT NULL,
    fingerprint VARCHAR,               -- hash of the last written frame: an identical write is a no-op
    revision BIGINT NOT NULL,          -- +1 for every write that changed rows or columns
    rows_inserted BIGINT NOT NULL DEFAULT 0,   -- last changing write
    rows_deleted BIGINT NOT NULL DEFAULT 0,
    edition_seq INTEGER NOT NULL DEFAULT 0,    -- editions: sequence number of the latest edition
    canonical_sha256 VARCHAR,          -- cached digest of the canonical CSV rendering at canonical_revision
    canonical_revision BIGINT,
    export_sha256 VARCHAR,             -- digest of the CSV export last written to legacy_path (overwrite guard)
    export_blocked VARCHAR,            -- why the last export was not written (a pre-existing legacy file)
    updated_at TIMESTAMPTZ NOT NULL
);

-- Immutable generations of edition datasets (fast-source 'versions/<id>/<name>.csv'). Rows are stored once and
-- carry the validity interval [_valid_from, _valid_to) of edition sequence numbers they belong to, so a new
-- generation that repeats most of the previous one stores only the rows that changed.
CREATE TABLE _dataset_editions (
    dataset VARCHAR NOT NULL,
    edition VARCHAR NOT NULL,
    seq INTEGER NOT NULL,
    legacy_path VARCHAR,
    columns JSON NOT NULL,
    row_count BIGINT NOT NULL,
    fingerprint VARCHAR,
    canonical_sha256 VARCHAR,
    rows_inserted BIGINT NOT NULL DEFAULT 0,
    rows_deleted BIGINT NOT NULL DEFAULT 0,
    export_sha256 VARCHAR,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (dataset, edition)
);
