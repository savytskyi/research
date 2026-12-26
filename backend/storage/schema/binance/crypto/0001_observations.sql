CREATE TABLE crypto_observations (
    instrument VARCHAR NOT NULL,
    feed VARCHAR NOT NULL,
    time_ms BIGINT NOT NULL,
    received_ns BIGINT NOT NULL,
    source VARCHAR NOT NULL,
    open DECIMAL(38,18),
    high DECIMAL(38,18),
    low DECIMAL(38,18),
    close DECIMAL(38,18),
    volume DECIMAL(38,18),
    funding DECIMAL(38,18),
    mark DECIMAL(38,18),
    premium DECIMAL(38,18),
    funding_interval_hours DECIMAL(38,18),
    index_price DECIMAL(38,18),
    open_interest DECIMAL(38,18),
    PRIMARY KEY (instrument, feed, time_ms, received_ns)
);

CREATE VIEW crypto_latest AS
SELECT *
FROM crypto_observations
QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1;
