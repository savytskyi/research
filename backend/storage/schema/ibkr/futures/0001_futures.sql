-- ibkr.duckdb / futures: ordinary IBKR futures market data (curves, daily and intraday bars) and the futures
-- instrument metadata the futures jobs use.
--
-- Mapping from the former SQLite database data/options/options.sqlite3 (table and column names unchanged):
--   options/schema.sql futures_contracts -> futures_contracts (a copy: options.duckdb keeps its own for the
--                                           option underlyings; both are upserted by con_id, idempotently)
--   migration 011 futures_curves         -> futures_curve_snapshots, futures_curve_points, futures_collector_runs
--   migration 012 futures_history        -> futures_history_runs, futures_history_requests, futures_daily_bars
--   migration 016 futures_intraday       -> futures_intraday_runs, futures_intraday_bars
-- Types: TEXT -> VARCHAR (ISO-8601 strings unchanged), REAL -> DOUBLE, INTEGER -> BIGINT; row ids -> sequences
-- (INSERT ... RETURNING id). Foreign keys (and futures_curve_points ON DELETE CASCADE) are comments only; nothing
-- deletes curve snapshots. Non-unique SQLite indexes are dropped.

CREATE TABLE futures_contracts (
    con_id BIGINT PRIMARY KEY,
    symbol VARCHAR NOT NULL, local_symbol VARCHAR NOT NULL, exchange VARCHAR NOT NULL, currency VARCHAR NOT NULL,
    sec_type VARCHAR NOT NULL DEFAULT 'FUT',
    contract_month VARCHAR, last_trade_date VARCHAR NOT NULL, real_expiration_date VARCHAR, last_trade_time VARCHAR,
    time_zone VARCHAR, multiplier DOUBLE, trading_class VARCHAR,
    details VARCHAR NOT NULL DEFAULT '{}',
    first_seen_at VARCHAR NOT NULL, last_seen_at VARCHAR NOT NULL
);

-- One retained curve snapshot, keyed by the sha256 of its canonical JSON (a resend is unchanged).
CREATE SEQUENCE futures_curve_snapshots_id_seq;
CREATE TABLE futures_curve_snapshots (
    id BIGINT PRIMARY KEY DEFAULT nextval('futures_curve_snapshots_id_seq'),
    sha256 VARCHAR NOT NULL UNIQUE,
    curve_version BIGINT NOT NULL,
    source VARCHAR NOT NULL,
    price_type VARCHAR NOT NULL CHECK (price_type IN ('live', 'delayed', 'settlement')),
    method VARCHAR NOT NULL,
    quality VARCHAR NOT NULL,
    trading_date VARCHAR NOT NULL,
    observed_at VARCHAR NOT NULL,
    captured_at VARCHAR NOT NULL,
    origin VARCHAR,
    received_at VARCHAR NOT NULL,
    products VARCHAR NOT NULL,
    contracts BIGINT NOT NULL,
    priced BIGINT NOT NULL,
    snapshot VARCHAR NOT NULL,
    published_at VARCHAR,
    publish_error VARCHAR
);

-- Every contract slot of an imported snapshot, priced or not.
CREATE TABLE futures_curve_points (
    snapshot_id BIGINT NOT NULL,                  -- futures_curve_snapshots(id)
    product VARCHAR NOT NULL,
    rank BIGINT NOT NULL,
    contract_id VARCHAR NOT NULL,
    local_symbol VARCHAR,
    con_id BIGINT,
    exchange VARCHAR,
    delivery_month VARCHAR NOT NULL,
    expiration_date VARCHAR,
    expires_at VARCHAR,
    unit VARCHAR,
    multiplier DOUBLE,
    price DOUBLE,
    price_at VARCHAR,
    price_source VARCHAR,
    quote_status VARCHAR,
    quality VARCHAR NOT NULL,
    bid DOUBLE, ask DOUBLE, mid DOUBLE, "last" DOUBLE, "close" DOUBLE, volume DOUBLE, open_interest DOUBLE,
    market_data_type BIGINT,
    origin VARCHAR,
    identity_source VARCHAR,
    PRIMARY KEY (snapshot_id, contract_id)
);

