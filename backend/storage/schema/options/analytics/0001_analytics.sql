-- options.duckdb / analytics: derived, rebuildable options analytics (options/analytics, options/volatility).
--
-- Mapping from the former SQLite database data/options/options.sqlite3 (table and column names unchanged):
--   migration 002 analytics_volatility   -> analytics_runs, volatility_points, volatility_forwards
--   migration 003 analytics_catalog      -> option_expiry_snapshots, option_catalog_runs
--   migration 004 analytics_fixes        -> index only (dropped); its data repair is not needed for new rows
--   migration 005 analytics_gamma        -> gamma_summaries (unique key on IFNULL(future_con_id/expiry_id, 0) kept)
--   migration 006 analytics_gamma_profile-> gamma_profiles (unique key kept)
--   migration 008 volatility_skew        -> volatility_skew
--   migration 009 settlement_backfill    -> settlement_backfill_runs, settlement_backfill
--   migration 014 gamma_trace            -> gamma_trace_futures, gamma_trace_strikes (WITHOUT ROWID -> plain PK)
-- Types: TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT; row ids -> sequences. Foreign keys are comments only
-- (DuckDB forbids updating referenced parents). Non-unique SQLite indexes are dropped.

CREATE SEQUENCE analytics_runs_id_seq;
CREATE TABLE analytics_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('analytics_runs_id_seq'),
    module VARCHAR NOT NULL,                      -- 'volatility', 'gamma', 'gamma_profile', 'gamma_trace', ...
    symbol VARCHAR NOT NULL,
    snapshot_run_id BIGINT,                       -- option_snapshot_runs(id)
    calculated_at VARCHAR NOT NULL,
    as_of VARCHAR,
    trading_date VARCHAR,
    status VARCHAR NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    method_version VARCHAR NOT NULL,
    config VARCHAR NOT NULL DEFAULT '{}',
    summary VARCHAR NOT NULL DEFAULT '{}',
    error VARCHAR
);

CREATE SEQUENCE volatility_points_id_seq;
CREATE TABLE volatility_points (
    id BIGINT PRIMARY KEY DEFAULT nextval('volatility_points_id_seq'),
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    tenor_rank BIGINT NOT NULL,
    future_con_id BIGINT NOT NULL,                -- futures_contracts(con_id)
    future_local_symbol VARCHAR NOT NULL,
    future_expiry VARCHAR,
    option_trading_class VARCHAR, option_expiry VARCHAR, expires_at VARCHAR,
    as_of VARCHAR NOT NULL,
    time_to_expiry_years DOUBLE, dte DOUBLE,
    future_bid DOUBLE, future_ask DOUBLE, future_last DOUBLE,
    future_price DOUBLE, future_price_source VARCHAR, future_quote_at VARCHAR,
    rate DOUBLE, rate_source VARCHAR, growth_factor DOUBLE,
    k0 DOUBLE, variance DOUBLE, implied_volatility DOUBLE,
    atm_volatility DOUBLE, atm_method VARCHAR,
    put_variance DOUBLE, call_variance DOUBLE, put_share DOUBLE, call_share DOUBLE,
    strikes_listed BIGINT, strikes_retrieved BIGINT, strikes_quoted BIGINT,
    strikes_used BIGINT, puts_used BIGINT, calls_used BIGINT,
    lowest_strike_used DOUBLE, highest_strike_used DOUBLE,
    status VARCHAR NOT NULL,
    quality VARCHAR NOT NULL CHECK (quality IN ('good', 'degraded', 'invalid')),
    flags VARCHAR NOT NULL DEFAULT '[]',
    diagnostics VARCHAR NOT NULL DEFAULT '{}',
    UNIQUE (analytics_run_id, future_con_id)
);

CREATE SEQUENCE volatility_forwards_id_seq;
CREATE TABLE volatility_forwards (
    id BIGINT PRIMARY KEY DEFAULT nextval('volatility_forwards_id_seq'),
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    tenor_rank BIGINT NOT NULL,
    near_con_id BIGINT, near_local_symbol VARCHAR,
    far_con_id BIGINT NOT NULL, far_local_symbol VARCHAR NOT NULL,
    t1 DOUBLE, t2 DOUBLE, variance1 DOUBLE, variance2 DOUBLE,
    forward_variance DOUBLE, forward_volatility DOUBLE,
    status VARCHAR NOT NULL,
    quality VARCHAR NOT NULL CHECK (quality IN ('good', 'degraded', 'invalid')),
    flags VARCHAR NOT NULL DEFAULT '[]',
    UNIQUE (analytics_run_id, far_con_id)
);

