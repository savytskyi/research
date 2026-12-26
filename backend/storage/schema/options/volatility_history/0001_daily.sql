-- Daily volatility from normalized feeds. Each verified availability timestamp
-- is a separate edition so a correction cannot change an earlier as-of result.
CREATE TABLE option_daily_volatility (
    underlying_kind VARCHAR NOT NULL,
    underlying_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    kind VARCHAR NOT NULL CHECK (kind IN ('implied', 'realized', 'volatility_index')),
    method VARCHAR NOT NULL,
    reference VARCHAR NOT NULL,
    tenor_days INTEGER NOT NULL CHECK (tenor_days >= 0), -- 0 represents an unspecified tenor
    session_date DATE NOT NULL,
    available_at TIMESTAMPTZ NOT NULL,
    "close" DOUBLE NOT NULL CHECK (isfinite("close") AND "close" >= 0),
    "open" DOUBLE CHECK (isfinite("open") AND "open" >= 0),
    high DOUBLE CHECK (isfinite(high) AND high >= greatest("open", "close")),
    low DOUBLE CHECK (isfinite(low) AND low >= 0 AND low <= least("open", "close")),
    PRIMARY KEY (underlying_kind, underlying_id, provider, kind, method, reference,
                 tenor_days, session_date, available_at)
);
