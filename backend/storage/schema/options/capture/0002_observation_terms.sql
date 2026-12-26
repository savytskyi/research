-- Keep the mutable terms used in strict research with the capture itself.
-- Option conId, strike, right, series, expiry and underlying are stable identities.
ALTER TABLE option_observations ADD COLUMN contract_terms VARCHAR;

-- The retained catalog details are witnessed at last sighting, not first discovery.
-- As in the futures baseline, a date-only witness is available at end of day UTC.
CREATE MACRO option_terms_witness(seen_at) AS (
    CASE WHEN length(seen_at) = 10
             THEN try_cast(seen_at || 'T23:59:59.999999Z' AS TIMESTAMPTZ)
         WHEN regexp_matches(seen_at, '(Z|[+-][0-9]{2}:[0-9]{2})$')
             THEN try_cast(seen_at AS TIMESTAMPTZ)
    END
);

CREATE VIEW option_capture_terms AS
SELECT c.id AS option_contract_id,
       option_terms_witness(c.last_seen_at) AS option_at,
       option_terms_witness(e.last_seen_at) AS expiry_at,
       c.multiplier AS option_multiplier, e.multiplier AS expiry_multiplier,
       c.exchange AS option_exchange, e.exchange AS expiry_exchange,
       c.currency, json_extract_string(c.details, '$.priceMagnifier') AS magnifier
FROM option_contracts c JOIN option_expiries e ON e.id = c.expiry_id
WHERE c.symbol = 'CL';

CREATE MACRO witnessed_option_terms(t, captured_at) AS (
    CASE WHEN t.option_at <= try_cast(captured_at AS TIMESTAMPTZ)
        THEN json_object(
            'captured_at', captured_at,
            'option_available_at', t.option_at,
            'option_multiplier', t.option_multiplier,
            'option_exchange', t.option_exchange,
            'currency', t.currency,
            'priceMagnifier', t.magnifier,
            'expiry_available_at', CASE WHEN t.expiry_at <= try_cast(captured_at AS TIMESTAMPTZ)
                                       THEN t.expiry_at END,
            'expiry_multiplier', CASE WHEN t.expiry_at <= try_cast(captured_at AS TIMESTAMPTZ)
                                     THEN t.expiry_multiplier END,
            'expiry_exchange', CASE WHEN t.expiry_at <= try_cast(captured_at AS TIMESTAMPTZ)
                                   THEN t.expiry_exchange END
        )
    END
);

UPDATE option_observations o SET contract_terms = witnessed_option_terms(t, o.captured_at)
FROM option_capture_terms t
WHERE t.option_contract_id = o.option_contract_id
  AND t.option_at <= try_cast(o.captured_at AS TIMESTAMPTZ);
