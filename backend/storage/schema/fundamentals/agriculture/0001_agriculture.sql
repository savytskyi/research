CREATE SCHEMA IF NOT EXISTS agriculture;

CREATE TABLE IF NOT EXISTS agriculture.releases (
    source VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    retrieved_at TIMESTAMPTZ NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source, url, retrieved_at)
);

CREATE TABLE IF NOT EXISTS agriculture.observations (
    source VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    crop VARCHAR NOT NULL,
    region VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    published DATE,
    unit VARCHAR NOT NULL,
    value DOUBLE NOT NULL,
    status VARCHAR NOT NULL DEFAULT '',
    variant VARCHAR NOT NULL DEFAULT ''
);
