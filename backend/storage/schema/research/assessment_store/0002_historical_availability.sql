-- Legacy imports may use the original ledger indexing time as an upper bound
-- on publication. A late upper bound alone does not prove look-ahead.
CREATE VIEW assessment_ledger.historical_availability AS
WITH timestamps AS (
    SELECT coalesce(s.assessment_id, l.assessment_id) AS assessment_id,
           coalesce(s.as_of, l.as_of) AS as_of,
           s.published_at,
           l.catalog_published_at,
           try_cast(s.published_at AS TIMESTAMPTZ) AS publication_time,
           try_cast(l.catalog_published_at AS TIMESTAMPTZ) AS catalog_time,
           (try_cast(coalesce(s.as_of, l.as_of) AS DATE) + INTERVAL 1 DAY)
               AT TIME ZONE 'UTC' AS cutoff,
           s.sha256 = l.sha256 AND s.as_of = l.as_of AS matching_snapshot
    FROM assessment_store.assessments s
    FULL JOIN assessment_ledger.assessments l USING (assessment_id)
)
SELECT assessment_id, as_of, published_at, catalog_published_at,
       CASE
           WHEN matching_snapshot AND catalog_time >= cutoff THEN 'look_ahead'
           WHEN matching_snapshot AND catalog_time <= publication_time
               AND publication_time < cutoff THEN 'point_in_time'
           ELSE 'unverified'
       END AS availability
FROM timestamps;

-- Preserve the raw ledger tables. Research views use only verified publications.
CREATE OR REPLACE VIEW assessment_ledger.daily_close AS
SELECT a.*
FROM assessment_ledger.assessments a
JOIN assessment_ledger.historical_availability h USING (assessment_id)
WHERE h.availability = 'point_in_time'
QUALIFY row_number() OVER (PARTITION BY a.as_of ORDER BY
    try_cast(h.published_at AS TIMESTAMPTZ) DESC, a.seq DESC) = 1;

CREATE OR REPLACE VIEW assessment_ledger.forecast_vintages AS
SELECT f.source, f.kind, f.item, f.period, f.metric, a.as_of, a.seq, f.value, f.vintage_sha256
FROM assessment_ledger.forecasts f
JOIN assessment_ledger.assessments a USING (assessment_id)
JOIN assessment_ledger.historical_availability h USING (assessment_id)
WHERE h.availability = 'point_in_time';
