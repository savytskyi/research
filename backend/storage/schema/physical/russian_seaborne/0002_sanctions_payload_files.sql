-- Russian seaborne copy of tanker_activity/0002. Sanctions list payloads move out of the table (tanker_activity/sanctions.py save_list): each distinct raw list is
-- kept once as an evidence file data/raw/sanctions/<authority>/<payload_sha256>, and rows keep its SHA-256.
-- Whole 30-50 MB lists as BLOB rows made every checkpoint of this table rewrite all stored payloads; at ~23 lists it
-- failed even in the heavy slot and blocked every later write to physical.duckdb (rehearsal 2026-12-08).
-- Rows written before this step keep their payload until the collector offloads it to the file (payload -> NULL).
ALTER TABLE russian_seaborne.sanctions ALTER COLUMN payload DROP NOT NULL;
ALTER TABLE russian_seaborne.sanctions ADD COLUMN payload_sha256 VARCHAR;
