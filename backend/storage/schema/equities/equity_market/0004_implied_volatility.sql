-- IBKR underlying option-implied volatility. Prices are annualized decimal volatilities.
CREATE TABLE equity_implied_volatility (
    instrument_id VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    session_date DATE NOT NULL,
    open DOUBLE NOT NULL CHECK (open > 0),
    high DOUBLE NOT NULL CHECK (high > 0),
    low DOUBLE NOT NULL CHECK (low > 0),
    close DOUBLE NOT NULL CHECK (close > 0),
    collected_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (instrument_id, reference, session_date)
);
