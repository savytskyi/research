# Options research

Savytskyi Research collects and analyzes options across several asset-class sections. The shared domain in `backend/markets/options` gives the Options workspace a common contract identity and a way to use the site's existing data and broker infrastructure.

## Collection and storage

| Area | Existing implementation | Use in Options |
| --- | --- | --- |
| Instrument identity | The equity catalog in `backend/markets/equities/catalog.py` has stable listing IDs for stocks, ETFs and indices with provider-specific bindings. IBKR captures have detailed futures delivery identities. Crypto has exchange instrument identities and Deribit option specifications. | Reference the existing instrument IDs. For futures options, identify the individual delivery contract. Reuse the relevant catalog's lookup and provider bindings. |
| Equity chains and IV | `equities/option_chains.py` discovers stock and ETF chains, normalizes batch results and records snapshots, attempts and instrument settings in `equities.duckdb`. `equities/volatility.py` collects daily IBKR IV and compares it with session-aligned realized volatility. | Reuse the chain collector and its settings. The shared equity IV reader already reads the existing table directly, using the catalog binding and recorded collection time. |
| Futures chains and volatility | `options/ibkr.py`, `collector.py`, `discovery.py` and `values.py` handle contract details, quote batches and normalization. `options.duckdb` holds contracts, capture editions, quote observations and derived analytics. Existing services provide Black–76, IV/skew/term structure, variance and gamma calculations. | Use existing capture and analytical functions through adapters. The commodity variance strip has a narrow quote projection tailored to its midpoint quality rules. |
| Crypto chains and IV | `crypto/sync_options.py` and `crypto/options_live.py` capture Deribit data. `deribit.duckdb` stores specifications, chain observations, trades and ATM history. | Map the existing specifications and observations when the shared tools enable crypto contracts, including linear and inverse payout conventions. |
| Broker access and scheduling | The IBKR gateway provides read-only market-data connectivity, request timeouts, reconnects and subscription cleanup. Market-data locks and budgets coordinate the options, equity and history jobs. Scheduler lanes and provider settings already live in `backend/orchestration` and `config/`. | Use existing gateway, lane and provider settings for any live market-data work. Configure broker previews independently of the market-data feed and keep their execution path separate. |
| Web API and UI | Python option and equity query handlers serve the existing frontend server adapters. Published snapshots already support equity volatility and chain reads. The section registry, instrument selectors, equity chain table and charts, and commodities/crypto option components provide the frontend patterns. | Add endpoints through the existing server adapter pattern and use the registered sections in `frontend/src/sections`. Reuse the table, chart and filter components as the tools are implemented. |

## Shared contracts and capabilities

- `backend/markets/options/domain.py` defines references to existing underlyings, economic contract identity, provider mappings, quotes, Greeks, chains, strategy legs and candidates, and incremental broker margin. Contract identity includes listing venue and series, exchange-local expiration date, strike, right, multiplier, strike and quote currencies, exercise style, settlement method and currency, and deliverable terms. Use the exchange specification to establish the series and deliverable keys, including distinctions such as AM and PM settlement and adjusted or inverse payouts. A broker routing alias such as SMART belongs in adapter metadata.
- Map IBKR conIds and Saxo UICs with `ContractMapping`. An adapter needs evidence of the exact contract before returning a mapping. The existing `options/models.py` types describe IBKR capture data and preserve its wire and storage shapes. Missing or ambiguous terms can remain available in provider-specific capture views.
- `backend/markets/options/providers.py` defines separate capabilities for chain discovery, quotes, volatility history, exact contract resolution and preview-only margin estimation. Strategy generation and financial calculations take normalized values. A scan consumes market data and produces temporary candidates. Margin Comparison previews the complete candidate with independently selected brokers. Keep signed margin changes and the broker's reporting currency, and retain unavailable results as explicit outcomes.
- Store historical IV durably. `options/volatility/observations.py` defines daily series and observations, including source, method, tenor, series reference and verified availability. `options/volatility/history.py` uses the existing DuckDB storage layer to append editions and select the latest eligible edition per session at a given cutoff. A late capture or correction is visible from its verified availability onward. Implied volatility, realized volatility and volatility indices are distinct series.
- Keep existing equity, futures and Deribit history in its source tables. `equities/volatility_history.py` exposes the recorded IBKR equity series with an unspecified tenor. Its existing table retains one edition per session and binding, so a superseded value is unavailable through that reader. New normalized history sources can use the append-only table.
- Watchlists, scan configurations and presets can use durable preferences. Keep scan candidates and broker comparisons in memory, and keep the preview capability free of order submission.

