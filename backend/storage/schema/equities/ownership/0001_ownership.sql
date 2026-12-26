CREATE TABLE ownership_imports (
    dataset VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (dataset, source)
);

CREATE TABLE ownership_13f_reports (
    accession VARCHAR PRIMARY KEY,
    manager_cik BIGINT NOT NULL,
    manager VARCHAR NOT NULL,
    period DATE NOT NULL,
    filed DATE NOT NULL,
    amendment INTEGER NOT NULL,
    report_type VARCHAR NOT NULL
);

CREATE TABLE ownership_13f_positions (
    accession VARCHAR NOT NULL,
    cusip VARCHAR NOT NULL,
    issuer VARCHAR NOT NULL,
    security_class VARCHAR,
    instrument_type VARCHAR NOT NULL,
    shares DOUBLE,
    value_usd DOUBLE
);

CREATE VIEW ownership_13f_effective_reports AS
WITH bases AS (
    SELECT *, report_type <> 'new holdings' AS is_base,
           max(amendment) FILTER (WHERE report_type <> 'new holdings') OVER (
               PARTITION BY manager_cik, period) AS base_number
    FROM ownership_13f_reports
)
SELECT * FROM bases
WHERE is_base AND amendment = base_number
   OR NOT is_base AND amendment > coalesce(base_number, 0)
QUALIFY row_number() OVER (PARTITION BY manager_cik, period, amendment
                          ORDER BY filed DESC, accession DESC) = 1;

CREATE TABLE ownership_form4 (
    accession VARCHAR NOT NULL,
    line_id VARCHAR NOT NULL,
    issuer_cik BIGINT NOT NULL,
    issuer VARCHAR NOT NULL,
    symbol VARCHAR,
    filed DATE NOT NULL,
    form VARCHAR NOT NULL,
    original_filed DATE,
    transacted DATE,
    security VARCHAR,
    derivative BOOLEAN NOT NULL,
    code VARCHAR,
    direction VARCHAR,
    shares DOUBLE,
    price DOUBLE,
    reported_value DOUBLE,
    swap BOOLEAN NOT NULL,
    venue_evidence VARCHAR,
    owners JSON NOT NULL,
    PRIMARY KEY (accession, line_id)
);

CREATE TABLE ownership_beneficial (
    accession VARCHAR NOT NULL,
    line INTEGER NOT NULL,
    issuer_cik BIGINT NOT NULL,
    issuer VARCHAR NOT NULL,
    owner_cik BIGINT,
    owner_name VARCHAR NOT NULL,
    security VARCHAR,
    cusip VARCHAR,
    shares DOUBLE,
    percent DOUBLE,
    event_date DATE,
    filed DATE NOT NULL,
    form VARCHAR NOT NULL,
    filing_path VARCHAR NOT NULL,
    PRIMARY KEY (accession, line)
);

CREATE TABLE ownership_short_interest (
    settlement DATE NOT NULL,
    symbol VARCHAR NOT NULL,
    market VARCHAR NOT NULL,
    issuer VARCHAR,
    short_shares BIGINT NOT NULL,
    prior_shares BIGINT,
    days_to_cover DOUBLE,
    PRIMARY KEY (settlement, symbol, market)
);
