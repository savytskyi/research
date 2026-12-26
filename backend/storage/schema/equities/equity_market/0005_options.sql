CREATE TABLE equity_option_settings (
    instrument_id VARCHAR PRIMARY KEY,
    enabled BOOLEAN NOT NULL,
    min_dte INTEGER NOT NULL,
    max_dte INTEGER NOT NULL,
    strike_pct INTEGER NOT NULL,
    frequency_minutes INTEGER NOT NULL
);

CREATE TABLE equity_option_snapshots (
    instrument_id VARCHAR NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL,
    underlying_con_id BIGINT NOT NULL,
    underlying_price DOUBLE,
    underlying_status VARCHAR NOT NULL,
    discovery JSON NOT NULL,
    PRIMARY KEY (instrument_id, captured_at)
);

CREATE TABLE equity_option_observations (
    instrument_id VARCHAR NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL,
    con_id BIGINT NOT NULL,
    expiry DATE NOT NULL,
    strike DOUBLE NOT NULL,
    option_right VARCHAR NOT NULL,
    local_symbol VARCHAR NOT NULL,
    trading_class VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL,
    multiplier DOUBLE,
    tick_at TIMESTAMPTZ,
    market_data_type INTEGER,
    status VARCHAR NOT NULL,
    bid DOUBLE,
    ask DOUBLE,
    last DOUBLE,
    underlying_price DOUBLE,
    iv DOUBLE,
    iv_source VARCHAR,
    delta DOUBLE,
    gamma DOUBLE,
    theta DOUBLE,
    vega DOUBLE,
    volume DOUBLE,
    open_interest DOUBLE,
    errors JSON NOT NULL,
    PRIMARY KEY (instrument_id, captured_at, con_id)
);

CREATE TABLE equity_option_attempts (
    instrument_id VARCHAR PRIMARY KEY,
    checked_at TIMESTAMPTZ NOT NULL,
    status VARCHAR NOT NULL,
    reason VARCHAR
);
