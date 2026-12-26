CREATE TABLE equity_company_profiles (
    instrument_id VARCHAR PRIMARY KEY,
    collected_at TIMESTAMPTZ NOT NULL,
    profile JSON NOT NULL
);

CREATE TABLE equity_company_periods (
    instrument_id VARCHAR NOT NULL,
    frequency VARCHAR NOT NULL,
    period_end DATE NOT NULL,
    details JSON NOT NULL,
    PRIMARY KEY (instrument_id, frequency, period_end)
);

CREATE TABLE equity_company_actions (
    instrument_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    action_date DATE NOT NULL,
    action_type VARCHAR NOT NULL,
    details JSON NOT NULL,
    PRIMARY KEY (instrument_id, kind, action_date, action_type)
);
