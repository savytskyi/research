-- options.duckdb / portfolio: manual CL/MCL options portfolio (options/portfolio.py, OPTIONS_PORTFOLIO.md).
--
-- Mapping from the former SQLite database data/options/options.sqlite3 (table and column names unchanged):
--   migration 007 portfolio -> portfolio_positions, portfolio_live_quotes
-- Types: TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT; row ids -> sequence. The references to
-- futures_contracts(con_id) / option_contracts(con_id) are checked by options/portfolio.py (no DuckDB FKs).

CREATE SEQUENCE portfolio_positions_id_seq;
CREATE TABLE portfolio_positions (
    id BIGINT PRIMARY KEY DEFAULT nextval('portfolio_positions_id_seq'),
    instrument_type VARCHAR NOT NULL CHECK (instrument_type IN ('FUTURE', 'OPTION')),
    underlying VARCHAR NOT NULL CHECK (underlying IN ('CL', 'MCL')),
    future_con_id BIGINT NOT NULL,                -- futures_contracts(con_id)
    option_con_id BIGINT,                         -- option_contracts(con_id)
    quantity BIGINT NOT NULL CHECK (quantity != 0),
    broker VARCHAR,
    note VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    CHECK ((instrument_type = 'FUTURE') = (option_con_id IS NULL))
);

-- Last live IBKR values per held contract (replaced on every live refresh); never mixed into option_observations.
CREATE TABLE portfolio_live_quotes (
    con_id BIGINT PRIMARY KEY,
    sec_type VARCHAR NOT NULL CHECK (sec_type IN ('FUT', 'FOP')),
    captured_at VARCHAR NOT NULL,
    market_data_type BIGINT,
    bid DOUBLE, ask DOUBLE, "last" DOUBLE, "close" DOUBLE,
    price DOUBLE, price_source VARCHAR,
    underlying_price DOUBLE,
    iv DOUBLE, iv_source VARCHAR,
    delta DOUBLE, gamma DOUBLE, theta DOUBLE, vega DOUBLE, greek_source VARCHAR,
    errors VARCHAR NOT NULL DEFAULT '[]',
    raw VARCHAR NOT NULL DEFAULT '{}'
);
