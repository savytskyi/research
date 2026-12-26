CREATE TABLE equity_instruments (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    kind VARCHAR NOT NULL CHECK (kind IN ('stock', 'etf', 'index')),
    venue VARCHAR NOT NULL,
    currency VARCHAR NOT NULL,
    timezone VARCHAR NOT NULL
);

CREATE TABLE equity_provider_refs (
    provider VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    instrument_id VARCHAR NOT NULL REFERENCES equity_instruments(id),
    exchange VARCHAR,
    valid_from DATE,
    PRIMARY KEY (provider, reference)
);

-- Append a revision only when a delivered value changes. Daily starts encode the session
-- date at UTC midnight; minute starts are exchange instants. Volume is in publisher units.
CREATE SEQUENCE equity_revision_id;

CREATE TABLE equity_bar_observations (
    instrument_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    interval VARCHAR NOT NULL CHECK (interval IN ('1d', '1m')),
    basis VARCHAR NOT NULL CHECK (basis IN ('split_adjusted', 'unadjusted', 'index_level')),
    session VARCHAR NOT NULL CHECK (session IN ('regular', 'publisher')),
    start_at TIMESTAMPTZ NOT NULL,
    session_date DATE NOT NULL,
    open DOUBLE NOT NULL,
    high DOUBLE NOT NULL,
    low DOUBLE NOT NULL,
    close DOUBLE NOT NULL,
    volume DOUBLE,
    adjusted_close DOUBLE,
    observed_at TIMESTAMPTZ NOT NULL,
    revision_id BIGINT DEFAULT nextval('equity_revision_id'),
    FOREIGN KEY (provider, reference) REFERENCES equity_provider_refs(provider, reference)
);

CREATE VIEW equity_latest_bars AS
SELECT * FROM equity_bar_observations
QUALIFY row_number() OVER (
    PARTITION BY instrument_id, provider, reference, interval, basis, session, start_at
    ORDER BY observed_at DESC, revision_id DESC
) = 1;
