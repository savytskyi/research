# Equity market data

Equities searches the US stock, ETF and index catalog by symbol, name, venue or provider identifier. Catalog search is independent of collection. Each chart uses one provider, interval, price basis and session convention. The default chooses the freshest session within the default price basis, then uses IBKR, FMP and Yahoo priority when dates tie. Unadjusted bars require explicit selection. The chart labels historical latency as unverified and identifies provisional streamed bars when present.

## Instruments and providers

The benchmark catalog uses verified IBKR contract identities, including the S&P 500, Nasdaq-100, Dow Jones Industrial Average, Russell 2000 and Cboe VIX. Existing listing IDs are retained. New broker-backed IDs use the stable IBKR contract ID. Indices use `IND` contracts and index points. Publisher-reported index volume stays in the raw observation and is excluded from OHLCV charts.

For bulk expansion, prepare a reviewed CSV with `symbol,primary_exchange` columns, using IBKR exchange names such as `NASDAQ`, `NYSE` and `ARCA`. Submit manageable batches through the read-only discovery tool. It resolves exact primary listings against IBKR and emits a proposed catalog to stdout. Review new names, venues, asset types and provider bindings before updating [config/equities.json](../../../config/equities.json). Keep existing IDs and apply ticker validity floors when binding ticker-based feeds.

```sh
.venv/bin/python -m backend.markets.equities.discover reviewed-listings.csv > proposed-equities.json
```

| Provider | Daily | One minute | Adjustment and session |
| --- | --- | --- | --- |
| IBKR Historical | Stocks, ETFs, mapped indices | Stocks, ETFs, mapped indices | `TRADES` and the broker's regular session. Equity prices reflect splits. Stock and ETF volume uses broker units. |
| FMP Historical | Stocks, ETFs and mapped indices | Stocks, ETFs and mapped indices | The default equity series is split-adjusted. An explicit unadjusted daily request uses the non-split-adjusted endpoint. Sessions follow the publisher. |
| Yahoo chart | Mapped stocks, ETFs and indices | Unimplemented | Split-adjusted equity OHLC and a separate split- and dividend-adjusted close when delivered. |

IBKR uses the dashboard's read-only TWS settings and a unique positive `EQUITIES_IBKR_CLIENT_ID`. FMP uses `FMP_API_KEY` and requires endpoint access. Yahoo requires express publisher permission for automated access. Use `EQUITIES_YAHOO_PERMISSION_REF` once permission is in place. Actual availability depends on the listing, subscription and response. An unavailable or empty request falls through the enabled providers for the requested interval and basis. Partial coverage is surfaced as gaps where a calendar is available. [IBKR historical bars](https://www.interactivebrokers.com/docs/tws-api/doc/md/historical-bars) · [FMP developer reference](https://site.financialmodelingprep.com/developer/docs) · [Yahoo terms](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html)

## Operations

Open **Administration → Equity Collection** for active instruments, queue status, provider diagnostics and the scheduler's next attempt. The **Data Explorer → Equities** link opens the listing catalog. Each instrument page shows available series, stored bar counts, the last successful historical request, recent missing sessions and the quote feed. Collection settings persist separately from catalog metadata. The default scheduled targets are the daily cross-market benchmarks in `config/equities.json`. XOP reuses the existing oil comparison’s distribution-adjusted close dataset. Stocks, minute bars and streaming require an explicit enable. Saving a disabled policy pauses scheduled work for that listing, preserving its archive and queued cursor.

For a managed backfill, enable the desired interval on the instrument page and queue a date range. Leaving the dates blank asks IBKR for its regular-session `TRADES` head timestamp and scans backward from the last closed exchange date. The head timestamp applies to `TRADES` and does not specify bar size. It bounds the scan and does not establish one-minute availability. Daily chunks span up to 365 calendar days. Minute requests cover one exchange date. The queue advances only after an answered request and storage of its result. A repeated range submission keeps the cursor. A new range replaces the queue entry for that instrument, provider and interval. A scan can finish with missing bars. Empty responses and partial coverage remain visible as gaps where the calendar is known. A broker error pauses that cursor for the next run.

