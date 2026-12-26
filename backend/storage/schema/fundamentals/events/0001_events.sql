-- Historical event database (EVENTS.md, events/store.py), formerly data/events/events.sqlite3 (events/schema.sql,
-- schema_version 1), plus the event-study tables of events/reactions/store.py (same SQLite file) and the IBKR bar
-- cache of events/reactions/bars.py (formerly data/event_reactions/bars.sqlite3). Main schema of fundamentals.duckdb;
-- table and column names unchanged.
--
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, INTEGER -> BIGINT / INTEGER.
-- * schema_version is replaced by storage migrations (_schema_migrations).
-- * expectation_entries.id, metric_revisions.id (INTEGER PRIMARY KEY AUTOINCREMENT) -> BIGINT DEFAULT nextval(...):
--   never reused, ordered by insertion, as before.
-- * Foreign keys (event_metrics/expectation_entries/metric_revisions/event_reactions -> events ON DELETE CASCADE,
--   event_reaction_points -> event_reactions ON DELETE CASCADE) are kept as comments: events are never deleted, and
--   events/reactions/store.write deletes an event's points itself before replacing its reaction row.
-- * Non-unique indexes events_type_time, expectation_entries_event, metric_revisions_event and
--   event_reaction_points_lookup are not recreated (small tables; DuckDB would not use compound ones).
-- * New column event_metrics.position: the metric's insertion order within its event (the configured order).
--   SQLite read metrics back by rowid; DuckDB does not guarantee rowid order for a multi-row insert.
CREATE TABLE events (
    id                VARCHAR PRIMARY KEY,       -- '<event_type>:<reference_period>', e.g. eia_wpsr:2026-10-09
    event_type        VARCHAR NOT NULL,
    title             VARCHAR NOT NULL,
    reference_period  VARCHAR NOT NULL,          -- week ending / month / meeting date the release describes
    scheduled_at      VARCHAR,                   -- UTC ISO; publisher calendar (rule or override)
    schedule_basis    VARCHAR NOT NULL,          -- rule | holiday_rule | override
    released_at       VARCHAR,                   -- UTC ISO of publication; NULL when unknown
    released_basis    VARCHAR,                   -- schedule_confirmed | schedule_rule_historical | NULL
    first_seen_at     VARCHAR,                   -- when this collector first held the release (possession, not publication)
    source            VARCHAR NOT NULL,
    status            VARCHAR NOT NULL CHECK (status IN ('scheduled', 'released', 'cancelled')),
    created_at        VARCHAR NOT NULL,
    updated_at        VARCHAR NOT NULL,
    UNIQUE (event_type, reference_period)
);

-- One row per metric of an event; see events/schema.sql history in EVENTS.md for the column semantics.
CREATE TABLE event_metrics (
    event_id              VARCHAR NOT NULL,      -- REFERENCES events(id) ON DELETE CASCADE
    metric                VARCHAR NOT NULL,
    label                 VARCHAR NOT NULL,
    units                 VARCHAR NOT NULL,
    basis                 VARCHAR NOT NULL CHECK (basis IN ('change', 'level')),
    expected              DOUBLE,                -- consensus in force at release; NULL = not available (never invented)
    expected_entered_at   VARCHAR,
    expected_source       VARCHAR,
    expected_quality      VARCHAR,               -- pre_release | backfilled
    actual                DOUBLE,                -- value as first attached to this event (immutable)
    actual_level          DOUBLE,
    actual_quality        VARCHAR,               -- first_release | current_vintage
    actual_attached_at    VARCHAR,
    actual_latest         DOUBLE,                -- latest vintage of 'actual'
    previous              DOUBLE,                -- prior period as originally reported
    revised_previous      DOUBLE,                -- prior period as shown in this release
    previous_revision     DOUBLE,                -- revised_previous - previous
    surprise_abs          DOUBLE,
    surprise_pct          DOUBLE,
    surprise_z            DOUBLE,
    surprise_percentile   DOUBLE,
    surprise_history_n    BIGINT,
    move_z                DOUBLE,
    move_percentile       DOUBLE,
    move_history_n        BIGINT,
    position              INTEGER,               -- insertion order within the event (configured metric order)
    PRIMARY KEY (event_id, metric)
);

-- Append-only consensus log. The effective expectation is the latest entry made before the release.
CREATE SEQUENCE expectation_entries_id_seq START 1;
CREATE TABLE expectation_entries (
    id           BIGINT PRIMARY KEY DEFAULT nextval('expectation_entries_id_seq'),
    event_id     VARCHAR NOT NULL,               -- REFERENCES events(id) ON DELETE CASCADE
    metric       VARCHAR NOT NULL,
    value        DOUBLE,                         -- NULL clears a pre-release entry
    raw_input    VARCHAR,
    source       VARCHAR,
    note         VARCHAR,
    entered_at   VARCHAR NOT NULL,
    quality      VARCHAR NOT NULL CHECK (quality IN ('pre_release', 'backfilled'))
);

