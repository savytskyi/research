# Historical volatility

Research checks the historical volatility universe every 12 minutes using its
existing scheduler. The interval rotates against 15-minute broker jobs and
leaves more than one 10-minute pacing window between volatility runs. US equity and benchmark ETF history updates after the
regular session and its publication grace period. When that falls outside the
configured IBKR connection window, the completed session is collected after
the next broker opening. Latest-session gaps take precedence over repairs.
One short daily history request per listing can also fill gaps in the last ten
calendar days. Already-current equity and index series do not repeat the same
repair throughout the day. The collector uses spare capacity to refresh missing
prices for the configured IV charts. Scheduled publication precomputes those
charts, and other listings are read from their stored observations on demand.
Use explicit backfill for older gaps.

A late publisher or TWS outage is retried hourly. A broker-budget or lease
deferral leaves the instrument in its place in the rotation. Early closes and
exchange holidays follow the configured calendar. Futures options have specific
exchange-local capture windows. A live-only target can retry within its window.
Deribit BTC and ETH DVOL use completed UTC daily candles, including weekends.

## Configure collection

Defaults live in `config/historical_volatility.json`. The collector combines
existing equity IV watchlists, the Research ETF list and a selection of legacy
tickers and futures. Equity tickers are selected only when they have a listing
and IBKR contract ID in the Research catalog.

On a private host, add overrides in
`state/historical_volatility_config.json`. Top-level keys there replace the
matching defaults. Use `equity_ids` to select mapped listings and `exclude` to
remove instruments from collection by `kind:id`, such as `etf:303` or
`future:NG`. Removal preserves history. Custom calendars, futures and other
source bindings can be configured under `instruments`. For futures, provide the
contract multiplier, exchange and standard option classes along with the capture
window and option expiry time.

The **Historical volatility** entry in Data Sources tracks the scheduled job.
Its summary file `state/historical_volatility.json` includes the expected and
latest collected sessions, the next publication or capture time, recent missing
dates, and provider attempts per instrument. Scheduled run logs record new
coverage, broker budget reservations, historical-request time, pacing and
market-data lease waits, and deferral reasons. The source operates with the existing provider switches and IBKR
request budget. Yahoo requires its configured permission and is used only for a
mapped index. The Cboe index on oil is OVX, based on USO options. It needs an
entitled index feed; the retained FRED OVX archive is not a current source.

## Query and backfill

```sh
python -m backend.markets.options.volatility.cli show etf:303 --lookback 3Y
python -m backend.markets.options.volatility.cli show future:CL --lookback 6M
python -m backend.markets.options.volatility.cli backfill crypto:BTC --from 2025-01-01 --through 2025-12-31
```

Lookbacks are `1M`, `3M`, `6M`, `1Y`, `3Y`, `5Y` and `10Y`. The shared
`HistoricalVolatility` reader returns each provider, methodology, reference and
tenor separately, with actual first and last observations and expected sessions.
A window with missing observations exposes its observed high and low and
withholds full-window rank and percentile. A complete shorter sample is
shown with its own dates and lookback in the monitor and scan results.
Strategy filters continue to use their configured lookback. Flat ranges have an undefined rank.
Percentiles give half weight to ties. Instrument charts show the latest stored close and derive each historical rank from the editions available at that session’s cutoff. The legacy equity IV table retains one edition per day. Volatility values, high, low and IV minus
RV use annualized decimals. Rank and percentile use a 0–100 scale.

Realized volatility uses the sample deviation of consecutive close-to-close log
returns, annualized using 252 exchange sessions or 365 continuous-market
sessions. Missing or nonpositive prices invalidate the affected RV window. The
IV/RV ratio requires positive RV. An equity query uses one series of historical
closes whose editions were available by the query cutoff. Other Research
consumers can supply comparable point-in-time closes when available.

IBKR equity IV OHLC remains in the equity archive. Its existing historical bar
binding leaves the tenor unspecified. The WTI options archive supplies separate
Black-76 ATM series, with the originating snapshot and methodology versions.
For a live futures fallback, the service uses two-sided live IBKR quote-implied
IV near the futures price. It interpolates total variance across expiries
bracketing each requested 30-, 45- or 60-day tenor. For CL, the collector checks the retained options snapshots for verified weekly
and monthly quote pairs when the monthly analytics do not bracket 30 days.
Missing qualifying brackets leave that tenor empty. Published volatility indices have their own methodology and
provider identity. Term structure uses tenors from the same capture and series
methodology.

## Private archive imports

Keep copies of the original inputs and their checksums outside the repository.
The importer opens them read-only and writes batches to the existing
`options.duckdb`. Run with `--dry-run` to count eligible observations before
writing.

```sh
python -m backend.markets.options.volatility.cli import-legacy \
  --scanner /private/archive/volatility_history.csv \
  --cboe-cache /private/archive/iv --dry-run
```

Scanner IV and broker HV values retain their original timestamp and contract
provenance. Cached Cboe and Boris values with unverified historical availability
become available to point-in-time queries at import. Boris expiry-level ATM
records can be imported with `--boris` and a reviewed `--boris-map` JSON object
mapping each legacy ticker to `[kind, stable_id]`. The importer retains the
original local timestamp and expiry and does not infer a timezone or a constant
tenor. A reviewed `symbol:record_id` entry can resolve an individual record
when a ticker has more than one historical identity. With
`--boris-constant-30d`, the importer also builds a separately labeled 30-day
equity series from exact or bracketing expiries in the same short capture. It
keeps the original record IDs and never extrapolates a single off-tenor point.
Preserve the Boris database for raw observations and unmapped rows.

## Options workspace

In **Options → Volatility**, pick a lookback and filter the monitor by asset
class, provider, freshness, or a browser-saved equity watchlist. Open an
instrument to inspect individual series, available underlying prices and
same-capture term structure. Broker IV with an unspecified tenor has its own
column. The monitor reports stale observations against the instrument's
expected session and uses observed closes for lookback highs and lows.

Search the monitor to find instruments with archived data outside the daily
watchlist. Use **Administration → Volatility collection** to add a supported
listing or enter a US stock or ETF ticker for live IBKR qualification.
The administration page also lets you remove instruments, restore defaults configured
on the host, or check recent provider attempts. Changes apply on the next
scheduler check. The same status is linked from **Historical volatility** in
Data Sources.
