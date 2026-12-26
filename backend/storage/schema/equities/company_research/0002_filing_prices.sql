-- Quarter-end prices as they traded, from the values and share counts in Form 13F reports.
CREATE TABLE equity_filing_prices (
    instrument_id VARCHAR NOT NULL,
    period DATE NOT NULL,
    price DOUBLE NOT NULL,
    reports INTEGER NOT NULL,
    PRIMARY KEY (instrument_id, period)
);