-- Every observed change of a released value after it was first attached.
CREATE SEQUENCE metric_revisions_id_seq START 1;
CREATE TABLE metric_revisions (
    id           BIGINT PRIMARY KEY DEFAULT nextval('metric_revisions_id_seq'),
    event_id     VARCHAR NOT NULL,               -- REFERENCES events(id) ON DELETE CASCADE
    metric       VARCHAR NOT NULL,
    field        VARCHAR NOT NULL,
    old_value    DOUBLE,
    new_value    DOUBLE,
    observed_at  VARCHAR NOT NULL
);

-- Reaction metrics (events/reactions/store.py, EVENT_STUDIES.md).
CREATE TABLE event_reactions (
    event_id            VARCHAR NOT NULL,        -- REFERENCES events(id) ON DELETE CASCADE
    instrument          VARCHAR NOT NULL,
    status              VARCHAR NOT NULL,        -- ok | no_contracts | catalog_gap | no_bars | no_reference
    reason              VARCHAR,
    anchor_at           VARCHAR NOT NULL,        -- UTC T0
    anchor_basis        VARCHAR NOT NULL,        -- released_at | scheduled_at
    session_date        VARCHAR,
    settle_session      VARCHAR,
    next_settle_session VARCHAR,
    legs                VARCHAR NOT NULL,        -- JSON: listed contracts valid at T0
    front_days_to_expiry DOUBLE,
    ref_price           DOUBLE,
    ref_at              VARCHAR,
    timing_ratio        DOUBLE,
    method_version      BIGINT NOT NULL,
    computed_at         VARCHAR NOT NULL,
    PRIMARY KEY (event_id, instrument)
);

CREATE TABLE event_reaction_points (
    event_id        VARCHAR NOT NULL,            -- (event_id, instrument) REFERENCES event_reactions ON DELETE CASCADE
    instrument      VARCHAR NOT NULL,
    point           VARCHAR NOT NULL,            -- t-30 t-5 ref t+1 t+5 t+15 t+30 t+60 settle next_settle
    offset_minutes  BIGINT,
    target_at       VARCHAR,
    price           DOUBLE,
    observed_at     VARCHAR,
    change          DOUBLE,
    pct             DOUBLE,
    stale_minutes   DOUBLE,
    source          VARCHAR,                     -- bar_close | daily_bar
    status          VARCHAR NOT NULL,            -- ok | missing | stale | pending | expired
    PRIMARY KEY (event_id, instrument, point)
);

-- Local cache of IBKR historical bars and contract identities (events/reactions/bars.py).
CREATE TABLE contracts (
    con_id        BIGINT PRIMARY KEY,
    product       VARCHAR NOT NULL,
    symbol        VARCHAR NOT NULL,
    local_symbol  VARCHAR NOT NULL,
    exchange      VARCHAR NOT NULL,
    currency      VARCHAR NOT NULL,
    trading_class VARCHAR NOT NULL,
    contract_month VARCHAR NOT NULL,
    last_trade_date VARCHAR NOT NULL,
    real_expiration_date VARCHAR,
    last_trade_time VARCHAR,
    time_zone     VARCHAR,
    multiplier    DOUBLE,
    discovered_at VARCHAR NOT NULL
);

CREATE TABLE bar_requests (
    con_id        BIGINT NOT NULL,
    bar_size      VARCHAR NOT NULL,
    what_to_show  VARCHAR NOT NULL,
    session       VARCHAR NOT NULL,              -- trading date (intraday) or 'through:<date>' (daily)
    status        VARCHAR NOT NULL CHECK (status IN ('ok', 'empty', 'error', 'not_entitled')),
    end_at        VARCHAR,
    duration      VARCHAR,
    bar_count     BIGINT NOT NULL DEFAULT 0,
    error         VARCHAR,
    attempts      BIGINT NOT NULL DEFAULT 1,
    requested_at  VARCHAR NOT NULL,
    PRIMARY KEY (con_id, bar_size, what_to_show, session)
);

CREATE TABLE bars (
    con_id        BIGINT NOT NULL,
    bar_size      VARCHAR NOT NULL,
    what_to_show  VARCHAR NOT NULL,
    start         VARCHAR NOT NULL,              -- UTC ISO bar start (intraday) or session date (daily)
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE NOT NULL, volume DOUBLE, wap DOUBLE, trades BIGINT,
    PRIMARY KEY (con_id, bar_size, what_to_show, start)
);
