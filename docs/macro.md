# Macro data and coverage

Source coverage and freshness are visible under Administration → Data Sources. FRED is a retained archive. The private retirement audit records the production series and independent publisher editions.

The Macro section uses the application's Macroeconomics, Fixed income and Foreign exchange tabs. Each dashboard lists published indicators with numeric observations. Country and region comparisons pair the same provider indicator, unit, frequency and definition. The selector includes World Bank’s Euro area, European Union and World aggregates where available.

## Publisher coverage

The U.S. publisher collector refreshes Federal Reserve Board rates, money and
banking data, industrial production and H.10 foreign exchange. Treasury and
New York Fed series have their own bindings. WDI provides annual country
comparisons. The [publisher vintage archive](publisher-vintages.md) supplies
verified historical editions for supported BLS, BEA, Census, DOL and Board
indicators. Coverage for current observations and dated historical editions
can differ.

Charts read one published Energy generation. Yield curves use one observation
date across maturities. The BLS and BEA integrations publish current CPI, payrolls, unemployment, real GDP and PCE when publisher access is available. First-vintage growth
uses numerator and year-earlier comparator from the same verified edition.
WDI annual readings carry observation periods and local fetch dates.

### Economic calendar

The Economic calendar collects upcoming and historical releases for the U.S., euro area, U.K., China, Japan, Canada and Australia. Each event opens a paginated release history with links to the publisher and to related Macro charts. Calendar times use the publisher’s IANA time zone and display in local time or UTC. A date-only entry retains its publisher date.

