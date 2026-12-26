CREATE TABLE deribit_option_instruments (
    symbol VARCHAR PRIMARY KEY, asset VARCHAR NOT NULL, settlement VARCHAR NOT NULL,
    quote VARCHAR NOT NULL, counter VARCHAR NOT NULL, style VARCHAR NOT NULL,
    expiry BIGINT NOT NULL, strike DOUBLE NOT NULL, side VARCHAR NOT NULL,
    contract_size DOUBLE NOT NULL, tick_size DOUBLE NOT NULL, min_amount DOUBLE NOT NULL,
    listed_at BIGINT NOT NULL, specification JSON NOT NULL
);
CREATE TABLE deribit_option_runs (
    asset VARCHAR NOT NULL, settlement VARCHAR NOT NULL, captured BIGINT NOT NULL,
    listed INTEGER NOT NULL, observed INTEGER NOT NULL, spot_usd DOUBLE, quote_usd DOUBLE,
    PRIMARY KEY (asset, settlement, captured)
);
CREATE TABLE deribit_option_chain (
    captured BIGINT NOT NULL, symbol VARCHAR NOT NULL, source_time BIGINT,
    bid DOUBLE, ask DOUBLE, mark DOUBLE, forward DOUBLE, iv DOUBLE, rate DOUBLE,
    oi DOUBLE, volume DOUBLE, premium_volume_usd DOUBLE,
    greek_time BIGINT, delta DOUBLE, gamma DOUBLE, vega DOUBLE, theta DOUBLE, rho DOUBLE
);
CREATE TABLE deribit_option_trades (
    currency VARCHAR NOT NULL, id VARCHAR NOT NULL, symbol VARCHAR NOT NULL, asset VARCHAR NOT NULL,
    event BIGINT NOT NULL, received BIGINT NOT NULL, side VARCHAR NOT NULL,
    amount DOUBLE NOT NULL, contracts DOUBLE, price DOUBLE NOT NULL, mark DOUBLE, iv DOUBLE, index_price DOUBLE,
    block_id VARCHAR, combo_id VARCHAR,
    PRIMARY KEY (currency, id)
);
CREATE TABLE deribit_option_trade_coverage (
    feed VARCHAR NOT NULL, currency VARCHAR NOT NULL, started BIGINT NOT NULL, ended BIGINT NOT NULL,
    records BIGINT NOT NULL, PRIMARY KEY (feed, currency, started, ended)
);
CREATE TABLE deribit_option_spot_daily (
    asset VARCHAR NOT NULL, day DATE NOT NULL, close DOUBLE NOT NULL, PRIMARY KEY (asset, day)
);
CREATE TABLE deribit_option_atm (
    asset VARCHAR NOT NULL, settlement VARCHAR NOT NULL, captured BIGINT NOT NULL, iv30 DOUBLE,
    PRIMARY KEY (asset, settlement, captured)
);