-- Each collector run of sync_options.py --job futures (its health summary).
CREATE TABLE futures_collector_runs (
    source VARCHAR NOT NULL,
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,
    account_mode VARCHAR,
    summary VARCHAR NOT NULL DEFAULT '{}',
    origin VARCHAR,
    received_at VARCHAR NOT NULL,
    PRIMARY KEY (source, started_at)
);

-- One run of sync_options.py --job futures-history.
CREATE SEQUENCE futures_history_runs_id_seq;
CREATE TABLE futures_history_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('futures_history_runs_id_seq'),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,
    account_mode VARCHAR,
    requests BIGINT NOT NULL DEFAULT 0,
    bars_inserted BIGINT NOT NULL DEFAULT 0,
    bars_revised BIGINT NOT NULL DEFAULT 0,
    summary VARCHAR,
    error VARCHAR
);

-- Every historical-data request (one contract, one basis), its outcome and the IBKR codes it returned.
CREATE SEQUENCE futures_history_requests_id_seq;
CREATE TABLE futures_history_requests (
    id BIGINT PRIMARY KEY DEFAULT nextval('futures_history_requests_id_seq'),
    run_id BIGINT NOT NULL,                       -- futures_history_runs(id)
    requested_at VARCHAR NOT NULL,
    con_id BIGINT NOT NULL,
    product VARCHAR NOT NULL,
    local_symbol VARCHAR NOT NULL,
    duration VARCHAR NOT NULL,
    what_to_show VARCHAR NOT NULL,
    use_rth BIGINT NOT NULL,
    status VARCHAR NOT NULL,
    bars BIGINT NOT NULL DEFAULT 0,
    inserted BIGINT NOT NULL DEFAULT 0,
    revised BIGINT NOT NULL DEFAULT 0,
    error VARCHAR
);

-- One completed session bar of one listed contract. Bars of the session still trading are never stored.
CREATE TABLE futures_daily_bars (
    con_id BIGINT NOT NULL,
    session_date VARCHAR NOT NULL,
    what_to_show VARCHAR NOT NULL,
    use_rth BIGINT NOT NULL,
    product VARCHAR NOT NULL,
    local_symbol VARCHAR NOT NULL,
    contract_id VARCHAR NOT NULL,
    delivery_month VARCHAR NOT NULL,
    expiration_date VARCHAR NOT NULL,
    "open" DOUBLE, high DOUBLE, low DOUBLE,
    "close" DOUBLE NOT NULL,
    volume DOUBLE, wap DOUBLE, trades BIGINT,
    source VARCHAR NOT NULL DEFAULT 'ibkr_historical_bars',
    quality VARCHAR NOT NULL DEFAULT 'historical_bar',
    first_fetched_at VARCHAR NOT NULL,
    fetched_at VARCHAR NOT NULL,
    revisions BIGINT NOT NULL DEFAULT 0,
    request_id BIGINT,                            -- futures_history_requests(id)
    PRIMARY KEY (con_id, session_date, what_to_show, use_rth)
);

CREATE SEQUENCE futures_intraday_runs_id_seq;
CREATE TABLE futures_intraday_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('futures_intraday_runs_id_seq'),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,
    bars_inserted BIGINT NOT NULL DEFAULT 0,
    bars_revised BIGINT NOT NULL DEFAULT 0,
    summary VARCHAR,
    error VARCHAR
);

CREATE TABLE futures_intraday_bars (
    con_id BIGINT NOT NULL,
    bar_time VARCHAR NOT NULL,
    bar_size VARCHAR NOT NULL,
    what_to_show VARCHAR NOT NULL,
    product VARCHAR NOT NULL,
    local_symbol VARCHAR NOT NULL,
    contract_id VARCHAR NOT NULL,
    delivery_month VARCHAR NOT NULL,
    expiration_date VARCHAR NOT NULL,
    "open" DOUBLE,
    high DOUBLE,
    low DOUBLE,
    "close" DOUBLE NOT NULL,
    volume DOUBLE,
    wap DOUBLE,
    trades BIGINT,
    fetched_at VARCHAR NOT NULL,
    PRIMARY KEY (con_id, bar_time, bar_size, what_to_show)
);