| Source | Calendar use |
| --- | --- |
| [Publisher vintage archive](publisher-vintages.md) | U.S. historical headline actuals are available from verified dated releases. Intraday research requires publication-time evidence. |
| [BLS](https://www.bls.gov/schedule/news_release/) and [BEA](https://www.bea.gov/news/schedule) | Official schedules supply upcoming dates. Checked-in BLS dates cover selected releases if publisher access fails. |
| [Eurostat](https://ec.europa.eu/eurostat/news/euro-indicators/release-calendar), [ONS](https://www.ons.gov.uk/releasecalendar), [China NBS](https://www.stats.gov.cn/english/PressRelease/ReleaseCalendar/), [Statistics Bureau of Japan](https://www.stat.go.jp/english/data/roudou/1543.htm), [Statistics Canada](https://www150.statcan.gc.ca/n1/dai-quo/cal1-eng.htm) and [ABS](https://www.abs.gov.au/release-calendar/future-releases-calendar) | Selected headline indicator schedules. Coverage varies with the source’s available history. |
| Central bank calendars | Fed, ECB, Bank of England, Bank of Japan, Bank of Canada and RBA. Fed and Bank of Canada entries include decision values when supported by publisher evidence. |
| World Bank, BIS, ECB SDMX and CFTC | Existing chart integrations. Observation periods, rate effective dates and current snapshots do not establish original release timestamps or consensus estimates. |
| [FMP](https://site.financialmodelingprep.com/developer/docs) | Optional forward consensus capture for the reviewed U.S. unemployment series only. Set `MACRO_CALENDAR_FMP=1` with an entitled `FMP_API_KEY` and applicable redistribution permission. The initial configured-key probe returned HTTP 429. Historical estimates without evidence of pre-release availability are excluded. |

The daily tier runs `backend.markets.macro_market.sync_calendar`. The collector retains elapsed occurrences under `data/clean/macro_calendar` and archives immutable publisher responses under `data/raw/macro_calendar/snapshots`. Failed refreshes preserve prior records. The same collector can be run directly to publish the first calendar. The published calendar uses direct Census retail and housing schedules and the DOL claims calendar. Legacy FRED dates stay in the retained source files. Forecasts must match the event, unit and official scheduled instant, and be received before that instant. An eligible surprise is the first-vintage reading minus the retained estimate, in percentage points. Gaps remain blank. Previous readings use the preceding period’s vintage available on the prior day. Later vintages retain their own dates and definitions.

### Provider definitions

- [BLS CPI](https://www.bls.gov/cpi/), [Employment Situation](https://www.bls.gov/news.release/empsit.toc.htm) and [BEA GDP](https://www.bea.gov/data/gdp/gross-domestic-product)
- [Federal Reserve H.15 yields and federal funds](https://www.federalreserve.gov/releases/h15/) and [ECB key interest rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/key_ecb_interest_rates/html/index.en.html)
- [Federal Reserve H.10 foreign exchange](https://www.federalreserve.gov/releases/h10/)
- [World Bank CPI inflation](https://data.worldbank.org/indicator/FP.CPI.TOTL.ZG) and [modeled ILO unemployment](https://data.worldbank.org/indicator/SL.UEM.TOTL.ZS)

## Global coverage

| Provider | Added history and comparison coverage |
| --- | --- |
| World Bank WDI | Annual broad money, bank credit, government revenue and net lending/borrowing, exports, imports, current account, household consumption and fixed investment growth. Coverage varies by indicator and economy. The GDP-deflator-adjusted real lending rate is available under Rates & spreads. |
| Eurostat | Harmonised inflation, unemployment, real GDP and consumption growth, manufacturing, real retail trade, house prices, government debt and Maastricht-criterion yields. The legacy HICP classification and fixed-membership euro area aggregates have distinct series. |
| Direct OECD, BIS, Board, Treasury and optional IMF | OECD yields, unemployment and leading indicators. BIS real broad exchange rates. Board H.10 currency pairs and U.S. rates. Treasury par curves and matched-tenor breakevens. IMF national-currency real GDP requires permission and opt-in. |
| BIS | Month-end policy rates for the U.S., euro area, China, Japan, U.K., Canada, Australia, Switzerland, India and other major economies. Each history includes the publisher's instrument definition and historical breaks. |
| ECB | Daily deposit facility rate, euro area all-ratings nominal spot curves at 3M, 2Y, 5Y, 10Y and 30Y, and quarterly longer-term inflation expectations from the Survey of Professional Forecasters. |
| CFTC | Futures-only currency positioning for 11 outright markets, including EUR, JPY, MXN and BRL. Each series retains the exchange and contract size. Net positions are long minus short and are displayed in contracts. |

The Macro dashboards can filter by country or region before choosing an indicator. Comparisons use matching units, frequency and provider definitions. The Rates & spreads dashboard links to historical curves and sovereign spreads. Sovereign spreads subtract monthly OECD 10-year yields for the same month. Policy rate differentials subtract BIS month-end observations for the same month. China’s BIS series follows its one-year loan prime rate and the previous official lending rate. The daily U.S.–euro area differential uses the Board federal funds rate and the direct ECB deposit rate. The yield curve compares dates within the selected curve, with the U.S. par-style constant-maturity series and the ECB zero-coupon curve identified by their own names.

The catalog publishes every successfully normalized series to Data Explorer and charts. Administration reports published counts, observation dates and collection outcomes by dataset. Current publisher collection and publisher archive ingestion run as independent jobs. Eurostat and WDI run in the slow tier. The BIS/ECB and CFTC TFF collectors run in the daily tier. BIS and ECB fetch full history on first run, refresh overlapping windows, and check full history annually. Eurostat checks the publisher update marker and validates full refreshed snapshots. CFTC reuses the 2006–2016 baseline and yearly archives, refreshing the active year and checking for newly available archives.

Targeted collection from an authorized checkout uses `backend.collectors.world_bank.sync --indicator <id> --full`, `backend.collectors.eurostat.sync --dataset <binding> --full`, `backend.markets.macro_market.sync --dataset <binding> --full` or `backend.collectors.cftc.fx --full`. Publish cached snapshots with `backend.markets.energy.sync --normalize-only --source "<provider>"`. Historical collection can continue after a code deployment.

The U.S. publisher job collects Board H.10 FX. The shared SDMX job collects BIS real broad exchange rates and OECD yields, unemployment and leading indicators. Use `python -m backend.markets.macro_market.sync --full --dataset <id>` to seed a selected SDMX history. Review the [publisher terms](data-sources.md#other-sources-and-attribution) before enabling the IMF datasets.

## Monetary policy and market-implied rates

The Monetary policy page uses Federal Reserve Board, ECB and BIS policy histories and official meeting calendars. The U.S. history uses the upper bound of the Fed's target range. The euro area uses the ECB deposit facility rate. Other economies and gaps in coverage use the published BIS month-end policy series. Consecutive observed moves in the same direction form a tightening or easing cycle. Holds can span a cycle. Missing observations or gaps greater than seven days for daily rates or 45 days for monthly rates break the cycle. Month-end observations can miss moves inside a month. Consult the source definition for changes to the underlying policy instrument. Inflation and yield comparisons retain their original definitions and observation frequencies.

| Existing provider or job | Audit and reuse |
| --- | --- |
| IBKR live energy futures and options | The live curve collector uses oil settlement windows and existing oil quote entitlements. Rate contracts use the existing optional daily futures-history lane, which discovers dated instruments from IBKR contract details, observes the shared pacing budget, stores contract identities, and writes completed daily bars to `ibkr.duckdb`. |
| Federal Reserve Board, BIS, ECB SDMX and the economic calendar | Published rate, yield, inflation and calendar histories provide comparison data and inputs to the Fed meeting calculation. The ECB Survey of Professional Forecasters and published central bank projections have different sources and are separate from futures pricing. |
| Other existing market integrations | CFTC positioning and commodity pricing feeds have no matching rate futures close series. The existing daily calendar job is registered for scheduled source refresh and freshness reporting. This uses the existing credentials, collection jobs and storage schema. |

| Contract | Futures-implied benchmark |
| --- | --- |
| ZQ, CBOT (IBKR ZQ) | Calendar-month arithmetic average of effective federal funds rates. [CME contract specs](https://www.cmegroup.com/markets/interest-rates/stirs/30-day-federal-fund/specs.html) |
| SR3, CME (IBKR SOFR3) | Three-month compounded SOFR between quarterly IMM dates. [IBKR mapping](https://www.interactivebrokers.com/support/faq/content/trade-cme-monthly-sr3-one-344071751), [CME settlement conventions](https://www.cmegroup.com/education/courses/understanding-stir-futures/trading-sofr-futures) |
| ER3, ICE Futures Europe (IBKR ER3) | Three-month compounded €STR, including listed serial months. [ICE contract specs](https://www.ice.com/products/82908552) |
| SO3, ICE Futures Europe (IBKR SONIA.N) | Three-month compounded SONIA. [IBKR mapping](https://www.interactivebrokers.com/support/faq/content/trade-ice-three-month-sonia-230008654), [ICE contract specs](https://www.ice.com/products/68361266) |

The curve uses `100 − close` from completed IBKR daily TRADES bars with positive volume. Each snapshot uses one trade date for that benchmark. Curve changes match the same contract across dates. Missing bars leave gaps. Quarterly reference windows are reconstructed from the contract's last-trade month and exchange accrual convention, with the end date exclusive. The curve includes periods already accruing, so those prices reflect both realized and forward rates. Futures may embed term premia, basis and convexity effects. The displayed benchmark rates are market-implied prices distinct from economist forecasts and official projections. The dashboard reads up to two years of pricing sessions. The existing job retains older bars, refreshes the recent overlap and requests expired contracts under its standard budget and IBKR's retention and subscription limits.

**Next-Fed-meeting odds.** The binary model uses the next published FOMC decision and its meeting-month ZQ close, with one scheduled decision in that contract month. The forecast effective date is the day after the decision. Known calendar-day DFF observations before the quote session count toward the monthly average. The latest known EFFR anchors unobserved days through decision day. The remaining days then imply a post-decision EFFR equal to `(implied monthly rate × days in month − sum of pre-change EFFR) / post-change days`. The implied change from the EFFR anchor divided by 25 bp gives a two-outcome estimate for hold versus one hike or cut. This assumes a constant EFFR-to-target basis, a single decision and no premium. A daily close alone cannot identify both tails or a full distribution. The dashboard withholds the estimate when the Fed calendar failed or is older than three days, the quote or EFFR anchor is more than four calendar days old, the meeting-month contract traded fewer than 100 lots, either side of the month has fewer than seven days, realized inputs are incomplete, or the implied probability falls outside the 5–95% guardrail. Later meetings and SOFR, ECB and BoE curves have no meeting-odds calculation. [CME FedWatch methodology](https://www.cmegroup.com/articles/2023/understanding-the-cme-group-fedwatch-tool-methodology.html)

## Economic cycles

Macro → Economic cycles uses the published DuckDB catalog and the shared chart engine. The U.S. regime uses BEA real GDP (GDPC1) and BLS CPI (CPIAUCSL). Eurostat economies appear when quarterly real GDP and monthly HICP are both published for the same geography. The selector also includes economies with a comparable OECD Composite Leading Indicator (CLI).

- **Growth and inflation.** U.S. year-over-year rates divide each level by its exact year-earlier period and subtract one. Eurostat supplies the year-over-year rates. Quarterly inflation is the mean of all three monthly year-over-year readings. The regime compares each rate with its value in the immediately preceding quarter, in percentage points. The signs indicate acceleration, deceleration or no change. Both quarters require complete data. Regimes describe changes in rates of growth and inflation.
- **Official U.S. cycle dating.** NBER publishes peak and trough months. The retired FRED USREC series applied a month-after-peak through trough convention. Recession shading requires a published and eligible source. [NBER chronology](https://www.nber.org/research/data/us-business-cycle-expansions-and-contractions), [FRED USREC convention](https://fred.stlouisfed.org/series/USREC).
- **Indicator comparisons.** The page shows published units or historical percentile ranks. Each rank is 100 × (number below + half the number tied) / numeric observations, using all loaded history at the series' native frequency. Ranks measure the standing of a reading within its own series. Chart zoom leaves that reference history intact. Comparison quarters use the last valid observation in the selected quarter. Timing groups describe typical behavior and can vary by cycle.
- **Point in time.** Select an as-of date to reproduce the publisher editions available through the end of that UTC day. The analysis omits unavailable series and does not substitute revised readings. Historical comparisons in this view use that same cutoff for both quarters. Recession shading and the NBER timeline are retrospective and appear in the latest revised view.

| Coverage audit | Cycle research |
| --- | --- |
| Real GDP, CPI, unemployment, payrolls, industrial production, housing starts, Empire State manufacturing and 10Y–2Y Treasury spread | Use current publisher series and independently verified editions where covered. Use Eurostat GDP and HICP for comparable European regimes. |
| OECD CLI | Add amplitude-adjusted monthly CLIs for the U.S., Germany, U.K. and Japan. The CLI indicates turning points relative to trend. OECD (2026), Composite Leading Indicators, OECD Data Explorer, accessed December 11, 2026. [OECD Data Explorer](https://data-explorer.oecd.org/), [OECD terms](https://www.oecd.org/en/about/terms-conditions.html). |
| Confidence | DG ECFIN provides European consumer confidence. A current Philadelphia Fed series is unavailable in the catalog. Link to the New York Fed household expectations release for the U.S. [Philadelphia Fed survey](https://fred.stlouisfed.org/series/GAFDFSA066MSFRBPHI), [European surveys](https://ec.europa.eu/eurostat/web/euro-indicators/information-data/business-consumer-surveys), [U.S. consumer expectations](https://www.newyorkfed.org/microeconomics/sce). |
| Manufacturing and services | Federal Reserve G.17 covers manufacturing production. Census supplies services revenue, manufacturers’ orders and business inventories when its current feed is available. [Manufacturing production](https://fred.stlouisfed.org/series/IPMAN), [Quarterly Services Survey](https://fred.stlouisfed.org/series/REV000000APSA). |
| Labor and housing | DOL provides current claims history and dated releases. Census supplies building permits when its current feed is available. [Claims](https://fred.stlouisfed.org/series/ICSA), [Permits](https://fred.stlouisfed.org/series/PERMIT). |
| Curve inversions and credit spreads | The 10Y–3M Treasury spread uses matched observations. Negative values indicate inversion. The AA financial commercial-paper spread and ICE high-yield OAS lack approved current feeds. [Treasury spread](https://fred.stlouisfed.org/series/T10Y3M), [Commercial paper spread](https://fred.stlouisfed.org/series/CPFFM). |
| Activity and recession | CFNAI, SAHMREALTIME and the NBER-based monthly flag lack current bindings. Chauvet and Piger’s smoothed probabilities are retrospective and the FRED series is retired. [CFNAI](https://fred.stlouisfed.org/series/CFNAIMA3), [Sahm Rule](https://fred.stlouisfed.org/series/SAHMREALTIME), [Smoothed probabilities](https://fred.stlouisfed.org/series/RECPROUSM156N). |

Source definitions and links appear with the charts. The publisher archive supplies independently verified editions. Unavailable series leave gaps in research.

## Liquidity and financial conditions

Macro → Liquidity and financial conditions reads the same published time-series catalog and historical revisions as the rest of Macro. Federal Reserve Board and Treasury data supply U.S. money, banking, commercial-paper rates and real yields. World Bank supplies annual broad money. ICE high-yield OAS is unavailable without an entitled feed.

| Source | Added coverage |
| --- | --- |
| [Federal Reserve H.4.1](https://www.federalreserve.gov/releases/h41/) and [New York Fed reverse repo operations](https://www.newyorkfed.org/markets/desk-operations/reverse-repo) | Fed total assets, Treasury cash, bank reserve balances, overnight Treasury reverse repos, securities held outright, Treasury and agency securities, MBS and primary credit. |
| [BIS central bank total assets](https://data.bis.org/topics/CBTA) | The Federal Reserve, Eurosystem, Bank of Japan, People's Bank of China and Bank of England. Monthly domestic-currency and USD series use the same BIS break-adjusted methodology. The original source, coverage and breaks are retained in the catalog. |
| [BIS global liquidity indicators](https://data.bis.org/topics/GLI) | Quarterly USD-, EUR- and JPY-denominated credit to non-banks outside the corresponding currency area. Published annual growth incorporates exchange-rate and break adjustments. |
| [ECB Data Portal](https://data.ecb.europa.eu/) | Euro area M1 and M2 stocks and annual growth, household deposit growth, non-financial corporate loan growth, rates on new corporate bank loans, Eurosystem securities held for monetary policy purposes, and the New CISS. The ECB also reports monthly net purchases at book value and month-end holdings for PSPP, CSPP, CBPP3 and ABSPP in its Open Market Operations dataset. ECB weekly holdings retain the original ISO week, charted at the Monday period label. |
| Board banking data and stress coverage | U.S. M1, bank loans and deposits, lending standards and AA financial commercial paper rates come from the Board. Current [NFCI and ANFCI](https://www.chicagofed.org/research/data/nfci/current-data) and [STLFSI4](https://fred.stlouisfed.org/series/STLFSI4) are unavailable in the application. ECB New CISS remains a euro-area measure with its own definition. |

The U.S. net liquidity proxy subtracts the Fed's Treasury General Account and New York Fed overnight Treasury reverse repos from Fed total assets. It uses exact Wednesday level matches and expresses the result in billions of USD. Missing inputs leave a gap. The measures chart assets and liabilities with their published coverage and support comparisons across quantitative easing and balance-sheet runoff. [Fed balance-sheet policy timeline](https://www.federalreserve.gov/monetarypolicy/timeline-balance-sheet-policies.htm), [Fed runoff and normalization](https://www.federalreserve.gov/monetarypolicy/policy-normalization.htm), [ECB asset purchase programmes](https://www.ecb.europa.eu/mopo/implement/app/html/index.en.html).

The FX contribution is USD asset growth minus domestic-currency growth over the same year, measured in percentage points. It includes the interaction between asset growth and exchange rate moves. Each historical rank uses all available numeric observations at the displayed series' native frequency. Change windows require observations at exact matching periods. U.S. M1 growth omits comparisons across its May 2020 definition change. The U.S. stress timeline requires eligible STLFSI4 observations. NBER recession shading and cycle series are retrospective context.

The daily BIS/ECB jobs fetch full history on first collection and refresh their revision windows thereafter. The catalog retains observed revisions and the existing archive retains publisher responses. The publisher vintage archive supplies covered macro histories. Publisher snapshots establish ingestion history for BIS and ECB.


## Cross-asset research

Open **Macro → Cross-Asset** to compare available equity ETFs, Treasury ETFs, commodity spot and futures, currencies, or crypto prices with a macro indicator. The page shows the matched sample, rolling Pearson correlation and return summaries grouped by economic regime. The return input is a price series, so results do not include distributions or fees.

BTC/USD and ETH/USD require the canonical Kraken spot minute archive. The close is the final minute bar of each completed UTC day, labeled by the day it ends. Missing or invalid closes break the return chain, and incomplete periods are excluded. The page reports the eligible close range and missing days through the requested month cutoff. The Deribit options collector keeps its separate daily spot history for options volatility calculations.

Check the sample size, overlap and source coverage before interpreting the result. Retrospective classifications may incorporate revised macro history. Where the page offers first-vintage classification, it requires eligible release evidence before the starting market close. [Cross-asset page](../frontend/src/sections/macro/CrossAssetPage.tsx)

### U.S. publisher collection

The daily `macro_market/sync_us.py` job publishes reviewed current histories
to the shared macro catalog. Run `python -m backend.markets.macro_market.sync_us
--release bea-gdp --release bea-pce` to check BEA independently. Set
`BEA_API_KEY` in the host-local `.env` using [BEA API registration](https://apps.bea.gov/api/signup/).
`BLS_API_KEY` enables registered API limits. CPI and payroll collection
prefers the publisher's narrowly scoped flat files. The registered API can
supply those same series when the public flat files are unavailable. Census uses
the Economic Indicators Time Series API and the existing `CENSUS_API_KEY`.

| Compatibility code | Publisher definition | Stored units |
| --- | --- | --- |
| CPIAUCSL / CPILFESL | BLS CUSR0000SA0 / CUSR0000SA0L1E, U.S. city average all items / excluding food and energy, monthly SA | 1982–84 = 100 |
| PAYEMS | BLS CES0000000001, total nonfarm payroll employment, monthly SA | Thousands of persons |
| UNRATE | BLS LNS14000000, civilian unemployment rate, monthly SA | Percent |
| GDPC1 | BEA NIPA T10106 line 1, real GDP, quarterly SAAR | Billions of chained 2017 dollars |
| PCEPI / PCEPILFE | BEA NIPA T20804 API lines 1 and 25, headline and core PCE prices, monthly SA | 2017 = 100 |
| RSAFS | Census MARTS total retail and food services sales, monthly SA | Millions of dollars |
| HOUST / PERMIT | Census New Residential Construction, total starts and permits, monthly SAAR | Thousands of units |
| AMTMNO / BUSINV | Census M3 total manufacturing new orders and MTIS total business inventories, monthly SA | Millions of dollars |
| REV000000APSA | Census QSS selected services total revenue, quarter-to-quarter change, SA | Percent |
| ICSA | DOL ETA weekly claims releases, latest evidenced seasonally adjusted initial claims and explicit prior-week revisions | Claims |

`state/us_macro.json` records each release's status, observed range and successful
source receipts. `unavailable` means access or credentials prevented the check.
`error` means the response or local publication failed validation. The DOL chart
covers weeks present in the retained release archive. It can omit revisions published
only in an annual benchmark and weeks absent from the archive.

The [publisher vintage archive](publisher-vintages.md) supplies research
cutoffs and actuals for the economic calendar. Calendar rows use publisher
schedules or publication evidence. A current-history fetch establishes local
possession at retrieval time. FRED compatibility codes remain stable. Retained
FRED and ALFRED data remain identifiable by source and are available through
archive and historical paths.
