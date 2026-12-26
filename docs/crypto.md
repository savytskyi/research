# Crypto market data

## Collection

| Exchange | Listings | Historical REST | Running snapshots |
| --- | --- | --- | --- |
| Binance | BTC/ETH spot and USD-M perpetuals quoted in USDT | Closed one-minute bars, settled funding, recent five-minute open interest | Mark and index prices |
| Kraken | BTC/ETH spot and linear perpetuals quoted in USD | Recent spot OHLC, perpetual one-minute bars, settled funding and OI analytics | Mark, index and indicated relative funding |
| Hyperliquid | BTC/ETH/HYPE native perpetuals and HYPE spot `@107` | Up to 5,000 recent minute candles per listing and paged settled funding | Mark, oracle, indicated funding and OI |

The three collectors use the existing fast tier and are registered on a 15-minute cadence. Each fetches completed one-minute bars and overlaps the recent tail to recover late arrivals and revisions. The first recurring poll requests one day of candles and OI and one week of funding, subject to the venue's rolling limits. Hyperliquid OI history begins at the first successful context poll. HyperCore perpetuals use USD-referenced prices and separate collateral denominations. [Hyperliquid contract specifications](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/contract-specifications) Recurring watermarks advance transactionally with accepted rows and describe the last observation seen. A watermark carries no guarantee about whether the provider returned every minute. A missing or more-than-five-minute-old bar is surfaced as a collector error. [Hyperliquid contract specifications](https://hyperliquid.gitbook.io/Hyperliquid-docs/trading/contract-specifications)

Each exchange writes native, typed tables through the existing storage layer to `binance.duckdb`, `kraken.duckdb` or `hyperliquid.duckdb`. Administration → Storage shows the resolved file for each exchange. DuckDB retains changed observations with receipt time and skips identical overlapping rows. Storage migrations initialize the schemas. The scheduler records exchange outcomes in the existing system SQLite database. Administration › Data Sources shows each exchange’s last completed bar, collection status, observation counts and errors from the collector summary. Counts are maintained in the same transaction as observations.

For a bounded historical REST run, pass UTC dates. The end is exclusive and defaults to the current completed minute. Choose a narrower backfill with `--instrument` and `--feed`. Omit both dates for incremental collection.

```sh
.venv/bin/python -m backend.markets.crypto.sync_binance --instrument binance:spot:BTCUSDT --feed bars --since 2026-11-01 --until 2026-11-08
```

For older Kraken spot candles or Binance Vision bars, settled funding and OI metrics, import publisher files explicitly. The ZIP importer handles one CSV member, verifies that member's CRC before publishing, and stages it in the local temporary directory. A Kraken multipart release needs to be assembled or extracted first. Use the publisher's matching listing and one-minute bar file. Pass `--sha256` when the publisher or export provides a digest. The database retains the digest, member name and count of imported source rows. Keep publisher archives for independent verification.

```sh
.venv/bin/python -m backend.markets.crypto.archive binance:perp:BTCUSDT oi /path/to/BTCUSDT-metrics-2026-11-01.zip
.venv/bin/python -m backend.markets.crypto.archive kraken:spot:XXBTZUSD bars /path/to/kraken-quarter.zip --member XBTUSD_1.csv
```

The scheduled historical lane resumes backfills from saved checkpoints. See [data collection](collectors.md) for scheduler setup.

## Chart conventions

The Crypto section registers BTC, ETH and HYPE in the shared section navigation. Instrument overview shows the latest in-range completed candle and the most recent mark/index snapshot. The price page compares same-market traded closes and volume, with spot/perpetual basis restricted to matching venues and quote currencies. The comparison uses closes from the same UTC minute. Cross-exchange spreads keep native USD, USDT and USDC quote differences. Positioning shows settlement rates per event and OI in native units. Longer ranges aggregate the accepted minute observations. Missing minutes remain absent from the source history.

The live service streams quotes and minute candles. The bounded history lane downloads qualified publisher archives and fills supported REST history.

## Derivatives research

