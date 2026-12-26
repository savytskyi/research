-- options.duckdb / capture: raw IBKR futures-options captures (non-recoverable observations).
--
-- Mapping from the former SQLite database data/options/options.sqlite3 (table and column names unchanged):
--   options/schema.sql (version 1)            -> futures_contracts, option_expiries, option_contracts,
--                                                option_snapshot_runs, option_underlying_quotes,
--                                                option_observations, option_run_events
--   migration 013 (oi_trading_date column)    -> option_snapshot_runs.oi_trading_date, folded in here
--   migrations 004 / 013 / 015 data repairs   -> not needed: rows are written with the final rules
--                                                (collector status, holiday-aware oi_trading_date)
--   schema_version table                      -> replaced by _schema_migrations (storage.migrations)
-- Types: TEXT -> VARCHAR (ISO-8601 timestamps and JSON kept as identical strings), REAL -> DOUBLE,
-- INTEGER -> BIGINT. INTEGER PRIMARY KEY row ids -> sequences (INSERT ... RETURNING id).
-- Foreign keys of the SQLite schema are documented as comments only: DuckDB forbids updating a referenced
-- parent row, and identity rows are updated (last_seen_at) on every capture. Integrity is kept by
-- options/store.py and options/ingest.py. Secondary SQLite indexes are dropped (DuckDB zone maps).
-- "right" is a reserved word in DuckDB: quote it ("right") wherever it is not qualified by a table alias.
--
-- futures_contracts also exists in ibkr.duckdb (instrument metadata of the futures jobs); both copies are
-- keyed by con_id and upserted idempotently, so re-upserting reconciles them (options/storage_map.py).

CREATE TABLE futures_contracts (
    con_id BIGINT PRIMARY KEY,
    symbol VARCHAR NOT NULL, local_symbol VARCHAR NOT NULL, exchange VARCHAR NOT NULL, currency VARCHAR NOT NULL,
    sec_type VARCHAR NOT NULL DEFAULT 'FUT',
    contract_month VARCHAR, last_trade_date VARCHAR NOT NULL, real_expiration_date VARCHAR, last_trade_time VARCHAR,
    time_zone VARCHAR, multiplier DOUBLE, trading_class VARCHAR,
    details VARCHAR NOT NULL DEFAULT '{}',
    first_seen_at VARCHAR NOT NULL, last_seen_at VARCHAR NOT NULL
);

-- One option expiration of one trading class on one underlying future.
CREATE SEQUENCE option_expiries_id_seq;
CREATE TABLE option_expiries (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_expiries_id_seq'),
    underlying_con_id BIGINT NOT NULL,            -- futures_contracts(con_id)
    trading_class VARCHAR NOT NULL, expiry VARCHAR NOT NULL, exchange VARCHAR NOT NULL,
    multiplier DOUBLE, declared_strike_count BIGINT,
    first_seen_at VARCHAR NOT NULL, last_seen_at VARCHAR NOT NULL,
    UNIQUE (underlying_con_id, trading_class, expiry)
);

CREATE SEQUENCE option_contracts_id_seq;
CREATE TABLE option_contracts (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_contracts_id_seq'),
    con_id BIGINT NOT NULL UNIQUE,                -- IBKR conId: the contract identity
    underlying_con_id BIGINT NOT NULL,            -- futures_contracts(con_id)
    expiry_id BIGINT NOT NULL,                    -- option_expiries(id)
    symbol VARCHAR NOT NULL, local_symbol VARCHAR NOT NULL, trading_class VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL, currency VARCHAR NOT NULL,
    expiry VARCHAR NOT NULL, strike DOUBLE NOT NULL, "right" VARCHAR NOT NULL CHECK ("right" IN ('C', 'P')),
    multiplier DOUBLE, underlying_month VARCHAR, last_trade_time VARCHAR, time_zone VARCHAR,
    details VARCHAR NOT NULL DEFAULT '{}',
    first_seen_at VARCHAR NOT NULL, last_seen_at VARCHAR NOT NULL,
    UNIQUE (underlying_con_id, trading_class, expiry, strike, "right")
);

