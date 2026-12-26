CREATE SCHEMA IF NOT EXISTS metals;

CREATE TABLE IF NOT EXISTS metals.observations (
    source VARCHAR NOT NULL,
    metal VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    period DATE NOT NULL,
    value DOUBLE NOT NULL,
    published DATE,
    retrieved_at TIMESTAMPTZ NOT NULL,
    url VARCHAR NOT NULL,
    note VARCHAR NOT NULL,
    edition SMALLINT NOT NULL,
    PRIMARY KEY (source, metal, metric, period, edition, retrieved_at)
);
