# Historical research and integrity

A report period describes when the observation was measured. An edition date describes when the publisher released that copy. The retrieval timestamp describes when this installation obtained the bytes. A schedule or an earliest local capture cannot establish the date of the original publication. An earlier local capture may establish that a specific value was known by a later research cutoff.

| Research surface | Historical selection |
| --- | --- |
| QuantLab strategies | Strict by default. Uses listed futures for execution and excludes publication-dependent inputs without cutoff evidence. Uses the settlement available by each simulated session end. Reconstructed COT values and estimated dates are available for descriptive conditional studies. Coverage travels with the JSON result. |
| Inventory Intelligence | The date picker defaults to strict. Reconstructed mode can fill a released period from its earliest stored later vintage. Seasonal charts and API results show exclusions and later-vintage coverage. Event surprises screen captured actuals and consensus by the cutoff. |
| Signal Research and historical signal evaluation | Strict is the default for new builds and historical evaluation requests. The build replays EIA inventory editions and archived STEO balances. Positioning, market structure and volatility inputs without verified cutoff evidence are excluded in strict builds. Reconstructed builds keep their source limitations in the run and report. Older runs without a provenance field are reconstructed. |
| COT positioning predictability and Inventory Hedger | Reconstructed walk-forward studies require explicit selection. Strict requests return an availability error until the study's input coverage is verified. Reports and curve responses carry the reconstructed basis. |
| Managed Money Momentum | Reconstructed walk-forward estimates use the current stored COT vintage and estimated release dates. Rolling ridge is the fixed primary for predictions, bands and skill. Boosted stumps are an exploratory comparison. |
| Event catalysts | Descriptive splits use stored weekly history. Event-specific first releases and revisions remain separate. |
| Supply & Demand, global stocks, JODI baskets and macro revisions | Supply & Demand and global stocks use STEO and OPEC editions available at the cutoff. The catalog can supply revisions recorded by the cutoff. JODI exposes the checksum-backed basket vintage history separately from its current values. Macro research uses [publisher vintages](publisher-vintages.md) with conservative bounds for date-only and periodic editions. |
| China crude balance | As-of filters the stored vintage using a mix of posted and estimated dates. Historical results are labelled reconstructed. Strict requests require matching original GACC, NBS and JODI releases. |
| Other historical displays and saved assessments | Live curve captures are distinguished from reconstructed listed bars. EIA rank histories and spot cracks have limited settlement identity or publication evidence. Regional charts built from latest-only files are descriptive. Saved assessment ledgers distinguish preserved inputs from retrospective reconstruction. |

## COT observation timestamps

Normalized CFTC and ICE COT rows retain `downloaded_at` and its UTC date
`available_date` as first-collection provenance for the report period. The COT
chart uses `reportFirstSeenDate` for collection lag. `revision_first_seen_at`
(`revisionFirstSeenAt` in the chart API) identifies when normalization first
stored the current row, including changes to weekly differences or rolling
statistics caused by earlier reports. Identical retries keep that timestamp.
The chart API and current trading snapshot use the revision's UTC date as
the current values' local availability date.

Signal captures keep the reported publication day (`release_date`, stored as
`vintage.release`) and `estimated_release_date` separate from those receipts.
The normalized rows provide date-level publication evidence at most, so
positioning metrics leave the publisher's `available_at` timestamp empty.
Reconstructed Signal Research can schedule current-vintage reports using
estimated dates and shutdown catch-up bounds. Its provider vintage labels
that schedule as `reconstructed_available_at`. Strict Signal Research
replays WTI managed-money long and short from the verified energy catalog by
the decision instant. Both legs must exist and be eligible. Withdrawals remove
the affected leg until reinstated. Incomplete evidence leaves positioning
unavailable. See [COT calendars and replay](cot-calendar.md).

