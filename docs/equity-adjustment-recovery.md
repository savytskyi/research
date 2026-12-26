# Daily equity adjustment-basis recovery

A correctness check reproduced a false
−75% SPY return on January 16, 2026 in a synthetic archive. That date was the
start of the incremental overlap. The simulated four-for-one split took effect
on February 2. A full provider download returned 0% on both dates. The
reproduction establishes the failure mode. The check
also reproduced a full download with an unadjusted older prefix. It covered
every retained date and matched the incremental overlap, yet published a false
−75% return at the boundary between the two bases. Production incidence is
unmeasured.

## Read-only assessment

Use an existing consistent backup or storage snapshot of the routed equities
DuckDB. Open it with `duckdb.connect(path, read_only=True)` from an isolated
environment. The following query runs against the original observations, so it
works before and after the reconciliation migration. It reports groups of
same-session OHLC revisions with a common scale. The timestamps, preceding
published close and issuer action records help distinguish an overlap seam from
an ordinary price correction.

```sql
WITH editions AS (
    SELECT instrument_id, provider, reference, session, session_date, observed_at,
           revision_id, open, high, low, close,
           lag(open) OVER price AS old_open,
           lag(high) OVER price AS old_high,
           lag(low) OVER price AS old_low,
           lag(close) OVER price AS old_close
    FROM equity_bar_observations
    WHERE interval = '1d' AND basis = 'split_adjusted' AND origin = 'historical'
    WINDOW price AS (
        PARTITION BY instrument_id, provider, reference, session, session_date
        ORDER BY observed_at, revision_id
    )
), scaled AS (
    SELECT *, close / old_close AS scale
    FROM editions
    WHERE least(open, high, low, close, old_open, old_high, old_low, old_close) > 0
      AND old_close IS NOT NULL
), groups AS (
    SELECT instrument_id, provider, reference, session, observed_at,
           round(ln(scale) / 0.015) AS scale_band, median(scale) AS scale,
           min(session_date) AS overlap_start, max(session_date) AS overlap_end,
           count(DISTINCT session_date) AS revised_sessions
    FROM scaled
    WHERE abs(ln(scale)) >= ln(1.02)
      AND greatest(abs(open / old_open / scale - 1),
                   abs(high / old_high / scale - 1),
                   abs(low / old_low / scale - 1)) <= 0.0075
    GROUP BY ALL
    HAVING count(DISTINCT session_date) >= 3
)
SELECT g.*, prior.session_date AS predecessor, prior.close AS predecessor_close,
       seam.close AS overlap_close, seam.close / nullif(prior.close, 0) - 1 AS seam_return
FROM groups g
LEFT JOIN LATERAL (
    SELECT session_date, close FROM editions e
    WHERE (e.instrument_id, e.provider, e.reference, e.session) =
          (g.instrument_id, g.provider, g.reference, g.session)
      AND e.session_date < g.overlap_start
    ORDER BY session_date DESC, e.observed_at DESC, revision_id DESC LIMIT 1
) prior ON true
LEFT JOIN LATERAL (
    SELECT close FROM editions e
    WHERE (e.instrument_id, e.provider, e.reference, e.session) =
          (g.instrument_id, g.provider, g.reference, g.session)
      AND e.session_date = g.overlap_start
    ORDER BY e.observed_at DESC, revision_id DESC LIMIT 1
) seam ON true
ORDER BY instrument_id, provider, observed_at, overlap_start;
```

Review verified issuer records in `equity_company_actions` even when the query
has no hits. An acknowledged action or a cleared hold can still warrant review
if the history was published by the older collector.

1. For the same listing, provider, reference and session, split the retained
   date range at the verified effective trading dates. For each pre-action
   session, use its latest raw historical OHLC observed before the first
   applicable action, using the listing's local date.
2. Compare the latest published OHLC and an authorized full provider download
   with that same-session baseline across the entire affected range. Multiply
   the old-share/new-share factors of all applicable splits to get the expected
   scale for each segment. For example, a four-for-one split followed by a
   one-for-eight reverse split implies a scale of 2 before both actions and 8
   between them. The effective session itself is already on that action's
   post-split basis.
3. Flag each date whose ratios disagree with the cumulative scale using the
   collector's rounding tolerance (`SCALE_TOLERANCE` in
   `backend/markets/equities/adjustment.py`). Flag a missing pre-action
   comparison as unverified. An old-basis prefix alongside a matching recent
   overlap is evidence of partial reconciliation. Use returns across seams to
   locate candidates, then use same-session comparisons to distinguish a basis
   error from market moves.

## Targeted repair

1. After the collector change and schema migration are available on the target
   environment, take the normal storage backup. Record the affected listing ID,
   provider, reference, basis, session, coverage, seam dates and supporting evidence.
2. Run the existing equity collector for just that listing and provider.

   ```sh
   python -m backend.markets.equities.sync incremental \
       --instrument <listing-id> --provider <ibkr-or-fmp-or-yahoo> \
       --interval 1d --basis split_adjusted --refresh-adjustment-basis
   ```

   The command withholds that series and rereads its retained range, including
   the historical prefix, in existing daily request windows. It uses the same
   provider permissions and pacing as collection. The collector checks coverage
   and same-session cumulative scales across the affected archive, including
   previously acknowledged splits. Equivalent ratios on one trading date count
   once. When a systematic overlap revision triggers a hold, retries must also
   confirm that revision. Without issuer terms, the revised scale must extend
   through the older prefix. A timeout, missing comparison or conflicting
   response leaves the series held. Retry after obtaining a consistent history and the
   required comparison evidence. For an action the older collector already
   acknowledged, use the read-only assessment to verify the provider's entire
   candidate history before running the targeted repair. Original OHLCV,
   separate adjusted closes, raw payloads and issuer actions remain retained.
3. Confirm `adjustment_refreshed` in the run and that no matching row is pending
   in `equity_adjustment_refresh`. Repeat the full segment comparison on the
   published archive and check the affected chart, Cross-Asset returns,
   earnings-event windows and volatility input closes. Confirm that legitimate
   price moves remain. Keep old point-in-time return results unavailable when
   the cutoff predates the confirmed repair and only an uncertain basis is retained.

This procedure covers split-adjusted daily OHLC. Index levels, unadjusted daily
prices, separate dividend-adjusted closes and minute bars keep their provider
conventions. No production repair was run as part of this change.
