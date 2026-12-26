-- Pre-v5 OPEC forecasts and STEO/OPEC disagreements may depend on later editions.
-- Exclude affected assessments from the existing historical research views.
-- Legacy imports may use the original ledger indexing time as an upper bound
-- on publication. A late upper bound alone does not prove look-ahead.
CREATE OR REPLACE VIEW assessment_ledger.historical_availability AS
WITH timestamps AS (
    SELECT coalesce(s.assessment_id, l.assessment_id) AS assessment_id,
           coalesce(s.as_of, l.as_of) AS as_of,
           s.published_at,
           l.catalog_published_at,
           try_cast(s.published_at AS TIMESTAMPTZ) AS publication_time,
           try_cast(l.catalog_published_at AS TIMESTAMPTZ) AS catalog_time,
           (try_cast(coalesce(s.as_of, l.as_of) AS DATE) + INTERVAL 1 DAY)
               AT TIME ZONE 'UTC' AS cutoff,
           s.sha256 = l.sha256 AND s.as_of = l.as_of AS matching_snapshot,
           (l.methodology_version IS NULL OR l.methodology_version IN (
               'oil-evidence-v1', 'oil-evidence-v2', 'oil-evidence-v3', 'oil-evidence-v4'
           )) AND EXISTS (
               SELECT 1 FROM assessment_ledger.forecasts f
               WHERE f.assessment_id = l.assessment_id
                 AND f.source IN ('opec', 'source_disagreements')
           ) AS opec_timing_unverified
    FROM assessment_store.assessments s
    FULL JOIN assessment_ledger.assessments l USING (assessment_id)
)
SELECT assessment_id, as_of, published_at, catalog_published_at,
       CASE
           WHEN matching_snapshot AND catalog_time >= cutoff THEN 'look_ahead'
           WHEN opec_timing_unverified THEN 'unverified'
           WHEN matching_snapshot AND catalog_time <= publication_time
               AND publication_time < cutoff THEN 'point_in_time'
           ELSE 'unverified'
       END AS availability
FROM timestamps;