Open **Crypto → Derivatives research** to rank tracked perpetuals and compare open interest, funding,
positioning and liquidations for an asset or an individual listing. Inverse contracts use their published
USD face value. Linear notional uses the publisher's quote-denominated OI where available or prices
near the observation. Kraken USDT/USD and USDC/USD trades convert quote amounts within two hours
of an observation. Historical USD values are absent when the required market data or contract
specifications are missing. Hyperliquid's native OI includes both sides, so the USD comparison uses
one side. OI funding weights and market shares use priced observations up to 30 minutes old.
Volume and Kraken historical liquidation notional use candle prices.

| Venue | Positioning and valuation | Liquidations |
| --- | --- | --- |
| Binance | Recent account, top trader account and position ratios, taker volumes, OI value and mark/index/premium candles. Vision metrics provide deeper USD-M positioning and OI, including a taker ratio. | Filled forced orders from the sampled public WebSocket. The Vision liquidation prefix was empty when checked. Windows with no received event have unknown coverage. |
| Kraken | Mark and spot reference candles, total and top-cohort account ratios, top-cohort native OI, taker flow and published predicted funding. | Historical combined liquidation volume from public analytics. Recent trade snapshots and new WebSocket fills provide the observed long/short split. These can overlap the historical totals. |
| Hyperliquid | Native OI, mark, oracle, funding/premium snapshots and observed WebSocket taker flow where subscription capacity permits. | No official market-wide public WebSocket for liquidation-tagged fills. Import publisher node archives for historical sides and counts. |

The historical lane automatically walks Binance Vision metrics for enabled USD-M backfills. Import a
specific publisher file through the same append-only writer. Hyperliquid's official S3 files require
requester-paid transfer. Download and decompress the desired day or hour separately, then import it
for each configured instrument. The importer uses the actual liquidation-tagged fill on the
liquidated account to avoid counting the counterparty.

```sh
.venv/bin/python -m backend.markets.crypto.archive binance:perp:BTCUSDT metrics /path/to/BTCUSDT-metrics-2026-12-08.zip
.venv/bin/python -m backend.markets.crypto.archive hyperliquid:perp:BTC asset_context /path/to/20261201.csv
.venv/bin/python -m backend.markets.crypto.archive hyperliquid:perp:BTC node_fills /path/to/14.jsonl
```

