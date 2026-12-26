DROP VIEW crypto_latest;

ALTER TABLE crypto_observations ALTER COLUMN volume SET DATA TYPE DECIMAL(38,24);

CREATE OR REPLACE VIEW crypto_latest AS
WITH timestamps AS (
    SELECT * REPLACE (CASE WHEN starts_with(instrument, 'binance:') AND feed = 'funding'
             THEN ((time_ms + 500) // 1000) * 1000 ELSE time_ms END AS time_ms)
    FROM crypto_observations
)
SELECT * FROM timestamps
QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1;
