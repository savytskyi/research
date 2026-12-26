-- Hold publication for one adjusted daily series while its archive is reconciled.
CREATE TABLE equity_adjustment_refresh (
    instrument_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    basis VARCHAR NOT NULL,
    session VARCHAR NOT NULL,
    generation UUID NOT NULL,
    pending BOOLEAN NOT NULL,
    reconciled_at TIMESTAMPTZ,
    evidence JSON NOT NULL DEFAULT '{}',
    actions VARCHAR[] NOT NULL DEFAULT [],
    PRIMARY KEY (instrument_id, provider, reference, interval, basis, session)
);

CREATE VIEW equity_latest_observed_bars AS
SELECT * FROM equity_bar_observations
QUALIFY row_number() OVER (
    PARTITION BY instrument_id, provider, reference, interval, basis, session, start_at
    ORDER BY (origin = 'historical') DESC, observed_at DESC, revision_id DESC
) = 1;

CREATE OR REPLACE VIEW equity_latest_bars AS
SELECT bars.*
FROM equity_latest_observed_bars bars
ANTI JOIN (SELECT * FROM equity_adjustment_refresh WHERE pending) refresh
USING (instrument_id, provider, reference, interval, basis, session);
