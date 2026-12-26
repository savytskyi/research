-- Market Intelligence (market_intelligence/), formerly data/market_intelligence/market_intelligence.sqlite3, minus the
-- Polymarket tables (pm_*, polymarket_contracts), which live in polymarket.duckdb (storage/schema/polymarket/polymarket/).
-- research.duckdb is shared by several components, so the tables live in the DuckDB schema `market_intelligence` with
-- the SQLite table and column names unchanged. market_intelligence/db.py sets search_path, so queries stay unqualified.
--
-- Folded SQLite history: market_intelligence/schema.sql (schema_version 1) + store.ADDED_COLUMNS + the indexes
-- store._add_columns / _migrate_physical_observations created. Mapping:
--   TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT (ids, counts) / INTEGER (0/1 flags kept as integers).
--   id INTEGER PRIMARY KEY -> BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.<table>_id_seq'); callers use
--   RETURNING id instead of lastrowid.
--   Partial unique indexes (... WHERE x IS NOT NULL) -> plain UNIQUE indexes: DuckDB treats NULLs as distinct, so
--   any number of NULL rows remain allowed, exactly as with the partial index.
--   Non-unique SQLite indexes (driver_notes_category, drivers_direction, drivers_category, driver_events_driver,
--   driver_catalysts_driver, scenarios_active, hermes_records_published, driver_event_reports_event,
--   mi_review_queue_status, scenario_revisions_horizon, physical_obs_indicator/_status/_article) are not recreated:
--   the tables are small, DuckDB scans them faster than it maintains ART indexes, and an index on an updated column
--   only adds constraint-check work. PRIMARY KEY / UNIQUE constraints are kept.
--   schema_version table dropped: storage._schema_migrations versions this component.
--   Foreign keys (and ON DELETE CASCADE) are kept as comments: DuckDB forbids updating/deleting referenced parents.
--   Nothing deletes drivers, hermes records, horizons or scenarios, so no cascade ever fired.
-- Cross-database links: pm_driver_mappings.driver_id (polymarket.duckdb) -> drivers.id here, and
-- driver_catalysts.market_id here -> pm_markets.id (polymarket.duckdb). Neither is enforced; joins go through
-- storage analytics (market_intelligence/db.py, Db.reading).
CREATE SCHEMA IF NOT EXISTS market_intelligence;

-- Free-form driver notes (legacy placeholder; superseded by the drivers registry).
CREATE SEQUENCE market_intelligence.driver_notes_id_seq START 1;
CREATE TABLE market_intelligence.driver_notes (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.driver_notes_id_seq'),
    category VARCHAR NOT NULL,                  -- supply / demand / geopolitical / macro / other
    title VARCHAR NOT NULL,
    body VARCHAR NOT NULL DEFAULT '',
    source_url VARCHAR,
    noted_at VARCHAR NOT NULL,                  -- ISO-8601 UTC
    created_at VARCHAR NOT NULL
);

-- Persistent market drivers (direction: bullish | bearish | mixed | uncertain; status: expected | developing |
-- partially_realized | realized | failed | reversed; expectation: increasing | decreasing | unchanged | unknown;
-- priced_in: unknown | yes | partially | no).
CREATE SEQUENCE market_intelligence.drivers_id_seq START 1;
CREATE TABLE market_intelligence.drivers (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.drivers_id_seq'),
    name VARCHAR NOT NULL,
    category VARCHAR NOT NULL,
    direction VARCHAR NOT NULL DEFAULT 'uncertain',
    status VARCHAR NOT NULL DEFAULT 'expected',
    latest_evidence VARCHAR,
    expectation VARCHAR NOT NULL DEFAULT 'unknown',
    priced_in VARCHAR NOT NULL DEFAULT 'unknown',
    priced_in_note VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    slug VARCHAR                                -- canonical id from driver_vocabulary.json (NULL: user-added)
);
CREATE UNIQUE INDEX drivers_slug ON market_intelligence.drivers (slug);

-- A development of a driver (one row per development; every Hermes report of it is a driver_event_reports row).
CREATE SEQUENCE market_intelligence.driver_events_id_seq START 1;
CREATE TABLE market_intelligence.driver_events (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.driver_events_id_seq'),
    driver_id BIGINT NOT NULL,                  -- REFERENCES drivers(id) ON DELETE CASCADE
    summary VARCHAR NOT NULL,
    source_url VARCHAR,
    occurred_at VARCHAR NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0,
    created_at VARCHAR NOT NULL,
    origin VARCHAR NOT NULL DEFAULT 'manual',   -- manual / hermes
    direction VARCHAR,                          -- bullish / bearish / mixed / uncertain (for WTI)
    event_type VARCHAR,
    verification VARCHAR,                       -- single_source / corroborated
    physical INTEGER NOT NULL DEFAULT 0,        -- physical supply effect confirmed by a report
    source_name VARCHAR,
    report_count INTEGER NOT NULL DEFAULT 1,
    last_reported_at VARCHAR
);

