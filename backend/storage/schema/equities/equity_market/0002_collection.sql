ALTER TABLE equity_bar_observations ADD COLUMN raw JSON;

CREATE OR REPLACE VIEW equity_latest_bars AS
SELECT * FROM equity_bar_observations
QUALIFY row_number() OVER (
    PARTITION BY instrument_id, provider, reference, interval, basis, session, start_at
    ORDER BY observed_at DESC, revision_id DESC
) = 1;

CREATE TABLE equity_collection_windows (
    collection_key VARCHAR NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    outcome JSON NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (collection_key, start_date, end_date)
);
