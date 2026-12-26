-- Polymarket collector tables (market_intelligence/polymarket/), formerly the pm_* tables and polymarket_contracts of
-- data/market_intelligence/market_intelligence.sqlite3. polymarket.duckdb holds only this component, so the tables
-- stay in the main schema with the SQLite table and column names unchanged.
--
-- Market states are non-recoverable history: Polymarket serves current order books and states only. Every
-- observation is kept with its capture time and the identifiers exactly as Polymarket gives them (text ids), NULL
-- stays NULL (no quote / not reported) and 0 stays 0. Collector writes are idempotent: the same capture (same
-- source identity and capture time) written twice changes nothing.
--
-- Mapping from SQLite (market_intelligence/schema.sql + store.ADDED_COLUMNS):
--   TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER 0/1 flags -> INTEGER, unix seconds -> BIGINT.
--   pm_runs.id / pm_driver_mappings.id INTEGER PRIMARY KEY -> BIGINT DEFAULT nextval(...) (RETURNING id).
--   pm_markets.event_id REFERENCES pm_events(id): kept as a comment (DuckDB forbids updating referenced parents,
--   and every run updates pm_events).
--   pm_driver_mappings.driver_id REFERENCES drivers(id): drivers live in research.duckdb; no cross-file FK.
--   Non-unique indexes (polymarket_category, pm_markets_event, pm_markets_group, pm_driver_mappings_status) are not
--   recreated: the tables are small and DuckDB scans them faster than it maintains ART indexes.
-- New in DuckDB (history that SQLite overwrote in place):
--   pm_price_history.captured_at   capture time (collector run start) of the stored p.
--   pm_price_history_revisions     every superseded (token_id, t) value, so a re-fetch that returns a different p
--                                  never loses the value observed earlier.
--   pm_market_states               one row per market per run with the market-level state Gamma reported
--                                  (outcome prices, best bid/ask, last trade, volume, liquidity, status flags);
--                                  pm_markets keeps only the latest state, as before.

-- Polymarket contract records (placeholder for a future integration; never written).
CREATE TABLE polymarket_contracts (
    id VARCHAR PRIMARY KEY,
    question VARCHAR NOT NULL,
    category VARCHAR NOT NULL DEFAULT 'oil',
    yes_price DOUBLE,
    no_price DOUBLE,
    volume_usd DOUBLE,
    end_date VARCHAR,
    fetched_at VARCHAR NOT NULL,
    raw VARCHAR NOT NULL
);

CREATE TABLE pm_events (
    id VARCHAR PRIMARY KEY,                     -- Gamma event id
    slug VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    description VARCHAR NOT NULL DEFAULT '',
    tags VARCHAR NOT NULL DEFAULT '[]',         -- JSON list of tag slugs
    neg_risk INTEGER NOT NULL DEFAULT 0,        -- 1 = mutually exclusive outcomes across the event's markets
    start_date VARCHAR,
    end_date VARCHAR,
    active INTEGER,
    closed INTEGER,
    volume DOUBLE,
    liquidity DOUBLE,
    open_interest DOUBLE,
    url VARCHAR NOT NULL,
    discovered_via VARCHAR NOT NULL DEFAULT '[]',
    first_seen VARCHAR NOT NULL,
    last_seen VARCHAR NOT NULL
);

CREATE TABLE pm_markets (
    id VARCHAR PRIMARY KEY,                     -- Gamma market id
    event_id VARCHAR NOT NULL,                  -- REFERENCES pm_events(id)
    condition_id VARCHAR,
    question_id VARCHAR,
    slug VARCHAR NOT NULL,
    question VARCHAR NOT NULL,
    rules VARCHAR NOT NULL DEFAULT '',          -- full resolution rules (Gamma "description")
    resolution_source VARCHAR,
    outcomes VARCHAR NOT NULL DEFAULT '[]',     -- JSON list of outcome labels
    token_ids VARCHAR NOT NULL DEFAULT '[]',    -- JSON list of CLOB token ids, same order as outcomes
    outcome_prices VARCHAR NOT NULL DEFAULT '[]',
    group_item_title VARCHAR,
    deadline VARCHAR,                           -- market endDate (UTC)
    active INTEGER,
    closed INTEGER,
    accepting_orders INTEGER,
    resolution_status VARCHAR,
    resolved_outcome VARCHAR,
    closed_time VARCHAR,
    volume DOUBLE,
    volume_24h DOUBLE,
    volume_1wk DOUBLE,
    liquidity DOUBLE,
    best_bid DOUBLE,
    best_ask DOUBLE,
    spread DOUBLE,
    last_trade DOUBLE,
    url VARCHAR NOT NULL,
    category VARCHAR,                           -- derived (recomputed on every run)
    relevance DOUBLE NOT NULL DEFAULT 0,
    relevance_terms VARCHAR NOT NULL DEFAULT '[]',
    group_key VARCHAR,
    group_label VARCHAR,
    quality VARCHAR,                            -- good / fair / poor / resolved
    quality_flags VARCHAR NOT NULL DEFAULT '[]',
    first_seen VARCHAR NOT NULL,
    last_seen VARCHAR NOT NULL,
    raw VARCHAR NOT NULL
);