Historical research uses the exact evidence captured by its own cutoff.
The energy catalog's explicit first-seen lookup uses the edition's
`recorded_at` as `available_at`. Strict QuantLab inputs retain their existing
capture requirements. Neither the report's first-collection timestamp nor
the normalizer's revision timestamp establishes a publisher release time
or makes an edition eligible for strict research.

The next normal COT extraction adds the new field. Unchanged legacy rows keep
it empty because their current revision's first observation is unknown.

## EIA observation timestamps

Clean EIA series follow the same rule. `first_seen_at` is the first collection of the period and never
changes. `revision_first_seen_at` is the first collection of the current value, unit or withdrawal.
Series pages and the current trading snapshot date a value from its revision, and a report event does not
call a value revised after its first collection a first release. Legacy rows with unknown revision
availability retain their values for latest-vintage use and keep the availability date blank. The period's
first collection cannot establish when a later value was available. Strict replay requires independently
verified evidence at its cutoff.
Refresh the current trading snapshot after extraction to reflect the corrected
metadata. No schema migration, archival rewrite or historical regeneration is
required.

## STEO publication evidence

The edition month comes from the archive's issue label and is checked against the workbook where its format supports that check. The STEO index and API preserve EIA's archive-listed date, any captured scheduled date, the supported publication date, and the local retrieval timestamp of the workbook. Excel creation and modification metadata can flag a discrepancy for review. December 2026's workbook template was created in 2006, its saved modification date was December 3, 2026, and the local download completed December 8 at 22:01 UTC. EIA's issue and December 8 press release establish its publication day. [EIA press release](https://www.eia.gov/pressroom/releases/press595.php), [release schedule](https://www.eia.gov/outlooks/steo/release_schedule.php), [archive index](https://www.eia.gov/outlooks/steo/outlook.php)

The December 13, 2026 audit matched 269 retained editions from August 2004 through December 2026 to EIA's workbook links. It compared archive dates with report covers and forecast comparisons, publisher notices, available schedules and the metadata of 162 XLSX workbooks. The reviewed dates are recorded with their evidence in `backend/collectors/steo/publication_dates.json`. EIA's archive is the date-level record where issue-specific confirmation is unavailable, unless a conflicting or amended archive date requires additional evidence.

| Edition | Archive lists | Published |
| --- | --- | --- |
| November 2008 | November 15 | November 12. [EIA issue](https://www.eia.gov/outlooks/steo/archives/nov08.pdf) |
| January 2012 | January 11 | January 10. [EIA issue](https://www.eia.gov/outlooks/steo/archives/jan12.pdf) |
| October 2016 | October 12 | October 13. [EIA publication changes](https://www.eia.gov/outlooks/steo/steo_changes.php) |
| May 2020 | May 11 | May 12. The retained Excel edition also carries the later archive correction cutoff. [EIA release history](https://www.eia.gov/about/new/?r=2400), [correction notice](https://www.eia.gov/outlooks/steo/archives/notice_data_12_08_2020.php) |
| December 2026 | December 7 | December 8. [EIA press release](https://www.eia.gov/pressroom/releases/press595.php) |

Examples of verified dates outside the current normal pattern include December 6, 2004 on a Monday, the January 15, 2019 edition, April 10, 2025 on a Thursday, and Wednesday releases on November 12, 2025 and September 9, 2026. A calendar rule supplies no historical publication evidence. The September 2016 workbook has a later modification date and no corroborated workbook posting date, so the exact file uses its logged retrieval as the availability bound. EIA's November 2021 notice also distinguishes the report from the later data browser and API update. [EIA archive](https://www.eia.gov/outlooks/steo/outlook.php), [April 2025 press release](https://www.eia.gov/pressroom/releases/press567.php), [November 2021 update](https://www.eia.gov/outlooks/steo/archives/notice_data_11_09_2021.php)

A workbook with date-level publication evidence becomes eligible at the start of the following New York day. When EIA documents a later workbook correction, that day governs the retained copy. A changed workbook hash or an edition without adequate publication evidence requires a timestamped receipt for the exact bytes. An edition with no supported availability is ineligible. These bounds are carried as `available_at`. Historical publisher timestamps remain null. An unresolved edition conflict makes the active workbook unavailable from its recorded conflict time up to, but excluding, its verified resolution. Historical queries still honor that interval after resolution. The STEO API accepts an optional `as_of` ISO date (end of day UTC) or timestamp with an offset. Forecast errors are visible once their reported observations are available.

OPEC MOMR historical readers select a retained PDF hash per issue month before calculating any forecasts or revisions. The current report and its consecutive-month comparison each need evidence by the same cutoff. A verified publisher timestamp applies to its exact PDF hash. A verified publisher date becomes eligible at the following New York midnight. The immutable archive's retrieval timestamp can establish availability for the retained hash when publisher evidence is absent. The retired downloader recorded its batch start in the retrieval field, so those copies require separate publication evidence. A cover date identifies the issue month. Missing timing evidence and tied editions leave explicit exclusions.

Oil Market assessments prepared before `oil-evidence-v5` that contain OPEC forecast analysis or STEO/OPEC forecast disagreements are marked unverified by the historical assessment ledger. Saved snapshots and frozen inputs remain available. On an existing installation, rebuild the OPEC prepared index with `python -m backend.collectors.opec.sync --rebuild` to expose editions already retained in the local archive. Until the rebuild, historical readers exclude reports from a latest-only index.

## QuantLab study validation

In **Conditional returns** and **Strategy test**, percentile mode ranks each signal against observations from 1 to 1,095 days before its signal date, inclusive. The window is a fixed count of days, including leap days. At least 26 distinct prior signal dates must fall within the window. When multiple values share a signal date, the last supplied value represents that date.

**Event Studies and Cross-market** default to strict point-in-time pricing. For each listed futures leg, the study uses the latest eligible edition of each required mark through the selected end date in New York. Missing editions leave gaps in event horizons and paired intervals. Contract discovery, qualification, and the holding schedule use the metadata witnessed by the same cutoff. Rolling correlations select metadata and price editions at each window end. Full-period and lead–lag correlations use the study end. The Event Studies calendar column identifies the evidence for each release date, including regular-week schedule estimates. Select **Retrospective** to use the latest stored history, which may contain later revisions. Equity, Bitcoin, real yield and dollar series require retrospective pricing in Cross-market because their QuantLab adapters lack verified historical editions.

Use **Development and validation** to set the first validation date. Choose the rule and any comparison horizons using the development period. Development entries and outcomes end before the validation date. Conditional validation compares the declared rule on the later period. Its optional walk-forward forecast refits matched and unmatched mean returns on an expanding history, alongside an unconditional mean forecast on the same decisions. A training outcome enters when all its price marks are verified by the end of the New York day before the next signal. Each fit selects the editions available at its own cutoff. A validation strategy starts flat and closes at the planned end settlement when it is available. The passive long comparison uses the same dates, futures roll rule and costs.

Conditional results show all eligible dates and the mutually exclusive non-matched dates. The mean-return difference is in percentage points. The Newey–West 95% interval uses a calendar of trading sessions and is shown when each group has at least ten non-overlapping outcomes and the estimated standard error is positive. Declare a family of horizons to get Holm-adjusted p-values. With a validation date, the family is evaluated on the validation period. Otherwise it is exploratory.

**EIA analogs** rank prior releases by how close their commercial crude seasonal deviation or signed working gas storage change was to the selected release. Both single- and multi-feature outcomes require a complete price path verified before the selected release day. A WNGSR seasonal observation is eligible only when its own dated evidence is available by the anchor release. The table shows each return and the summary weights overlapping episodes equally. The price coverage and release basis appear alongside the results. For multi-feature market analogs, each percentile requires at least eight distinct earlier feature periods. A period is eligible from 1,095 days before the release date (inclusive) up to the current feature period (exclusive).

**Run and save** captures the study inputs and result together in the private `reports/quantlab/` directory. Saved artifacts record the resolved parameters, release and price evidence, QuantLab methodology version, code revision, and input and result checksums. Replay uses the captured inputs and compares the output with the saved checksum for supported methodologies. Methodology 3 applies dated price editions to Event Studies and Cross-market. Event Studies and Cross-market results from methodologies 1 and 2 are flagged as obsolete in the saved list and when opened. Methodology 4 evaluates each rolling correlation at its own cutoff, freezes simulated strategy settlements by session, and limits CL options forecasts to inputs available at capture. Earlier affected Cross-market, strategy and CL options results are flagged as obsolete. Methodology 5 makes analog curve features depend on dated editions and ranked contract identities. Earlier curve-based analog results are flagged. Methodology 6 requires verified inputs for strategies and walk-forward studies, reports missing entry settlements from the first simulated trade, retains independently verified earlier EIA captures, and limits CL options capture coverage to completed runs at the study cutoff. Earlier results affected by these rules are flagged. Methodology 7 captures dated futures contract metadata and recalculates selection and rolls at each workflow’s cutoff. Retained legacy metadata is eligible from its last recorded sighting because that is the evidence for the retained details. Older affected studies are flagged. Rerunning creates a new artifact.

The other QuantLab workflows use editions at their relevant cutoffs. Strict conditional outcomes use the evaluation period end. Strategies freeze each settlement at the end of its New York session. A settlement that first becomes verifiable later leaves a gap in the simulation. Walk-forward fits select training returns as of each decision cutoff. Momentum and the gold/silver ratio use editions available at each signal date. Historical analog outcome windows use the day before the target, and CL options uses captured implied volatility, realized momentum and realized variance as forecast controls. It selects training labels at each decision cutoff and scores holdout outcomes at the evaluation cutoff. Descriptive conditional studies can use reconstructed history as indicated by their pricing provenance. Affected methodology 1 results remain flagged. An identical IBKR refetch updates collection freshness and preserves the edition's original evidence time. For legacy bars, a completed request run bounds availability of retained values. A bar without that evidence becomes eligible from migration time.

Signal Research v4 replays STEO by edition and verified availability. It retains the strict WPSR rule introduced
in v3, starting with the latest archived edition eligible at the first evaluation instant and adding later releases
by availability. Affected older runs carry an obsolete methodology notice. Rebuild the original date range
and provenance mode to regenerate their daily states.

Signal Research v8 reevaluates OECD inventory at the start and resolution of recorded STEO conflicts, including between
weekly inventory releases. Review saved Signal Research runs whose evaluation cutoffs overlap those intervals and whose
rules or composites use OECD inventory. Rebuild affected runs with their original date range and provenance mode.
Review saved Oil Market Assessments with a New York day cutoff in a conflict interval if they used the affected issue
for STEO forecast context or comparisons. Retain the original evidence and treat the affected forecast section as
unavailable at that cutoff.

The WPSR archive importer uses manually downloaded edition files and the current-week stock cells in each Table 1 file for commercial, strategic and total crude, gasoline, distillate, jet fuel and total petroleum. It archives the source bytes and receipts and inserts append-only records into the energy catalog's existing vintage table. The stored numeric values are thousand barrels. Original strings use the units of the cited evidence: legacy Table 1 uses million barrels and the newer balance sheet CSV uses thousand barrels. If a table is more than seven days after its reference week, the issue page must be imported too and corroborate both dates. A verified PDF edition can retain its original rounded precision when the CSV is inconsistent. The archive confirms a publication **day**. An intraday cutoff can use an edition only after that day ends in New York. QuantLab enters on a later settlement. Other WPSR series and later editions of an older period require separate evidence.

```sh
python -m backend.analytics.asof.wpsr_archive --import-edition YYYY-MM-DD psw02.2.csv
python -m backend.analytics.asof.wpsr_archive --start 2012-01-01 --end YYYY-MM-DD
python -m backend.analytics.asof.wpsr_archive --start 2012-01-01 --end YYYY-MM-DD --apply
python -m backend.storage integrity
python -m backend.storage integrity --publish
```

The first archive command imports one downloaded edition. The second checks the retained editions without saving anything, and the third publishes those that are missing. None of them contacts EIA, whose robots.txt disallows automated access to the archive. A receipt can survive a failed database transaction and is checksum-verified on retry. Import recovery is independent of collection schedules.

The storage audit inventories all configured databases. It checks dataset registry references, selected source and application invariants, a bounded catalog revision sample and SQLite structural consistency. Sparse option and order-book fields are profiled separately. Audit counts are candidates for review against the relevant provider and backups. Nightly maintenance publishes the report under `state/data_integrity.json`, with age and flagged counts available through application health. Empty databases, denied providers and coverage gaps require source-specific interpretation.

- [EIA WPSR archived editions](https://www.eia.gov/petroleum/supply/weekly/archive/)

### Weekly Natural Gas Storage Report

`backend.analytics.asof.wngsr_archive` retains EIA's dated Natural Gas Weekly Update and WNGSR Supplement evidence, and captures the rolling WNGSR table for future research. Run `.venv/bin/python -m backend.analytics.asof.wngsr_archive --start 2002-05-01 --apply` to backfill or use `--current --apply` to retain the rolling report. The importer validates publication and storage dates, uses explicit Bcf figures, and keeps the pre-2015 three-region geography distinct. Each vintage carries its first local retrieval time and content-addressed raw receipt. Supplement publication dates have their own receipts. The originals support daily research from the following New York day. They do not establish an intraday reaction timestamp.

Regional changes come from dated storage tables. Lower 48 prose contributes explicit same-week values and published departures from the five-year average. Published net change and implied flow are separate. A later edition's previous-week column retains the value disclosed by that edition, with its own publication date. The EIA revision workbook is retained as raw evidence, including revision and reclassification notes. Workbook estimates and current historical downloads cannot fill a strict original-release gap. Missing or conflicting values remain visible in coverage diagnostics.

QuantLab uses these editions for gas release dates and strict signals, and draws on published storage comparisons for gas market analogs when available. The Gas Fundamentals dashboard includes the dated Lower 48 comparison as a research reading alongside the latest-vintage score. Contract history and verified outcome availability independently limit usable study windows.

- [EIA Natural Gas Weekly Update archive](https://www.eia.gov/naturalgas/weekly/includes/archive.php)
- [EIA WNGSR Supplement](https://www.eia.gov/naturalgas/weekly/supplement/)
- [EIA WNGSR revision policy](https://ir.eia.gov/ngs/revisions.html)

- [EIA Petroleum Supply Monthly editions](https://www.eia.gov/petroleum/supply/monthly/)
- [CFTC historical reports](https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalViewable/index.htm)
- [CFTC publication schedule and historical release date limitations](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
- [Provider access and reuse terms](data-sources.md)

## Zero and negative commodity futures prices

Use the original signed prices for price levels, spreads and same-contract dollar P&L. Additive continuous contracts use the outgoing contract’s change through the roll close, including moves across zero. A front-rank observation can differ from the held contract after a roll. The May 2020 WTI contract settled at −$37.63 on April 20, 2020. [CFTC staff report summary](https://www.cftc.gov/PressRoom/PressReleases/8315-20)

Percentage futures holding returns and log-return volatility require strictly positive prices on the relevant observations. A signed settlement makes the affected return or volatility window unavailable. A percentage-rebalanced simulation stops if an open position or attempted entry reaches an unsupported price. Historical studies still require observation and contract-identity evidence available at their stated cutoff.

Pre-expiry Black–76 requires strictly positive futures prices and strikes. The stress pricer can extend a valid positive baseline through zero using discounted intrinsic value on the negative side. Expiry payoff uses the signed futures price and strike directly. Futures variation margin remains quantity × contract multiplier × price change.
