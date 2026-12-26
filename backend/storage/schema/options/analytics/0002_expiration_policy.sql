-- Rebuild the derived catalog when the exchange expiration policy changes.
ALTER TABLE option_catalog_runs ADD COLUMN expiration_policy INTEGER DEFAULT 0;
