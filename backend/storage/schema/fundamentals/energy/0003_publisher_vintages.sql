ALTER TABLE historical_vintages ADD COLUMN edition VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN available_at VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN time_precision VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN methodology VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN first_release BOOLEAN;
ALTER TABLE historical_vintages ADD COLUMN receipt_path VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN publication_receipt_path VARCHAR;
ALTER TABLE historical_vintages ADD COLUMN edition_hash VARCHAR;
