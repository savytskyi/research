-- Per-run receipt of the bytes. A deduplicated raw_inputs row cannot date retries.
ALTER TABLE sync_runs ADD COLUMN input_acquired_at VARCHAR;