-- Catalysts linked to a driver: specific future outcomes to watch.
CREATE SEQUENCE market_intelligence.driver_catalysts_id_seq START 1;
CREATE TABLE market_intelligence.driver_catalysts (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.driver_catalysts_id_seq'),
    driver_id BIGINT NOT NULL,                  -- REFERENCES drivers(id) ON DELETE CASCADE
    description VARCHAR NOT NULL,
    deadline VARCHAR,
    probability_pct INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    origin VARCHAR NOT NULL DEFAULT 'manual',   -- manual / hermes / polymarket
    dedupe_key VARCHAR,                         -- pm:<market id> or hermes:<text>|<deadline>
    market_id VARCHAR                           -- polymarket.duckdb pm_markets.id for origin polymarket
);
CREATE UNIQUE INDEX driver_catalysts_dedupe ON market_intelligence.driver_catalysts (driver_id, dedupe_key);

-- Scenario records (qualitative forward-looking scenarios, not forecasts).
CREATE SEQUENCE market_intelligence.scenarios_id_seq START 1;
CREATE TABLE market_intelligence.scenarios (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.scenarios_id_seq'),
    title VARCHAR NOT NULL,
    description VARCHAR NOT NULL DEFAULT '',
    horizon VARCHAR NOT NULL DEFAULT 'swing',   -- short / swing / long
    direction VARCHAR NOT NULL DEFAULT 'neutral',
    probability_pct INTEGER,                    -- 0-100 subjective estimate
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    slug VARCHAR,                               -- stable key of a seeded scenario
    sort_order INTEGER NOT NULL DEFAULT 0,
    exclusive INTEGER NOT NULL DEFAULT 1        -- 1 = part of the mutually exclusive set that sums to 100%
);
CREATE UNIQUE INDEX scenarios_slug ON market_intelligence.scenarios (slug);

-- ------------------------------------------------------------------ Hermes inbox importer
CREATE TABLE market_intelligence.hermes_records (
    event_id VARCHAR PRIMARY KEY,               -- Hermes event id (file name stem)
    file_name VARCHAR NOT NULL,
    content_hash VARCHAR NOT NULL,              -- sha256 of the file bytes last imported
    schema_version VARCHAR NOT NULL,
    hermes_run_id VARCHAR,
    published_at VARCHAR NOT NULL,              -- UTC, normalized
    summary VARCHAR NOT NULL,
    source_url VARCHAR,
    source_name VARCHAR,
    source_type VARCHAR,
    event_type VARCHAR NOT NULL,
    wti_direction VARCHAR NOT NULL,
    novelty VARCHAR NOT NULL,
    verification_status VARCHAR NOT NULL,
    physical_supply_confirmed INTEGER NOT NULL DEFAULT 0,
    claim_confidence DOUBLE,
    source_quality DOUBLE,
    impact_direction INTEGER,
    impact_magnitude DOUBLE,
    hermes_driver_ids VARCHAR NOT NULL DEFAULT '[]',
    proposed_driver_name VARCHAR,
    catalysts VARCHAR NOT NULL DEFAULT '[]',
    link_status VARCHAR NOT NULL,               -- linked / review
    revisions INTEGER NOT NULL DEFAULT 0,
    first_imported_at VARCHAR NOT NULL,
    last_imported_at VARCHAR NOT NULL,
    raw VARCHAR NOT NULL
);

CREATE TABLE market_intelligence.hermes_rejects (
    file_name VARCHAR NOT NULL,
    content_hash VARCHAR NOT NULL,
    errors VARCHAR NOT NULL,                    -- JSON list of messages
    first_seen VARCHAR NOT NULL,
    last_seen VARCHAR NOT NULL,
    PRIMARY KEY (file_name, content_hash)
);

CREATE TABLE market_intelligence.driver_event_reports (
    hermes_event_id VARCHAR NOT NULL,           -- REFERENCES hermes_records(event_id)
    driver_id BIGINT NOT NULL,                  -- REFERENCES drivers(id) ON DELETE CASCADE
    driver_event_id BIGINT NOT NULL,            -- REFERENCES driver_events(id) ON DELETE CASCADE
    link_rule VARCHAR NOT NULL,                 -- hermes:<driver id> or keyword:<rule>
    linked_at VARCHAR NOT NULL,
    PRIMARY KEY (hermes_event_id, driver_id)
);

