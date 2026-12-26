ALTER TABLE futures_contracts ADD COLUMN metadata_observed_at TIMESTAMPTZ;
-- Direct captures are available at observation. Imported metadata is available
-- at receipt, but its source observation still determines edition order.
ALTER TABLE futures_contract_editions ADD COLUMN observed_at TIMESTAMPTZ;

UPDATE futures_contracts f SET metadata_observed_at = b.available_at
FROM futures_contract_baseline b WHERE b.con_id = f.con_id;