[Hyperliquid historical data](https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data) ·
[Binance Vision](https://data.binance.vision/) ·
[Kraken analytics definitions](https://support.kraken.com/articles/analytics-widgets-on-kraken-pro)

## Order flow and liquidity

Open **Crypto → Order flow** for the tape, L2 ladder, configurable sweep estimates, cumulative delta, volume by price,
trade sizes, and historical spread, liquidity and imbalance. Enable **Compare venues** to compare comparable listings in
the same base asset and market class. Open **Market Depth → Crypto liquidity heatmap** for the shared zoomable historical
viewer. Research windows are one, six or 24 hours. An ending day in UTC lets you inspect imported history.

Trades and books have separate switches on each listing's Order Flow page. Defaults cover selected BTC, ETH and HYPE spot and perpetual listings across the three exchanges. Open any other listing from the market catalog to enable either feed. The settings file is
`state/crypto_selection.json`, with optional `trades` and `book` flags alongside the candle settings.

| Venue | Live trade granularity | Live book | Historical trade sources |
| --- | --- | --- | --- |
| Binance Spot | Individual trades | REST snapshot bridged to sequenced WebSocket deltas | Recent raw REST trades, Vision `trades` CSV/ZIP |
| Binance perpetual | Exchange aggregate trades | REST snapshot bridged to deltas, with previous-sequence validation | Paged aggregate-trade REST, Vision `aggTrades` CSV/ZIP |
| Kraken Spot | Individual trades | WebSocket snapshot and updates validated by CRC | Cursor-paged REST, seven-column Kraken Time & Sales CSV/ZIP |
| Kraken perpetual | Individual trades | Unified WebSocket snapshot and updates validated by CRC | Published executions, without a time limit |
| Hyperliquid | Individual trades | Exchange L2 snapshots | Recent trades REST, decompressed `node_fills_by_block` JSONL |

Example imports from the checkout using its interpreter:

```sh
.venv/bin/python -m backend.markets.crypto.flow_backfill kraken:spot:XXBTZUSD --rest --since 2026-12-01T10:00:00Z --until 2026-12-01T10:05:00Z
.venv/bin/python -m backend.markets.crypto.flow_backfill binance:spot:ETHUSDT --archive /path/ETHUSDT-trades-2017-08-17.zip --sha256 "$PUBLISHER_SHA256"
.venv/bin/python -m backend.markets.crypto.flow_backfill kraken:spot:XXBTZUSD --archive /path/Kraken_Trades_2026Q3.zip --member XXBTZUSD.csv
.venv/bin/python -m backend.markets.crypto.trade_gaps kraken:perp:PF_XBTUSD --since 2026-12-01 --until 2026-12-02
.venv/bin/python -m backend.markets.crypto.flow_backfill hyperliquid:perp:HYPE --archive /path/node_fills.jsonl
```

Kraken can drop perpetual trades from its live feed. Every Kraken run compares the recorded trades with
[Kraken's published executions](https://docs.kraken.com/api-reference/market-history/get-public-execution-events) once they are
20 minutes old and adds the missing ones. `state/crypto_kraken_trades.json` lists the published, stored and restored counts per
window and how far each listing has been checked. Earlier periods count as unchecked until `trade_gaps` has compared them.
Executions carry no sequence ID, so a restored trade has Kraken's execution UID as its ID. If a stored trade is absent
from the published executions, the window fails and nothing is written.

[Binance Vision trade files](https://github.com/binance/binance-public-data) ·
[Kraken spot Time & Sales](https://support.kraken.com/articles/360047543791-downloadable-historical-market-data-time-and-sales-) ·
[Hyperliquid historical data](https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data)

Older Kraken CSVs with only time, price and size lack trade IDs and aggressor sides. Use the current seven-column export
or the REST endpoint for order flow. Hyperliquid archive downloads can require requester-pays access. The importer takes
already downloaded files. Recent-only REST endpoints require a start inside the provider's available window. Imports
append independently of the live settings. Research deduplicates overlapping provider trade IDs.

Trade and book batches use Zstandard-compressed Parquet next to the exchange databases under
`crypto-flow/<exchange>/<feed>/<UTC date>/`. Collection maintains the venue book in memory and saves at most one top
snapshot per five seconds per listing. The archived book has up to 100 tracked levels per side, or the smaller venue
limit. Binance spot BTCUSDT and ETHUSDT also have a `depth` feed. It holds the total quantity per price step of at
least one basis point, up to 100 steps per side, over the range the collector already tracks in memory. A missing batch or
disconnected book leaves a gap, and a restart or lost subscription writes a
status row where each series stops. Each collector process also marks where it takes over a series, so a crash is visible. The
collector packs older immutable batches into daily files
without expiring observations. Include `crypto-flow/` in storage-level backups to preserve trade and book history.

### Live collector processes

`backend.markets.crypto.collector` supervises one process for each group of feeds: Binance, Kraken spot, Kraken
perpetuals, Hyperliquid, and the other spot venues with Deribit option trades (`workers.py`). A worker owns its exchange
connections, book validation and archive writes, so a backlog or crash in one leaves the others running. The collector
restarts a worker that exits or stops publishing for 60 seconds. It also refreshes listings, answers history queries and
serves one local socket which joins the workers' books. Set `SR_CRYPTO_SOCKET` to run it
as its own service.

Hyperliquid publishes a full 20-level book slowly and a 5-level book about twice a second. Listings leased by a plugin
subscribe to both. The collector keeps them as two books, each with its own exchange time and generation, and never
joins their levels. A lease receives the 5-level book while
it is valid, otherwise the full one, and `coverage` names the feed and its depth. Charts, samples and
archives use the full book.

Buy and sell refer to the aggressor. Binance perpetual trade counts are exchange aggregate prints, which may contain
multiple fills. Volume comparison shows native units or converts supported inverse contracts to base units from face
value. USD, USDC and USDT books remain in their native prices. Bands report visible size on each side and suppress imbalance
when either side falls short of the full band. Slippage is a sweep through sampled levels relative to mid, before fees.

## BTC and ETH options

Open **Crypto → Options** for Deribit inverse and USDC-linear chains. Select the settlement family, expiration and an observed snapshot. Use the calendar to compare expiries, the strike charts to inspect positioning, and the trade tape to select a UTC day or rank recent prints by underlying notional.

### Data coverage

| Feed | Source and history |
| --- | --- |
| Active instruments and chains | Deribit bulk public snapshots. Each successful capture is stored permanently with exchange and receipt clocks. The historical API supplies instrument catalogs and trades, but no public archive of synchronized chains with quotes, IV and OI was found. |
| Greeks | Deribit ticker Greeks for a configurable number of active near-the-money contracts per asset and settlement, recorded with their own timestamps. The chain also shows separately identified Black-76 model estimates. |
| Public trades | Deribit WebSocket with one connection across configured currencies, buffered for up to one minute. The recurring REST job repairs missing recent intervals and follows the delayed historical endpoint. Archive samples from September 2025 (USDC) and December 2026 (BTC and USDC) returned trades, while the tested January 2019 and January 2020 BTC windows were empty. These probes do not establish the archive's earliest available date. |
| Realized volatility | Kraken daily BTC/USD and ETH/USD completed closes, collected once per UTC day and retained. The API initially supplied 720 days per asset in qualification. |


### Units and calculations

- Deribit reports option amounts, 24-hour volume and OI in base-coin units. Divide by the contract size for contracts. Multiplying base quantity by the USD spot index gives underlying notional. Inverse premiums are quoted and settled in BTC or ETH. Native premiums convert to USD with the spot index, using the trade-time index for prints. Linear premiums and settlement use USDC. The snapshot USD premium uses the observed USDC/USD conversion. Linear trade premiums stay in USDC. Linear trade notional uses the trade-time USDC index and a captured USDC/USD conversion at most 15 minutes old when one exists. Older prints without an observed conversion show USDC notional. Product collateral eligibility can also depend on account margin mode. [Inverse contract specifications](https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options) · [Linear contract specifications](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)
- Deribit publishes bulk OI with an eight-hour delay. Reported 24-hour volume includes delayed blocks under the exchange's rules. Positioning changes compare matching contracts and preserve missing values. The baseline is the latest capture at least 24 hours prior, or the nearest earlier capture when there is less history. [Deribit bulk quote fields](https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency)
- The smile uses put IV below the forward, call IV above it and a weighted blend within 1% of ATM. ATM is interpolated at the forward without extrapolation. Skew subtracts the 110%-of-forward IV from the 90%-of-forward IV. The 30-day series interpolates total variance across listed expiries and uses the latest snapshot per UTC day. Realized volatility uses 30 consecutive daily close-to-close log returns with sample standard deviation and √365 annualization.
- Estimated gamma exposure is absolute undiscounted Black-76 forward gamma × base-coin OI × forward² × 1%. For a USDC forward, the result is converted with the captured USDC/USD index. Black-76 assumes flat carry and a fixed mark IV for the local sensitivity. The positive call and negative put signs are a plotting convention. OI does not identify dealer holdings or their hedging direction.
- Max pain minimizes the aggregate intrinsic payout among listed strikes using available OI. For inverse settlement, the coin payout would be converted back at the same candidate settlement price, yielding the corresponding dollar payout. This calculation describes the current chain and has no forecasting role.

### Operation

The existing scheduler runs the collector in the current Crypto lane every five minutes. Settings are in `config/crypto_options.json`. It batches writes in the Deribit DuckDB file, samples venue Greeks within a fixed request budget, and avoids individual quote requests for inactive options. The existing dashboard market-data worker owns the trade WebSocket. The Administration data-source row shows snapshot counts, first and last observed trades, queried windows, and collector status. First and last timestamps can span gaps.

For historical trade backfill, run the following from the intended checkout. The end day is exclusive and must be at least two days old. Repeat with the same range to resume the next page. Currency can be BTC, ETH or USDC. Omit it to use all configured settlement currencies.

```bash
.venv/bin/python -m backend.markets.crypto.sync_options --currency BTC --backfill-from 2026-12-01 --backfill-to 2026-12-02 --pages 30
```

The scheduler budgets a few pages per currency for the initial archive seed. Run a wider manual backfill during a quiet period. The public history endpoint may omit older windows or trades outside the publisher's retained data. Time-window receipts distinguish queried windows from rows actually available. [Deribit public trade history](https://docs.deribit.com/api-reference/market-data/public-get_last_trades_by_currency_and_time)