The additive `options/volatility_history/0001_daily.sql` migration creates the history table in `options.duckdb`. Deployments apply it through the [storage update and restore procedure](storage.md#updates-and-restore). Include this migration in any rollback revision used after it has been applied.

## Options workspace

| Page | Available workflow |
| --- | --- |
| **Strategy Finder** | Screen 33 structures and two diagnostics using normalized chains, with optional theoretical capital and broker previews. |
| **Margin Comparison** | Select short puts or calls by expiration and delta, then compare preview estimates for the same priced contract and quantity. |
| **Volatility** | Review daily IV and RV, six lookbacks, series provenance and same-capture term structure. Manage the collection universe in Administration. |
| **Option Chains** | Inspect listed calls and puts with optional Greeks, open interest, volume and feed status. |

Existing asset-class routes serve commodity, equity and crypto analytics. Interactive scans reuse the Research instrument catalog and load equity watchlists. For US equities and ETFs outside the catalog, add a ticker on either scan page or save it from Equity Watchlists. The broker qualifies the listing when you scan. Saved settings and presets live in browser storage. Scan progress and results stream from Python, with the current page retaining completed rows until navigation or the next scan. Closing the page or cancelling ends collection. Wide IBKR queries may sample strikes near the underlying price and report partial coverage. Per-instrument bounds let you target specific strikes.

[CL options studies in QuantLab](#cl-options-indicators) test stored captures against exact-delivery futures outcomes.

## On-demand option chains

Use `new_scan()` from `backend.markets.options.research_chain` once per research scan and call `OptionChainScan.collect()` for each requested slice. A scan reuses listing discovery and exact-contract quotes across slices. It reports provider attempts and returns normalized contracts, broker references and quotes. A failed or partial quote request can still return the listed contracts. Missing values appear as `None` and in `OptionQuote.missing_fields`. Capture time, provider tick time when supplied, feed type, and known delay and indicative status travel with the quote. The scan does not persist quotes or candidates, and scheduled historical capture continues through its existing entry points.

For a bounded read-only check, choose a listed expiry and strike and run:

```sh
.venv/bin/python -m scripts.collect_option_chain etf ibkr-756733 2026-12-18 2026-12-18 \
  --provider ibkr --min-strike 600 --max-strike 600 --summary
```

The expiration window and strike bounds are inclusive. `--right` and `--series` can be repeated, and `--listings-only` skips quote collection. Use `--require-field` and `--max-quote-age` to express data needs. Quote age uses the provider tick timestamp. Check feed type and indicative status separately when selecting quotes for a strategy. `--fallback` tries an alternate provider in the requested order. If the preferred provider supplied listings, a fallback must cover those exact economic contracts. Quotes from different feeds are never combined in one result.

| Provider | Coverage and limits |
| --- | --- |
| IBKR | The adapter qualifies ordinary USD US stocks and ETFs and checks the standard OCC root, exact underlying conId, multiplier and option symbol. Reviewed exceptions include SPX AM and PM series and monthly NYMEX WTI (`LO`) options on an exact delivery. Use the existing equity catalog ID or a futures ID such as `CL:202702`. Market-data subscriptions determine bid, ask, last, model Greeks, volume and open interest. Rho is unavailable. The adapter shares the scheduled equity options client ID under the existing market-data lock. It yields to the options lane and releases the lock between bounded qualification and quote batches. |
| Saxo | The adapter searches and verifies standard US equity and ETF roots using Saxo reference data and batches indicative InfoPrices by asset type. Reviewed bindings cover exceptional roots. Bid, ask, last, delta, gamma, volume and open interest are optional. Provide verified normalization scales in the binding to enable IV, theta, vega or rho. Account entitlement and market state determine field availability. Single-option margin previews use a separate capability. Multi-leg previews and crypto chain collection are unavailable. |

Keep exceptional listing bindings in [the collection configuration](../config/option_collection.json) or its private runtime override, `config/option_collection.local.json`. Automatic US ticker scans encode the broker-qualified primary market in the series key, so another broker must identify the same market before a fallback or margin comparison can use the contract. Use reviewed terms for adjusted deliverables, index settlement conventions, and options on exact futures deliveries.

### Interactive Brokers setup

Enable socket clients and read-only API access in TWS or IB Gateway. Use the
broker session and market-data subscriptions for your chosen instruments. Set
`IBKR_HOST` explicitly for scheduled collection, even for a broker on the same
host. Set `IBKR_PORT` to the configured socket port (live defaults are 7496
for TWS and 4001 for Gateway). Use distinct client IDs for concurrent API clients.
From a native install, run `.venv/bin/python -m scripts.sync_options --job tws-check`
to check the read-only connection. With Compose, prefix that command with
`docker compose exec web` and use a broker address reachable from the container.
For capture permissions and margin previews, see [provider setup and rights](data-sources.md)
and [options margin](options-margin.md).

### Saxo authorization

In **Settings → Data Sources → Saxo OpenAPI**, enter your Saxo app key and click **Connect Saxo**. After you sign in, Saxo redirects you back to Data Sources. The dashboard saves the session privately and refreshes it as needed. Click **Reconnect Saxo** if the session expires.

New browser connections default to SIM. Set `SAXO_ENVIRONMENT=live` in the private runtime environment to connect a LIVE app. For a local dashboard, register `http://localhost/api/saxo/oauth/callback` for PKCE. The app includes the actual web port in its callback request. For a dashboard opened remotely, register its HTTPS callback ending in `/api/saxo/oauth/callback` with Saxo. Set `SAXO_REDIRECT_URI` only if you need to override the default callback. Confidential apps use `SAXO_API_SECRET` from the private runtime environment.

The runtime CLI remains available for unattended hosts with manual callback handling. Set `SAXO_API_KEY` and `SAXO_REDIRECT_URI` and run `.venv/bin/python -m backend.markets.options.saxo_auth`. A standalone `SAXO_ACCESS_TOKEN` is also supported.

Research discovers the account from the authorized session. If multiple eligible accounts remain, choose one with `SAXO_ACCOUNT_KEY`. Stock and ETF searches qualify the option root and exact linked underlying through Saxo's reference API. See [Saxo OAuth with PKCE](https://developer.saxobank.com/openapi/learn/oauth-authorization-code-grant-pkce), [Saxo option spaces](https://developer.saxobank.com/openapi/referencedocs/ref/v1/instruments/get__ref__contractoptionspaces_optionrootid), and [OCC equity specifications](https://www.theocc.com/clearance-and-settlement/clearing/equity-options-product-specifications).

Private ticker groups can be configured once in `config/options_scan_universes.local.json`. Each group has a `name`, a `tickers` list and an optional `etfs` list. Both scan pages expose the groups in the instrument picker. Catalog matches retain their stable listing IDs. Other eligible US tickers are qualified on demand.

## Strategy Finder backend

[Options strategy engine](options-strategy-engine.md) documents preset-based scans, supported payoff conventions and the Python entry points for the Strategy Finder interface.

## Implement a provider adapter

1. Implement `CollectionProvider` in [providers.py](../backend/markets/options/providers.py). Report discovery and quote fields through `capabilities`, return reviewed `ContractMapping` values from `discover_options`, and return `OptionQuote` observations for those exact mappings from `quote_options`. Supply timestamps, units and quote provenance. Leave unavailable fields empty.
2. Inject the adapter under its provider ID into `OptionChainScan`. Add a binding and register the adapter in `research_chain.new_scan` and the research catalog to expose it in the application. Use `ScanDeadline.remaining()` before requests, honor provider rate limits and release subscriptions after each batch.
3. Implement `VolatilityProvider` for historical series. Preserve methodology, tenor, units and the time when each observation became available. Implement `MarginEstimator` only if the broker offers a preview operation. Resolve the same economic contract and pass the same signed quantities and limit prices. Keep reporting currency and unavailable estimates explicit. Verify the preview transport with a synthetic client and omit any execution capability.

Strategy evaluation receives `OptionChain` and `ResearchContext`. To test an adapter, exercise those contracts with synthetic quotes and verify that the same economics result regardless of provider. The existing fixtures cover ambiguous listings, incompatible fallbacks, missing quotes and preview safety.

## CL options indicators

In QuantLab, open **CL options indicators** to set the capture date range and chronological holdout. The Options Volatility and Gamma pages link to the study. **Run and save** stores the aligned inputs, results, parameters and checksums in QuantLab's private report store. Replay uses those inputs and checks the result hash. The capture audit shows the run ID, completion cutoff, exact delivery, option expiry, comparable gamma coverage and price-window exclusions.

- Select the latest live full-chain request each settlement date that finished before the following window's Globex open. The capture's selected-futures roster determines the nearest delivery. Use one eligible expiry per family and horizon, ordered by expiry date then trading class, with the expiry strictly after the last outcome date. Windows require positive, internally consistent daily bars on that same delivery. Exclude windows that start on or span a session potentially affected by abbreviated holiday trading. Multi-session outcomes use the first open and final close.
- Join each option to its own recorded underlying quote and verify delivery, live feed, multiplier and timestamp. The linked quote can follow the option capture by up to 30 seconds if both were available by run completion. Require 90% qualified gamma or model inputs for their respective estimates, and the previous settlement session's OI for exposure calculations. Gamma walls use the largest gross gamma strike. A flip is the single zero of the static-IV, calls-positive and puts-negative Black–76 curve within ±10% of the capture price. Both use observed OI, which has no dealer-side information. Vanna and charm use the same hypothetical sign convention. Model calculations use a fixed 4% continuous discount rate to avoid a reconstructed funding-rate vintage.
- Compare each level with two ordinary levels bracketing its distance on the same side of both capture and opening prices. Interpolate the control outcomes by distance. The primary wall match uses listed strikes outside the top gross-gamma quartile and the same whole-dollar, half-dollar or other category within $1.50. The distance-only sensitivity uses a $0.50 distance caliper and any roundness. Flip controls use ordinary quarter-dollar offsets and the same roundness requirement. A level must lie inside a day's observed range to count as touched. The follow-through comparison conditions on all three levels being touched in the outcome window.
- Compute ATM IV with the existing quote filters and Black–76 calculator. Option observations must be within 45 minutes of run completion, and option ticks within the existing ten-minute quote-age tolerance for the selected expiry slice. Allow the slice's underlying marks to differ by at most 1% from the median recorded underlying. Freeze the resulting IV and scale it by the square root of the session horizon divided by 252, using the next session open as the price reference. Report range coverage against a 68.3% reference, realized RMS against implied RMS, and matched variance loss against trailing realized variance. The benchmark uses 20 already recorded exact-delivery open-to-close and close-to-close returns, with at most three sessions of publication lag. Quoted straddles are audited when present.
- Compare consecutive capture exposures on common option conIds for the same delivery and expiry. Require matching contract specifications, feeds, gamma sources and IV sources on at least 90% of the larger qualified capture. A reported zero remains eligible. The capture audit records exclusions by reason. Expanding ridge models compare each Greek change and all three jointly against the same baseline of ATM IV, trailing realized variance, momentum and the opening gap. Training outcomes must have ended and their stored bar editions must have been available before the test capture cutoff. The evaluation uses matched squared errors and keeps development windows that touch the holdout out of the development estimates.
- Separate monthly and weekly chains and 1-, 3- and 5-session outcomes, and show all, below-35% ATM IV and at-least-35% ATM IV views. QuantLab uses session-spaced Newey–West uncertainty for paired effects and Holm adjustment over the declared holdout family. Untestable members still count toward the family size.

[CME WTI futures contract specifications](https://www.cmegroup.com/markets/energy/crude-oil/light-sweet-crude/specs) · [WTI weekly options FAQ](https://www.cmegroup.com/articles/faqs/faq-tuesday-and-thursday-weekly-wti-options.html)

Use **Check coverage** in QuantLab to compare against the open saved CL
study, or the latest saved CL study when none is open. The coverage check
refreshes the last three weeks of the saved period and any later dates.
It reuses the saved inputs for earlier dates and counts eligible test
windows without fitting models. A test justifies a rerun when new data
bring it to the holdout minimum or add at least that many independent
outcomes. **Rerun and save** keeps the original start and holdout cutoff,
extends the end through today and saves a new artifact.

Earlier studies retain their inputs and results for audit. Coverage checks use the updated rules across the entire date range when an obsolete study is selected.

### Regeneration after the contract-terms correction

QuantLab methodology 11 requires the latest futures contract edition strictly
before each original run completion to qualify. A disqualifying edition takes
effect only at subsequent capture cutoffs. The study also requires option multiplier and price
scaling evidence witnessed by the observation timestamp. An expiry multiplier is
eligible only if the expiry terms were witnessed by that same timestamp. The options
schema migration preserves retained terms for older captures where a dated witness
exists. Captures without this evidence contribute no affected observation.

All saved `cl_options` studies created before methodology 11 are obsolete. The correction applies to CL options studies.

During the next authorized deployment, apply the options storage migration with
the normal protected migration procedure. List saved QuantLab reports and select
each obsolete CL options study. To reproduce an existing closed study, run and
save the same start, end and validation start under methodology 11. Use **Rerun
and save** when extending through today is intended. Keep the original artifacts
for the audit trail and verify each replacement by replaying it and reviewing the
holdout counts and missing contract terms in the capture audit.
