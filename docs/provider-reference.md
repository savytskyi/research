# Provider reference

This inventory includes collection adapters, manual inputs and upstream references. An entry can describe a source used indirectly, such as a publisher cited in a release calendar. Start with the [data-source setup guide](data-sources.md). Review the applicable terms for your feed, account and intended use before collecting or sharing data. “Active” means a scheduled path exists. Switches, credentials, approvals and holds determine actual execution. Administration settings show the current verification state.

### accenture_ir — Accenture Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://newsroom.accenture.com/)

Citation only. No provider data collected by this link.

### aisstream — AISStream

Live Yanbu AIS and derived tanker activity. Integration in the repository: Separate rights-gated persistent stream.

Repository references include [backend/analytics/tanker_activity/stream.py](../backend/analytics/tanker_activity/stream.py), [config/tanker_activity.json](../config/tanker_activity.json), [config/russian_seaborne.json](../config/russian_seaborne.json).

Scheduled source IDs are `tanker_activity`.

[Official provider reference](https://aisstream.io/)

AISStream announced that the free WebSocket stream ends on 31 December 2026. Its public API documentation is insufficient evidence of permission to archive positions, replay tracks or use them commercially.

### alfred — ALFRED (St. Louis Fed)

Retired API; historical provenance.

[Official website](https://alfred.stlouisfed.org/)

Historical provenance only. No active collection or bundled history.

### publisher_vintages — Macro publisher vintages

Retained original releases and Philadelphia Fed research snapshots. Scheduled source IDs are `publisher_vintages` and `publisher_rates`.

`ALLOWED_WITH_CONDITIONS`. Review the retained datasets, intended research use and attribution in the [publisher vintage inventory](publisher-vintages.md).

### api_weekly — American Petroleum Institute

Weekly U.S. petroleum stocks and reported changes. Integration in the repository: Manual entry and optional licensed/news evidence.

Scheduled source IDs are `api_weekly`.

`PERMISSION_REQUIRED`. Checked 2026-12-12. Subscription / Contact sales / custom quote. The repository supports manually entered Weekly Statistical Bulletin figures and a separate news review. Confirm rights to use the original subscribed report, structured observations, derived summaries and history in each audience.

[Official provider reference](https://www.api.org/products-and-services/statistics)

WSB is a subscription product via LSEG or ICE. Check subscriber rights for private entry, history and calculations. Independently licensed news and manual observations require their own provenance.

[Official evidence · WSB subscription](https://www.api.org/energy-insights/statistics/wsb)

### apple_ir — Apple Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://investor.apple.com/)

Citation only. No provider data collected by this link.

### australia_energy — Australia DCCEEW

Petroleum production and stocks; reported IEA cover. Integration in the repository: Scheduled XLSX.

Repository references include [backend/collectors/official_inventories/sync.py](../backend/collectors/official_inventories/sync.py), [backend/markets/energy/inventories.py](../backend/markets/energy/inventories.py), [config/recovery.json](../config/recovery.json).

Scheduled source IDs are `australia`.

`PUBLIC_WITH_CONDITIONS`. Checked 2026-12-12. Free public releases. Commonwealth-owned Australian Petroleum Statistics material is CC BY 4.0 unless otherwise marked. Credit the Commonwealth, identify changes, and exclude the coat of arms and third-party material.

[Official provider reference](https://www.energy.gov.au/copyright)

Credit source, link license and indicate changes. Commonwealth workbook. Check edition exceptions and third-party contributions.

[Official evidence · CC BY 4.0](https://www.energy.gov.au/copyright)

### abs — Australian Bureau of Statistics

Labour, CPI and GDP release calendars. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.abs.gov.au/website-privacy-copyright-and-disclaimer)

Credit source, link license and indicate changes. ABS calendar. Exclude marked content and third-party rights.

[Official evidence · CC BY 4.0](https://www.abs.gov.au/website-privacy-copyright-and-disclaimer)

### baker_hughes — Baker Hughes

North America and international rig counts. Integration in the repository: Official workbook manual import; historical AOGR provenance.

Repository references include [backend/collectors/rigs/baker_hughes_north_america.py](../backend/collectors/rigs/baker_hughes_north_america.py), [config/catalysts.json](../config/catalysts.json).

Scheduled source IDs are `baker_hughes`.

[Official provider reference](https://rigcount.bakerhughes.com/)

Public Rig Count site FAQ allows use including downloads with Baker Hughes and site credit subject to site terms. Databricks material has a separate restrictive notice. Confirm bulk template and research product scope.

[Official evidence · Can I use Baker Hughes rig count data; Databricks Access and Use Notice §§1–2](https://rigcount.bakerhughes.com/rig-count-faqs)

### bis — Bank for International Settlements

Policy rates, credit, liquidity and banking series. Integration in the repository: Scheduled SDMX.

Repository references include [backend/markets/macro_market/liquidity.py](../backend/markets/macro_market/liquidity.py), [backend/markets/macro_market/data.py](../backend/markets/macro_market/data.py).

Scheduled source IDs are `bis`.

[Official provider reference](https://www.bis.org/terms_conditions.htm), [Portal](https://data.bis.org/)

Cite BIS, disclose unofficial translations and avoid implied endorsement. Inclusion in commercial products must not result in any additional charge. Use current API versions within its access restrictions.

[Official evidence · Terms of permitted use of BIS statistics; BIS data for developers](https://data.bis.org/help/legal)

### boc — Bank of Canada

Policy-announcement calendar. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.bankofcanada.ca/terms/)

Bank permits use and copying with attribution, accuracy and change disclosure subject to exclusions. No specific automated calendar grant identified.

[Official evidence · §§1–2](https://www.bankofcanada.ca/terms/)

### boe — Bank of England

Monetary Policy Committee dates and related policy references. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.bankofengland.co.uk/legal)

MPC calendar is ordinary web content for personal or internal noncommercial use. Do not apply the statistical database OGL to these pages. Confirm automated capture.

[Official evidence · Copyright and Database](https://www.bankofengland.co.uk/legal)

### boj — Bank of Japan

Monetary-policy meeting calendar. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.boj.or.jp/en/about/copyright.htm)

Credit BOJ for noncommercial copying of meeting dates. Commercial copies and third-party or image content excluded. HTML automation unspecified.

[Official evidence · Copyright i–iii](https://www.boj.or.jp/en/copyright.htm)

### barentswatch — BarentsWatch / Norwegian Coastal Administration

Historical Norwegian AIS tracks and tanker movements. Integration in the repository: Optional OAuth-backed analysis.

Repository references include [backend/analytics/russian_seaborne/norway.py](../backend/analytics/russian_seaborne/norway.py), [config/russian_seaborne.json](../config/russian_seaborne.json).

[Official provider reference](https://developer.barentswatch.no/docs/AIS/historic-ais-api/)

Credit publisher, identify changes and respect service limits. Only open historical AIS under the registered service. Check coverage, vessel privacy and exclusions.

[Official evidence · NLOD](https://www.barentswatch.no/en/articles/open-data-via-barentswatch/)

### binance — Binance

Spot and USD/coin-margined derivatives candles; funding, open interest, basis and flow; order books and trade archives. Integration in the repository: Scheduled REST, public archives and optional live streams.

Repository references include [backend/markets/crypto/streams.py](../backend/markets/crypto/streams.py), [backend/markets/crypto/binance.py](../backend/markets/crypto/binance.py), [backend/markets/crypto/publisher_archive.py](../backend/markets/crypto/publisher_archive.py).

Scheduled source IDs are `binance`, `crypto_history`.

[Official provider reference](https://developers.binance.com/en/docs/products/spot/rest-api), [Archives](https://data.binance.vision/)

Reviewed 2026-12-24. Vision archives and derived series only. CC BY-NC-SA 4.0 plus supplemental terms. Version 1.1 allows personal trading on your own account with your own funds. Confirm separate live spot, futures and depth terms.

[Official evidence · Vision terms §§2–5](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md)

### bitstamp — Bitstamp

Optional public spot listings and Level 2 order books. Available when an active subscription requests Bitstamp and the provider switch permits collection.

[Official provider reference](https://www.bitstamp.net/api/)

Reviewed 2026-12-24. The API documentation directs commercial users to a Data License Agreement. The general terms could not be opened, and personal storage is not addressed.

[Official evidence · Commercial Use of Bitstamp's Exchange Data](https://www.bitstamp.net/api/)

### coinbase — Coinbase Exchange

Optional public spot product metadata and batched Level 2 updates. Native USD and USDC product states are tracked separately.

[Official provider reference](https://docs.cdp.coinbase.com/exchange/)

Reviewed 2026-12-24. The terms page refused a direct read. Search extracts limit use to personal or research purposes, and bar supplying raw or derived data to third parties, creating indices and training AI models without consent. Read the current terms before enabling a listing.

[Official evidence · Market Data Terms](https://www.coinbase.com/legal/market_data)

### okx — OKX

Optional public spot instrument metadata and sequence-validated Level 2 order books. The configured venue and provider switch govern collection.

[Official provider reference](https://www.okx.com/docs-v5/en/)

Reviewed 2026-12-24. API Agreement §9.4 also binds users without a key. It licenses market data for personal, non-commercial trading and account management. Redistribution, display to third parties and competing data products need consent. It does not mention research or a retention period. The configured openapi.okx.com host does not serve US, AU and EU accounts.

[Official evidence · API Agreement §9.4](https://www.okx.com/en-eu/help/okx-api-agreement)

### blackrock_ishares — BlackRock / iShares

Indirect or configuration/reference.

[Official website](https://www.ishares.com/)

Historical provenance only. No active collection or bundled history.

### blockchain_com — Blockchain.com

Bitcoin historical network charts. Integration in the repository: Scheduled public charts API.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://www.blockchain.com/explorer/api/charts_api)

API retrieval of public Bitcoin aggregates is covered within permitted use. Only purpose-limited storage is allowed. Confirm keyless Charts scope, site certification, full-history cache, trading and calculations. Never transfer an API key, program or provider content to users.

[Official evidence · API License §§1–6](https://www.blockchain.com/static/pdf/APITermsOfService_Dec-11-2026.pdf)

### blockchair — Blockchair

Blockchain network statistics. Integration in the repository: Scheduled public API.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://blockchair.com/api)

Public API limits identify capacity. Obtain the actual plan for persistent Ethereum blocks and statistics, private charts and trading analysis.

### depth_archive — User-supplied historical market depth

Historical Depth reads user-supplied Parquet, coverage and publication metadata. Users are responsible for obtaining the permissions required for capture, storage, replay, non-display processing, display and any redistribution of the data or derived outputs. Rights depend on the applicable source, vendor and exchange agreements. The application does not supply historical depth data. [Depth Archive import format](market-depth.md#depth-archive-import-format)

Generic archive input. Record the producer, exchange, entitlement and rights of each file. Some vendor agreements prohibit external copying, extraction, derivatives and third-party transfer, and replay permission does not establish an external-use grant.

### anp — Brazil Agência Nacional do Petróleo

Monthly crude production. Integration in the repository: Scheduled open-data CSV.

Repository references include [backend/collectors/official_production/sync.py](../backend/collectors/official_production/sync.py), [backend/collectors/official_production/parsers.py](../backend/collectors/official_production/parsers.py).

Scheduled source IDs are `official_production`.

[Official provider reference](https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos)

Production CSV under ANP dados-abertos. Machine-readable open data allow use and combination with credit. Check separately marked inputs.

[Official evidence · Decree 8777 Art. 2 III](https://www.planalto.gov.br/ccivil_03/_ato2015-2018/2016/decreto/d8777.htm)

### cer — Canada Energy Regulator

Monthly crude exports by destination. Integration in the repository: Scheduled CSV.

Repository references include [backend/collectors/official_production/sync.py](../backend/collectors/official_production/sync.py).

Scheduled source IDs are `official_production`.

[Official provider reference](https://www.cer-rec.gc.ca/en/about/website-terms-conditions.html)

Monthly destination series under Open Government Licence Canada. Attribute CER and source. No endorsement. Confirm service limits for polling.

[Official evidence · Crude Oil – Exports, OGL Canada](https://open.canada.ca/data/en/dataset/0b7bf4b3-423a-45d0-a92b-e69be0b81ce4)

### cpc_pipeline — Caspian Pipeline Consortium

Pipeline and terminal disruption notices. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/monitoring/notices.py](../backend/collectors/monitoring/notices.py).

Scheduled source IDs are `official_notices`.

[Official provider reference](https://www.cpc.ru/)

Press index identifies the publisher. No grant located for recurring HTML capture and permanent event text. Exclude syndicated press.

### cboe — Cboe Global Markets

Cboe OVX and VIX. Retained FRED provenance, optional entitled broker integration and methodology references.

Repository references include [config/fred_series.json](../config/fred_series.json), [config/equities.json](../config/equities.json), [backend/markets/options/volatility/calculator.py](../backend/markets/options/volatility/calculator.py).

[Official provider reference](https://www.cboe.com/market_data_services/)

Clear the specific Cboe feed or index, use classification, recipient entitlement and hosted approval. IBKR and other distributors impose their own additional limitations.

[Official evidence · Display, Non-Display, Index products and Hosted Solutions](https://cdn.cboe.com/resources/membership/Market_Data_Policies.pdf)

### cme — CME Group (CME, CBOT, NYMEX, COMEX)

Futures and options quotes, curves and settlements via IBKR; exchange notices and research references. Integration in the repository: Indirect, with operator-supplied exchange evidence.

Repository references include [config/contract_prices.json](../config/contract_prices.json), [config/options.json](../config/options.json), [backend/markets/options/ibkr.py](../backend/markets/options/ibkr.py), [config/catalysts.json](../config/catalysts.json).

[Official provider reference](https://www.cmegroup.com/market-data/license-data/market-data-policy-education-center.html), [Fees](https://www.cmegroup.com/market-data/files/december-2026-market-data-fee-list.pdf), [Derived](https://www.cmegroup.com/market-data/browse-data/derived-data.html)

Subscriber, non-display and derived-product licenses are distinct. Clear the product, recipient, internal calculations and downstream uses. Standard data access supplies no public distribution grant.

[Official evidence · Derived Data Agreement §§2.1, 2.7–2.8](https://www.cmegroup.com/market-data/files/cme-derived-data-license-agreement.pdf)

### coin_metrics — Coin Metrics

Network activity, supply, fees, valuation and reference metrics. Integration in the repository: Scheduled Community API.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://docs.coinmetrics.io/getting-started), [Docs](https://docs.coinmetrics.io/getting-started), [Community archive license](https://github.com/coinmetrics/data/blob/master/README.md)

Verify Community status per metric. Flat files are CC BY-NC 4.0. No automatic extension of that version to all v4 response fields, reference markets or trading use.

[Official evidence · Community metric coverage](https://coverage.coinmetrics.io/asset-metrics/PriceUSD)

### coingecko — CoinGecko

Market caps, dominance and exchange/perpetual reference data. Integration in the repository: Scheduled public API.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://www.coingecko.com/en/api/pricing), [Licensing](https://www.coingecko.com/en/api/enterprise/data-license)

Temporary or paid active retention, attribution and display depend on plan. Raw distribution and access syndication require additional rights.

[Official evidence · Commercial versus custom licenses; Caching and storage](https://support.coingecko.com/articles/1043089972-what-are-the-differences-between-commercial-and-custom-licenses)

### copernicus — Copernicus Data Space Ecosystem

Sentinel scene metadata; cropped imagery previews. Integration in the repository: Scheduled STAC; optional OAuth for imagery.

Repository references include [backend/collectors/monitoring/copernicus_imagery.py](../backend/collectors/monitoring/copernicus_imagery.py), [backend/collectors/monitoring/copernicus.py](../backend/collectors/monitoring/copernicus.py).

Scheduled source IDs are `copernicus`.

[Official provider reference](https://cds.climate.copernicus.eu/licences/ec-sentinel), [Quotas](https://documentation.dataspace.copernicus.eu/Quotas.html)

Covered Sentinel products permit reproduction, distribution and adaptation. Retain the required credit and modifications. Service/process quotas and third-party layers remain separate.

[Official evidence · Permitted uses (a)–(e) and source attribution](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice)

### dma — Danish Maritime Authority

Local historical AIS import via --source dma (disabled in source permissions).

[Import paths](../backend/analytics/russian_seaborne/sync.py) · [Processing](../backend/analytics/tanker_activity/core.py)

Denmark offers historical files for download and analysis under its public sector information framework. Check archive retention, privacy, vessel identification, trading and commercial reuse before enabling imports. No Danish live feed is required.

[Official evidence · Historical AIS data](https://www.dma.dk/safety-at-sea/navigational-information/ais-data)

### defillama — DefiLlama

Protocol TVL, stablecoins, yields and perpetual DEX volume. Integration in the repository: Scheduled public APIs.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://api-docs.defillama.com/)

Reviewed 2026-12-24. Clause 8 permits programmatic access to the official public API, which this integration uses. Personal, non-commercial use is licensed. Reselling, republishing and commercial extraction need permission. The clause also bars copying "the materials" without saying how that applies to a private local history.

[Official evidence · §§7–8](https://defillama.com/terms)

### deribit — Deribit

Options chains, surfaces, volatility index, funding context. Integration in the repository: Scheduled REST; optional WebSocket.

Repository references include [backend/markets/crypto/options_live.py](../backend/markets/crypto/options_live.py).

Scheduled source IDs are `crypto_options`.

[Official provider reference](https://docs.deribit.com/), [Terms](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE)

API access and personal processing do not override the systematic extraction ban. Obtain signed approval for scheduled chains, trade backfill, DVOL and WebSocket recording. Confirm entity and retention terms.

[Official evidence · FZE §§2.10–11, 27.1(i), 46.2](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE)

### dydx — dYdX

Perpetual market data from chain indexer. Integration in the repository: Scheduled indexer.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://docs.dydx.xyz/)

Indexer reference describes v4 candles. No operator data grant found for historical storage and processing. Chain and trading interface licenses are separate.

### eog — Earth Observation Group / World Bank GGFR

Satellite gas flaring workbook and site context. Integration in the repository: Optional/discovered workbook, distributed by World Bank.

Repository references include `config/satellite_evidence.json`, [backend/collectors/monitoring/satellite_evidence.py](../backend/collectors/monitoring/satellite_evidence.py), [backend/collectors/world_bank/pink_sheet.py](../backend/collectors/world_bank/pink_sheet.py).

Scheduled source IDs are `flare_context`.

[Official provider reference](https://www.worldbank.org/en/programs/gasflaringreduction/global-flaring-data)

Credit NOAA, Payne Institute at Colorado School of Mines and World Bank/GFMR. Confirm catalog coverage of the specific 2012–25 individual-site workbook, automated discovery and third-party fields. Raw Nightfire inputs are separate.

[Official evidence · Global Gas Flaring Database, CC BY 4.0](https://datacatalog.worldbank.org/search/dataset/0037743/global-gas-flaring-database)

### energy_institute — Energy Institute

Statistical Review production, consumption and bilateral oil trade. Integration in the repository: Optional workbook, online discovery path.

Repository references include [backend/collectors/energy_institute/sync.py](../backend/collectors/energy_institute/sync.py), [backend/collectors/energy_institute/adapter.py](../backend/collectors/energy_institute/adapter.py), [config/recovery.json](../config/recovery.json).

Scheduled source IDs are `energy_institute`.

[Official provider reference](https://www.energyinst.org/statistical-review/resources-and-data-downloads)

2026 Statistical Review data may be used and replicated with year-specific credit. Check edition-specific materials, third-party notices and service access separately.

[Official evidence · 2026 user guide §6, Can I use your data?](https://www.energyinst.org/__data/assets/pdf_file/0005/1848245/2609-SR-USER-GUIDE31c.pdf#page=16)

### enterprise_sg — Enterprise Singapore / StatLink

Catalog/reference; source permissions required before new automation.

[Official website](https://statlink.enterprisesg.gov.sg/TermsOfUse.aspx)

Citation only. No provider data collected by this link.

### entsog — ENTSOG

Gas transmission flows, interconnections and capacity. Integration in the repository: Scheduled Transparency Platform API.

Repository references include [backend/collectors/entsog/client.py](../backend/collectors/entsog/client.py), [backend/collectors/entsog/adapter.py](../backend/collectors/entsog/adapter.py), `config/entsog.json`.

Scheduled source IDs are `entsog`.

[Official provider reference](https://transparency.entsog.eu/)

API downloads, storage and good-faith use allowed subject to manual limits and non-disruption. Preserve notices, cite ENTSOG TP, download date and platform URL, avoid endorsement and supply requested circulation figures.

[Official evidence · TP rev. 3 §§5.1–5.7](https://transparency.entsog.eu/pdf/TRA0394_20161115_ENTSOG_TP_Privacy_TC_of_Use_Rev_3.pdf)

### equasis — Equasis

Indirect or configuration/reference.

[Official website](https://www.equasis.org/EquasisWeb/Static/MOA/FAQ/faq.html)

Citation only. No provider data collected by this link.

### eurocontrol — EUROCONTROL

Daily European flight counts. Integration in the repository: Scheduled API.

Repository references include [backend/collectors/aviation/activity.py](../backend/collectors/aviation/activity.py).

Scheduled source IDs are `aviation_activity`.

[Official provider reference](https://ansperformance.eu/about/disclaimer/)

Attributed copying without financial gain. Written permission required for modifications. Confirm Data App API scope and aggregation before use.

[Official evidence · Copyright](https://ansperformance.eu/about/disclaimer/)

### ecb — European Central Bank

Monetary rates/liquidity and Governing Council dates/decisions. Integration in the repository: Scheduled SDMX and HTML.

Repository references include [backend/markets/macro_market/liquidity.py](../backend/markets/macro_market/liquidity.py), [backend/markets/macro_market/data.py](../backend/markets/macro_market/data.py), [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `ecb`, `macro_calendar`.

[Official provider reference](https://www.ecb.europa.eu/services/disclaimer/html/index.en.html), [API](https://data.ecb.europa.eu/help/api/overview)

Attribute the ECB and disclose changes. Paid publications must tell buyers before payment and each time they access ECB information that the source is available free. Clear applicable third-party copyright.

[Official evidence · Copyright, conditions 1–4](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html)

### eu_sanctions — European Union / EUR-Lex

Local EUR-Lex consolidated Annex XLII HTML import and optional list refresh (disabled in sanctions configuration).

[Import paths](../backend/analytics/russian_seaborne/sync.py) · [Processing](../backend/analytics/tanker_activity/sanctions.py)

EU-owned consolidated texts use CC BY 4.0. Attribute EUR-Lex and indicate changes. Check personal data and third-party material. The separate automated refresh needs transport clearance. Use the official dated consolidated text for manual screening.

[Official evidence · Copyright and reuse of consolidated texts](https://eur-lex.europa.eu/content/legal-notice/legal-notice.html)

### eurostat — Eurostat

Comext petroleum trade; oil balances/stocks and partner series; aviation totals and release calendar. Integration in the repository: Scheduled JSON-stat and Comext.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py), [backend/collectors/eurostat/adapter.py](../backend/collectors/eurostat/adapter.py), [backend/collectors/aviation/eurostat.py](../backend/collectors/aviation/eurostat.py).

Scheduled source IDs are `eurostat`, `petroleum_trade`, `aviation_activity`, `macro_calendar`.

[Official provider reference](https://ec.europa.eu/eurostat/help/copyright-notice), [API](https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access)

Commercial and noncommercial reuse of Eurostat statistics requires source credit. Check third-party and dataset exceptions and preserve access dates and change notices.

[Official evidence · General principles; Exceptions; How to cite](https://ec.europa.eu/eurostat/help/copyright-notice)

### fhwa — Federal Highway Administration

Indirect or configuration/reference.

[Official website](https://www.fhwa.dot.gov/policyinformation/travel_monitoring/tvt.cfm)

Citation only. No provider data collected by this link.

### chicago_fed — Federal Reserve Bank of Chicago

Indirect or configuration/reference.

[Official website](https://www.chicagofed.org/utilities/legal-notices)

Historical provenance only. No active collection or bundled history.

### nyfed — Federal Reserve Bank of New York

Direct daily Markets API collection for SOFR and overnight Treasury reverse
repo results. The Empire State Manufacturing Survey uses the publisher's
seasonally adjusted diffusion-index CSV. Scheduled source ID is `us_macro`.
Published reference rates are subject to the New York Fed's attribution and
disclaimer requirements. The SOFR methodology uses inputs licensed from DTCC
Solutions. The publisher's terms govern internal use and further distribution.

[New York Fed terms](https://www.newyorkfed.org/privacy/termsofuse.html),
[Markets API documentation](https://markets.newyorkfed.org/static/docs/markets-api.html).

Markets APIs expressly incorporate the site terms. Non-disruptive automated processing and personal or business copying allowed. Preserve credit, title, integrity, notices and downstream terms. Review specific rate exceptions.

[Official evidence · Content license and automated access](https://www.newyorkfed.org/privacy/termsofuse)

### philadelphia_fed — Federal Reserve Bank of Philadelphia

Manufacturing business outlook. No current collection of the survey index. Integration in the repository: Indirect or configuration/reference.

[Official provider reference](https://www.philadelphiafed.org/surveys-and-data/regional-economic-analysis/mbos)

Real-Time Data Set workbooks are supplied for research. Copyright caveat calls for owner permission on protected material. No specific automated archive or commercial grant located.

[Official evidence · Copyright](https://www.philadelphiafed.org/about-us/privacy-notice)

### fed — Federal Reserve Board

Direct collection from the H.15, H.10, H.4.1, H.6, H.8, G.17, SLOOS and policy
rate release XML archives. The FOMC target history and G.17 schedule and release
evidence come from Board HTML. Scheduled source IDs are `us_macro` and
`macro_calendar`. Cite the Board for covered material. Its site identifies
Board material as public domain unless otherwise indicated and directs users
to the owners of third-party exceptions.

[Board copyright policy](https://www.federalreserve.gov/disclaimer.htm),
[Release download guidance](https://www.federalreserve.gov/data/ddp-retirement-frequently-asked-questions.htm).

Board releases, H.10, H.15 and schedules. Credit the Board. Exclude marked third-party material. No express bot grant inferred.

[Official evidence · Public domain exceptions](https://www.federalreserve.gov/disclaimer.htm)

### us_treasury — U.S. Treasury

The `us_macro` job collects the official government par yield and real par
yield curves from annual CSVs and Treasury's historical CSV archive. These
public Treasury data supply the inputs to locally calculated spreads,
breakevens and forward inflation compensation. Retain Treasury attribution
and the native maturity labels.

[Treasury interest-rate definitions](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics/),
[Treasury archive](https://home.treasury.gov/interest-rates-data-csv-archive/).

US federal work rule, limited to US copyright. Treasury-produced yield curve CSV and archive data. Exclude third-party inputs.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### fmp — Financial Modeling Prep

Equity/ETF price history; economic calendar. Integration in the repository: Optional key or fallback.

Repository references include [backend/markets/macro_market/sync_calendar.py](../backend/markets/macro_market/sync_calendar.py), [backend/markets/equities/providers.py](../backend/markets/equities/providers.py), [backend/markets/equities/README.md](../backend/markets/equities/README.md).

Scheduled source IDs are `equity_market`, `macro_calendar`.

[Official provider reference](https://site.financialmodelingprep.com/developer/docs/pricing), [Terms](https://site.financialmodelingprep.com/terms-of-service), [Pricing](https://site.financialmodelingprep.com/pricing-plans)

Standard personal permission excludes investment, trading and professional use. A separate commercial or enterprise grant is needed for those uses. Clear storage and derived display explicitly, along with exchange riders.

[Official evidence · Terms §2 and Acceptable Data Use Policy §§1–3](https://site.financialmodelingprep.com/terms-of-service)

### finra — FINRA

Consolidated equity short interest. Integration in the repository: Equity ownership integration.

Repository references include [backend/markets/equities/ownership_sync.py](../backend/markets/equities/ownership_sync.py).

Scheduled source IDs are `equity_ownership`.

[Official provider reference](https://developer.finra.org/finra-api-terms-service)

Reviewed 2026-12-24. Off by default until you add a free Public Credential. The Equity Data terms allow non-commercial personal or professional use, derived data and free redistribution with attribution. §1.2 calls for access credentials.

[Official evidence · Specific Terms for Equity Data §§1.1–1.2 and 2.2–2.4](https://developer.finra.org/specific-terms-equity-data)

Contact: [FINRA developer support](https://developer.finra.org/support).

### digitraffic — Fintraffic Digitraffic

Baltic vessel positions and metadata. Integration in the repository: Optional/supplemental AIS.

Repository references include [backend/analytics/russian_seaborne/ais.py](../backend/analytics/russian_seaborne/ais.py), [config/russian_seaborne.json](../config/russian_seaborne.json).

[Official provider reference](https://www.digitraffic.fi/en/marine-traffic/)

Credit source, link license and indicate changes. Finite Finnish AIS coverage. Include Fintraffic and retrieval time.

[Official evidence · CC BY 4.0](https://www.digitraffic.fi/en/terms-of-service/)

### fred — FRED (St. Louis Fed)

Retired API; legacy storage reads and reference links.

[Official website](https://fred.stlouisfed.org/)

Historical provenance only. No active collection or bundled history.

### ftse_russell — FTSE Russell (LSEG)

Russell 2000 index via broker/vendor. Integration in the repository: Indirect.

Repository references include [config/equities.json](../config/equities.json).

`PERMISSION_REQUIRED`. Checked 2026-12-12. Contact sales / custom quote. Clear the exact benchmark or feed with the owner and distribution vendor. Request coverage for delayed, historical and derived use, public display, caching and exports as separate rights. The repository has no recorded grant for those uses.

[Official provider reference](https://www.lseg.com/en/ftse-russell)

### foiz — Fujairah Oil Industry Zone

Catalog/reference; restricted upstream S&P Global data may apply.

[Official website](https://foiz.gov.ae/copyright/)

Citation only. No provider data collected by this link.

### gie — Gas Infrastructure Europe

AGSI underground gas inventories; ALSI LNG terminal stocks, sendout and receipts. Integration in the repository: Scheduled API when configured.

Scheduled source IDs are `gie`.

[Official provider reference](https://agsi.gie.eu/)

GIE permits reuse with source credit. Register an individual API key and respect fair use. No explicit perpetual archive, trading or post-account grant located. IIP conditions alone do not govern these platforms.

[Official evidence · AGSI and ALSI transparency statement](https://www.gie.eu/wp-content/uploads/filr/7928/GIE_Transparency2023.pdf#page=3)

### gacc — General Administration of Customs of China

Oil and product trade monthly tables. Integration in the repository: Scheduled reports/HTML; access can be interrupted.

Repository references include [backend/collectors/gacc/parser.py](../backend/collectors/gacc/parser.py), [backend/analytics/inventory_intel/china_balance.py](../backend/analytics/inventory_intel/china_balance.py), [config/recovery.json](../config/recovery.json).

Scheduled source IDs are `gacc`.

[Official provider reference](http://english.customs.gov.cn/statics/report/monthly.html)

Monthly statistics page and access interruptions do not establish scripted HTML, file retention or normalized history rights. Ask Customs for an approved export.

### gfw — Global Fishing Watch

AIS vessel events, apparent effort and shipping activity. Integration in the repository: Scheduled token; optional regional collector.

Repository references include [backend/markets/energy/shipping.py](../backend/markets/energy/shipping.py), [backend/collectors/monitoring/gfw.py](../backend/collectors/monitoring/gfw.py), [backend/analytics/russian_seaborne/prepare.py](../backend/analytics/russian_seaborne/prepare.py).

Scheduled source IDs are `gfw`, `gfw_shipping`.

[Official provider reference](https://globalfishingwatch.org/our-apis/documentation/docs/license-rate-limits), [Tokens](https://globalfishingwatch.org/our-apis/documentation/docs/authentication)

API CC BY-NC 4.0, with attribution, mission and use limits. Registration asks users to represent an organisation that supports sustainable ocean use. Commercial internal use requires a separate license. Verify product-specific terms and AIS redistribution limits.

[Official evidence · Usage and API licensing; commercial-use FAQ](https://globalfishingwatch.org/our-apis/documentation/docs/license-rate-limits)

### hermes — Hermes local feed/inbox

Research news developments and candidates for manual API weekly review. Integration in the repository: Separate importer and local RSS-cache reader.

Repository references include [backend/analytics/market_intelligence/hermes.py](../backend/analytics/market_intelligence/hermes.py), [backend/collectors/api_weekly/news.py](../backend/collectors/api_weekly/news.py).

[Official provider reference](https://about.seekingalpha.com/terms)

Local cache provenance varies. Check RSS, social and article agreements by item before copying, classifying or retaining text.

### hyperliquid — Hyperliquid

Spot/perpetual candles, funding, open interest and books/trades. Integration in the repository: Scheduled REST and live streams.

Repository references include [backend/markets/crypto/streams.py](../backend/markets/crypto/streams.py), [backend/markets/crypto/hyperliquid.py](../backend/markets/crypto/hyperliquid.py).

Scheduled source IDs are `hyperliquid`, `crypto_history`.

[Official provider reference](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api), [Limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits)

Provider explicitly allows recording additional API history. Respect rate limits. S3 requester-pays is separate. Trading use, company rights and external supply remain unresolved.

[Official evidence · Historical data](https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data)

### portwatch — IMF / Oxford PortWatch via Esri

Daily port and chokepoint AIS calls, capacity and estimated trade. Integration in the repository: Optional scheduled collection with a local permission record.

Repository references include [backend/collectors/monitoring/portwatch_global.py](../backend/collectors/monitoring/portwatch_global.py), [backend/collectors/monitoring/portwatch.py](../backend/collectors/monitoring/portwatch.py), [backend/analytics/russian_seaborne/prepare.py](../backend/analytics/russian_seaborne/prepare.py).

Scheduled source IDs are `portwatch`.

[Official provider reference](https://www.imf.org/en/About/copyright-and-terms)

All five ArcGIS items refer to IMF terms. Written automated history clearance required for this collector, plus GDACS review for disruptions. A personal-use declaration cannot enable capture.

[Official evidence · Prohibitions and Restrictions](https://www.imf.org/en/about/copyright-and-terms)

### india_dgcis — India DGCIS / TradeStat

Monthly petroleum HS trade and national partner statistics. Integration in the repository: Scheduled MEIDB HTML/queries.

Repository references include [backend/collectors/petroleum_trade/national.py](../backend/collectors/petroleum_trade/national.py), [backend/collectors/comtrade/adapter.py](../backend/collectors/comtrade/adapter.py), `config/bilateral_trade.json`.

Scheduled source IDs are `petroleum_trade`.

[Official provider reference](https://tradestat.commerce.gov.in/meidb/region_wise_import)

TradeStat provides an interactive MEIDB form. No terms located for automated submissions, bulk history or derived trade tables. Seek a licensed extract.

### ppac — India Petroleum Planning & Analysis Cell

Oil production, refining, consumption and reports. Integration in the repository: Scheduled HTML/files.

Repository references include [backend/collectors/asian_oil/sources.py](../backend/collectors/asian_oil/sources.py).

Scheduled source IDs are `asian_oil`.

[Official provider reference](https://ppac.gov.in/terms-conditions)

Accurate credited reproduction allowed here but Website Policies require permission. Resolve the specific report and bulk route before enabling.

[Official evidence · Reproduction](https://ppac.gov.in/terms-conditions)

### insights_global — Insights Global / PJK

Reference only; licensed series not collected.

[Official website](https://www.insights-global.com/)

Citation only. No provider data collected by this link.

### ism — Institute for Supply Management

Manufacturing/services report schedules, releases and referenced indicators. Integration in the repository: Operator-maintained calendar and first-release evidence.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

Use operator-maintained evidence only when entitled. Review the actual report and calendar license and any historical scraped archive before reuse.

[Official evidence · Terms of Service](https://www.ismworld.org/footer/terms-of-use/)

### ibkr — Interactive Brokers

Futures settlements and curves; daily and intraday futures; equities, ETFs and indices; options quotes and Greeks; private account positions. Integration in the repository: Optional TWS/Gateway and remote ingest.

Repository references include [backend/markets/options/ibkr.py](../backend/markets/options/ibkr.py), [scripts/sync_options.py](../scripts/sync_options.py), [scripts/ibkr_sync.py](../scripts/ibkr_sync.py).

Scheduled source IDs are `options`, `commodity_options`, `ibkr_futures`, `ibkr_futures_history`, `ibkr_futures_intraday`, `ibkr_equities`, `equity_market`, `equity_options`.

[Official provider reference](https://www.interactivebrokers.com/docs/market-data/faq), [Pricing](https://portal.interactivebrokers.com/en/pricing/market-data-pricing.php), [Entitlements](https://www.interactivebrokers.com/docs/market-data/tws-data-vs-api-data)

Own-account trading-related use and confidential local storage during the agreement only. No third-party display or shared drives under the standard API grant. Account positions are private and CME, Cboe, OPRA and other exchange entitlements apply.

[Official evidence · FAQ 5–9; API Supplement §§1.1, 2.1.4, 5 and GFIS §§1, 3, 8.A](https://www.interactivebrokers.com/docs/market-data/faq)

### ice — Intercontinental Exchange / ICE Futures Europe

ICE Futures Europe COT; Brent and rates contracts via IBKR; benchmark constituents in other feeds. Integration in the repository: Scheduled COT; indirect quotes.

Repository references include [backend/collectors/cftc/_sync.py](../backend/collectors/cftc/_sync.py).

Scheduled source IDs are `ice_cot`.

[Official provider reference](https://www.ice.com/publicdocs/data/Market_Data_Vendor_Guide.pdf), [Licensing](https://www.ice.com/market-data), [Benchmarks](https://www.ice.com/iba/licensing/data-vendors-redistribution)

Reviewed 2026-12-24. Automated collection requires ICE's permission. The website terms prohibit robots and systematic retrieval into a database, and state no exception for the COT files. ICE describes these files as its own CFTC-style report, separate from the weekly position report that UK MAR 10.4 requires. A yearly CSV that you downloaded can be imported under Data Sources → Manual. Confirm with ICE that you may keep a compiled history.

Contact: marketregulation-europe@ice.com for the COT reports, or the licensed [ICE Data API and ICE Connect](https://developer.ice.com/fixed-income-data-services/catalog/ice-commitment-traders).

[Official evidence · Website terms and report 122](https://www.ice.com/privacy-security-center/terms-of-use)

### iea — International Energy Agency

Reference only; no OMR collector.

[Official website](https://www.iea.org/terms)

Citation only. No provider data collected by this link.

### internet_archive — Internet Archive

Historical snapshots of publisher reports for recovery and research. Integration in the repository: Archive/recovery; source rights survive archiving.

Repository references include [backend/collectors/jodi/vintages.py](../backend/collectors/jodi/vintages.py), `config/jodi_vintage_evidence.json`, `config/jodi_release_calendar.json`.

[Official provider reference](https://archive.org/about/terms.php)

Archive terms cannot license publisher works. Confirm recovery mechanism, original edition grant and availability evidence before restoring.

### iraq_somo — Iraq SOMO

Official oil marketing/operating notices. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/monitoring/notices.py](../backend/collectors/monitoring/notices.py).

Scheduled source IDs are `official_notices`.

[Official provider reference](https://www.somooil.gov.iq/)

Arabic news listing gives no identified permission for recurring extraction, evidence copies or derived notice histories. Request a licensed feed.

### japan_customs — Japan Customs

Petroleum HS imports/exports by partner. Integration in the repository: Scheduled downloadable tables.

Repository references include `config/bilateral_trade.json`.

Scheduled source IDs are `petroleum_trade`.

[Official provider reference](https://www.customs.go.jp/english/)

Credit Ministry of Finance for covered tables, note edits, retain third-party exceptions. Check e-Stat delivery separately.

[Official evidence · PDL 1.0](https://www.customs.go.jp/copyright_e.htm)

### meti — Japan METI / ANRE via e-Stat

Petroleum production, throughput, demand, inventories and stock-cover reports. Integration in the repository: Scheduled HTML and workbooks.

Repository references include [backend/markets/energy/inventories.py](../backend/markets/energy/inventories.py), [backend/collectors/official_inventories/sync.py](../backend/collectors/official_inventories/sync.py), [backend/collectors/asian_oil/sources.py](../backend/collectors/asian_oil/sources.py).

Scheduled source IDs are `asian_oil`, `anre`.

[Official provider reference](https://www.e-stat.go.jp/en/terms-of-use)

Covered e-Stat contents permit commercial use with attribution and modification notes. Exclude third-party rights, logos and external API feeds with separate terms. Check the original ANRE workbook notice.

[Official evidence · Use rules ¶¶1–3; API exception](https://www.e-stat.go.jp/terms-of-use)

### jodi — Joint Organisations Data Initiative / IEF

Monthly oil supply, trade, demand and stocks; primary/secondary products; vintages. Integration in the repository: Scheduled CSV and archive tools.

Repository references include [backend/collectors/jodi/inventories.py](../backend/collectors/jodi/inventories.py), [backend/analytics/inventory_intel/china_balance.py](../backend/analytics/inventory_intel/china_balance.py), [backend/markets/energy/inventories.py](../backend/markets/energy/inventories.py).

Scheduled source IDs are `jodi`.

[Official provider reference](https://www.jodidata.org/terms-of-use.aspx)

Oil CSV history is offered for download. Registered REST access is separate. Confirm recurring scripted CSV capture, edition archives, analytics and Wayback recovery with IEF. No active gas collector identified.

[Official evidence · Intellectual Property and dataset downloads](https://www.jodidata.org/terms-of-use.aspx)

### petronet — KNOC / Petronet

Catalog/reference or operator evidence.

[Official website](https://www.petronet.co.kr/v4/htm/popup/footer_pop03.html)

Citation only. No provider data collected by this link.

### korea_customs — Korea Customs Service via data.go.kr

Monthly bilateral HS petroleum trade. Integration in the repository: Scheduled API when configured.

Repository references include [backend/collectors/petroleum_trade/national.py](../backend/collectors/petroleum_trade/national.py), `config/bilateral_trade.json`.

Scheduled source IDs are `petroleum_trade`.

[Official provider reference](https://www.data.go.kr/data/15100475/openapi.do)

Portal marks this specific HS by partner API unrestricted. Use approved service key and quota. Local cap 9,000/day. Does not cover unrelated UniPass products.

[Official evidence · KCS nitemtrade, 이용허락범위](https://www.data.go.kr/data/15100475/openapi.do)

### kraken — Kraken

Spot and derivatives bars/trades; funding and liquidity; option listings; bulk spot archives. Integration in the repository: Scheduled REST, archives and live streams.

Repository references include [backend/markets/crypto/streams.py](../backend/markets/crypto/streams.py), [backend/markets/crypto/kraken.py](../backend/markets/crypto/kraken.py), [backend/markets/crypto/publisher_archive.py](../backend/markets/crypto/publisher_archive.py).

Scheduled source IDs are `kraken`, `crypto_options`, `crypto_history`.

[Official provider reference](https://docs.kraken.com/api/), [Archives](https://support.kraken.com/articles/360047543791-downloadable-historical-market-data-time-and-sales)

Prior permission for non-personal commercial public endpoint use. Confirm applicable regional terms for systematic spot, futures, streams and persistent archive derivatives.

[Official evidence · API notices](https://docs-legacy.kraken.com/api/docs/guides/global-intro/#notices)

### libya_noc — Libya National Oil Corporation

Operating disruptions and production notices. Integration in the repository: Scheduled RSS.

Repository references include [backend/collectors/monitoring/notices.py](../backend/collectors/monitoring/notices.py).

Scheduled source IDs are `official_notices`.

[Official provider reference](https://noc.ly/)

Reviewed 2026-12-24. The site publishes terms of use, but the page and the feed refused automated requests, so the wording is not confirmed. Read the terms before republishing notices.

[Official evidence · Terms of Use](https://noc.ly/en/terms-of-use/)

### micron_ir — Micron Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://investors.micron.com/)

Citation only. No provider data collected by this link.

### microsoft_ir — Microsoft Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://www.microsoft.com/en-us/Investor/)

Citation only. No provider data collected by this link.

### mysteel — Mysteel / Longzhong

Weekly China commercial gasoline and diesel inventories. Integration in the repository: Scheduled reading of public web pages, through an open browser session when available.

Repository references include [backend/collectors/mysteel/_sync.py](../backend/collectors/mysteel/_sync.py), [backend/markets/energy/inventories.py](../backend/markets/energy/inventories.py), [config/inventory_intel.json](../config/inventory_intel.json).

Scheduled source IDs are `mysteel`.

`PERMISSION_REQUIRED`. Checked 2026-12-12. Contact sales / custom quote. The collector is off by default. Longzhong/Mysteel site access can require subscriber or authenticated browser access. Obtain consent for automated use, retention, republication and public charting. Existing browser and collection holds apply.

[Official provider reference](https://www.mysteel.net/)

Reviewed 2026-12-24. Automated collection requires authorization from Mysteel or a data access agreement. Clauses 5.3(f) and 5.3(g) of the terms bar automated gathering and extraction, including for personal use, and clause 6.3(a) bars storing pages on network-connected devices. The agreement should cover this collector's web access, saved pages and derived history. Mysteel also sells a data feed API, which this collector does not use.

Contact: inquiries@mysteel.com for permission, or globalsales@mysteel.com for the [data feed API](https://www.mysteel.net/products-services/data-products/).

[Official evidence · Terms §§5.3(f)–(g), 6.2–6.3](https://www.mysteel.net/terms-conditions/)

### firms — NASA FIRMS

VIIRS/MODIS hotspots; area records and availability. Integration in the repository: Scheduled API when configured.

Repository references include [backend/collectors/monitoring/satellite_evidence.py](../backend/collectors/monitoring/satellite_evidence.py).

Scheduled source IDs are `firms`.

[Official provider reference](https://firms.modaps.eosdis.nasa.gov/api/area/)

Open NASA products request the FIRMS citation and LANCE notices. Verify exact product and upstream sensor terms, API key/quota and current disclaimers.

[Official evidence · NASA Earthdata guidance on FIRMS data and imagery](https://forum.earthdata.nasa.gov/viewtopic.php?p=18042)

### nasdaq — Nasdaq / Nasdaq Indexes

Nasdaq index levels and listed securities via broker or vendor. Integration in the repository: Indirect; no direct Nasdaq API collector identified.

Repository references include [config/equities.json](../config/equities.json), [backend/markets/equities/README.md](../backend/markets/equities/README.md).

`PERMISSION_REQUIRED`. Checked 2026-12-12. Contact sales / custom quote. Clear the exact benchmark or feed with the owner and distribution vendor. Request coverage for delayed, historical and derived use, public display, caching and exports as separate rights. The repository has no recorded grant for those uses.

[Official provider reference](https://www.nasdaq.com/products/data/market-data-catalog)

### nber — National Bureau of Economic Research

Reference and indirect.

[Official website](https://www.nber.org/research/data/us-business-cycle-expansions-and-contractions)

Historical provenance only. No active collection or bundled history.

### nbs_china — National Bureau of Statistics of China

Crude output, throughput and product output; release calendars. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/asian_oil/sync.py](../backend/collectors/asian_oil/sync.py), [backend/collectors/asian_oil/sources.py](../backend/collectors/asian_oil/sources.py).

Scheduled source IDs are `asian_oil`, `macro_calendar`.

[Official provider reference](https://www.stats.gov.cn/english/nbs/200701/t20070104_59236.html)

Statistical download and use allowed with credit and good-faith quotation limits. Exclude marked, third-party and reprinted material. No automatic release-page archive clearance.

[Official evidence · Terms of Service](https://www.stats.gov.cn/english/nbs/200701/t20070104_59236.html)

### natural_earth — Natural Earth

Bundled land geometry for maps. Integration in the repository: Static asset; no runtime collector.

Repository references include [docs/data-distribution.md](../docs/data-distribution.md), [frontend/src/components/NgaMap.tsx](../frontend/src/components/NgaMap.tsx).

[Official provider reference](https://www.naturalearthdata.com/about/terms-of-use/)

Published Natural Earth map products are public domain, including commercial modification and redistribution. Preserve existing credit in the application.

[Official evidence · Terms of Use](https://www.naturalearthdata.com/about/terms-of-use/)

### nike_ir — Nike Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://investors.nike.com/)

Citation only. No provider data collected by this link.

### noaa — NOAA (NCEI, NHC, CPC and NOAA Digital Coast)

GHCN weather; operational NCEP GFS and NCEI station climate normals; cyclone advisories and tracks; degree days and climate outlooks; maritime context. Integration in the repository: Scheduled downloads and supplements.

Repository references include [backend/collectors/weather/sync.py](../backend/collectors/weather/sync.py), [backend/collectors/weather/supplemental.py](../backend/collectors/weather/supplemental.py), [backend/collectors/weather/adapter.py](../backend/collectors/weather/adapter.py).

Scheduled source IDs are `noaa_weather`, `noaa_gfs`, `gulf_disruptions`, `market_context`.

The public GFS bucket needs no account or key. Its NODD terms permit use and redistribution. Credit NOAA/NCEP, distinguish derived indices from original NOAA data, and avoid implied endorsement. [Dataset terms](https://registry.opendata.aws/noaa-gfs-bdp-pds/) · [Collector methodology](weather-forecasts.md)

[Official provider reference](https://www.noaa.gov/office-education/outreach-communication/faq)

Internally generated NOAA data can be CC0. Check product metadata for incoming data and keep the NOAA/NCEI source and dates. AWS is a GFS delivery mirror.

[Official evidence · Appendix E Cases 1 and 2](https://www.ncei.noaa.gov/sites/default/files/2025-04/NAO_212-15B-Data_Mgt_Handbook-2024-Oct-1_destinations_2025.pdf%23.pdf)

### sodir — Norwegian Offshore Directorate

Monthly oil production by field. Integration in the repository: Scheduled FactPages CSV.

Repository references include [backend/collectors/official_production/sync.py](../backend/collectors/official_production/sync.py).

Scheduled source IDs are `official_production`.

[Official provider reference](https://www.sodir.no/en/about-us/about-this-website/)

Credit publisher, identify changes and respect service limits. FactPages field production CSV. Third-party rights excluded.

[Official evidence · NLOD](https://factpages.sodir.no/)

### imf — International Monetary Fund

- Datasets: Quarterly National Economic Accounts and Primary Commodity Prices.
- Integration: opt-in direct SDMX with explicit bulk authority recorded in `IMF_MACRO_PERMISSION_REF` and approved datasets selected in `IMF_MACRO_ALLOWED_DATASETS`.
- Switch: `DATA_SOURCE_IMF_ENABLED` (off by default).

PCPS is named. Check QNEA source and third-party contributions. Preserve accurate IMF citations and label transformations. Full snapshots require explicit automated bulk clearance. Request any commercial reuse.

[Official evidence · Statistical Data and Prohibitions](https://www.imf.org/en/about/copyright-and-terms)

### oecd — OECD

Long-term benchmark yields, harmonised unemployment and amplitude-adjusted leading indicators. Integration in the repository: direct SDMX on the `oecd_macro` schedule.

OECD-owned public data can be used with attribution, subject to dataset and contributor exceptions. API use is subject to OECD limits and conditions.

[Official evidence · Data; APIs; Third-party content](https://www.oecd.org/en/about/terms-conditions.html)

### oilprice — OilPrice.com

Indirect or configuration/reference.

[Official website](https://oilprice.com/terms-and-conditions)

Citation only. No provider data collected by this link.

### opec — OPEC

Monthly Oil Market Report PDFs, country output, demand and supply forecasts and revisions. The operator obtains a report and uploads it for local parsing.

Repository references include [backend/collectors/opec/sync.py](../backend/collectors/opec/sync.py), [backend/collectors/opec/collector.py](../backend/collectors/opec/collector.py), [config/opec_sources.json](../config/opec_sources.json).

The `opec` source identifier remains for release, assessment and freshness metadata. No OPEC collection job is scheduled.

[Official provider reference](https://www.opec.org/terms-and-conditions.html)

**Full-copy permission required.** OPEC discovery and direct-file downloading have been removed. The offline upload retains one original through Data Recovery and stores extracted observations for charts. Legacy copies are retained. The report notice allows attributed noncommercial use of information and requires written permission for full reproduction or copying. The operator is responsible for rights covering storage and any commercial use or sharing. [Report notice](https://www.opec.org/assets/assetdb/momr-october-2026.pdf#page=2).

Full report copies require written permission. Credited noncommercial information use is narrower than database ingestion and transformation. Verify each edition and any third-party inputs.

[Official evidence · MOMR notice p. ii](https://www.opec.org/assets/assetdb/momr-november-2026.pdf#page=2)

### oracle_ir — Oracle Investor Relations

Equity earnings evidence or configuration; issuer-owned material.

[Official website](https://investor.oracle.com/)

Citation only. No provider data collected by this link.

### psmsl — Permanent Service for Mean Sea Level

Indirect or configuration/reference.

[Official website](https://psmsl.org/data/obtaining/)

Citation only. No provider data collected by this link.

### paj — Petroleum Association of Japan

Catalog/reference or operator evidence.

[Official website](https://stats.paj.gr.jp/en/guidelines)

Citation only. No provider data collected by this link.

### polymarket — Polymarket

Market discovery, odds history and order-book snapshots. Integration in the repository: Separate Market Intelligence service.

Repository references include [backend/analytics/market_intelligence/polymarket/collector.py](../backend/analytics/market_intelligence/polymarket/collector.py), [backend/analytics/market_intelligence/polymarket/client.py](../backend/analytics/market_intelligence/polymarket/client.py).

[Official provider reference](https://polymarket.com/tos), [Limits](https://docs.polymarket.com/quickstart/introduction/rate-limits)

Restrictions include extraction and API data for specified capital-market clients, affiliates and distributors absent agreement. Verify eligibility, retention and sending resolution text to classifiers.

[Official evidence · Prohibited activities and Data](https://polymarket.com/tos)

### pr_newswire — PR Newswire / Cision

Manually curated calendar links only.

[Official website](https://www.prnewswire.com/terms-of-use/)

Citation only. No provider data collected by this link.

### publicnode — PublicNode

Ethereum beacon-chain staking data. Integration in the repository: Scheduled public beacon endpoint.

Repository references include [backend/markets/crypto/research_providers.py](../backend/markets/crypto/research_providers.py).

Scheduled source IDs are `crypto_research`.

[Official provider reference](https://www.publicnode.com/)

Public RPC listing does not specify automated beacon archive, validator statistics retention or trading rights. Obtain applicable node terms or use an authorized node.

### qatar_caa — Qatar Civil Aviation Authority via Qatar Open Data

Monthly passengers and flight movements. Integration in the repository: Scheduled portal API.

Repository references include [backend/collectors/aviation/activity_sync.py](../backend/collectors/aviation/activity_sync.py), [backend/collectors/aviation/activity.py](../backend/collectors/aviation/activity.py).

Scheduled source IDs are `aviation_activity`.

[Official provider reference](https://www.data.gov.qa/)

Credit source, link license and indicate changes. Air traffic dataset. Adapter checks license_url before accepting data.

[Official evidence · CC BY 4.0](https://www.data.gov.qa/pages/license/annexes/)

### rba — Reserve Bank of Australia

Policy board calendar. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.rba.gov.au/copyright/)

Eligible RBA material is CC BY 4.0. Cash Rate and other financial data have specific terms and notices that must be checked for each observation and product.

[Official evidence · CC BY grant and excluded financial data; §§4–5](https://www.rba.gov.au/copyright/)

### sp_dji — S&P Dow Jones Indices

S&P 500 and Dow Jones index levels via broker/vendor. Integration in the repository: Indirect.

Repository references include [config/equities.json](../config/equities.json), [config/fred_series.json](../config/fred_series.json).

`PERMISSION_REQUIRED`. Checked 2026-12-12. Contact sales / custom quote. Clear the exact benchmark or feed with the owner and distribution vendor. Request coverage for delayed, historical and derived use, public display, caching and exports as separate rights. The repository has no recorded grant for those uses.

[Official provider reference](https://www.spglobal.com/spdji/en/licensing/)

### sp_commodity_insights — S&P Global Commodity Insights

Fujairah stocks attribution and benchmark dependencies. Integration in the repository: Indirect or configuration/reference.

`PERMISSION_REQUIRED`. Checked 2026-12-12. Contact sales / custom quote. Clear the exact benchmark or feed with the owner and distribution vendor. Request coverage for delayed, historical and derived use, public display, caching and exports as separate rights. The repository has no recorded grant for those uses.

[Official provider reference](https://www.spglobal.com/commodityinsights/en)

### aramco — Saudi Aramco

Company reports and official operational notices. Integration in the repository: Scheduled RSS and page evidence.

Repository references include [backend/collectors/monitoring/official_sources.py](../backend/collectors/monitoring/official_sources.py), `config/gfw_zones.json`, `config/nga_infrastructure.json`.

Scheduled source IDs are `aramco`.

[Official provider reference](https://www.aramco.com/)

Personal copies and limited attributed unchanged extracts. Recurring RSS and HTML evidence, SAMREF, transformations and commercial use need confirmation.

[Official evidence · Copyright](https://www.aramco.com/en/terms-and-conditions)

### saudi_moe — Saudi Ministry of Energy

Official energy announcements. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/monitoring/official_sources.py](../backend/collectors/monitoring/official_sources.py).

Scheduled source IDs are `aramco`.

[Official provider reference](https://www.moenergy.gov.sa/)

Ministry news is outside the identified national open-data catalog grant. No archive or recurrent HTML permission found. Confirm announcement-specific rights.

### saxo — Saxo OpenAPI

Listed options reference data and indicative quotes. The on-demand adapter uses option spaces and InfoPrices. It requires an authorized token, account context and reviewed root bindings. Availability depends on market-data entitlements. See the [options research setup](options-research.md#on-demand-option-chains).

Confirm OpenAPI permissions for instrument quotes, translated previews and retention. User authentication and account-specific entitlements apply.

[Official evidence · OpenAPI documentation; executed account and application terms required](https://www.developer.saxo/openapi)

### sec — SEC EDGAR

Submissions and XBRL facts; issuer releases and filings; 13F, Form 4, 13D/G; N-PORT holdings, transactions and flows. Integration in the repository: Scheduled HTTP; filings supplied by issuers and filers.

Repository references include [backend/markets/equities/etf_sync.py](../backend/markets/equities/etf_sync.py), [backend/markets/equities/research_sync.py](../backend/markets/equities/research_sync.py), [backend/markets/equities/ownership_sync.py](../backend/markets/equities/ownership_sync.py).

Scheduled source IDs are `equity_company_research`, `equity_ownership`, `equity_etfs`.

[Official provider reference](https://www.sec.gov/search-filings/edgar-application-programming-interfaces), [Access](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)

SEC FAQ allows reuse of public filings and government-created content. Use a declared client and stay within the 10 requests/second guidance. Clear independent privacy, logos and third-party rights before bulk republishing filing exhibits.

[Official evidence · Copyright; programmatic downloads and fair access](https://www.sec.gov/about/webmaster-frequently-asked-questions)

### seeking_alpha — Seeking Alpha

Market Currents headlines in operator's Hermes cache. Integration in the repository: Indirect RSS.

`PRIVATE_ONLY`. Checked 2026-12-12. Free limited RSS; subscription access separate. The configured Market Currents feed description limits its use to personal, noncommercial purposes. The application reads an operator-supplied cache. Republishing headlines or running a public historical feed needs clearance.

[Official provider reference](https://about.seekingalpha.com/terms)

### singstat — Singapore Department of Statistics

Air passenger and airport traffic tables. Integration in the repository: Scheduled Table Builder API.

Repository references include [backend/collectors/aviation/activity.py](../backend/collectors/aviation/activity.py).

Scheduled source IDs are `aviation_activity`.

[Official provider reference](https://data.gov.sg/open-data-licence)

Covered data and derived analyses may be used commercially and redistributed with dataset, source, access-date and license notice. Check additional downstream and third-party restrictions.

[Official evidence · Grant, limitations and attribution](https://data.gov.sg/open-data-licence)

### japan_statistics — Statistics Bureau of Japan

Labour release dates. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.stat.go.jp/english/info/riyou.html)

Covered content requires credit and edited-data notice. Verify exceptions and third-party rights.

[Official evidence · Public Data License v1.0; source citation](https://www.stat.go.jp/english/info/riyou.html)

### statcan — Statistics Canada

Oil production and inventories; air traffic; indicator release calendar. Integration in the repository: Scheduled WDS/CSV/HTML.

Repository references include [backend/collectors/official_inventories/sync.py](../backend/collectors/official_inventories/sync.py), [backend/collectors/aviation/activity.py](../backend/collectors/aviation/activity.py), [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `statcan`, `official_production`, `aviation_activity`, `macro_calendar`.

[Official provider reference](https://www.statcan.gc.ca/en/reference/licence)

Worldwide reuse and sale of eligible data or value-added products with accurate reproduction and source credit. Excludes uncovered third-party material.

[Official evidence · Licence Grant, Attribution, Exemptions](https://www.statcan.gc.ca/en/terms-conditions/open-licence)

### telegram — Telegram Bot API

Outbound options-sync failure notifications. Integration in the repository: Optional outbound delivery; no market-data ingestion.

Repository references include [backend/markets/options/sync_notifications.py](../backend/markets/options/sync_notifications.py).

`UNKNOWN`. Inventoried 2026-12-12. Exact license, commercial use, public display, retention, redistribution and plan limits remain unresolved. Contact sales / custom quote where the provider sells licensed access.

[Official provider reference](https://core.telegram.org/bots/api)

### aogr — The American Oil & Gas Reporter

Historical provenance only.

[Official website](https://www.aogr.com/web-exclusives/us-rig-count)

Historical provenance only. No active collection or bundled history.

### epdk — Türkiye EPDK

Monthly petroleum-market reports and trade by partner. Integration in the repository: Optional backfill and document parser.

Repository references include [backend/collectors/petroleum_trade/epdk.py](../backend/collectors/petroleum_trade/epdk.py), `config/bilateral_trade.json`.

Scheduled source IDs are `petroleum_trade`.

[Official provider reference](https://www.epdk.gov.tr/)

Monthly report index does not establish historical bulk PDF capture, parsing and storage rights. Verify each document and delivery channel.

### bea — U.S. Bureau of Economic Analysis

Release calendar and verified GDP and PCE publisher editions.

Repository references include [backend/markets/macro_market/sync_calendar.py](../backend/markets/macro_market/sync_calendar.py), [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.bea.gov/about/policies-and-information), [Copyright](https://www.bea.gov/help/faq/147)

BEA site information is public domain unless stated otherwise. Retain publisher and edition attribution.

[Official evidence · Reproduction FAQ](https://www.bea.gov/help/faq/145)

### bls — U.S. Bureau of Labor Statistics

Release calendar and verified CPI and employment publisher editions.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py), [backend/markets/macro_market/sync_calendar.py](../backend/markets/macro_market/sync_calendar.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.bls.gov/bls/linksite.htm), [Copyright](https://www.bls.gov/opub/copyright-information.htm)

The API terms require the BLS data and analysis disclaimer with uses of API data and request the access date. Use the registration-dependent quota and separately review non-BLS photographs and illustration rights.

[Official evidence · Secondary Use; Citing Data; Right to Limit](https://www.bls.gov/developers/termsOfService.htm)

### bsee — U.S. Bureau of Safety and Environmental Enforcement

Gulf storm shut-ins and offshore outage notices. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/gulf/core.py](../backend/collectors/gulf/core.py).

Scheduled source IDs are `gulf_disruptions`.

[Official provider reference](https://www.bsee.gov/)

BSEE-authored shut-in data only. Exclude marked third-party material. No express bot grant inferred.

[Official evidence · Public domain exceptions](https://www.bsee.gov/bsee/privacy-policy)

### bts — U.S. Bureau of Transportation Statistics

U.S. airline passengers, freight and movements. Integration in the repository: Scheduled Socrata API.

Repository references include [backend/collectors/aviation/bts.py](../backend/collectors/aviation/bts.py).

Scheduled source IDs are `bts`.

[Official provider reference](https://www.bts.gov/)

US federal work rule, limited to US copyright. BTS-origin Socrata observations only. Check source notes per indicator and platform throttling.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### census — U.S. Census Bureau

Petroleum imports and exports by commodity and partner; release calendar. Integration in the repository: retained archive inspection.

Repository references include [backend/collectors/petroleum_trade/sync.py](../backend/collectors/petroleum_trade/sync.py), [backend/collectors/petroleum_trade/prepare.py](../backend/collectors/petroleum_trade/prepare.py), [config/us_schedule_b.json](../config/us_schedule_b.json).

Scheduled source IDs are `census_trade`, `petroleum_trade`, `macro_calendar`.

[Official provider reference](https://www.census.gov/data/developers/guidance/api-user-guide.html)

API permits services for retrieval, display and analysis. Preserve the API non-endorsement notice and separate attribution for modified data. Respect privacy and request limits.

[Official evidence · Use; Attribution; Modification; Right to Limit](https://www.census.gov/data/developers/about/terms-of-service.html)

### cftc — U.S. Commodity Futures Trading Commission

Disaggregated futures-only and combined COT, currency and equity-index TFF, and COMEX gold and silver Bank Participation futures and gross options. Integration in the repository: Scheduled ZIP and public reporting.

Repository references include [backend/collectors/cftc/_sync.py](../backend/collectors/cftc/_sync.py), [backend/collectors/cftc/fx.py](../backend/collectors/cftc/fx.py), [config/catalysts.json](../config/catalysts.json).

Scheduled source IDs are `cftc_cot`, `cftc_cot_combined`, `cftc_fx`, `cftc_bank_participation`.

[Official provider reference](https://www.cftc.gov/WebPolicy/index.htm)

Applies to CFTC-produced COT, FX and bank-participation material with source credit. ICE rows in combined series require separate clearance.

[Official evidence · Copyright Policy](https://www.cftc.gov/WebPolicy/index.htm)

### dol — U.S. Department of Labor

Seasonally adjusted initial unemployment insurance claims from weekly ETA releases and the weekly claims release schedule. Integration in the repository: scheduled PDF evidence and HTML schedule. Dated releases are retained from 2020-12; earlier seasonally adjusted national history is not collected.

[Official provider reference](https://www.dol.gov/general/aboutdol/copyright)

ETA claims and calendar. Retain dated release provenance. Exclude marked third-party material. No express bot grant inferred.

[Official evidence · Public domain exceptions](https://www.dol.gov/general/aboutdol/copyright)

### eia — U.S. Energy Information Administration

Weekly petroleum balances and dated WPSR editions; dated WNGSR evidence, national and regional gas storage and monthly supply; EIA-930 hourly gas-fired generation; petroleum company imports and PSM; international energy balances; STEO editions and futures charts; spot benchmarks. Integration in the repository: Scheduled API and report downloads.

Repository references include [backend/markets/energy/adapters.py](../backend/markets/energy/adapters.py), [backend/collectors/steo/market.py](../backend/collectors/steo/market.py), [backend/collectors/eia/petroleum.py](../backend/collectors/eia/petroleum.py).

Scheduled source IDs are `eia_weekly`, `eia_wpsr_original`, `eia_wngsr_original`, `eia_gas_weekly`, `eia_930_gas_generation`, `eia_gas_monthly`, `pricing`, `eia_petroleum`, `steo`, `eia_international`.

[Official provider reference](https://www.eia.gov/about/copyrights_reuse.php), [API](https://www.eia.gov/opendata/documentation.php), [Registration](https://www.eia.gov/opendata/register.php)

EIA-authored data may be reused and distributed. Credit EIA and the publication date and clear third-party material separately. API use and keys are governed by the separate API terms.

[Official evidence · Public domain and use of EIA content; Protected materials](https://www.eia.gov/about/copyrights_reuse.php)

### usgs — U.S. Geological Survey

Minerals statistics and palladium supply workbook. Integration in the repository: Scheduled downloads.

Repository references include [backend/markets/metals/sync.py](../backend/markets/metals/sync.py).

Scheduled source IDs are `usgs_metals`.

[Official provider reference](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)

USGS-produced data are in the US public domain. Credit USGS, exclude third-party licensed content and retain the dataset edition.

[Official evidence · Copyrights and Credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)

### usitc — U.S. International Trade Commission

HTS commodity-code reference used in petroleum trade configuration. Integration in the repository: Indirect or configuration/reference.

Repository references include [config/petroleum_trade.json](../config/petroleum_trade.json).

[Official provider reference](https://hts.usitc.gov/)

US federal work rule, limited to US copyright. Selected statutory HTS lines and project mappings in petroleum_trade.json. See also 19 USC 1202.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### marad — U.S. Maritime Administration

Maritime security advisories. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/monitoring/notices.py](../backend/collectors/monitoring/notices.py).

Scheduled source IDs are `official_notices`.

[Official provider reference](https://www.maritime.dot.gov/msci-advisories)

US federal work rule, limited to US copyright. MARAD-authored advisories only. Foreign and industry notices need separate review.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### nga — U.S. National Geospatial-Intelligence Agency

Navigational warnings, maritime publications and security metadata. Integration in the repository: Scheduled API/HTML and archived notices.

Repository references include [backend/collectors/monitoring/nga_security.py](../backend/collectors/monitoring/nga_security.py), [backend/collectors/monitoring/nga.py](../backend/collectors/monitoring/nga.py).

Scheduled source IDs are `nga`.

[Official provider reference](https://msi.nga.mil/)

US federal work rule, limited to US copyright. US-authored safety notices only. No blanket grant for foreign notices, chart products or systematic MSI use.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### tsa — U.S. Transportation Security Administration

Daily checkpoint throughput. Integration in the repository: Scheduled HTML.

Repository references include [backend/analytics/market_context/sync.py](../backend/analytics/market_context/sync.py).

Scheduled source IDs are `market_context`.

[Official provider reference](https://www.tsa.gov/travel/passenger-volumes)

US federal work rule, limited to US copyright. TSA-produced passenger counts. No express HTML automation rule verified.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### treasury — U.S. Treasury Fiscal Data

U.S. government gold reserve. Integration in the repository: Scheduled public API.

Repository references include [backend/markets/metals/sync.py](../backend/markets/metals/sync.py).

Scheduled source IDs are `treasury_gold`.

[Official provider reference](https://fiscaldata.treasury.gov/api-documentation/)

Fiscal Service API permits copying, adaptation, redistribution and commercial use. Keyless API. Cite the dataset and release. This applies to Fiscal Data, with other Treasury products reviewed separately.

[Official evidence · License and Authorization](https://fiscaldata.treasury.gov/api-documentation/)

### ofac — U.S. Treasury OFAC

Vessel sanctions lists. Integration in the repository: Optional tanker enrichment.

Repository references include [config/russian_seaborne.json](../config/russian_seaborne.json), [config/tanker_activity.json](../config/tanker_activity.json).

[Official provider reference](https://ofac.treasury.gov/sanctions-list-service)

US federal work rule, limited to US copyright. OFAC-authored list entries only. Review third-party records and personal data.

[Official evidence · 17 USC §105](https://uscode.house.gov/us/usc/t17/s105/)

### desnz — UK DESNZ

Energy Trends petroleum production and stocks. Integration in the repository: Scheduled HTML and spreadsheet.

Repository references include [backend/collectors/official_production/sync.py](../backend/collectors/official_production/sync.py).

Scheduled source IDs are `desnz`, `official_production`.

`PUBLIC_WITH_CONDITIONS`. Checked 2026-12-12. Free public reports. Use Crown material marked under the Open Government Licence v3, acknowledge the source and link the licence, and honor third-party and other exclusions. Scope is the DESNZ Energy Trends material covered by the licence.

[Official provider reference](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)

Preserve attribution and identify changes. Energy Trends section 3 spreadsheets, except credited third-party works.

[Official evidence · Open Government Licence](https://www.gov.uk/help/terms-conditions)

### fcdo — UK FCDO Sanctions List

Sanctioned vessels. Integration in the repository: Optional tanker enrichment.

Repository references include [config/tanker_activity.json](../config/tanker_activity.json), [config/russian_seaborne.json](../config/russian_seaborne.json).

[Official provider reference](https://www.gov.uk/government/publications/the-uk-sanctions-list)

Preserve attribution and identify changes. UK Sanctions List only. Check CSV notices and separate personal data restrictions.

[Official evidence · Open Government Licence](https://www.gov.uk/government/publications/the-uk-sanctions-list)

### nsta — UK North Sea Transition Authority

UKCS monthly production by field. Integration in the repository: Scheduled ArcGIS service.

Repository references include [backend/collectors/official_production/sync.py](../backend/collectors/official_production/sync.py).

Scheduled source IDs are `official_production`.

[Official provider reference](https://www.nstauthority.co.uk/)

Accurate credited reuse of covered information. PPRS ArcGIS item dd38204275a04618ab7ddd00f87224e3 has no licenseInfo. Confirm application to service, submitted fields and bulk extraction.

[Official evidence · NSTA Open User Licence](https://www.nstauthority.co.uk/footer/terms-and-conditions/)

### ons — UK Office for National Statistics

Release timetable. Integration in the repository: Scheduled HTML.

Repository references include [backend/markets/macro_market/calendar_sources.py](../backend/markets/macro_market/calendar_sources.py).

Scheduled source IDs are `macro_calendar`.

[Official provider reference](https://www.ons.gov.uk/help/terms-conditions)

Most ONS content is OGL, including published feed and cache use. Credit Crown copyright and ONS. Check third-party items and non-OGL exceptions.

[Official evidence · Using ONS content; Copyright exemptions](https://www.ons.gov.uk/help/terms-conditions)

### ukmto — UKMTO / JMIC

Maritime security advisories and incident notices. Integration in the repository: Scheduled HTML.

Repository references include [backend/collectors/monitoring/notices.py](../backend/collectors/monitoring/notices.py).

Scheduled source IDs are `official_notices`.

[Official provider reference](https://www.ukmto.org/)

Preserve attribution and identify changes. Clause 20 covers UKMTO. Confirm JMIC authorship before retaining third-party notices.

[Official evidence · Open Government Licence](https://www.ukmto.org/terms-and-conditions)

### gdacs — UN / EU GDACS

Disaster and cyclone alerts and exposure context. Integration in the repository: Scheduled RSS/API.

Repository references include [backend/collectors/monitoring/satellite_evidence.py](../backend/collectors/monitoring/satellite_evidence.py).

Scheduled source IDs are `gdacs`.

[Official provider reference](https://www.gdacs.org/)

Check republication and upstream rights for hazards sourced from scientific and weather agencies. Preserve GDACS attribution and disclaimers and distinguish estimates from published observations.

[Official evidence · March 2025 terms, data sources and acknowledgements](https://www.gdacs.org/documents/2025/GDACS_Terms_of_use_Mar_25.pdf)

### comtrade — UN Statistics Division / UN Comtrade

HS bilateral oil/product and metals flows; reporter and partner lookups. Integration in the repository: Scheduled monthly/annual API and bounded backfills.

Repository references include [backend/collectors/gacc/analytics.py](../backend/collectors/gacc/analytics.py), [backend/collectors/comtrade/client.py](../backend/collectors/comtrade/client.py), [backend/collectors/comtrade/adapter.py](../backend/collectors/comtrade/adapter.py).

Scheduled source IDs are `comtrade`, `comtrade_backfill`, `comtrade_metals`.

[Official provider reference](https://uncomtrade.org/docs/policy-on-comtrade-data-use/), [Pricing](https://uncomtrade.org/docs/subscriptions/), [Redissemination](https://uncomtrade.org/docs/re-dissemination-of-data/)

Reviewed 2026-12-24. The data use policy directs users to the API for automated extraction and allows internal use without permission. Sharing the data outside needs permission, with limited exceptions. License §5 has general wording against automated downloading without permission, which the more specific policy appears to address. Preview is for quick views.

[Official evidence · Usage Agreement §§1, 5](https://comtrade.un.org/en/license-agreement)

### usda — USDA (FAS, NASS and OCE)

WASDE forecasts; PSD balances; crop progress, export sales and optional Quick Stats. Integration in the repository: Scheduled CSV/API with optional NASS API key.

Repository references include [backend/markets/agriculture/sync.py](../backend/markets/agriculture/sync.py), [backend/markets/agriculture/usda.py](../backend/markets/agriculture/usda.py), [backend/markets/agriculture/README.md](../backend/markets/agriculture/README.md).

Scheduled source IDs are `usda_agriculture`.

[Official provider reference](https://www.usda.gov/policies-and-links)

NASS-produced public-domain information may be downloaded and reproduced with source acknowledgment. Check FAS/OCE holdings and incorporated third-party inputs per dataset and keep optional NASS API keys private.

[Official evidence · NASS public-domain data and citation request; separate FAS/OCE datasets](https://www.nass.usda.gov/Data_and_Statistics/Citation_Request/)

### world_bank — World Bank

Macro/economic indicators; commodity monthly Pink Sheet benchmarks. Integration in the repository: Scheduled API and XLSX.

Repository references include [backend/collectors/monitoring/satellite_evidence.py](../backend/collectors/monitoring/satellite_evidence.py), [backend/collectors/world_bank/sync.py](../backend/collectors/world_bank/sync.py), [backend/collectors/world_bank/pink_sheet.py](../backend/collectors/world_bank/pink_sheet.py).

Scheduled source IDs are `world_bank`, `world_bank_pink_sheet`.

[Official provider reference](https://datacatalog.worldbank.org/public-licenses), [API](https://datahelpdesk.worldbank.org/knowledgebase/articles/889392)

CC BY 4.0 is the default for Bank-produced open data. Credit, indicate changes and verify every Pink Sheet or third-party series notice before redistribution.

[Official evidence · CC BY 4.0 and dataset-specific licenses](https://datacatalog.worldbank.org/public-licenses)

### x — X via Hermes

Geopolitical/news evidence, subject to operator feed configuration. Integration in the repository: Indirect only.

`UNKNOWN`. Inventoried 2026-12-12. Exact license, commercial use, public display, retention, redistribution and plan limits remain unresolved. Contact sales / custom quote where the provider sells licensed access.

[Official provider reference](https://x.com/en/tos)

### yahoo — Yahoo Finance

Equity/ETF/index historical bars. Integration in the repository: Unofficial fallback.

Repository references include [backend/markets/equities/providers.py](../backend/markets/equities/providers.py).

Scheduled source IDs are `equity_market`.

[Official provider reference](https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apitnc/index.html)

The unofficial chart endpoint requires authorization for automated collection. Commercial reuse and substitute archives are restricted. Upstream venue and index rights apply. The local permission reference is an operator declaration.

[Official evidence · Yahoo Terms §6 and Finance Additional Terms](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html)

### anthropic — Anthropic API

Model-generated Polymarket relevance and driver suggestions. Optional classifier sends market questions and resolution rules via SDK.

[Official website](https://www.anthropic.com/legal/commercial-terms)

Optional metered classifier. Customer input rights are required for Polymarket rules and prompts. Output terms and use policies apply and input license and privacy obligations survive.

[Official evidence · Sections A–D and F](https://www.anthropic.com/legal/commercial-terms)

### opra — Options Price Reporting Authority

Listed US equity options quotes. Upstream via broker feeds where entitled.

[Official website](https://www.opraplan.com/)

Current and historical definitions, professional status and upstream vendor rights matter. Some OPRA riders allow historical distribution, while IBKR separately prohibits redistribution of its API bars and quotes.

[Official evidence · Distribution Questionnaire; Hosted Solutions policy and Indirect Circuit Connection Rider](https://www.opraplan.com/access-quiz)

### caas — Civil Aviation Authority of Singapore

Changi Airport aircraft departures (M650031). Upstream publisher via SingStat Table Builder.

[Official website](https://www.caas.gov.sg/)

Use for the covered M650031 statistics via SingStat. Credit the dataset, publisher, access date and license. No third-party or personal data rights and no downstream sublicense beyond the grant.

[Official evidence · Grant, limitations and attribution](https://data.gov.sg/open-data-licence)

### reuters — Reuters via Kitco

Fixed link in earnings configuration.

[Official website](https://www.reuters.com/)

Citation only. No provider data collected by this link.

### statistics_estonia — Statistics Estonia

Fixed reference in petroleum trade configuration.

[Official website](https://www.stat.ee/en)

Citation only. No provider data collected by this link.

### apeda — India APEDA

Operator trade configuration references APEDA.

[Official website](https://apeda.gov.in/)

Citation only. No provider data collected by this link.

### crea — Centre for Research on Energy and Clean Air

Fixed shipping methodology reference.

[Official website](https://www.russiafossiltracker.com/methodology/)

Citation only. No provider data collected by this link.

### imo — International Maritime Organization

Fixed shipping methodology reference.

[Official website](https://www.imo.org/)

Citation only. No provider data collected by this link.

### world_gold_council — World Gold Council

Outbound link from metals research UI.

[Official website](https://www.gold.org/goldhub/data/gold-reserves-by-country)

Citation only. No provider data collected by this link.

### silver_institute — The Silver Institute

Outbound link from metals research UI.

[Official website](https://silverinstitute.org/all-world-silver-surveys-2025/)

Citation only. No provider data collected by this link.

### ecmwf — ECMWF

Prior project weather provenance; no enabled collector.

[Official website](https://www.ecmwf.int/en/forecasts/access-forecasts/ordering)

Historical provenance only. No active collection or bundled history.

### open_meteo — Open-Meteo

Weather source qualification documentation.

[Official website](https://open-meteo.com/en/terms)

Citation only. No provider data collected by this link.

### un_m49 — UN Statistics Division M49

Previous country compilation superseded by Unicode CLDR 48.

[Official website](https://unstats.un.org/unsd/methodology/m49/)

Former direct compilation replaced by a build from CLDR 48. UN website terms do not establish wholesale adaptation and redistribution rights.

### unicode_cldr — Unicode CLDR

config/countries.json and config/epdk_countries.json.

[Official website](https://unicode.org/reports/tr35/)

CLDR 48 territory codes, containment and names plus Turkish EPDK lookup. Preserve config/licenses/CLDR-48.txt and config/CLDR-LICENSE.txt.

[Official evidence · Unicode License v3](https://www.unicode.org/license.txt)
