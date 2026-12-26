-- Historical signal and forecast ledger (assessment/ledger.py), formerly data/derived/oil_market/ledger.sqlite3.
-- research.duckdb is shared by several components, so the ledger lives in its own DuckDB schema
-- `assessment_ledger`; SQLite table, view, index and column names are unchanged:
--   assessments, dimension_signals, evidence_signals, forecasts, changes;
--   views daily_close, evidence_revisions, forecast_vintages.
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT (assessments.seq: the history.json position,
-- assigned by the writer, not an auto id). REFERENCES assessments(assessment_id) are kept in code (one
-- transaction per assessment writes all of its rows).
CREATE SCHEMA IF NOT EXISTS assessment_ledger;

CREATE TABLE assessment_ledger.assessments (
    seq BIGINT PRIMARY KEY,
    assessment_id VARCHAR NOT NULL UNIQUE,
    sha256 VARCHAR NOT NULL,
    as_of VARCHAR NOT NULL,
    previous_assessment_id VARCHAR,
    methodology_version VARCHAR,
    git_commit VARCHAR,
    code_sha256 VARCHAR,
    policy_sha256 VARCHAR,
    catalog_published_at VARCHAR,
    revision_watermark BIGINT,
    marker_basis VARCHAR,
    overall_direction VARCHAR,
    overall_confidence VARCHAR,
    overall_state VARCHAR,
    market_direction VARCHAR,
    market_confidence VARCHAR,
    market_relationship VARCHAR,
    change_count BIGINT NOT NULL,
    error_count BIGINT NOT NULL,
    indexed_at VARCHAR NOT NULL
);

CREATE TABLE assessment_ledger.dimension_signals (
    assessment_id VARCHAR NOT NULL,            -- REFERENCES assessments(assessment_id)
    dimension VARCHAR NOT NULL,
    kind VARCHAR,
    direction VARCHAR,
    confidence VARCHAR,
    state VARCHAR,
    regime VARCHAR,
    eligible_inputs BIGINT,
    expected_inputs BIGINT,
    PRIMARY KEY (assessment_id, dimension)
);

CREATE TABLE assessment_ledger.evidence_signals (
    assessment_id VARCHAR NOT NULL,            -- REFERENCES assessments(assessment_id)
    dimension VARCHAR NOT NULL,
    evidence_id VARCHAR NOT NULL,
    source VARCHAR,
    source_series_id VARCHAR,
    title VARCHAR,
    unit VARCHAR,
    frequency VARCHAR,
    role VARCHAR,
    family VARCHAR,
    rule VARCHAR,
    eligible BIGINT,
    direction VARCHAR,
    reason VARCHAR,
    freshness VARCHAR,
    period VARCHAR,
    reported_period VARCHAR,
    current DOUBLE,
    recent_change DOUBLE,
    recent_pct DOUBLE,
    percentile DOUBLE,
    coverage DOUBLE,
    input_sha256 VARCHAR,
    revision_id BIGINT,
    raw_sha256 VARCHAR,
    PRIMARY KEY (assessment_id, dimension, evidence_id)
);

CREATE TABLE assessment_ledger.forecasts (
    assessment_id VARCHAR NOT NULL,            -- REFERENCES assessments(assessment_id)
    source VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    item VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    value DOUBLE,
    unit VARCHAR,
    direction VARCHAR,
    vintage_sha256 VARCHAR,
    PRIMARY KEY (assessment_id, source, kind, item, period, metric)
);

CREATE TABLE assessment_ledger.changes (
    assessment_id VARCHAR NOT NULL,            -- REFERENCES assessments(assessment_id)
    position BIGINT NOT NULL,
    dimension VARCHAR,
    input VARCHAR,
    revision_changed BIGINT,
    before VARCHAR,
    after VARCHAR,
    PRIMARY KEY (assessment_id, position)
);

CREATE INDEX evidence_by_series ON assessment_ledger.evidence_signals (evidence_id, period);
CREATE INDEX assessments_by_day ON assessment_ledger.assessments (as_of, seq);
CREATE INDEX forecasts_by_period ON assessment_ledger.forecasts (source, metric, period);

-- Last publication of each day: the daily "what the dashboard believed" series.
CREATE VIEW assessment_ledger.daily_close AS
    SELECT a.* FROM assessment_ledger.assessments a
    JOIN (SELECT as_of, MAX(seq) AS seq FROM assessment_ledger.assessments GROUP BY as_of) d ON d.seq = a.seq;

-- The same evidence period valued differently by successive assessments.
CREATE VIEW assessment_ledger.evidence_revisions AS
    SELECT e.evidence_id, e.period, a.seq, a.as_of, a.assessment_id, e.current, e.revision_id, e.input_sha256
    FROM assessment_ledger.evidence_signals e JOIN assessment_ledger.assessments a USING (assessment_id)
    WHERE (e.evidence_id, e.period) IN (SELECT evidence_id, period FROM assessment_ledger.evidence_signals
                                        WHERE period IS NOT NULL
                                        GROUP BY evidence_id, period HAVING COUNT(DISTINCT current) > 1);

-- Forecast vintages: each assessment's forecast for a target period, for revision/outcome analysis.
CREATE VIEW assessment_ledger.forecast_vintages AS
    SELECT f.source, f.kind, f.item, f.period, f.metric, a.as_of, a.seq, f.value, f.vintage_sha256
    FROM assessment_ledger.forecasts f JOIN assessment_ledger.assessments a USING (assessment_id);