US stock and ETF gap checks use the regular-session calendar, including holidays and early closes, and wait 30 minutes after the close. Repair selects individual missing session dates and compares the union of archived historical bars. Unresolved gaps are retried on a backoff of up to 32 days. A halt or an interval with zero reported trades can appear as missing. Index completeness is unverified because their sessions differ from the stock calendar. Old minute depth may take substantial time to establish. At four requests an hour, a year with 252 eligible sessions takes at least 63 hourly runs per instrument even before pauses and repairs.

Run the catalog command below once in the intended checkout to initialize or migrate the Equities database before opening the administration page. The Equity stage is off by default. To opt in, set `EQUITIES_SCHEDULE_ENABLED=1` and configure a unique positive `EQUITIES_IBKR_CLIENT_ID`. Each hourly run reserves up to six request windows for incremental refresh, one for targeted repair and four for managed backfills. Incremental refresh rotates between active series. Higher-priority backfills receive capacity first. Reconciliation overlaps the last historical observations. The standard same-checkout collection lock serializes historical runs. The shared Equities request budget allows at most 12 broker historical requests in 10 minutes across restarts, with a 15-second holdoff on identical requests and local spacing inside each worker. The stage goes after the existing fast-tier stages and defers while the options lane or shared market-data lines are busy. It does not impose a new limit on other collectors. Cross-checkout and externally hosted IBKR clients have their own activity and account-wide usage must be measured before rollout.

```sh
.venv/bin/python -m scripts.sync_fast --stage=backend/markets/equities/scheduled.py
.venv/bin/python -m backend.markets.equities.sync catalog
.venv/bin/python -m backend.markets.equities.sync backfill --instrument 301 --from 2026-11-20 --through 2026-12-04 --provider ibkr --max-windows 2 --resume
.venv/bin/python -m backend.markets.equities.sync incremental --instrument 301 --interval 1m --provider ibkr --max-windows 1
.venv/bin/python -m backend.markets.equities.sync probe-fmp
```

