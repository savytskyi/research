CREATE TABLE equity_collection_settings (
    instrument_id VARCHAR PRIMARY KEY,
    enabled BOOLEAN NOT NULL,
    intervals VARCHAR[] NOT NULL,
    priority INTEGER NOT NULL,
    stream_quotes BOOLEAN NOT NULL,
    stream_minutes BOOLEAN NOT NULL
);

CREATE TABLE equity_backfills (
    instrument_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    requested_from DATE,
    end_date DATE NOT NULL,
    cursor_date DATE NOT NULL,
    floor_date DATE,
    status VARCHAR NOT NULL,
    error VARCHAR,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (instrument_id, provider, interval)
);

CREATE TABLE equity_gaps (
    instrument_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    session_date DATE NOT NULL,
    missing INTEGER NOT NULL,
    next_attempt TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (instrument_id, provider, interval, session_date)
);

ALTER TABLE equity_bar_observations ADD COLUMN origin VARCHAR DEFAULT 'historical';
CREATE OR REPLACE VIEW equity_latest_bars AS
SELECT * FROM equity_bar_observations
QUALIFY row_number() OVER (
    PARTITION BY instrument_id, provider, reference, interval, basis, session, start_at
    ORDER BY (origin = 'historical') DESC, observed_at DESC, revision_id DESC
) = 1;

CREATE TABLE equity_quote_observations (
    instrument_id VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    trade_at TIMESTAMPTZ,
    feed VARCHAR NOT NULL,
    bid DOUBLE,
    ask DOUBLE,
    last DOUBLE,
    PRIMARY KEY (instrument_id, received_at)
);

CREATE TABLE equity_stream_status (
    instrument_id VARCHAR PRIMARY KEY,
    status VARCHAR NOT NULL,
    feed VARCHAR NOT NULL,
    error VARCHAR,
    checked_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE equity_series_success (
    instrument_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    interval VARCHAR NOT NULL,
    basis VARCHAR NOT NULL,
    session VARCHAR NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (instrument_id, provider, reference, interval, basis, session)
);
