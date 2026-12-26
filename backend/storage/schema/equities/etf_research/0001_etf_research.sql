CREATE TABLE etf_observations (
    symbol VARCHAR, date DATE, source VARCHAR, cadence VARCHAR,
    filed DATE, accession VARCHAR, nav DOUBLE, aum DOUBLE, shares DOUBLE,
    net_flow DOUBLE, quantity DOUBLE, quantity_unit VARCHAR,
    PRIMARY KEY (symbol, date, source, cadence)
);
CREATE TABLE etf_holdings (
    symbol VARCHAR, date DATE, source VARCHAR, row_id VARCHAR,
    name VARCHAR NOT NULL, ticker VARCHAR, isin VARCHAR, cusip VARCHAR,
    asset VARCHAR, country VARCHAR, weight DOUBLE, quantity DOUBLE, unit VARCHAR,
    maturity DATE, PRIMARY KEY (symbol, date, source, row_id)
);
CREATE TABLE etf_holdings_snapshots (
    symbol VARCHAR, date DATE, source VARCHAR, filed DATE, accession VARCHAR,
    PRIMARY KEY (symbol, date, source)
);
CREATE TABLE etf_imports (archive VARCHAR PRIMARY KEY, imported_at TIMESTAMPTZ DEFAULT now());
