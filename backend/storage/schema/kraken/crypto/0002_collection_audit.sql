ALTER TABLE crypto_observations ADD COLUMN source_time_ms BIGINT;

CREATE TABLE crypto_stream_counts (
    instrument VARCHAR NOT NULL,
    feed VARCHAR NOT NULL,
    first_ms BIGINT NOT NULL,
    last_ms BIGINT NOT NULL,
    records BIGINT NOT NULL,
    revisions BIGINT NOT NULL,
    PRIMARY KEY (instrument, feed)
);

INSERT INTO crypto_stream_counts
SELECT instrument, feed, min(time_ms), max(time_ms), count(DISTINCT time_ms),
       count(*) - count(DISTINCT time_ms)
FROM (
    SELECT instrument, feed, CASE WHEN starts_with(instrument, 'binance:') AND feed = 'funding'
           THEN ((time_ms + 500) // 1000) * 1000 ELSE time_ms END AS time_ms
    FROM crypto_observations
)
GROUP BY instrument, feed;

CREATE OR REPLACE VIEW crypto_latest AS
WITH timestamps AS (
    SELECT * REPLACE (CASE WHEN starts_with(instrument, 'binance:') AND feed = 'funding'
             THEN ((time_ms + 500) // 1000) * 1000 ELSE time_ms END AS time_ms)
    FROM crypto_observations
)
SELECT * FROM timestamps
QUALIFY row_number() OVER (PARTITION BY instrument, feed, time_ms ORDER BY received_ns DESC) = 1;

CREATE TABLE crypto_archive_imports (
    instrument VARCHAR NOT NULL,
    feed VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    publisher_file VARCHAR NOT NULL,
    csv_member VARCHAR NOT NULL,
    source_rows BIGINT NOT NULL,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (instrument, feed, sha256, csv_member)
);
