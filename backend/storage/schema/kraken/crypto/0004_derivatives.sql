DROP VIEW crypto_latest;
ALTER TABLE crypto_observations ADD COLUMN open_interest_quote DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN account_ratio DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN top_account_ratio DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN top_position_ratio DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN top_open_interest DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN taker_buy DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN taker_sell DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN taker_ratio DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN liquidation_total DECIMAL(38,18);
ALTER TABLE crypto_observations ADD COLUMN indicated_funding DECIMAL(38,18);

CREATE OR REPLACE VIEW crypto_latest AS
WITH timestamps AS (
    SELECT * REPLACE (CASE WHEN starts_with(instrument, 'binance:') AND feed = 'funding'
             THEN ((time_ms + 500) // 1000) * 1000 ELSE time_ms END AS time_ms)
    FROM crypto_observations
)
SELECT * FROM timestamps
QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1;

CREATE TABLE crypto_liquidations (
    instrument VARCHAR NOT NULL,
    event_id VARCHAR NOT NULL,
    time_ms BIGINT NOT NULL,
    side VARCHAR NOT NULL CHECK (side IN ('long', 'short')),
    price DECIMAL(38,18) NOT NULL,
    quantity DECIMAL(38,18) NOT NULL,
    PRIMARY KEY (instrument, event_id)
);
