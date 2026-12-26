-- Energy publication in the database (energy/generation.py, energy/catalog.py; ENERGY_ARCHITECTURE.md "Publication").
--
-- Replaces the file publication (one JSON object per series under data/energy/objects plus the data/energy/current.json
-- pointer). Observations and their revisions are NOT copied: a generation records revision cutoffs, and readers query
-- observation_revisions at those cutoffs. Only genuinely derived information is stored.
--
-- Visibility: a generation's rows are written in bounded batches while its energy_publications row is 'building'
-- (readers only use 'published' generations); one final transaction records its source cutoffs and health and marks
-- it 'published'. Rows of a generation that never published are deleted by the next publication.
--
-- Versioning: energy_series_derived and energy_overview_groups keep one row per change. A row is valid from its
-- generation until superseded_at (the generation that wrote the next row of the series; NULL while current), so the
-- rows of generation G are `generation <= G AND (superseded_at IS NULL OR superseded_at > G) AND NOT retired`: a plain
-- filter, no window over versions. Writing generation G sets superseded_at = G on the rows it replaces; readers of an
-- earlier generation still see them (superseded_at > their generation). A failed generation's superseded_at marks are
-- reset and its rows deleted by the next publication. Unchanged series are not rewritten.

CREATE SEQUENCE energy_publication_seq START 1;
CREATE TABLE energy_publications (
    generation BIGINT PRIMARY KEY,
    status VARCHAR NOT NULL CHECK (status IN ('building', 'published', 'failed')),
    scope VARCHAR NOT NULL CHECK (scope IN ('full', 'sources')),
    sources VARCHAR[],                            -- scope sources; NULL for a full publication
    started_at VARCHAR NOT NULL,
    published_at VARCHAR,
    revision_cutoff BIGINT NOT NULL,              -- highest observation_revisions.id read by this generation
    vintage_cutoff BIGINT NOT NULL,               -- highest historical_vintages.id read
    sync_run_cutoff BIGINT NOT NULL,              -- sync status/times of every series and the run list: runs <= this id
    ruleset VARCHAR NOT NULL,                     -- derivation and quality ruleset versions
    code_version VARCHAR,                         -- git commit of the publishing code
    derived_series BIGINT,                        -- series derived by this generation
    changed_series BIGINT,                        -- rows written (new or changed derived information)
    retired_series BIGINT,
    duration_s DOUBLE,
    detail VARCHAR                                -- failure reason, or the publication summary
);

-- Revision cutoff per source of a generation: a scoped publication carries untouched sources' cutoffs forward, so
-- every series is read exactly at the cutoff its derived row was computed from.
CREATE TABLE energy_publication_sources (
    generation BIGINT NOT NULL,
    source VARCHAR NOT NULL,
    revision_cutoff BIGINT NOT NULL,
    vintage_cutoff BIGINT NOT NULL,
    derived_generation BIGINT NOT NULL,           -- the generation that last derived this source
    series BIGINT NOT NULL,                       -- current series of the source in this generation
    PRIMARY KEY (generation, source)
);

-- Derived catalog information of one series (energy/derive.py): typed columns for selection, JSON for the nested
-- derived structures. item_json is the API catalog item without the run-derived sync fields (taken from sync_runs at
-- the generation's sync_run_cutoff by the reader); history_sha256 fingerprints the history payload exactly as the
-- legacy object stored it ({meta, points, warnings, extras}), verified on every history read.
CREATE TABLE energy_series_derived (
    series_id VARCHAR NOT NULL,
    generation BIGINT NOT NULL,
    superseded_at BIGINT,
    retired BOOLEAN NOT NULL DEFAULT FALSE,
    source VARCHAR NOT NULL,
    row_sha256 VARCHAR,
    history_sha256 VARCHAR,
    values_sha256 VARCHAR,                        -- (period, value) fingerprint: identical-history detection
    dataset VARCHAR,
    source_series_id VARCHAR,
    country VARCHAR,
    region VARCHAR,
    commodity VARCHAR,
    product VARCHAR,
    metric VARCHAR,
    frequency VARCHAR,
    unit VARCHAR,
    scope VARCHAR,
    origin_country VARCHAR,
    destination_country VARCHAR,
    facility VARCHAR,
    title VARCHAR,
    priority INTEGER,
    first_date VARCHAR,
    last_period VARCHAR,
    observations BIGINT,
    numeric_observations BIGINT,
    latest_date VARCHAR,                          -- latest numeric period (summary.latest_date)
    latest_value DOUBLE,
    max_revision_id BIGINT,                       -- highest current revision the row was derived from
    quality_status VARCHAR,
    has_data BOOLEAN,                             -- a numeric latest value exists
    public BOOLEAN,                               -- in the general catalog (not a bilateral Comtrade pair)
    views VARCHAR[],                              -- browser pages listing the series (energy/prepared.py page_matches)
    sections VARCHAR[],                           -- country page tabs it opens (energy/prepared.py matches)
    country_codes VARCHAR[],                      -- country pages listing it (country; ENTSOG origin/destination)
    comparison_key VARCHAR,                       -- same-definition cross-country cohort, or NULL
    comparable_key VARCHAR,                       -- definition-compatible group for the preferred series
    overview_key VARCHAR,                         -- Global Overview ranking cohort, or NULL
    item_json VARCHAR,
    warnings_json VARCHAR,
    extras_json VARCHAR                           -- aviation_indicators, drilling_monthly
);
-- No index: an ART index is loaded into every connection's memory (the catalog's take ~110-130 MiB of a light
-- connection's 158 MiB); a scan of this table's narrow columns is milliseconds. energy/generation.py writes each
-- (series_id, generation) once.

-- Global Overview ranking cohorts (energy/overview.py): members and observation periods; the rank points themselves
-- are computed from the members' observations at the generation's cutoffs when a cohort is requested.
CREATE TABLE energy_overview_groups (
    key VARCHAR NOT NULL,
    generation BIGINT NOT NULL,
    superseded_at BIGINT,
    retired BOOLEAN NOT NULL DEFAULT FALSE,
    source VARCHAR NOT NULL,
    row_sha256 VARCHAR,
    metric VARCHAR,
    commodity VARCHAR,
    product VARCHAR,
    frequency VARCHAR,
    unit VARCHAR,
    scope VARCHAR,
    count BIGINT,
    periods VARCHAR[],                            -- every member observation period, newest first
    members_json VARCHAR,                         -- [{id, title, country, ...}] in series-id order
    PRIMARY KEY (key, generation)
);

-- Collector health shown with a generation (state files read when it was published): kind 'catalog' (UN Comtrade,
-- CFTC/ICE fetch, GIE, ENTSOG, Energy Institute, aviation) or 'external' (shipping/satellite collectors).
CREATE TABLE energy_source_health (
    generation BIGINT NOT NULL,
    kind VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    status VARCHAR,
    detail VARCHAR,
    health_json VARCHAR NOT NULL,
    PRIMARY KEY (generation, kind, source)
);
