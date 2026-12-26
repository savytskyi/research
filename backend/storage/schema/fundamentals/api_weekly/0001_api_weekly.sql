-- API weekly inventory observations and news-candidate reviews (api_weekly/, API_WEEKLY.md), formerly created by
-- api_weekly/store.py and api_weekly/news.py inside data/events/events.sqlite3 next to the api_weekly events they feed.
-- They live in fundamentals.duckdb (route key api_weekly -> fundamentals), the database of the event tables, so an
-- observation and the event expectation it sets commit in one transaction. Main schema; names unchanged.
--
-- Mapping: TEXT -> VARCHAR, REAL -> DOUBLE, id INTEGER PRIMARY KEY AUTOINCREMENT -> BIGINT DEFAULT
-- nextval('api_observations_id_seq') (ids are never reused, as with AUTOINCREMENT; callers use RETURNING id).
-- CHECK constraints kept. The non-unique index api_observations_week is not recreated (small table).
-- api_observations is append-only: a revision is a new row, a rejection only sets rejected_at/rejected_reason.
CREATE SEQUENCE api_observations_id_seq START 1;
CREATE TABLE api_observations (
    id               BIGINT PRIMARY KEY DEFAULT nextval('api_observations_id_seq'),
    reference_period VARCHAR NOT NULL,          -- week ending Friday (YYYY-MM-DD)
    metric           VARCHAR NOT NULL,          -- crude_inventories | gasoline_inventories | distillate_inventories | cushing_inventories
    kind             VARCHAR NOT NULL CHECK (kind IN ('actual', 'consensus')),
    value            DOUBLE NOT NULL,           -- weekly change, million barrels, + build / - draw
    precision_mb     DOUBLE NOT NULL,           -- last written step of the figure, million barrels
    raw_input        VARCHAR NOT NULL,
    source           VARCHAR NOT NULL,
    source_kind      VARCHAR NOT NULL CHECK (source_kind IN ('primary', 'secondary')),
    source_url       VARCHAR,
    released_at      VARCHAR,                   -- UTC publication time stated by the source; NULL = not stated
    retrieved_at     VARCHAR NOT NULL,
    entered_at       VARCHAR NOT NULL,
    entry_method     VARCHAR NOT NULL CHECK (entry_method IN ('cli', 'csv', 'dashboard', 'news_review')),
    note             VARCHAR,
    rejected_at      VARCHAR,
    rejected_reason  VARCHAR
);

CREATE TABLE api_news_reviews (
    article_id     VARCHAR PRIMARY KEY,         -- Hermes RSS article_id
    decision       VARCHAR NOT NULL CHECK (decision IN ('approved', 'dismissed')),
    decided_at     VARCHAR NOT NULL,
    observation_id BIGINT,                      -- api_observations.id written on approval
    reason         VARCHAR
);
