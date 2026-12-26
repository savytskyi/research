-- A successful run ties the validated timestamp to its input digest. Keep
-- original revision timestamps and raw receipts for audit and recovery.
ALTER TABLE sync_runs ADD COLUMN input_validated_at VARCHAR;

CREATE VIEW observation_revision_availability AS
SELECT r.*, s.input_validated_at,
    CASE
        WHEN s.input_validated_at IS NULL THEN
            -- The legacy clock truncated to seconds. The following second
            -- bounds acquisition even when start and finish show the same time.
            strftime(
                (TRY_CAST(s.finished_at AS TIMESTAMPTZ) + INTERVAL '1 second') AT TIME ZONE 'UTC',
                '%Y-%m-%dT%H:%M:%S.%fZ'
            )
        -- An interrupted batch must remain invisible as a partial snapshot.
        WHEN s.source = 'UN Comtrade' THEN s.finished_at
        ELSE s.input_validated_at
    END AS available_at
FROM observation_revisions r
LEFT JOIN sync_runs s ON s.id = r.run_id AND s.input_sha256 = r.raw_sha256
    AND s.status = 'ok'
    AND regexp_matches(s.finished_at, '(Z|[+-][0-9]{2}:[0-9]{2})$')
    AND TRY_CAST(s.finished_at AS TIMESTAMPTZ) >= TRY_CAST(s.started_at AS TIMESTAMPTZ);