The explicit FMP probe checks the implemented endpoints with one instrument and one session. It stops on HTTP 429 or 401 and uses the persistent provider cooldown. Scheduled refresh prefers IBKR on broker-mapped listings. Explicit historical requests still support same-basis fallback. Yahoo remains gated by publisher permission. [IBKR historical request and pacing limits](https://interactivebrokers.github.io/tws-api/historical_limitations.html)

### Streaming

Set `EQUITIES_STREAM_ENABLED=1` and a separate, unique positive `EQUITIES_STREAM_IBKR_CLIENT_ID`, and opt in to quotes or minutes on each instrument. Run `.venv/bin/python -m backend.markets.equities.stream` in an authorized environment. The service uses the two highest-priority enabled streaming targets and requires at least two reserved lines in the options broker configuration. It checks the options lane and market-data line coordinator before admission and throughout the session. A short verification run can use `--once 90 --instrument 301`. An interrupted stream closes its session and reconnects with backoff.

Quotes are sampled from ticker updates at most once per second per listing. The dashboard identifies the feed using the broker's market-data-type callback and separately reports receipt time and trade time when delivered. A quote can have a recent receipt timestamp and a delayed trade timestamp. The instrument page refreshes its quote and connection status every five seconds when streaming is selected. Stock and ETF quotes can run in extended hours. Their minute subscriptions use the regular session. Index sessions follow the provider. A quote entitlement does not establish a minute entitlement. [IBKR market-data types](https://interactivebrokers.github.io/tws-api/market_data_type.html) · [IBKR live-updating historical bars](https://ibkrcampus.com/campus/trading-lessons/requesting-market-data/)

Minute streaming uses IBKR's live-updating historical bar request. Its initial window restores recent completed bars on reconnect. Subsequent historical refresh reconciles that window and any longer outage from the last historical observation. Stream-origin rows are provisional and share the canonical IBKR series key with history. Historical observations take precedence, and unchanged replays are skipped. The archive retains provider observations and revisions without age-based deletion. Charts show the most recent 2,000 daily or 3,000 minute bars. The coverage panel counts the full archive.

## Company research

Open **Equities → Companies** or **Data Explorer → Equity company research**. The EDGAR collector covers the configured S&P 500 research universe as filings become available. Each company links to its market-price instrument page, SEC filings and investor relations. The daily `equity_company_research` scheduler source is independent of historical or streaming price collection.

- **SEC:** Company Facts supplies consolidated US GAAP data and Submissions supplies fiscal period ends, filing dates, SEC industry and exchange. Fiscal quarters use the issuer’s reporting calendar. Standalone cash flows use year-to-date differences where needed. When quarterly diluted EPS is absent and reported share counts support a derivation, the table marks it as derived. A unique Item 2.02 8-K can supply an event date for a nearby 10-Q or 10-K. The 8-K filing date is stored separately. The company description, sector and country are reviewed catalog metadata.
- **Investor relations:** Apple publishes a dividend and split table. Microsoft publishes a dividend workbook and split history. The data retains original per-share amounts and any dates the issuer supplies. The calendar displays a projected window based on prior results when no confirmed date is configured. A verified date can be entered in `config/equity_research.json` as `next_earnings` with `date` (ISO) and `source` (issuer URL).
- **Valuation:** Current valuation uses a recent trade quote or an eligible archived daily close, fiscal-period shares and trailing results. P/E uses market cap and GAAP net income. EV/EBITDA uses operating income plus reported depreciation and amortization, financial debt and cash plus short-term investments. Separately reported finance leases are displayed on the balance sheet. IBKR's legacy fundamentals request is deprecated and its Wall Street Horizon calendar requires separate access.
- **FMP:** The existing integration is for market history. The observed HTTP 429 and unverified entitlement to the calendar and estimates endpoints leave FMP enrichment disabled. EDGAR and issuer histories do not provide analyst consensus, so analyst estimates and surprises have no values in this pilot.

Migrate the Equities database before the first production collection. To seed or refresh manually from the correct checkout:

```sh
.venv/bin/python -m backend.markets.equities.research_sync
```

The SEC requests use a sequential fair-access client. Set `EQUITIES_SEC_USER_AGENT` in your environment or `.env` to an organization name and their contact address. The collector stores each successful dataset in DuckDB and preserves stored rows during upstream failures. Data Sources reports the last check and latest fiscal period.

### SEC statements as of a historical date

`GET /api/equities/research?id=301&asOf=2025-02-14` returns the annual and quarterly statements recoverable by the end of that SEC filing date. Each row keeps the original periodic filing date and accession in `filed` and `accession`. The `available_on` date identifies when the returned set of values became available. A later amendment or comparative filing enters on its own date. Derived values use only inputs available by the requested date. For a trading decision during a session, use a cutoff before that session's date.

The normal SEC rotation refreshes issuers collected under the old format even if the latest filing accession is unchanged. This rebuilds dated vintages from the SEC observations that still exist and stores them inside the existing period records. The latest values remain available to company, screener and peer views while this runs. Rows with legacy values alone, missing dated facts, or an unavailable fiscal calendar may have gaps in historical coverage. Recovering a missing vintage requires dated underlying filing evidence. Company Facts can omit observations and reflects SEC corrections and removals.

The fiscal calendar comes from annual revenue, or from annual profit when the filer's revenue tag is not in the reviewed list. Such a statement keeps its profit, cash flow and balance sheet, and revenue stays empty. `RevenueFromContractWithCustomerIncludingAssessedTax` can cover a small part of revenue, so it counts only for issuers reviewed in `TAX_INCLUSIVE_REVENUE_CIKS`.

Historical statement queries return SEC statements and period metadata. An earnings calendar date range filters release events. Any market cap shown alongside those events is dated to the current quote. QuantLab, signals and existing backtests do not consume these SEC statement rows.

### Historical valuation ratios

Both views value a regular close with the statements that were public before it. Nothing is stored. The ratios are calculated on read in `valuation_history.py`.

- **Daily historical ratio:** `GET /api/equities/valuation-history?id=301` returns every archived daily close with its price, market cap and multiples, the `period_end` used and its `statement_available_on` filing date.
- **Filing valuation:** `filing_valuation` on each annual and quarterly row of the research response is the daily ratio at the first close after the original filing. It keeps the originally filed figures when a period is amended later.

A filing with a stored SEC acceptance time (`accepted_at`) counts from the first regular close after that time. With a date alone it counts from the next session. Statements refreshed since this field was added carry the time. Amendments and restated comparatives apply from their own filing. Trailing figures need the annual report or four consecutive public quarters. A statement more than 200 days past its period end is treated as outdated, because a later report is then missing from Company Facts.

Split-adjusted closes are converted back to the units that traded that day before they meet the share count. A missing value carries a code in `reasons`, or in `reason` when the whole company or period is affected. Typical causes are an unverified split history, several listed securities, no usable share count, a loss, or missing prices. Statements are read only in the listing currency, so amounts are never converted or mixed. Issuers that report under IFRS or on Form 20-F have no statements here.

### Split basis and valuation cache recovery

Company Research, the market overview, screens and watchlists, peer comparisons and the earnings calendar use the same split-basis rules. Forward and reverse split ratios apply from the first split-basis trading session, including that session. An announcement, record date or distribution date alone does not establish that session. Apple labels the effective trading date in its dividend table. Microsoft gives it in the post-split closing-price column. [Apple dividend history](https://investor.apple.com/dividend-history/default.aspx), [Microsoft split history](https://www.microsoft.com/en-us/investor/faq).

The calculation scales outstanding shares into the quote's session units and scales per-share cash distributions inversely, leaving stored amounts and statement cash flows intact. Yield includes payments made in the trailing 365 days. The ex-dividend date determines the units of an original payment. For Apple, the record date is usable when the declared-to-record interval has no split. Adjusted amounts require a verified basis date. For shares, successive SEC vintages can establish a restatement when the changed count exactly matches the verified cumulative split ratio applied to the same period's pre-split observation. An issuer can also provide an explicit basis date. A split-adjusted archive revised after the price date is eligible only when its basis is unchanged across that interval.

Metrics are withheld independently when their input basis is unknown. A missing issuer action history does not establish a no-split interval, and matching price records do (see below). Split distributions with an unknown effective session, conflicting ratios, unverified restatements, dividend-adjusted total-return prices, multi-class issuer valuation, spin-offs and other corporate actions are outside the supported valuation basis. The collector supplies issuer action histories for Apple and Microsoft. Other listings rely on the price evidence, and valuation fields remain empty where it is missing. Existing Microsoft records with distribution dates gain effective dates on the next successful issuer action refresh.

**Price evidence for splits.** Form 13F values divided by share counts give the price that traded at a quarter end. The IBKR archive restates the same close for later splits. If the two agree to the cent, no net split took effect between that quarter end and the archive's last observation, and an exact ratio such as 10:1 proves a split of that size. `split_evidence.py` applies this per quarter. It needs at least three agreeing reports that form a majority. Values stay empty while a date falls inside a quarter that contains a split, before the first proven quarter end, before a ratio that no split explains (a spin-off adjustment, for example) and across an overnight gap of more than 30%. The evidence covers listings with a CUSIP in `config/equity_ownership.json` and archived IBKR bars. A CUSIP is added only when an SEC Schedule 13D/G names it for the issuer's CIK, the latest SPY N-PORT holds it as common equity, and it is the issuer's most widely reported share class in Form 13F. Listings that fail one of these checks stay unmapped.

**Share counts.** The balance-sheet count comes first. If the statement tags none, the cover-page count of the original filing is used on its own date, provided it lies within 0.8 to 1.25 times the diluted average for the period. That check rejects misstated scales and covers that list one share class.

**Net income** is the part that belongs to the parent's shareholders. Some filings tag only `ProfitLoss`, which includes minority interests. The collector then subtracts a minority amount tagged for the same period, or accepts the total if the same filing shows there are no minority owners (its balance sheet, or common earnings that agree within rounding). Otherwise `net_income`, P/E and the other ratios built on it stay empty, and the total is kept as `profit_including_minorities`.

Recompute affected market cap, P/E, P/S, P/B, EV/EBITDA, free cash flow yield, dividends-to-cap and trailing dividend yield for quotes and statements or payment windows that cross a split. Discard values previously published for an unverifiable basis. Refresh any saved exports of Company Research, market tables, watchlists, screens, peer comparisons and the earnings calendar that include those values.

- `state/equity_market_overview.json` contains derived market table values. The market API rejects the prior valuation cache version and writes a fresh snapshot after a successful market request.
- `state/equity_peers.json` contains inputs for peer valuation. The next company-research publication rebuilds it with corporate actions and price basis metadata. Older snapshots yield empty valuation fields when their inputs lack this evidence.
- Company Research and the earnings calendar calculate results on read. Reload their responses after the input refresh. The FMP quote snapshot and SEC and issuer source records are retained inputs and require no valuation rewrite.

## Earnings intelligence

Open **Equities → Earnings** for upcoming reporting windows and recent releases, or open the Earnings tab in company research. The calendar uses New York dates and can be filtered by company, sector, date range and a browser-saved watchlist. The watchlist and screener share the Next earnings column.

Results use the existing quarterly SEC statements. The calendar labels issuer releases and SEC-matched dates separately. An 8-K cover date must agree with the filing date or same-day SEC publication before it can enter the calendar. Legacy rows hold 8-K filing dates until the normal SEC rotation refreshes them. They can contribute to an estimated window and are identified as filing dates on company pages. Add reviewed announcements and release timing to `config/equity_earnings.json` using stable listing IDs. Historical overrides are keyed by fiscal period end. The first release date takes effect on the page once the corresponding quarterly statement is in the archive. EDGAR acceptance establishes before-market availability when it occurs before the open on the same event date. After-market alignment requires separate timing evidence.

Reaction returns use one split-adjusted price series per instrument and event. Session 1 is the first regular close after release, and the 3-, 5-, 10- and 20-session returns use the same pre-release close. SPY and the matching sector ETF use the same dates. **Fill prices** uses the existing bounded on-demand requests and broker limits for that event window. It does not enroll listings in continuous collection.

IV uses the daily close on either side of the event. Rank and percentile require a full 252-session lookback. Expected moves require a recent pre-release IBKR snapshot with a real-time underlying quote and a matched, standard near-ATM call and put with two-sided real-time quotes. The selected expiry covers the first reaction session. The straddle premium includes time to expiry. Earlier releases typically have no archived contract observations. Analyst consensus and surprises remain unavailable. FMP's calendar and the IBKR Wall Street Horizon calendar were reviewed, with access requirements documented above.

## Overview, screening and watchlists

**Equities** opens the index dashboard. Movers and breadth use stock closes on the latest archived SPY session, with separate counts for same-day closes, prior-session comparisons, provider volume and sufficient 52-week history. Index and sector ETF returns use each instrument’s latest archived session. Returns use closing prices and exclude dividends. Sector relative performance and 20-session rotation use dates shared by each sector ETF and SPY.

The S&P 500 proxy uses the December 9, 2026 [IVV holdings snapshot](https://www.ishares.com/us/products/239726/ishares-core-s-p-500-etf), filtered to actively listed USD equities. The checked-in snapshot records the source and date. SEC CIK mappings use the [EDGAR ticker and exchange directory](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data). Refresh the snapshot with the publisher’s holdings as needed and preserve existing instrument IDs and provider bindings. The scheduled history budget serves only configured benchmarks and explicitly enabled instruments. In the instrument view, daily chart ranges and the latest minute session fill missing data through IBKR or FMP where available. Company pages request a short daily window when they need a recent price. Catalog search does not call either provider.

Each daily company-research run checks curated issuers and rotates through up to 50 additional SEC-mapped listings. The collector consults new filing accessions before downloading Company Facts. It attempts one batch-quote refresh per day when FMP is configured. The Peers & Industry tab compares matched annual periods and recent valuation across comparable issuers, sectors and the S&P 500 research universe. It shows the median, quartiles and available contributor counts per metric. Selected peers are stored in the browser. Watchlists and saved screens are stored in the browser, using the same persistence scope as saved charts.

## Index breadth and concentration

The Equities market overview and SPX, NDX, INDU and RUT instrument pages reuse the daily price archive and chart components. The overview also offers the existing sector ETF universes. No additional collection runs or provider requests are required by the analytics.

| Metric | Existing dashboard coverage | Index breadth panel |
| --- | --- | --- |
| Advances, declines, unchanged and new highs/lows | Latest collected-stock counts across the catalog | Dated universe, exact prior close, 252 prior session closing highs/lows and eligible counts |
| Moving-average breadth | No constituent-level measure on the market or index pages | Percentage above the 20-, 50- and 200-session simple averages, with an independent denominator per window |
| Cumulative A/D and McClellan | No accumulated constituent indicators | Fixed published ETF cohorts on consecutive fully covered post-filing sessions |
| Equal-weight participation | Benchmark and sector returns | Matching-sample one-session returns, plus RSP versus SPY price performance when common archived closes exist |
| Concentration and return attribution | ETF portfolio top-ten weight and concentration history | Reported equity top-five/top-ten weights, effective holdings, and signed constituent contributions at disclosed weights |

The latest S&P 500 issuer snapshot is a catalog proxy for current participation. SPY, QQQ, DIA and IWM SEC N-PORT filings supply dated ETF holdings and weights for the major indices, and the sector panels use their corresponding ETFs. The panels display report and filing dates independently. ETF reports lag the market and represent fund holdings. In particular, DIA is a price-weighted Dow proxy, and QQQ tracks a modified capitalization-weighted index. Archived filings provide dated holdings evidence. Verified daily index membership and official daily constituent weights are unavailable in the dashboard. A selected-change S&P reconstruction and current Nasdaq-100 snapshots do not establish that history.

Snapshot participation uses archived split-adjusted closes on consecutive exchange sessions. Moving-average and 52-week counts require complete lookbacks. The one-session attribution uses report weights only after filing and keeps uncovered fund weight out of the contribution total. The matching-sample weighted return rescales only the disclosed weights with comparable returns. Effective holdings is the inverse Herfindahl index over reported positive common-equity weights. ETF price returns exclude distributions.

The cumulative A/D line and McClellan indicators use the fixed common-stock holdings of the latest available SEC report from the first trading session after filing. They describe the ETF disclosure cohort, with no membership carried backward. Unmapped holdings or missing closes break the series and reset state. The oscillator uses the 19- and 39-session EMAs of raw net advances, seeded at the first observation of each segment. The oscillator and its running sum are shown from session 39. The dashboard exposes no point-in-time index history from the current catalog or the ETF reports.

## Underlying volatility

The hourly equity job also checks a bounded batch of the listings in
`config/equities.json` under `implied_volatility`. Add the stable ID of a mapped
stock or ETF there to enable daily collection. The dashboard's instrument page
can request a history without enrolling it. Operators can run
`.venv/bin/python -m backend.markets.equities.sync volatility` to advance a batch, or add
`--instrument <id>` to request a specific listing. This shares the equity client,
pacing budget and collection lock, and yields to the options capture lane.

The initial request asks IBKR for five years of daily underlying IV, then
collection overlaps recent completed sessions to capture revisions. Actual
coverage depends on IBKR's listing history and market-data subscription.
Daily IV OHLC remains in DuckDB by listing, IBKR contract ID and session.
The collector refreshes a local read snapshot for the dashboard after committing
new data, so charts can serve the last published sessions while storage is busy.
The companion price request uses the existing IBKR split-adjusted daily
price archive. Historical charts use the archived price series and require
every adjacent trading-session return in the RV window.

IV percentile, IV rank and coverage counts use exchange sessions. The default
lookbacks are 252 sessions, including the observation being evaluated. The
percentile uses a strict comparison against preceding closes, while rank uses
the highest and lowest closing IV in the window. Volatility risk premium is
shown as the same-session IV less RV30, in annualized percentage points.

## Listed options

Open **Equities → Options**, or the **Options** tab on an IBKR-mapped stock or ETF. **Discover and capture** asks TWS
for standard 100-share contracts, samples the selected expiration or the configured surface, and saves an observation
in the Equities DuckDB database. The expiry picker shows dates discovered by the last capture. Snapshot timestamps
are UTC and contract tick times are IBKR API receipt times. Real-time and delayed describe the feed at capture.
Frozen or off-session data is marked stale. Missing IBKR fields stay blank.

SPY, QQQ, IWM, USO, UNG, GLD and SLV start enabled. The scheduler checks every 15 minutes during US regular hours and
takes one due listing when the shared equity budget and IBKR market-data lines are available. Defaults are 180 minutes,
3–90 calendar days to expiry and a 12% strike band. Change these settings from the instrument's Options tab or open
the listing from **Administration → Equity collection**. The first, middle and last eligible expirations each use up
to nine strikes with both rights. A single-expiry capture uses up to 27 strikes. Commodity capture takes priority.
TWS client ID 77 is reserved by default. Override with a unique `EQUITIES_OPTIONS_IBKR_CLIENT_ID` if needed.

Historical comparisons use archived contract snapshots. There is no contract-level backfill or age-based deletion.
ATM IV uses the nearest observed strike to spot. The 25-delta risk reversal requires usable interpolation brackets for
both OTM wings. Put/call ratios and totals cover the contracts with a reported value in the sample. The separate
underlying IV and realized-volatility panel uses prior completed daily observations.

## Ownership and positioning

The daily `backend.markets.equities.ownership_sync` collector imports the latest six SEC 13F archives, eight SEC ownership archives,
and 24 FINRA settlement files incrementally. Each run imports a bounded number of new archives and settlements.
EDGAR indexes identify structured Schedules 13D/G for issuers in the company research catalog over the current and
previous three calendar quarters. Filings and settlement snapshots stay queryable after they leave the backfill window.
To seed or catch up on a single source, run `.venv/bin/python -m backend.markets.equities.ownership_sync --dataset 13f` (or
`form4`, `short`, or `beneficial`). The caller can set the batch size with `--limit`.

- Form 13F pages use report-period holdings as filed, apply restatements and additional holdings amendments, and show
  the separate filing dates. Changes use raw reported shares without split adjustments. Company links and portfolio
  sector weights use the checked-in SEC CUSIP crosswalk and the existing catalog classification. Unmapped shares show
  as unclassified, and the reported long-share value excludes put, call and principal-amount lines.
- Form 4 extracts report both non-derivative and derivative lines with their original transaction codes.
  For aggregates, P and S are open-market **or private** and are grouped separately from awards, exercises, gifts,
  and other codes. The open-market subset requires an explicit reference in a linked share or price footnote.
  Originals and amendments are visible, with original filings used for aggregates. The rolling 90-day window ends at
  the most recent imported filing date. Amounts use the values and units provided by filers.
- FINRA data represents short positions by settlement date, with prior-period shares and days to cover where provided.
  FINRA does not provide free float in this dataset. Daily short-sale volume is not used.

## ETF research

Equities → ETFs uses existing instrument IDs for price and options links. The default collection is the 28 funds in
`config/equity_etfs.json`. Additional ETFs in the instrument catalog are searchable. For a registered fund, add its
verified EDGAR series ID and rerun the relevant SEC archive to add history. An SEC series that also contains mutual-fund
share classes should not be treated as ETF-only flow coverage.

- `python -m backend.markets.equities.etf_sync` checks the current SEC Form N-PORT archive and collects available financial statements.
  The daily scheduler runs the same command. `--quarters N` extends the archive window and `--archive PATH` imports a
  downloaded SEC quarterly archive. Existing observations are retained. The archive import filters to the configured
  series and unit trusts. It reads a compressed archive on disk and does the parsing before taking a write lease.
- The reported monthly flow basis is N-PORT sales less redemptions, excluding the separately reported dividend
  reinvestment field. Month three is the report month. The SEC quarterly archives are organized by filing date, and
  holdings dates vary with fund fiscal calendars. Holdings weight is expressed as a percentage of fund net assets.
- Portfolio comparisons use CUSIP and ISIN. Sector and industry coverage is limited to securities mapped in the existing
  equities catalog. Bond maturity is bucketed from filed maturity dates. Weight changes compare filed snapshots.
- USCF positions and physical or crypto units come from SEC Schedules of Investments. The futures table shows contract
  counts. Amounts in a futures disclosure's unrealized gain/loss column are excluded from portfolio weights.
- Public issuer downloads were reviewed alongside SEC disclosures. State Street, iShares and the GLD historical archive
  carry reuse restrictions. Production collects SEC filings. The current feeds provide monthly reported flows and
  periodically filed holdings. Daily and weekly flows, distribution history and yield, and bond credit grades and
  duration have no configured feed. AUM changes are shown as asset history.
