-- physical.duckdb / russian_seaborne: Russian seaborne AIS evidence (russian_seaborne/, route 'russian_seaborne').
--
-- Formerly its own SQLite file data/raw/russian_seaborne/evidence.sqlite, separate from tanker activity's
-- data/raw/tanker_activity/evidence.sqlite. Both now live in physical.duckdb, so Russian seaborne keeps its own
-- DuckDB schema `russian_seaborne`: its raw/reception/sanctions never mix with tanker activity's tables in `main`.
-- russian_seaborne/evidence.py hands out tanker_activity.core.Evidence(root, schema='russian_seaborne'), which sets
-- search_path to this schema alone, so the shared tanker_activity code (store, process, sanctions) runs unchanged
-- with unqualified table names.
--
-- Mapping from the SQLite tables (names and columns unchanged):
--   raw, reception, sanctions  tanker_activity/core.py database() (same shape as physical/tanker_activity/0001)
--   import_files               russian_seaborne/ais.py backfill(): verified file hash cache, keyed by resolved path
--   imports                    russian_seaborne/ais.py backfill(): resumable import cursor per (file hash, source)
--   norwegian_transit          russian_seaborne/norway.py schema(); its index norwegian_transit_time is not recreated
--                              (insert-only table read with ORDER BY ... LIMIT 250; DuckDB zone maps suffice)
-- Types: TEXT -> VARCHAR (ISO-8601 timestamps and JSON kept as identical strings), BLOB -> BLOB,
--   INTEGER offset/rows -> BIGINT, INTEGER complete (0/1) -> INTEGER, INTEGER PRIMARY KEY -> sequence.
-- Reserved words in DuckDB, quote them in SQL: "at", "offset", "timestamp".
CREATE SCHEMA IF NOT EXISTS russian_seaborne;

CREATE TABLE russian_seaborne.raw (
    id VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,
    received_at VARCHAR NOT NULL,
    payload VARCHAR NOT NULL,
    rights VARCHAR NOT NULL
);

CREATE SEQUENCE russian_seaborne.reception_id_seq;
CREATE TABLE russian_seaborne.reception (
    id BIGINT PRIMARY KEY DEFAULT nextval('russian_seaborne.reception_id_seq'),
    "at" VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    detail VARCHAR
);

CREATE TABLE russian_seaborne.sanctions (
    id VARCHAR PRIMARY KEY,
    authority VARCHAR NOT NULL,
    fetched_at VARCHAR NOT NULL,
    source_url VARCHAR NOT NULL,
    payload BLOB NOT NULL,
    entries VARCHAR NOT NULL
);

CREATE TABLE russian_seaborne.import_files (
    path VARCHAR PRIMARY KEY,
    fingerprint VARCHAR,
    file_sha256 VARCHAR
);

CREATE TABLE russian_seaborne.imports (
    id VARCHAR PRIMARY KEY,
    "offset" BIGINT,
    "rows" BIGINT,
    complete INTEGER,
    file_sha256 VARCHAR,
    received_at VARCHAR
);

CREATE TABLE russian_seaborne.norwegian_transit (
    id VARCHAR PRIMARY KEY,
    mmsi VARCHAR,
    "timestamp" VARCHAR,
    received_at VARCHAR,
    payload VARCHAR
);
