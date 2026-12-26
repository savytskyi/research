-- Market depth catalog (MARKET_DEPTH.md). The raw events (every MBO/MBP record with its order ids,
-- nanosecond timestamps, sequence, wire offset and exact record bytes) stay in the immutable raw Parquet the
-- producer publishes; this database records which recordings exist, what they contain, how they were verified and
-- which parts the current publication selects. Rows are never deleted: a recording or generation that leaves the
-- producer's catalog is marked retired.

-- One row per raw Parquet generation of a recording (artifact = '' for a recording that failed to decode).
CREATE TABLE archive_import_recordings (
    source VARCHAR NOT NULL,                 -- recording path relative to the producer's input directory
    artifact VARCHAR NOT NULL,               -- raw Parquet path relative to the producer's DATA_ROOT
    status VARCHAR NOT NULL,                 -- complete | partial (verified prefix of a truncated recording) | failed
    rows BIGINT,                             -- raw events, per the producer
    schema_version VARCHAR,                  -- raw Parquet schema version
    raw_sha256 VARCHAR,                      -- SHA-256 of all raw record bytes in sequence order
    output_sha256 VARCHAR,                   -- SHA-256 of the Parquet file (NULL: legacy, not attested)
    file_sha256 VARCHAR,                     -- SHA-256 of the original recording
    raw_published_at VARCHAR,
    failure_kind VARCHAR,
    error VARCHAR,
    coverage JSON,                           -- producer coverage summary (instruments, dates, lifecycles)
    recovery JSON,                           -- partial recovery details
    min_timestamp_ns BIGINT,
    max_timestamp_ns BIGINT,
    publication_id BIGINT,                   -- publication that selected spans of this artifact (NULL: none)
    canonical_spans JSON,                    -- half-open sequence ranges selected for canonical market data
    withheld JSON,                           -- windows withheld from canonical data (overlap quarantine, duplicates)
    current BOOLEAN NOT NULL,                -- listed in the producer's latest catalog
    verification VARCHAR NOT NULL,           -- verified | mismatch | missing | failed
    verification_error VARCHAR,
    verified_sha256 VARCHAR,                 -- file digest computed here
    verified_rows BIGINT,                    -- Parquet footer row count read here
    verified_size BIGINT,
    verified_mtime_ns BIGINT,
    verified_at TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ NOT NULL,
    retired_at TIMESTAMPTZ,
    PRIMARY KEY (source, artifact)
);

-- Instruments in each recording (from the producer's coverage), for discovery and time-range pruning.
CREATE TABLE archive_import_instruments (
    source VARCHAR NOT NULL,
    artifact VARCHAR NOT NULL,
    alias VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,                 -- '' when the recording has none
    exchange VARCHAR NOT NULL,
    instrument_type VARCHAR NOT NULL,
    rows BIGINT,
    min_timestamp_ns BIGINT,
    max_timestamp_ns BIGINT,
    trading_dates JSON,
    PRIMARY KEY (source, artifact, alias, symbol, exchange, instrument_type)
);

-- Every producer publication seen (append-only): canonical selection key, liquidity run and algorithm versions.
CREATE TABLE archive_import_publications (
    publication_id BIGINT PRIMARY KEY,
    dataset_version VARCHAR NOT NULL,
    published_at VARCHAR,
    canonical_key VARCHAR,
    liquidity VARCHAR,                       -- liquidity run directory relative to the producer's DATA_ROOT
    liquidity_identity VARCHAR,
    algorithms JSON,
    exclusions JSON,
    sources JSON,                            -- {source: {spans, withheld}}
    imported_at TIMESTAMPTZ NOT NULL
);

-- Raw generations the producer retained (append-only history of re-decoded recordings).
CREATE TABLE archive_import_generations (
    source VARCHAR NOT NULL,
    artifact VARCHAR NOT NULL,
    published_at VARCHAR,
    status VARCHAR,
    schema_version VARCHAR,
    rows BIGINT,
    raw_sha256 VARCHAR,
    output_sha256 VARCHAR,
    file_sha256 VARCHAR,
    source_fingerprint VARCHAR,
    recovery JSON,
    first_seen_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source, artifact)
);