-- Market-level state per collection run (new; see header).
CREATE TABLE pm_market_states (
    market_id VARCHAR NOT NULL,                 -- Gamma market id
    observed_at VARCHAR NOT NULL,               -- collection run start (UTC, ISO-8601)
    event_id VARCHAR NOT NULL,
    outcome_prices VARCHAR NOT NULL DEFAULT '[]',
    best_bid DOUBLE,
    best_ask DOUBLE,
    spread DOUBLE,
    last_trade DOUBLE,
    volume DOUBLE,
    volume_24h DOUBLE,
    volume_1wk DOUBLE,
    liquidity DOUBLE,
    active INTEGER,
    closed INTEGER,
    accepting_orders INTEGER,
    resolution_status VARCHAR,
    resolved_outcome VARCHAR,
    closed_time VARCHAR,
    deadline VARCHAR,
    PRIMARY KEY (market_id, observed_at)
);

-- Order-book snapshot per collection run (one row per token per run).
CREATE TABLE pm_quotes (
    token_id VARCHAR NOT NULL,
    observed_at VARCHAR NOT NULL,
    market_id VARCHAR NOT NULL,
    outcome VARCHAR,
    bid DOUBLE,
    ask DOUBLE,
    mid DOUBLE,
    spread DOUBLE,
    bid_depth_usd DOUBLE,                       -- notional within 5 cents of the best bid
    ask_depth_usd DOUBLE,
    PRIMARY KEY (token_id, observed_at)
);

-- CLOB /prices-history points (first outcome token only; the complement is 1 - p).
CREATE TABLE pm_price_history (
    token_id VARCHAR NOT NULL,
    t BIGINT NOT NULL,                          -- unix seconds
    p DOUBLE NOT NULL,
    captured_at VARCHAR NOT NULL,               -- collection run that stored this p (new)
    PRIMARY KEY (token_id, t)
);

-- Earlier values of a (token_id, t) point that a later fetch returned differently (new).
CREATE TABLE pm_price_history_revisions (
    token_id VARCHAR NOT NULL,
    t BIGINT NOT NULL,
    p DOUBLE NOT NULL,                          -- the superseded value
    captured_at VARCHAR NOT NULL,               -- when that value was captured
    superseded_at VARCHAR NOT NULL,             -- capture that replaced it in pm_price_history
    PRIMARY KEY (token_id, t, captured_at)
);

CREATE SEQUENCE pm_runs_id_seq START 1;
CREATE TABLE pm_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('pm_runs_id_seq'),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    status VARCHAR NOT NULL DEFAULT 'running',  -- running / ok / partial / failed
    requests INTEGER NOT NULL DEFAULT 0,
    events_seen INTEGER NOT NULL DEFAULT 0,
    markets_relevant INTEGER NOT NULL DEFAULT 0,
    quotes INTEGER NOT NULL DEFAULT 0,
    history_points INTEGER NOT NULL DEFAULT 0,
    errors VARCHAR NOT NULL DEFAULT '[]'
);

-- Optional AI classification cache, keyed on the exact rules text and model.
CREATE TABLE pm_classifications (
    market_id VARCHAR NOT NULL,
    rules_hash VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    oil_relevance VARCHAR NOT NULL,             -- high / medium / low / none
    mechanism VARCHAR,
    direction_if_yes VARCHAR,
    suggested_driver VARCHAR,
    suggested_catalyst VARCHAR,
    ambiguity VARCHAR,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (market_id, rules_hash, model)
);

-- Suggested market -> driver links. Never applied without an explicit approve decision.
CREATE SEQUENCE pm_driver_mappings_id_seq START 1;
CREATE TABLE pm_driver_mappings (
    id BIGINT PRIMARY KEY DEFAULT nextval('pm_driver_mappings_id_seq'),
    market_id VARCHAR NOT NULL,                 -- REFERENCES pm_markets(id)
    driver_id BIGINT NOT NULL,                  -- research.duckdb market_intelligence.drivers(id); no cross-file FK
    source VARCHAR NOT NULL,                    -- rules / ai
    suggested_catalyst VARCHAR,
    status VARCHAR NOT NULL DEFAULT 'suggested',-- suggested / approved / rejected
    note VARCHAR,
    created_at VARCHAR NOT NULL,
    decided_at VARCHAR,
    -- 0 = a person excluded this approved market from Scenarios reference odds and expectation headlines
    scenario_reference INTEGER NOT NULL DEFAULT 1,
    UNIQUE (market_id, driver_id)
);
