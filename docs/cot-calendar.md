# COT publication and reporting weeks

## Calendar maintained in `config/cot_calendar.json`

The [CFTC announcement](https://www.cftc.gov/PressRoom/PressReleases/9336-26)
sets the first semiweekly publication on December 16, 2026 for December 14 positions.
The [release schedule](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm)
covers futures only and futures and options combined. The previous normal Tuesday → Friday
cycle changes to Monday → Wednesday and Wednesday → Friday at 15:30 New York time.
This includes disaggregated, financial futures and CFTC-reported ICE WTI.
Bank Participation Reports have a separate calendar.

The published dates are tentative. Federal holidays can delay a release by one or two
business days. The calendar lists December 23 and 30 with no intervening release.
We therefore treat December 21 as the sole scheduled observation of Christmas week.
This is inferred. Check for December 23 positions before relying on that weekly final.
Retain any unexpected report and review the exception table before rebuilding.
The January 4, June 21, November 15 and 29 and December 27, 2027 releases move
the usual Friday publication to Monday. Reconcile the table with new notices and
extend it before 2028. The CFTC lists no December 31, 2027 release. Friday
December 31 is the [observed federal New Year's Day holiday](https://www.opm.gov/policy-data-oversight/pay-leave/federal-holidays/).
The first poll for the December 29 positions rolls to Monday January 3 under the
existing holiday convention. Confirm the observation and release dates when the
CFTC publishes its 2028 schedule. Later regular dates are projections.

[ICE Futures Europe](https://www.ice.com/publicdocs/futures/CoT_Notes.pdf)
normally reports Tuesday holdings Friday at 18:30 London time. [Circular 26/200](https://www.ice.com/publicdocs/circulars/26200.pdf)
moves December 22 and 29 positions to December 28 and January 4 at noon GMT for
Exchange and Financial COT. MiFID dates differ. Check new ICE circulars separately.
Both clocks use local daylight saving rules. Earlier estimated dates remain estimates,
including legacy holiday and shutdown conventions.

## Identity, analytics and availability

* Keep the existing source, report family, contract and observation date key. Each
  position date survives annual file refreshes. Corrected values have the same key.
  Raw snapshots and catalog editions retain evidence. No schema migration is required.
* The previous three-day estimate, Friday-only scheduling and age threshold could
  accept an earlier report as current. A successful fetch now has to reach the due
  position in the new regime. Check interior gaps separately from trailing lateness.
* GET `/api/cot/wti?resolution=native` returns actual rows. Use `resolution=weekly`
  for scheduled finals by Monday–Sunday observation week. The metadata frequency
  remains weekly for existing clients. Report changes use the previous actual row.
  Weekly changes require adjacent finals. A missing Wednesday normally leaves a hole,
  even if Monday was published. A missing Monday does not suppress Wednesday.
  Holiday releases keep their observation week. Cross-market studies match weeks
  and wait for both legs. Display the actual dates separately.
* Counting consecutive rows as weeks doubled the weight of semiweekly data. Use
  calendar slots for weekly spans, lags and seasonality. For live level scores the
  newest report can occupy the current slot once. The normalized sample z-score
  includes that slot and 155 prior slots with at least 52 finite observations.
  No interpolation. Gaps can change legacy results where old windows reached too
  far back or first differences crossed missing weeks.
* `scheduledReleaseAt` is a projection. Preserve any known `release_date`,
  first collection `downloaded_at` and current edition `revision_first_seen_at`.
  Archive ZIPs do not establish actual intraday publication. Never assign the
  scheduled time to a missing receipt. Retries keep unchanged timestamps.
* Strict Signal Research replays the eligible WTI catalog editions before selecting
  weekly history and the latest observation. A subsequent correction cannot enter
  an earlier cutoff. Lack of verified coverage is an exclusion. Backfill cannot
  prove earlier availability. See [historical research](historical-research.md)
  for reconstructed-only studies and QuantLab restrictions. Reconstructed analyses
  still use a current edition and cannot reproduce an unknown historical edition.
* Invalidate prior formats through Positioning Research and Inventory Hedger v6,
  Momentum v5, Signal Research v10 and Market Signals 2026-12-20.1. Refresh
  oil and gas assessment publications and the energy catalog. Retain prior runs.

## Positioning percentiles

Single-market COT charts and Risk Intelligence rank the current value in a trailing
sample that includes the current report. The percentile is
`100 × (number below + 0.5 × number tied) / sample size`. COT charts use calendar-year
windows and can rank partial histories. Risk Intelligence uses day-count windows
and requires 52 valid observations per metric. Aggregate positioning, trader
categories and positioning flows align report weeks and use the share strictly
below the current observation.

## Repairing archive coverage

Use [focused collection](collectors.md) to refresh an affected COT source. The
annual refresh recovers current files. For an older gap, use `--full` on the
affected fetch module and rerun its downstream extraction. Resolve coverage
rejections against the original archive before publishing. See [COT archive
corrections and withdrawals](data-sources.md#cot-archive-corrections-and-withdrawals)
for receipt retention and [data recovery](data-recovery.md) for missing inputs.