-- One capture run (an edition): several runs may exist per trading date and each keeps its own observations.
CREATE SEQUENCE option_snapshot_runs_id_seq;
CREATE TABLE option_snapshot_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_snapshot_runs_id_seq'),
    symbol VARCHAR NOT NULL, exchange VARCHAR NOT NULL,
    started_at VARCHAR NOT NULL, finished_at VARCHAR, trading_date VARCHAR NOT NULL,
    status VARCHAR NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed', 'aborted')),
    account_mode VARCHAR, market_data_type BIGINT, config VARCHAR NOT NULL DEFAULT '{}',
    selected_futures VARCHAR NOT NULL DEFAULT '[]',
    futures_count BIGINT, expiries_count BIGINT,
    strike_universe_count BIGINT, contracts_discovered BIGINT, contracts_qualified BIGINT,
    contracts_requested BIGINT, complete_count BIGINT, partial_count BIGINT, failed_count BIGINT,
    bid_ask_coverage DOUBLE, iv_coverage DOUBLE, greeks_coverage DOUBLE, oi_coverage DOUBLE, volume_coverage DOUBLE,
    error VARCHAR,
    oi_trading_date VARCHAR                       -- migration 013/015: CME session whose OI the run carries
);

CREATE SEQUENCE option_underlying_quotes_id_seq;
CREATE TABLE option_underlying_quotes (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_underlying_quotes_id_seq'),
    run_id BIGINT NOT NULL,                       -- option_snapshot_runs(id)
    future_con_id BIGINT NOT NULL,                -- futures_contracts(con_id)
    captured_at VARCHAR NOT NULL, market_data_type BIGINT,
    bid DOUBLE, ask DOUBLE, "last" DOUBLE, "close" DOUBLE, mark_price DOUBLE,
    bid_size DOUBLE, ask_size DOUBLE, volume DOUBLE, open_interest DOUBLE,
    raw VARCHAR NOT NULL DEFAULT '{}'
);

-- Unique per run, not per trading date: intraday/settlement snapshots coexist.
CREATE SEQUENCE option_observations_id_seq;
CREATE TABLE option_observations (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_observations_id_seq'),
    run_id BIGINT NOT NULL,                       -- option_snapshot_runs(id)
    option_contract_id BIGINT NOT NULL,           -- option_contracts(id)
    captured_at VARCHAR NOT NULL, trading_date VARCHAR NOT NULL,
    underlying_con_id BIGINT NOT NULL,
    underlying_quote_id BIGINT,                   -- option_underlying_quotes(id)
    underlying_price DOUBLE, underlying_price_source VARCHAR,
    status VARCHAR NOT NULL CHECK (status IN ('complete', 'partial', 'failed')),
    missing VARCHAR, error_codes VARCHAR, error_message VARCHAR, attempts BIGINT NOT NULL DEFAULT 1,
    market_data_type BIGINT, last_tick_at VARCHAR,
    bid DOUBLE, ask DOUBLE, "last" DOUBLE, "close" DOUBLE, "open" DOUBLE, high DOUBLE, low DOUBLE,
    mark_price DOUBLE, midpoint DOUBLE,
    bid_size DOUBLE, ask_size DOUBLE, last_size DOUBLE,
    volume DOUBLE, avg_volume DOUBLE, option_volume DOUBLE, call_volume DOUBLE, put_volume DOUBLE,
    open_interest DOUBLE, call_open_interest DOUBLE, put_open_interest DOUBLE,
    implied_volatility DOUBLE, hist_volatility DOUBLE,
    model_iv DOUBLE, model_delta DOUBLE, model_gamma DOUBLE, model_vega DOUBLE, model_theta DOUBLE,
    model_opt_price DOUBLE, model_pv_dividend DOUBLE, model_und_price DOUBLE,
    bid_iv DOUBLE, bid_delta DOUBLE, bid_gamma DOUBLE, bid_vega DOUBLE, bid_theta DOUBLE,
    bid_opt_price DOUBLE, bid_pv_dividend DOUBLE, bid_und_price DOUBLE,
    ask_iv DOUBLE, ask_delta DOUBLE, ask_gamma DOUBLE, ask_vega DOUBLE, ask_theta DOUBLE,
    ask_opt_price DOUBLE, ask_pv_dividend DOUBLE, ask_und_price DOUBLE,
    last_iv DOUBLE, last_delta DOUBLE, last_gamma DOUBLE, last_vega DOUBLE, last_theta DOUBLE,
    last_opt_price DOUBLE, last_pv_dividend DOUBLE, last_und_price DOUBLE,
    raw VARCHAR NOT NULL DEFAULT '{}',
    UNIQUE (run_id, option_contract_id)
);

-- Discovery/qualification/market-data problems, for debugging data quality.
CREATE SEQUENCE option_run_events_id_seq;
CREATE TABLE option_run_events (
    id BIGINT PRIMARY KEY DEFAULT nextval('option_run_events_id_seq'),
    run_id BIGINT NOT NULL,                       -- option_snapshot_runs(id)
    recorded_at VARCHAR NOT NULL, stage VARCHAR NOT NULL, level VARCHAR NOT NULL,
    con_id BIGINT, code BIGINT, message VARCHAR NOT NULL, context VARCHAR NOT NULL DEFAULT '{}'
);
