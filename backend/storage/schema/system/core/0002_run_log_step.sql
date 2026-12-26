-- Which sync step wrote each run-log row (orchestration/runner.py passes OIL_RUN_ID and OIL_STEP to every step), so a
-- step's row counts no longer include rows written meanwhile by steps of other, concurrently running tiers.
ALTER TABLE run_log ADD COLUMN run_id TEXT;
ALTER TABLE run_log ADD COLUMN step TEXT;