CREATE SEQUENCE market_intelligence.mi_review_queue_id_seq START 1;
CREATE TABLE market_intelligence.mi_review_queue (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.mi_review_queue_id_seq'),
    kind VARCHAR NOT NULL,                      -- unmatched_event
    item_key VARCHAR NOT NULL,
    hermes_event_id VARCHAR NOT NULL,           -- REFERENCES hermes_records(event_id)
    detail VARCHAR,
    status VARCHAR NOT NULL DEFAULT 'open',     -- open / dismissed
    created_at VARCHAR NOT NULL,
    decided_at VARCHAR,
    UNIQUE (kind, item_key, hermes_event_id)
);

CREATE SEQUENCE market_intelligence.hermes_runs_id_seq START 1;
CREATE TABLE market_intelligence.hermes_runs (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.hermes_runs_id_seq'),
    started_at VARCHAR NOT NULL,
    finished_at VARCHAR,
    inbox VARCHAR NOT NULL,
    stats VARCHAR NOT NULL DEFAULT '{}'         -- JSON counts
);

-- ------------------------------------------------------------------ Scenario estimates and driver expectations
CREATE SEQUENCE market_intelligence.scenario_horizons_id_seq START 1;
CREATE TABLE market_intelligence.scenario_horizons (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.scenario_horizons_id_seq'),
    horizon_date VARCHAR NOT NULL UNIQUE,       -- YYYY-MM-DD
    note VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL
);

CREATE TABLE market_intelligence.scenario_estimates (
    horizon_id BIGINT NOT NULL,                 -- REFERENCES scenario_horizons(id) ON DELETE CASCADE
    scenario_id BIGINT NOT NULL,                -- REFERENCES scenarios(id) ON DELETE CASCADE
    probability_pct DOUBLE,                     -- 0-100; exclusive active scenarios sum to 100
    wti_low DOUBLE,
    wti_high DOUBLE,
    note VARCHAR,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (horizon_id, scenario_id)
);

CREATE SEQUENCE market_intelligence.scenario_revisions_id_seq START 1;
CREATE TABLE market_intelligence.scenario_revisions (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.scenario_revisions_id_seq'),
    horizon_id BIGINT NOT NULL,                 -- REFERENCES scenario_horizons(id) ON DELETE CASCADE
    saved_at VARCHAR NOT NULL,
    reference_contract VARCHAR,
    reference_session VARCHAR,
    reference_price DOUBLE,
    weighted_price DOUBLE,
    estimates VARCHAR NOT NULL                  -- JSON list of the saved rows
);

CREATE TABLE market_intelligence.driver_expectations (
    driver_id BIGINT PRIMARY KEY,               -- REFERENCES drivers(id) ON DELETE CASCADE
    probability_pct DOUBLE,
    horizon_date VARCHAR,
    assumption VARCHAR,
    source VARCHAR NOT NULL DEFAULT 'manual',   -- manual / forecast
    updated_at VARCHAR NOT NULL
);

-- ------------------------------------------------------------------ Physical market observations
-- Identity is content_hash (the legacy dedupe_key unique index physical_obs_dedupe was dropped in SQLite and is not
-- recreated); source_article_id is the Hermes per-article key ({event_id}::{index}).
CREATE SEQUENCE market_intelligence.physical_observations_id_seq START 1;
CREATE TABLE market_intelligence.physical_observations (
    id BIGINT PRIMARY KEY DEFAULT nextval('market_intelligence.physical_observations_id_seq'),
    indicator_id VARCHAR NOT NULL,
    indicator_name VARCHAR NOT NULL,
    benchmark VARCHAR,
    region VARCHAR,
    source_name VARCHAR NOT NULL,
    source_author VARCHAR,
    source_url VARCHAR,
    publication_date VARCHAR NOT NULL,          -- YYYY-MM-DD
    report_period VARCHAR,
    observation_date VARCHAR,
    market_structure VARCHAR,
    structure_change VARCHAR,
    evidence_excerpt VARCHAR NOT NULL,
    classification VARCHAR NOT NULL DEFAULT 'reported_fact',
    has_numeric_values INTEGER NOT NULL DEFAULT 0,
    futures_structure VARCHAR,
    agrees_with_futures INTEGER,                -- 1 yes / 0 no / NULL unknown
    origin VARCHAR NOT NULL DEFAULT 'manual',
    hermes_event_id VARCHAR,                    -- soft ref to hermes_records.event_id
    status VARCHAR NOT NULL DEFAULT 'approved', -- draft / approved
    dedupe_key VARCHAR,                         -- indicator_id|publication_date|source_name (informational)
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    content_hash VARCHAR,
    source_article_id VARCHAR
);
CREATE UNIQUE INDEX physical_obs_content ON market_intelligence.physical_observations (content_hash);
