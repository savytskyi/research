-- Quote sightings advance last_seen_at independently of contract details.
ALTER TABLE futures_contracts ADD COLUMN metadata_observed_at TIMESTAMPTZ;
ALTER TABLE option_contracts ADD COLUMN metadata_observed_at TIMESTAMPTZ;

-- Legacy rows have only their last sighting as a conservative ordering bound.
UPDATE futures_contracts SET metadata_observed_at = option_terms_witness(last_seen_at);
UPDATE option_contracts SET metadata_observed_at = option_terms_witness(last_seen_at);
