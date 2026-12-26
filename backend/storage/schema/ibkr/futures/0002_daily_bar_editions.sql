CREATE TABLE futures_daily_bar_editions (
    con_id BIGINT NOT NULL,
    session_date VARCHAR NOT NULL,
    what_to_show VARCHAR NOT NULL,
    use_rth BIGINT NOT NULL,
    product VARCHAR NOT NULL,
    revision BIGINT NOT NULL,
    "open" DOUBLE, high DOUBLE, low DOUBLE,
    "close" DOUBLE NOT NULL,
    volume DOUBLE, wap DOUBLE, trades BIGINT,
    first_seen_at TIMESTAMPTZ NOT NULL,
    request_id BIGINT,
    PRIMARY KEY (con_id, session_date, what_to_show, use_rth, revision)
);

-- Legacy fetch timestamps record request start. A completed run gives an
-- upper bound on receipt. Otherwise the migration itself witnesses the value.
-- A previously revised bar only preserves the current edition's values.
WITH completed_requests AS (
    SELECT r.con_id, r.what_to_show, r.use_rth, r.requested_at,
           min(try_cast(h.finished_at AS TIMESTAMPTZ)) AS known_at
    FROM futures_history_requests r JOIN futures_history_runs h ON h.id=r.run_id
    WHERE r.status='ok' AND h.finished_at IS NOT NULL
    GROUP BY r.con_id, r.what_to_show, r.use_rth, r.requested_at
)
INSERT INTO futures_daily_bar_editions
SELECT b.con_id, b.session_date, b.what_to_show, b.use_rth, b.product, b.revisions,
       b."open", b.high, b.low, b."close", b.volume, b.wap, b.trades,
       coalesce(r.known_at, current_timestamp), b.request_id
FROM futures_daily_bars b
LEFT JOIN completed_requests r
  ON r.con_id=b.con_id AND r.what_to_show=b.what_to_show AND r.use_rth=b.use_rth
 AND r.requested_at=CASE WHEN b.revisions=0 THEN b.first_fetched_at ELSE b.fetched_at END;
