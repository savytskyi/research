ALTER TABLE option_daily_volatility ADD COLUMN observed_at TIMESTAMPTZ;
ALTER TABLE option_daily_volatility ADD COLUMN collected_at TIMESTAMPTZ;
ALTER TABLE option_daily_volatility ADD COLUMN provenance JSON;
