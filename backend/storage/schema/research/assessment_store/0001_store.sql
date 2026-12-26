-- Oil Market assessment store (assessment/storage.py, assessment/history.py), formerly the filesystem store
-- data/derived/oil_market/cas/ (gzip blob per chunk, gzip node tree per object) and history.json/current.json.
--
-- Logical identity is unchanged: a frozen object or saved assessment is named by the SHA-256 of its canonical JSON
-- bytes and rebuilt and verified byte for byte on every read. Rows are content addressed and immutable: they are only
-- ever inserted (INSERT OR IGNORE), never updated or deleted, so a retried or interrupted run cannot change one.
-- Blobs and objects of a run may be committed in several bounded transactions before its publication; an assessment
-- exists only once its row in `assessments` is committed (one transaction together with its ledger rows).
CREATE SCHEMA IF NOT EXISTS assessment_store;

-- Chunks of logical objects: gzip of the chunk's canonical JSON; sha256 names the uncompressed bytes.
CREATE TABLE assessment_store.blobs (
    sha256 VARCHAR PRIMARY KEY,
    size BIGINT NOT NULL,              -- uncompressed bytes
    content BLOB NOT NULL              -- gzip (mtime 0)
);

-- Logical objects: gzip of the canonical node tree {format, sha256, size, node} (assessment/storage.py).
CREATE TABLE assessment_store.objects (
    sha256 VARCHAR PRIMARY KEY,        -- SHA-256 of the object's canonical JSON bytes
    size BIGINT NOT NULL,              -- canonical JSON bytes
    node BLOB NOT NULL                 -- gzip of the canonical node tree
);

-- Saved assessments in publication order (formerly data/derived/oil_market/history.json; the latest row replaces
-- current.json). seq continues after the entries of a legacy history.json, which stay readable and are listed first.
CREATE TABLE assessment_store.assessments (
    seq BIGINT PRIMARY KEY,
    assessment_id VARCHAR NOT NULL UNIQUE,
    sha256 VARCHAR NOT NULL,           -- the snapshot object (assessment_store.objects)
    as_of VARCHAR NOT NULL,
    direction VARCHAR,
    confidence VARCHAR,
    evidence_id VARCHAR NOT NULL,
    previous_assessment_id VARCHAR,
    energy_generation BIGINT,          -- the energy catalog generation (fundamentals.duckdb) the inputs were read from
    published_at VARCHAR NOT NULL
);
