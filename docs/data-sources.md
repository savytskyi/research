# Data sources and usage rights

Savytskyi Research is open-source, self-hosted research software. It starts with empty databases. You configure your own credentials, broker sessions, subscriptions and historical inputs. Your installation contacts the sources directly and stores data and analytics outputs locally. The project operates no central service that collects or redistributes users’ market data. Configure only the providers you want to use, using `.env.example` and [Administration → Data Sources](collectors.md#scheduled-collection). The [source registry](../config/data_sources.json) describes scheduled sources and release rules. Some collectors run as separate commands. The [provider reference](provider-reference.md) lists the available integrations and upstream references.

| Coverage | Sources and setup |
| --- | --- |
| U.S. energy and macro | EIA spot prices for Henry Hub, WTI and Brent use `EIA_API_KEY`. Federal Reserve Board, U.S. Treasury, New York Fed and DOL use public publisher downloads. Set `BLS_API_KEY` for the optional registered BLS API path, `BEA_API_KEY` for NIPA and `CENSUS_API_KEY` for eligible Census feeds. The private retirement audit lists FRED and publisher coverage. |
| International macro | BIS real effective exchange rates, ECB policy rates, OECD sovereign yields, unemployment and leading indicators, and World Bank indicators use publisher endpoints. IMF QNEA and PCPS are opt-in. |
| International energy and trade | JODI, OPEC, Eurostat and ENTSOG expose public reports or endpoints. GIE uses `GIE_API_KEY`. Configure `COMTRADE_API_KEY`, `CENSUS_API_KEY`, and `KCS_SERVICE_KEY` for the relevant trade collectors. The Energy Institute collector accepts a workbook obtained from the publisher. |
| Shipping, weather and physical evidence | PortWatch access follows the permission gate described below. Global Fishing Watch uses `GFW_API_TOKEN`. Copernicus STAC discovery is public and the imagery preview path uses `CDSE_CLIENT_ID` and `CDSE_CLIENT_SECRET`. NASA FIRMS uses `FIRMS_MAP_KEY`. Optional continuous AIS collection uses `AISSTREAM_API_KEY`. |
| Equities | Set `EQUITIES_SEC_USER_AGENT` to your own name or organization and contact email for SEC EDGAR requests. Confirm the plan and configure `FMP_API_KEY` for optional historical prices. IBKR history and streaming depend on the instruments and your subscriptions. |
| Futures and options | Set `IBKR_HOST` explicitly to enable scheduled IBKR jobs. Configure `IBKR_PORT` and `IBKR_CLIENT_ID` for your read-only TWS or Gateway endpoint. With Docker Desktop, use `host.docker.internal` for TWS on the host and configure TWS to accept the container connection. Existing collection defaults expect a live session. Enable the exchange market-data subscriptions needed by your instruments. The optional remote ingest path requires a separate shared token. |
| Saxo | Register your own OpenAPI application and supply its credentials under **Administration → Settings → Data Sources → Saxo OpenAPI**. |
| Crypto | Your installation connects directly to public Binance, Kraken and Hyperliquid APIs and optionally Deribit for supported spot, derivatives and options data. Network and DeFi research uses sources including Coin Metrics Community and DefiLlama. Some histories are limited by publisher retention or rate limits. |
| Market depth | Supply authorized recordings using the [Depth Archive import format](market-depth.md#depth-archive-import-format). |

## Rights checks by provider

Administration → Settings → Data Sources links to the official website, terms and
provider reference. The list includes manual inputs, upstream rights holders
and legacy sources such as older depth recordings and retained FRED/ALFRED history.
The optional Anthropic classifier sends Polymarket questions and resolution
rules to a metered external API. Use it only with rights to share those inputs.

A configured provider, installed adapter, subscription or permission reference
does not by itself establish the rights to automate collection, retain history,
display results publicly, export them or sell research. Scope each permission to
the feed, dataset, recipient and use. For mixed-source indicators, preserve
publisher and release provenance and apply the conditions of each input.

This product uses the Census Bureau Data API but is not endorsed or certified
by the Census Bureau. [Census API Terms of Service](https://www.census.gov/data/developers/about/terms-of-service.html)

### Reading the registry

**Public display** covers sharing data publicly. Expand **Use conditions** for
separate assessments of automated access, local processing, storage, trading
and redistribution. These labels describe the evidence for each use.

- **Restricted** means the cited terms limit that use or require separate authority.
- **Conditional** means the documented grant has conditions, such as attribution or account entitlements.
- **Unresolved** means the available evidence establishes neither permission nor a prohibition. This includes missing agreements and terms that are silent on automation.
- **N/A** means the use does not apply. **Code only** concerns the independently written adapter.

For example, JODI offers oil downloads but recurring scripted retrieval remains
unresolved. IMF's explicit automated bulk restriction applies to a different
access pattern. Check the provider note for the dataset, channel and volume.
A switch controls requests. It does not settle rights to historical observations.

## Configure collection

1. Use `.env.example` as a reference and add only your selected provider settings to `.env`. Preserve existing settings, including the `SR_RUN_AS` entry created by Compose setup. Keep `.env` local. Restart the process that uses a changed credential.
2. Use **Administration → Settings → Data Sources** or the matching `DATA_SOURCE_<ID>_ENABLED` variable to control collection. Saved settings override the environment. Collector-specific credentials, permissions and opt-ins still apply.
3. Start with a targeted job from [the collection guide](collectors.md). Enable scheduling once you are ready for release-driven collection and potential backfills.

Under **Data Sources → Manual**, you can import authorized Baker Hughes North America workbooks and OPEC monthly reports. ISM release dates and first-release evidence use operator-maintained inputs. See [data recovery](data-recovery.md) and [operator reference files](data-distribution.md#operator-reference-inputs).

## U.S. publisher macro history

The daily `us_macro` job collects H.15, H.10, H.4.1, H.6, H.8, G.17, SLOOS
and policy rates from Board release downloads. It also collects the FOMC
target range, Treasury nominal and real par yield curves, and the New York Fed
SOFR, overnight Treasury reverse repo and seasonally adjusted Empire State
series. The Board crosswalk links the configured series names to native keys.
Use `python -m backend.markets.macro_market.sync_us` for the same full-history
refresh on demand. The daily scheduler publishes the series through the shared
dataset catalog. [Board download guidance](https://www.federalreserve.gov/data/ddp-retirement-frequently-asked-questions.htm),
[Treasury CSV archives](https://home.treasury.gov/interest-rates-data-csv-archive/),
[New York Fed Markets API](https://markets.newyorkfed.org/static/docs/markets-api.html),
[Empire State survey](https://www.newyorkfed.org/survey/empire/empiresurvey_overview#tabs-3).

Spreads and breakevens use matching trading dates and tenors. Calculations use
H.15 before June 21, 2019, and Treasury par curves from that date. The 30-year
monthly series averages paired daily observations in completed months. The
five-year forward starting in five years compounds the five- and ten-year
breakevens. Options uses the Board's three-month secondary-market bill quote
on a bank-discount basis with a 360-day denominator and a configured 91-day
reference bill. [Treasury rate definitions](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics/).

Current-release downloads backfill the publishers' latest historical estimates.
Immutable source receipts record local capture time. Board receipts keep the
reviewed native series elements and the source archive checksum. Dated G.17 release tables
can establish the original estimate and its contemporaneous index base.
Existing FRED observations and ALFRED vintage intervals retain their original
attribution and remain available as historical evidence.

Current collection uses direct publishers. The original source attribution and
availability evidence still apply to FRED and ALFRED records in existing
installations. Options uses the Federal Reserve Board H.15 DTB3 file when an
eligible quote is available, with a labeled configured fallback rate.

## Using provider data in your installation

The [AGPL-3.0-only license](../LICENSE) covers the project software. Each provider’s terms apply when you access and process its data. Check the terms for your account, region, feed and exchange before enabling scheduled collection, saving history or running non-display analytics. Observe the provider’s rate limits, retention rules and required credits.

| Source | Access and limits that affect local use |
| --- | --- |
| Saxo OpenAPI | Register your own application. LIVE access can require Saxo approval, and API market data may require separate activation and exchange entitlements. Saxo’s published third-party application market-data terms limit use to your own non-commercial benefit and restrict copying, modification and downloading without written permission. Confirm that your agreement covers local capture, retention and analysis. Saxo documents personal and internal application registration. [Application registration](https://developer.saxobank.com/openapi/learn/writing-an-openapi-application), [Market-data terms](https://developer.saxobank.com/excel/user-guide/enabling-market-data), [Exchange entitlements](https://developer.saxobank.com/openapi/learn/core-business-concepts) |
| IBKR | Connect your own read-only TWS or IB Gateway session with the applicable API and exchange subscriptions. IBKR supports custom and third-party TWS applications. Its API market-data terms allow analytics and local storage for trading-related use tied to your own IBKR account, subject to your agreements. Standalone research unrelated to that account falls outside that grant. Keep API data inaccessible to third parties and verify retention at termination. Research uses `ib_async` and the operator supplies TWS or Gateway. [TWS API overview](https://www.interactivebrokers.com/campus/trading-lessons/what-is-the-tws-api/), [Market-data API FAQ](https://www.interactivebrokers.com/docs/market-data/faq) |
| Binance | Binance documents REST and WebSocket market-data access by external clients and programmatic downloads from its public historical archive. Follow your regional and product terms and API limits. The archive guidance leaves live-feed retention and other data rights to the applicable terms. [API access](https://www.binance.com/en/support/faq/detail/865f0fe3cb6a4d73a21609b3b7326f31), [Archive downloads](https://www.binance.com/en-PH/academy/articles/how-to-retrieve-binance-spot-market-data-efficiently), [Terms](https://www.binance.com/en/terms) |
| Kraken | The public market endpoints do not require API keys. Kraken’s API notices require advance permission for certain uses, including non-personal commercial use of public endpoint data. Check the applicable regional terms for collection and retention. [Public API access](https://support.kraken.com/articles/how-to-create-an-api-key-on-kraken-pro), [API notices](https://docs-legacy.kraken.com/api/docs/guides/global-intro/#notices), [Regional terms](https://www.kraken.com/legal) |
| Hyperliquid | Hyperliquid explicitly documents recording additional history through its API and provides a separate historical archive. Follow the limits of the configured endpoint. [Historical data](https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data), [API limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits) |
| DefiLlama | Uses the official public API. The terms allow personal, non-commercial use. Obtain permission before you republish, resell or commercially extract the data. [Terms §§7–8](https://defillama.com/terms) |
| Deribit | Off by default. The FZE and DRB Panama terms restrict market and derived data to personal use unless approved. Both also prohibit systematic or automated data collection. Confirm that the applicable terms or written approval cover scheduled API capture and local retention before using those paths. [API docs](https://docs.deribit.com/), [FZE terms](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE), [DRB Panama terms](https://support.deribit.com/hc/en-us/articles/25944471089437-Terms-of-Service-DRB-Panama-Inc) |
| FMP | Obtain a commercial or enterprise agreement for investment or trading, including personal trading under the Acceptable Data Use Policy. Use your own API key and entitled endpoints. The acceptable data use policy restricts local archives that bypass plan limits or substitute for continued access. Check that the selected plan covers your historical collection and chart display. [Terms and Acceptable Data Use Policy](https://site.financialmodelingprep.com/terms-of-service) |
| Historical Market Depth | The archive uses user-supplied data. Users are responsible for obtaining the permissions required for capture, storage, replay, non-display processing, display and any redistribution of the data or derived outputs. Check the applicable source, vendor and exchange agreements. [Depth Archive import format](market-depth.md#depth-archive-import-format) |

For the client paths above, the reviewed public material did not establish a ban on publishing independently authored open-source adapters. Application approval, API access and permission for automated capture, retention or research remain specific to the provider and account.

### Other sources and attribution

- **Board H.10, BIS, ECB and OECD.** The publisher macro jobs refresh these histories. Credit the Board, BIS, ECB or OECD and keep the original dataset and definition links. Apply OECD’s data terms and contributor notices, ECB’s statistical reuse conditions and BIS’s restriction on charging for its statistics. [Board H.10](https://www.federalreserve.gov/releases/h10/current/), [Board reuse](https://www.federalreserve.gov/disclaimer.htm), [BIS terms](https://data.bis.org/help/legal), [ECB terms](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html), [OECD terms](https://www.oecd.org/en/about/terms-conditions.html)
- **IMF.** Obtain explicit permission for automated full snapshots, record its reference in `IMF_MACRO_PERMISSION_REF`, enable the IMF provider and set `IMF_MACRO_ALLOWED_DATASETS` to the approved names, `imf_real_gdp` and/or `imf_commodity_prices`. Confirm that your intended use and repeated local retention are covered. IMF requires a permission request for potential commercial reuse and explicit permission for automated bulk downloading. Retain the dataset attribution and report material transformations. [IMF terms](https://www.imf.org/en/about/copyright-and-terms)

The [publisher bindings](../config/macro_publisher_series.json) identify the series and definitions used for collection. A local capture only establishes that its edition was available from that capture time. Earlier cutoffs require independent publication or vintage evidence. The legacy FRED series and ALFRED evidence already held by the installation remain in storage.

- **EIA and FRED.** Credit EIA with the publication date and check labeled third-party exceptions. For FRED, check the series owner’s rights and citation instructions as well as FRED’s API terms. [EIA reuse](https://www.eia.gov/about/copyrights_reuse.php), [FRED terms](https://fred.stlouisfed.org/legal/terms/)
- **UN Comtrade.** Use the API with your own key for internal use. The policy requires permission for sharing the data outside. Apply the UN license and citation and re-dissemination rules to the data and your intended use. [License](https://comtrade.un.org/en/license-agreement), [Re-dissemination guidance](https://uncomtrade.org/docs/re-dissemination-of-data/)
- **FINRA.** The equity data terms allow non-commercial use and call for access credentials. Collection is off in new installations. To set it up:
  1. Open the [FINRA API Console](https://gateway.finra.org/app/dfo-console) and select **Create Account Here** for an individual account. Use the emailed link within one hour to set the password.
  2. In the console, add an API credential of type **Public** (free) and accept the terms.
  3. Copy the API Client ID. Within 24 hours, open the emailed **Create API Client Secret** link, enter the Client ID as the User ID and choose the secret.
  4. Save both values as `FINRA_API_CLIENT_ID` and `FINRA_API_CLIENT_SECRET` under **Administration → Settings → Data Sources**, then enable FINRA.

  The secret expires after one year. Reset it in the console. [Terms](https://developer.finra.org/specific-terms-equity-data), [API documentation](https://developer.finra.org/docs)
- **ICE Futures Europe COT.** ICE allows personal, non-commercial downloads. Its terms require written permission for automated retrieval and for systematic compilation into databases. Collection is off in new installations. You can import a yearly CSV that you downloaded under **Data Sources → Manual**. Whether that import falls under the compilation clause is unresolved, so ask ICE if you rely on it. If ICE authorizes automated retrieval, enable the source under **Administration → Settings → Data Sources**. ICE also licenses this data through [its Data API and ICE Connect](https://developer.ice.com/fixed-income-data-services/catalog/ice-commitment-traders). Contact: marketregulation-europe@ice.com. [Reports](https://www.ice.com/report/122), [Terms](https://www.ice.com/privacy-security-center/terms-of-use)
- **Mysteel.** Automated collection requires authorization from Mysteel or a data access agreement. The terms prohibit automated extraction, including for personal use, and storing pages on network-connected devices. Collection is off in new installations and there is no file import. Contact: inquiries@mysteel.com for permission, globalsales@mysteel.com for the [data feed API](https://www.mysteel.net/products-services/data-products/), which this application does not support. [Terms](https://www.mysteel.net/terms-conditions/)
- **Coinbase, OKX and Bitstamp.** Order books are recorded only for listings that you select. OKX limits market data to personal trading and account management. Coinbase limits it to personal or research use. Bitstamp requires an agreement for commercial use. Check the terms before you select a listing. [OKX §9.4](https://www.okx.com/en-eu/help/okx-api-agreement), [Coinbase](https://www.coinbase.com/legal/market_data), [Bitstamp](https://www.bitstamp.net/api/)
- **Global Fishing Watch.** Standard API access is for non-commercial use. Attribute Global Fishing Watch as specified in its API terms and check any dataset-specific notices. [GFW API license and attribution](https://globalfishingwatch.org/our-apis/documentation/docs/license-rate-limits)
- **Publisher reports and workbooks.** Retain required credits and check the edition’s terms for local copying and retention. OPEC’s MOMR notice requires permission for archiving the full report. The Energy Institute allows attributed quotation under its published guidance and identifies third-party material with separate terms. [OPEC MOMR notice](https://www.opec.org/assets/assetdb/momr-november-2026.pdf#page=2), [Statistical Review and downloads](https://www.energyinst.org/statistical-review/resources-and-data-downloads)
- For other integrations, follow the official references in the [provider reference](provider-reference.md), including series and product-level notices.

For PortWatch collection, obtain written permission covering the selected
layers, automated history retrieval and retention. Record it in the private
`config/portwatch_usage.json` with `basis: "written_permission"`,
`written_permission: true`, an ISO date in `decided_on` and a nonempty
`permission_reference`. With Compose, mount that file read-only at
`/app/config/portwatch_usage.json` using a local override.

If your grant covers only storage and processing of existing copies, use
`basis: "history_only"` with the same evidence fields. That permits local
history and derivation while blocking API requests and backfills. Check the
original acquisition rights, layer contributors and intended use before
recording the grant. Legacy personal-use declarations do not establish bulk
download permission. The software preserves existing files when a grant is
missing. [IMF copyright and usage terms](https://www.imf.org/en/About/copyright-and-terms)

Some collectors require operator-supplied reference files in addition to
credentials. The [data inventory](data-distribution.md#operator-reference-inputs)
lists the local paths. Retain the publisher credits when configuring Savytskyi
Research to use those inputs.

The optional API Weekly news review reads a local feed cache. Keep feed items,
headlines and extracted observations in the operator's installation. Check the
publisher's terms before using or sharing feed material. [Seeking Alpha terms](https://about.seekingalpha.com/terms)


## Publishing the software

For source export checks, bundled reference provenance and binary notices, see
[Data inventory and distribution](data-distribution.md). Review rights separately
before sharing provider observations or derived results.

## Coverage limits

- Historical depth varies by provider. A live feed can build local history from the time it is enabled. Earlier order-book and options snapshots depend on archives you can access or recordings you already hold.
- Vintage-aware studies need evidence of when observations became available. Some releases have no usable vintage archive. Retrospective results can reflect revisions published after the period studied.
- Some integrations are manual, indirect or depend on an external process. Broker market data requires an appropriately subscribed read-only session. Depth replay requires compatible recordings. Access methods and available series can change upstream.
- A provider adapter is part of the application code. New integrations require a collector, configuration and tests.

## Local provider reference files

Use `config/comtrade.local.json` for authorized Comtrade reporter selections and `config/comtrade_partners.local.json` for the bilateral partner crosswalk. Use `config/portwatch_global.local.json` for your authorized port and chokepoint selection after recording the collection permission. Each collector loads its local file when present. Mount local configuration under `/app/config/` with a Compose override when running in a container.

## Order-book analytics

Historical analytics use sessions from your configured Depth Archive. Availability follows the archive’s verified publication timestamps.

Live crypto analytics use the configured Binance, Kraken and Hyperliquid depth streams. Live futures or equities require a compatible adapter, a depth subscription for the venue and product, and appropriate display and non-display entitlements. See [Market Depth](market-depth.md) for recording compatibility and replay behavior.

## Selective fundamentals feeds

| Dataset and official source | Collection and historical availability |
| --- | --- |
| EIA [Weekly Natural Gas Storage Report](https://www.eia.gov/naturalgas/storage/) | Working gas in Bcf from 2010 for East (R31), Midwest (R32), South Central (R33), Mountain (R34) and Pacific (R35). The collector runs on the published WNGSR calendar and retains API response receipts and a 400-day revision window. |
| EIA [Short-Term Energy Outlook](https://www.eia.gov/outlooks/steo/outlook.php) | Monthly archived workbooks from August 2004. The daily collector checks for new editions. Series coverage varies with workbook format. Target month, workbook release date, retrieval, raw checksum, cell classification and definition are retained. The Henry Hub path includes EIA forecast and estimate cells. Historical spot prices credited to Refinitiv are excluded from the new gas series. |
| EIA [Hourly Electric Grid Monitor / Form EIA-930](https://www.eia.gov/electricity/930-content/about.html) | Lower 48 natural gas-fired net generation, hour-ending UTC in MWh. The API series starts in January 2019. The daily poll revisits 14 days. Daily totals require 24 distinct UTC intervals ending from 01:00 through the following midnight. Rolling hourly averages require 90% coverage, and 7-day year-over-year comparisons use a 364-day offset to match weekdays. The current view uses revised observations. The API exposes no per-hour publication time. Reported gas consumption is a separate Bcf/d series. |
| EIA [Weekly Petroleum Status Report](https://www.eia.gov/petroleum/supply/weekly/) and [dated archive](https://www.eia.gov/petroleum/supply/weekly/archive/) | Weekly aggregate product supplied (WRPUPUS2), with API history from 1990. Dated tables also provide original stocks, crude flows, total product supplied and utilization. Dated editions are imported by hand, because EIA's robots.txt disallows automated access to the archive. QuantLab uses publisher edition dates and preserves separate retrieval evidence. Missing or ambiguous rows stay missing. |
| BEA [National Income and Product Accounts](https://apps.bea.gov/api/) | Real GDP and headline and core PCE price indices from NIPA. Set `BEA_API_KEY` using BEA registration. Original GDP and Personal Income and Outlays editions supply separate availability evidence. |
| BLS [time-series downloads](https://download.bls.gov/pub/time.series/) and [Public Data API](https://www.bls.gov/developers/) | Seasonally adjusted all-items and core CPI, nonfarm payrolls and civilian unemployment. Targeted flat files supply CPI and payrolls. The API supplies unemployment in bounded year windows. |
| Census Bureau [Economic Indicators Time Series](https://www.census.gov/data/developers/data-sets/economic-indicators.html) and [release calendar](https://www.census.gov/economic-indicators/calendar-listview.html) | Seasonally adjusted national retail sales, housing starts and permits, factory orders, business inventories and services revenue growth. Retained dated retail and housing releases carry their published precision. |
| DOL ETA [Weekly Claims Releases](https://oui.doleta.gov/unemploy/claims_arch.asp) | Initial claims, seasonally adjusted. The current chart uses the latest verified readings from retained releases. Historical cutoff reads use the original edition evidence. |
| Federal Reserve Board [H.4.1](https://www.federalreserve.gov/releases/h41/) and [IORB](https://www.federalreserve.gov/monetarypolicy/reserve-balances.htm) | Collect the Treasury General Account and reserve balances as Wednesday levels from the H.4.1 release XML. Collect IORB directly from the Board policy rates XML from July 2021. |
| Federal Reserve Board [H.15](https://www.federalreserve.gov/releases/h15/)  | Add DGS1MO, DGS6MO, DGS1, DGS3, DGS7 and DGS20 to the daily U.S. Treasury curve. History depends on tenor. The local T5YIFR replacement derives the 5-year forward inflation expectation from matched nominal and real 5- and 10-year yields. |
| New York Fed [cash SOFR](https://www.newyorkfed.org/markets/reference-rates/sofr) and [overnight reverse repo operations](https://www.newyorkfed.org/markets/desk-operations/reverse-repo) | Collect SOFR since April 2018 and overnight Treasury reverse repo results since September 2013 directly from the Markets API. Store the accepted amount in billions of dollars and the published award rate in percent. SOFR can be corrected after first publication. [New York Fed Markets API](https://markets.newyorkfed.org/static/docs/markets-api.html) |
| CFTC [Traders in Financial Futures, futures only](https://publicreportinghub.cftc.gov/d/gpe5-46if) | [COT schedule](cot-calendar.md) for equity-index ES (13874A), NQ (209742) and RTY (239742) positions by trader group. The collector reuses the already retained 2006–2016 baseline and later annual ZIPs. Position dates and release dates have different meanings. [CFTC historical ZIPs](https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalCompressed/index.htm) |
| CFTC [Bank Participation Reports](https://www.cftc.gov/MarketReports/BankParticipationReports/index.htm) | Monthly COMEX gold and silver futures and gross options. Calls and puts retain separate long and short counts. Check the linked report archive daily and retain original HTML by checksum. Report dates describe positions. First-seen time records local possession. The CFTC keeps the latest 25 monthly issues online. The recovered Lab futures files add four dates in 2024. [Report definitions](https://www.cftc.gov/MarketReports/BankParticipationReports/ExplanatoryNotes/index.htm) |

The WNGSR collector publishes validated series in the Energy catalog even during partial refreshes. Previous published readings remain for failed series. The job reports incomplete coverage and returns a failed aggregate status. To repair and republish existing storage snapshots
without contacting EIA, run `.venv/bin/python -m backend.collectors.eia.gas_weekly
--repair-only`. The repair follows the publisher code on each row, retains the
original collection clocks and archives the affected clean inputs separately
from the EIA response receipts.

### Census economic indicator access

Census EITS data queries require a registered, activated `CENSUS_API_KEY`. The
collector uses `marts` for advance retail sales, `resconst` for national housing
starts and permits at seasonally adjusted annual rates, `m3` for factory orders,
`mtis` for business inventories, and `qss` for services revenue growth. The MTIS
API and dictionary have different names (`mtis` and `mti-s-api.xml`).
[Census API keys](https://www.census.gov/data/developers/guidance/api-user-guide.API_Key.html),
[EITS dataset catalog](https://www.census.gov/data/developers/data-sets/economic-indicators.html),
[EITS parameter guide](https://www2.census.gov/data/api-documentation/EITS_API_User_Guide_Dec2020.pdf#page=30)

An HTTP 403 Cloudflare access block can affect keyed API requests and public
downloads. Such a response leaves key activation and validity undetermined.
The collector reports the access block and omits the keyed request URL and
denial body from its records. For help with authorized access, give Census
support the unkeyed endpoint, request timestamp and Cloudflare Ray ID.
[Census API support](https://www.census.gov/data/developers/guidance/api-user-guide.Help_%26_Contact_Us.html)

The Census bulk catalog lists MARTS, RESCONST, M3, MTIS and QSS ZIPs. Its
downloads and survey time-series files contain revised data. Dated MARTS and
New Residential Construction releases can supply historical evidence through
the existing vintage collector when the release date and printed observation
are verified. The housing report includes preliminary permits in Table 1 and
starts in Table 3. The housing schedule separates the joint release from the
later revised-permits release. The application marks transcribed dates as
tentative while the calendar feed is unavailable. Actuals require verified
release evidence.
[Bulk catalog](https://www.census.gov/econ_datasets/),
[retail archive](https://www.census.gov/retail/marts/historic_releases.html),
[construction archive](https://www.census.gov/construction/nrc/data/releases.html),
[retail calendar](https://www.census.gov/retail/release_schedule.html),
[construction and revised-permits calendar](https://www.census.gov/construction/soc/schedule.html)


- **EIA.** The API requires a free key, the publication archive requires no subscription, and the API terms permit automated retrieval, display and analysis. EIA-authored government data may be retained and reused in personal and commercial research, backtests, non-display processing and machine learning. Raw and derived public outputs and paid reports may use EIA-authored data with attribution and publication date. Exclude labeled third-party material, including underlying historical vendor prices from STEO workbook exports. Credit the U.S. Energy Information Administration and avoid implying endorsement. [API reference](https://www.eia.gov/opendata/documentation.php), [API terms](https://www.eia.gov/opendata/terms-of-service.php), [copyright and reuse](https://www.eia.gov/about/copyrights_reuse.php)
- **BEA and Board of Governors.** Their agency-authored data are public domain unless indicated otherwise. Personal and commercial local retention, automated use, derived analytics, backtesting, machine learning and non-display use of those agency data are allowed, as are publication and commercial reports with source credit. Exclude third-party and logo exceptions. [BEA copyright](https://www.bea.gov/help/faq/147), [Board disclaimer](https://www.federalreserve.gov/disclaimer.htm)
- **FRED and ALFRED.** The St. Louis Fed terms require prior written consent for storage, caching, archiving or database incorporation of FRED content. A free API key, local-only storage and a public-domain underlying statistic do not grant that consent. Retained raw responses, normalized observations and vintage evidence stay under their existing access controls pending an operator custody decision. Preserve source, attribution and verified availability evidence. [FRED Services and API terms](https://fred.stlouisfed.org/legal/terms/)
- **Direct U.S. macro alternatives.** Use BEA NIPA for real GDP and headline/core PCE. Match the table, line, frequency and reference base to the existing series. Use the BEA Data Archive and dated releases for older estimates. Use the BLS Public Data API for CPI (including core CPI), household unemployment and establishment payrolls. BLS asks API users to cite their access date. Use dated CPI and Employment Situation releases to verify what was known at a historical cutoff. The current API downloads include revisions. [BEA API and terms](https://apps.bea.gov/api/), [BEA previously published PCE estimates](https://www.bea.gov/data/personal-consumption-expenditures-price-index), [BLS API terms](https://www.bls.gov/developers/termsOfService.htm), [BLS news release archive](https://www.bls.gov/bls/newsrels.htm)
- **Direct rates.** Prefer the Board's ongoing H.15 XML publication for a DGS10 replacement, with the original Board series code and percent units. The preformatted Board download is scheduled to retire March 31, 2027. Treasury's keyless XML feed supplies daily nominal and real par-yield curves, including the 10-year tenor. A Treasury feed should carry Treasury provenance, and its definitions and overlap must be verified before a switch. For policy series use Board target-range releases or the New York Fed for effective federal funds and SOFR. Collect verified release evidence separately from observation dates. [Board H.15 release and XML](https://www.federalreserve.gov/releases/h15/), [Board reuse policy](https://www.federalreserve.gov/disclaimer.htm), [Treasury XML](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed), [New York Fed markets API](https://markets.newyorkfed.org/static/docs/markets-api.html)
- **S&P 500.** The existing equities collector binds the Cboe SPX index to IBKR contract 416904. The CBOE Streaming Market Indexes subscription covers the underlying SPX index. Options or futures subscriptions alone do not include it. IBKR's API FAQ limits local retention to the subscriber's own account-related trading use under their signed agreements and excludes third-party access. Historical bars establish technical delivery, while account and exchange agreements govern retention. Use the existing collector with separate provenance if entitled. SPY and futures are different instruments. [FRED SP500 series notes](https://fred.stlouisfed.org/series/SP500), [IBKR subscriptions](https://www.interactivebrokers.com/docs/market-data/popular-market-data-subscriptions), [IBKR API usage and storage FAQ](https://www.interactivebrokers.com/docs/market-data/faq)
- **New York Fed.** Its reference rate terms provide for use and redistribution with the publisher notice and disclaimers and identify DTCC Solutions as an input licensor for SOFR. Use the published rate and operation statistics, preserve credit and the SOFR notice in displays and reports, and monitor corrections. Review the terms before hosting the data or distributing derived research commercially. The license for inputs used to calculate SOFR does not transfer to application operators. [NY Fed terms and SOFR notice](https://www.newyorkfed.org/privacy/termsofuse.html)
- **CFTC.** Public ZIPs, published BPR pages and the reporting portal require no paid subscription. CFTC government information is public domain. The published figures can be retrieved, retained, used for personal or commercial research, backtesting, non-display analytics and machine learning, and redistributed as raw or derived material. Acknowledge the CFTC and exclude protected third-party works. [CFTC data portal](https://www.cftc.gov/data), [web policy](https://www.cftc.gov/WebPolicy/index.htm)

### Sources pending rights or operational qualification

- **ECMWF / Open-Meteo.** Open-Meteo publishes data under CC BY 4.0 with source attribution and identification of modifications. Its free hosted API is limited to noncommercial use and has usage limits. Commercial hosted collection requires an appropriate subscription or separately qualified self-hosting and upstream model rights. ECMWF open data can be used commercially and redistributed with the applicable credit and notices. Qualification for Fundamental Lab's 2024 IFS cache depends on the exact product and access terms that applied when obtained. Leave it out of default collection, analytics and the public demo until confirmed. [Single Runs API](https://open-meteo.com/en/docs/single-runs-api), [Open-Meteo terms](https://open-meteo.com/en/terms), [ECMWF forecast access and terms](https://www.ecmwf.int/en/forecasts/access-forecasts/ordering)
- **Operational weather.** NOAA/NCEP GFS provides the original deterministic cycles at 00, 06, 12 and 18 UTC. The dashboard collects the 1° grid's six-hourly 2 m temperature field through hour 384 from NOAA Open Data Dissemination. It retains point values at 49 Lower 48 and D.C. climate-station locations and source receipts. The NOAA station normals and the existing daily observation collectors supply climatology and observed weather independently. Each edition comes directly from a dated operational model run. See [GFS gas weather collection and methodology](weather-forecasts.md). [NOAA/NODD GFS access and reuse](https://registry.opendata.aws/noaa-gfs-bdp-pds/)
- **Volatility indices.** VIX, OVX, VVIX, VIX9D, VIX3M, VIX6M, SKEW, VXN, RVX and GVZ use Cboe index data. MOVE uses ICE Data Indices. IBKR's API subscription supports entitled trading-related use and restricts external display, redistribution and creation of derived works. Separate vendor rights may be required for automated retention, backtesting, non-display use, machine learning, research distribution or paid reports. Provider listings and API contract support do not establish those rights. Keep these out of new default collection and distribution pending written terms for the intended use. [IBKR API market-data FAQ](https://www.interactivebrokers.com/docs/market-data/faq), [IBKR RVX subscription](https://www.interactivebrokers.com/support/faq/content/market-data-package-need-see-66010691), [Cboe historical index listings](https://www.cboe.com/tradable-products/vix/vix-historical-data), [Cboe market data policies](https://cdn.cboe.com/resources/membership/Market_Data_Policies.pdf), [MOVE](https://developer.ice.com/fixed-income-data-services/catalog/ice-data-indices-move-index), [ICE index terms](https://www.ice.com/publicdocs/IDI_-_Terms_and_Conditions_for_the_Index_Data_and_Custom_Index_Services.pdf)
- **ICE high-yield OAS, STLFSI4 and recession probabilities.** ICE’s OAS requires an entitled source. STLFSI4 is unavailable without an approved direct feed. Cboe volatility and other stress measures keep their separate definitions. Chauvet and Piger’s smoothed probabilities use information beyond the reference month. Keep them out of current and historical cutoff calculations unless the appropriate dated evidence and rights are established. [ICE index terms](https://www.ice.com/publicdocs/IDI_-_Terms_and_Conditions_for_the_Index_Data_and_Custom_Index_Services.pdf), [STLFSI4 definition](https://fred.stlouisfed.org/series/STLFSI4), [Piger’s release and methodology](https://jeremypiger.com/recession_probs_faq/)
- **Shiller / Yale.** The public workbook has CAPE and related historical inputs. Its download page provides no affirmative permission covering automated collection, retained editions, machine learning, public raw or derived redistribution or commercial research. The three Lab workbook editions remain outside the integration, repository and public demo pending clearance from the rights holders. [Robert Shiller online data](https://www.econ.yale.edu/~shiller/data.htm)

### COT archive corrections and withdrawals

COT downloads and migrated raw files use the existing content-addressed source snapshots in
`data/raw/cftc/snapshots/`. The collector compares observation keys by report date, report
kind and CFTC contract code or ICE market name. It accepts revised values on existing keys.
A missing key blocks publication and the saved candidate SHA-256 identifies the bytes to
review. A pending COT manifest names the accepted bytes so the next run can finish rebuilding
the DuckDB aggregate and annual file projections after an interruption.

When the publisher explicitly confirms a withdrawal, retain the notice with the existing
`backend.common.snapshots.capture` function and review the exact removed keys. In
`config/cot_withdrawals.json`, add an entry under the stream name (`cftc`, `cftc_combined`,
`cftc_fx_tff` or `ice`). The entry contains `archive` (the year as a string or `baseline`),
`sha256` (the candidate archive digest), `evidence_receipt` (the local snapshot receipt
path), and `rows`. Each row is an array containing a `code:<contract code>` or
`name:<market name>` identity, an ISO report date, and `futonly` or `combined`.
Rerun the affected collector with `--full` for a settled year or baseline.

## Restore provider settings

If `state/data_provider_settings.json` is invalid or unreadable, provider collection
is blocked and scheduler health reports the problem. The scheduler continues to
write heartbeats and keeps pending collection requests until settings are restored.

Keep a copy of the damaged file. Prepare a complete JSON object from a known-good
backup or reviewed operator settings. Include every explicit override, especially
providers set to `false`. From the installation directory, run the command with
the same runtime root and Python environment as the scheduler.

```sh
python -m backend.orchestration.provider_settings restore /path/to/verified-provider-settings.json
```

The command validates the replacement and installs it atomically under the same
lock as normal settings updates. It refuses to overwrite a valid settings file.
The scheduler picks up the restored settings on its next tick.
