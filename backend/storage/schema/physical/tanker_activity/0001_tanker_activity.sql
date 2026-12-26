-- physical.duckdb / tanker_activity: experimental Yanbu AIS evidence (tanker_activity/, route 'tanker_activity').
--
-- Mapping from the former SQLite database data/raw/tanker_activity/evidence.sqlite (tanker_activity/core.py
-- database(); table and column names unchanged):
--   raw        immutable received AIS messages, keyed by content digest (INSERT OR IGNORE keeps the first receipt)
--   reception  stream connection log; INTEGER PRIMARY KEY row id -> sequence reception_id_seq
--   sanctions  retrieved official sanctions-list snapshots (raw list bytes + parsed vessel entries)
-- Types: TEXT -> VARCHAR (ISO-8601 timestamps and JSON kept as identical strings), BLOB -> BLOB.
-- "at" is a reserved word in DuckDB: quote it ("at") in SQL.

CREATE TABLE raw (
    id VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,
    received_at VARCHAR NOT NULL,
    payload VARCHAR NOT NULL,
    rights VARCHAR NOT NULL
);

CREATE SEQUENCE reception_id_seq;
CREATE TABLE reception (
    id BIGINT PRIMARY KEY DEFAULT nextval('reception_id_seq'),
    "at" VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    detail VARCHAR
);

CREATE TABLE sanctions (
    id VARCHAR PRIMARY KEY,
    authority VARCHAR NOT NULL,
    fetched_at VARCHAR NOT NULL,
    source_url VARCHAR NOT NULL,
    payload BLOB NOT NULL,
    entries VARCHAR NOT NULL
);