CREATE TABLE option_expiry_snapshots (
    run_id BIGINT NOT NULL,                       -- option_snapshot_runs(id)
    expiry_id BIGINT NOT NULL,                    -- option_expiries(id)
    underlying_con_id BIGINT NOT NULL,
    symbol VARCHAR NOT NULL,
    run_status VARCHAR NOT NULL,
    trading_date VARCHAR NOT NULL,
    captured_at VARCHAR NOT NULL,
    first_captured_at VARCHAR NOT NULL,
    future_price DOUBLE,
    contracts BIGINT NOT NULL,
    with_data BIGINT NOT NULL,
    with_oi BIGINT NOT NULL, with_volume BIGINT NOT NULL, with_iv BIGINT NOT NULL, with_gamma BIGINT NOT NULL,
    usable BIGINT NOT NULL,
    PRIMARY KEY (expiry_id, run_id)
);

CREATE TABLE option_catalog_runs (
    run_id BIGINT PRIMARY KEY,                    -- option_snapshot_runs(id)
    run_status VARCHAR NOT NULL, finished_at VARCHAR, catalogued_at VARCHAR NOT NULL
);

CREATE SEQUENCE gamma_summaries_id_seq;
CREATE TABLE gamma_summaries (
    id BIGINT PRIMARY KEY DEFAULT nextval('gamma_summaries_id_seq'),
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    snapshot_run_id BIGINT NOT NULL,              -- option_snapshot_runs(id)
    symbol VARCHAR NOT NULL,
    level VARCHAR NOT NULL CHECK (level IN ('total', 'future', 'expiry')),
    future_con_id BIGINT,
    future_local_symbol VARCHAR,
    contract_rank BIGINT,
    expiry_id BIGINT,                             -- option_expiries(id), level 'expiry' only
    option_expiry VARCHAR, trading_class VARCHAR,
    trading_date VARCHAR NOT NULL, captured_at VARCHAR NOT NULL,
    future_price DOUBLE,
    contracts BIGINT NOT NULL, with_gamma BIGINT NOT NULL, with_oi BIGINT NOT NULL,
    gross_gamma_exposure_count BIGINT NOT NULL,
    open_interest DOUBLE,
    gamma_oi DOUBLE, abs_gamma_oi DOUBLE, delta_change_1usd_bbl DOUBLE, delta_notional_change_1usd DOUBLE,
    gamma_notional_1pct DOUBLE, gamma_curvature_pnl_1pct DOUBLE,
    gross_gamma_exposure DOUBLE, call_gross_gamma_exposure DOUBLE, put_gross_gamma_exposure DOUBLE,
    signed_gex_proxy DOUBLE,
    call_gamma_share DOUBLE, put_gamma_share DOUBLE, call_put_gamma_ratio DOUBLE,
    delta_oi DOUBLE, call_delta_oi DOUBLE, put_delta_oi DOUBLE,
    delta_notional DOUBLE, call_delta_notional DOUBLE, put_delta_notional DOUBLE,
    share_within_2pct DOUBLE, share_within_5pct DOUBLE, share_beyond_10pct DOUBLE,
    gamma_weighted_absolute_distance_pct DOUBLE, gamma_weighted_distance_pct DOUBLE,
    top_strikes_share DOUBLE,
    largest_gross_gamma_strike DOUBLE, largest_call_gamma_strike DOUBLE, largest_put_gamma_strike DOUBLE,
    dominant_cluster_low DOUBLE, dominant_cluster_high DOUBLE, dominant_cluster_center DOUBLE,
    dominant_cluster_share DOUBLE,
    detail VARCHAR NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX gamma_summaries_key
    ON gamma_summaries (analytics_run_id, level, IFNULL(future_con_id, 0), IFNULL(expiry_id, 0));

CREATE SEQUENCE gamma_profiles_id_seq;
CREATE TABLE gamma_profiles (
    id BIGINT PRIMARY KEY DEFAULT nextval('gamma_profiles_id_seq'),
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    snapshot_run_id BIGINT NOT NULL,              -- option_snapshot_runs(id)
    symbol VARCHAR NOT NULL,
    level VARCHAR NOT NULL CHECK (level IN ('total', 'future')),
    future_con_id BIGINT,
    future_local_symbol VARCHAR,
    contract_rank BIGINT,
    trading_date VARCHAR NOT NULL, captured_at VARCHAR NOT NULL,
    reference_price DOUBLE,
    gross_at_current DOUBLE, signed_at_current DOUBLE,
    primary_zero DOUBLE,
    primary_zero_distance DOUBLE, primary_zero_distance_pct DOUBLE,
    zero_crossings BIGINT NOT NULL,
    gross_peak DOUBLE,
    model_to_observed_gross DOUBLE, used_share_of_observed_gross DOUBLE,
    rate DOUBLE, rate_source VARCHAR,
    detail VARCHAR NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX gamma_profiles_key ON gamma_profiles (analytics_run_id, level, IFNULL(future_con_id, 0));

CREATE SEQUENCE volatility_skew_id_seq;
CREATE TABLE volatility_skew (
    id BIGINT PRIMARY KEY DEFAULT nextval('volatility_skew_id_seq'),
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    future_con_id BIGINT NOT NULL,
    future_local_symbol VARCHAR NOT NULL,
    method_version VARCHAR NOT NULL,
    target_delta DOUBLE NOT NULL,
    put_iv DOUBLE, call_iv DOUBLE, atm_iv DOUBLE,
    risk_reversal DOUBLE,
    butterfly DOUBLE,
    put_status VARCHAR, call_status VARCHAR,
    status VARCHAR NOT NULL,
    diagnostics VARCHAR NOT NULL DEFAULT '{}',
    calculated_at VARCHAR NOT NULL,
    UNIQUE (analytics_run_id, future_con_id, method_version)
);

CREATE SEQUENCE settlement_backfill_runs_id_seq;
CREATE TABLE settlement_backfill_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('settlement_backfill_runs_id_seq'),
    product VARCHAR NOT NULL,
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL,                      -- running | ok | unverified | failed
    basis VARCHAR,
    summary VARCHAR NOT NULL DEFAULT '{}'
);

CREATE SEQUENCE settlement_backfill_id_seq;
CREATE TABLE settlement_backfill (
    id BIGINT PRIMARY KEY DEFAULT nextval('settlement_backfill_id_seq'),
    run_id BIGINT NOT NULL,                       -- settlement_backfill_runs(id)
    product VARCHAR NOT NULL,
    con_id BIGINT NOT NULL,
    local_symbol VARCHAR NOT NULL,
    trading_date VARCHAR NOT NULL,
    settlement DOUBLE NOT NULL,
    basis VARCHAR NOT NULL,
    UNIQUE (con_id, trading_date)
);

CREATE TABLE gamma_trace_futures (
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    snapshot_run_id BIGINT NOT NULL,              -- option_snapshot_runs(id)
    future_con_id BIGINT NOT NULL,
    future_price DOUBLE,
    first_captured_at VARCHAR NOT NULL, last_captured_at VARCHAR NOT NULL,
    contracts BIGINT NOT NULL, with_oi BIGINT NOT NULL, with_gamma BIGINT NOT NULL, with_exposure BIGINT NOT NULL,
    PRIMARY KEY (analytics_run_id, future_con_id)
);

CREATE TABLE gamma_trace_strikes (
    analytics_run_id BIGINT NOT NULL,             -- analytics_runs(id)
    future_con_id BIGINT NOT NULL,
    expiry_id BIGINT NOT NULL,
    strike DOUBLE NOT NULL,
    sides BIGINT NOT NULL,
    call_oi DOUBLE, put_oi DOUBLE,
    call_x_usd DOUBLE, put_x_usd DOUBLE,
    call_x_fut DOUBLE, put_x_fut DOUBLE,
    call_iv DOUBLE, put_iv DOUBLE,
    call_src BIGINT, put_src BIGINT,
    PRIMARY KEY (analytics_run_id, future_con_id, expiry_id, strike)
);
