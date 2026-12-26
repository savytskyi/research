CREATE TABLE crypto_research_entities (
    section VARCHAR NOT NULL,
    entity VARCHAR NOT NULL,
    label VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    description VARCHAR NOT NULL,
    PRIMARY KEY (section, entity)
);

CREATE TABLE crypto_research_daily (
    section VARCHAR NOT NULL,
    entity VARCHAR NOT NULL,
    metric VARCHAR NOT NULL,
    day DATE NOT NULL,
    value DOUBLE NOT NULL CHECK (isfinite(value)),
    PRIMARY KEY (section, entity, metric, day)
);
