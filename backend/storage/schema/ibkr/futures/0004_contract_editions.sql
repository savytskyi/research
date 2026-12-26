-- Keep dated contract details independently of the mutable instrument catalog.
CREATE SEQUENCE futures_contract_editions_seq;
CREATE TABLE futures_contract_editions (
    id BIGINT PRIMARY KEY DEFAULT nextval('futures_contract_editions_seq'),
    con_id BIGINT NOT NULL,
    available_at TIMESTAMPTZ NOT NULL,
    symbol VARCHAR NOT NULL, local_symbol VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL, currency VARCHAR NOT NULL,
    contract_month VARCHAR, last_trade_date VARCHAR NOT NULL,
    real_expiration_date VARCHAR, last_trade_time VARCHAR, time_zone VARCHAR,
    multiplier DOUBLE, trading_class VARCHAR
);

-- The catalog retains only the latest metadata. Its first sighting proves
-- discovery, but only its last sighting witnesses the retained details.
CREATE VIEW futures_contract_baseline AS
SELECT con_id, available_at, symbol, local_symbol, exchange, currency, contract_month,
       last_trade_date, real_expiration_date, last_trade_time, time_zone, multiplier, trading_class
FROM (
    SELECT *, CASE
        WHEN length(last_seen_at) = 10 THEN try_cast(last_seen_at || 'T23:59:59.999999Z' AS TIMESTAMPTZ)
        WHEN regexp_matches(last_seen_at, '(Z|[+-][0-9]{2}:[0-9]{2})$')
            THEN try_cast(last_seen_at AS TIMESTAMPTZ)
    END AS available_at
    FROM futures_contracts
)
WHERE available_at IS NOT NULL;


INSERT INTO futures_contract_editions
    (con_id, available_at, symbol, local_symbol, exchange, currency, contract_month,
     last_trade_date, real_expiration_date, last_trade_time, time_zone, multiplier, trading_class)
SELECT * FROM futures_contract_baseline;
