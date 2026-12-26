# QuantLab signals and forward outcomes

`backend/analytics/quantlab/signals` evaluates registered signals at research instants and measures what prices did next. It reads the existing databases and archives through their own readers. The public library is complete without plugins. Enabled [plugins](plugins.md#quantlab-extensions) can add signals and outcomes.

The QuantLab pages use the same code: **Signal Research** runs the [research](#signal-research) below, **Signal Library** lists the catalog and **Saved Research** keeps configurations. [Strategies](quantlab-strategies.md) turn signals into trading rules and test them.

The Trading Signals page is separate. It runs a fixed daily WTI rule set with its own saved history.

## Run a study

```sh
python -m backend.analytics.quantlab.signals catalog
python -m backend.analytics.quantlab.signals coverage CL NG GC ES BTC --availability reconstructed
python -m backend.analytics.quantlab.signals run study.json --save
python -m backend.analytics.quantlab.signals current conditions.json
```

```json
{
  "instrument": "BTC", "timeframe": "1h", "price_timeframe": "1m",
  "from": "2026-10-01", "to": "2026-12-01", "availability": "reconstructed",
  "clock": {"type": "grid", "step": "15m"},
  "conditions": [
    {"signal": "technical.ichimoku_cloud", "params": {"position": "above"}},
    {"signal": "technical.rsi", "timeframe": "4h", "op": "<", "value": 60}
  ],
  "horizons": ["15m", "4h", "sessions:1"],
  "outcomes": [{"outcome": "forward.return"}, {"outcome": "forward.adverse_excursion"}],
  "strategy": {"horizon": "4h", "cost_bps": 2}
}
```

The result repeats the resolved configuration, which is itself a valid request. The same configuration, inputs and code give the same `result_sha256`. Pin `as_of` to reproduce a result after new data arrive. Saved studies go to `reports/quantlab/signals/`.

| API | Result |
| --- | --- |
| `GET /api/quantlab/signals` | Catalog, including which plugins loaded or failed |
| `POST /api/quantlab/signals/run`, `/current`, `/coverage` | `202` with a job ID. Jobs run one at a time at low priority. `run` saves its report. |
| `GET /api/quantlab/signals/jobs/<id>` | Job state and result. The last 20 jobs are kept until the web service restarts. |

## Signal research

```sh
python -m backend.analytics.quantlab.signals instruments
python -m backend.analytics.quantlab.signals research research.json
python -m backend.analytics.quantlab.signals bars window.json
```

```json
{
  "mode": "matrix", "instruments": ["CL", "GC", "BTC"], "timeframes": ["1h", "4h", "1d"],
  "signal": "technical.macd_cross", "params": {"direction": "up"}, "horizons": ["4h"],
  "outcome": {"outcome": "forward.return", "params": {}},
  "availability": "reconstructed", "holdout_from": "2026-06-01"
}
```

- `signal` studies occurrences, `feature` studies a number in bins, and `matrix` studies one horizon for up to 16 instruments and every signal timeframe. A study takes up to 12 horizons. Omit `horizons` for defaults that suit the timeframe.
- `bins` is `{"type": "quantile"|"width", "count": 5}` or `{"type": "edges", "edges": [-5, 0, 5]}`. Quantile and width edges come from the development period when a holdout is set.
- The pages ask for `reconstructed` history, because strict history is still short. The command and API default to `strict`.

| Result | Method |
| --- | --- |
| Interval and p-value | Newey–West errors on the difference in means with a Student-t reference, for at least ten non-overlapping outcomes. Below that, only the counts and averages are shown. |
| Unconditional baseline | Every bar where the signal was known, including the occurrences. For publications, every price bar. |
| Matched baseline | Bars without the signal in the same part of the day or week and the same third of recent volatility. For publications, the other reports. |
| Repeated tests | Holm and Benjamini–Hochberg over the outcome comparisons of the run. The rank correlation, the split by feature bin and earlier runs are not part of that count. |
| Holdout | Outcomes that cross the split are removed from the development period. Both periods are reported. |
| Event study | Average path of one fixed set of occurrences that have a complete window, with a baseline of equal windows. |

A win rate below the baseline rate is flagged even when it is above 50%. A result without a holdout is exploratory.

Results are cached by configuration, cutoff and code in `state/quantlab_cache/research/`. Without `as_of`, the cutoff is the last full hour. A saved configuration in `reports/quantlab/research/` holds the request, cutoff, code revision and result hash, not prices or results. Rerun it with its cutoff to check that it still gives the same hash.

| API | Result |
| --- | --- |
| `POST /api/quantlab/signals/research` | `202` with a job ID. An identical request joins the active job. |
| `GET`, `DELETE /api/quantlab/signals/jobs/<id>` | Progress and result, or cancel |
| `GET /api/quantlab/signals/instruments` | Instruments with enough stored prices |
| `POST /api/quantlab/signals/bars` | Bars around one occurrence |
| `GET /api/quantlab/signals/occurrences/<key>` | Every occurrence as CSV. The page shows the newest 500 of each instrument. |
| `GET`, `POST /api/quantlab/signals/saved` and `PATCH`, `DELETE .../saved/<id>` | Saved configurations |

## Instruments

| ID | Source | Timeframes |
| --- | --- | --- |
| `futures:<product>` | IBKR listed futures | 15m to 4h, 1d, 1w |
| `depth:<exchange>:<root>` | Depth Archive trades | 1m to 4h |
| `<exchange>:<kind>:<symbol>` | Venue one-minute candles | 1m to 1d (UTC days), 1w |
| `equity:<listing>` | Stored US stock, ETF and index sessions, split-adjusted. Reconstructed only. | 1d, 1w |

`CL`, `NG`, `GC` and `SI` are short for the listed futures, `ES` for `depth:CME:ES` and `BTC` and `ETH` for `binance:spot:BTCUSDT` and `ETHUSDT`. Results always name the venue. A week starts on Monday and is dropped when a scheduled session is missing.

## Time

Every observation has separate times:

- **event_time**: the source instant, such as a bar close or the end of a report period.
- **available**: when every input was usable.
- **computed**: when the value could exist, at or after `available`.
- **expires**: when it stops describing the present.

The study adds **evaluated**, the research instant, and **entry_time**, the first executable price.

`strict` availability is the default and uses recorded evidence:

| Input | Strict | Reconstructed |
| --- | --- | --- |
| US stocks, ETFs and indexes | Unavailable, because splits restate earlier bars | Regular session close |
| Daily futures | First collected edition, with the contract details known then | 17:00 New York |
| 15-minute futures | End of the collection run. Without a run record, the next request for the contract. | Bar close |
| Crypto candles | First receipt of the completed candle | Bar close |
| Depth Archive | Publication time of the archive | Bar close |
| EIA reports | New York midnight after the archived publication date | Same |
| CFTC positioning | Unavailable | New York midnight after the estimated release |
| Implied volatility | First recorded edition | Session close |

Reconstructed bars can contain later corrections. Treat those studies as descriptive.

## Evaluation

A **signal clock** evaluates at each new observation of the first condition. A **grid clock** evaluates at fixed UTC steps while the market is open. The signal timeframe, the evaluation step, the price timeframe and the horizon are independent.

- A **state** or **feature** uses the newest observation known at the instant. It is unknown once expired, or older than `max_age`.
- An **event** counts once, when it became known within the last grid step, or within `within`. An outage inside that window makes the absence of an event unknown.
- The operator `known` is true wherever the signal has a value, for studying a number without a threshold.
- Conditions combine with AND. Any false condition makes the instant false. Otherwise any unknown one makes it unknown.
- Unknown instants are excluded and counted by reason. They are never treated as "no signal".

Bars never bridge missing data. A bucket with unobserved open market time is dropped, and indicators restart after the gap. Daily futures rolls are joined with the closes of both contracts on the roll day, and only later bars are adjusted. Intraday rolls have no shared close, so they break continuity.

Ichimoku signals use the cloud that was projected `displacement` bars earlier. The lagging line compares the current close with the close `displacement` bars earlier.

## Outcomes

The **reference price** is the last completed close at the instant. The **first executable price** is the open of the first bar that starts at or after it, in the contract held then. Returns, excursions and barriers start at the executable price. Slippage and depth are not modeled. The simple strategy charges `cost_bps` per side, again for both sides of a futures roll, and nothing when it is left out. Backtesting models costs in full.

Horizons are elapsed (`1m` to days), `bars:N` of the price timeframe, or `sessions:N`. A session ends at 17:00 New York on a settlement date, or at UTC midnight for markets that never close. Missing outcomes carry a reason:

| Reason | Meaning |
| --- | --- |
| `unresolved` | The horizon is after the last stored price |
| `gap_or_roll` | Missing data or an unjoined roll inside the window |
| `market_closed` | An elapsed horizon ends in a scheduled closure |
| `no_executable_price` | No bar started within `max_entry_delay` |
| `ambiguous_bar` | One bar touched both barriers. Use finer prices. |

`matched` is compared with every instant where the conditions were known to be false. The interval uses QuantLab's existing overlap and Newey–West rules, and appears only with ten disjoint outcomes in each group. The strategy section holds one position at a time for a fixed horizon.

## Extension interface

An extension exports `register(registry)` and calls `registry.signal(Signal(...))` and `registry.outcome(Outcome(...))`. IDs must start with the plugin ID. Import the registration types from [`plugin_api.py`](../backend/analytics/quantlab/plugin_api.py) and see [the example](examples/quantlab-extension/signals.py) for a working signal and outcome. Declare `PYTHON_API_VERSION = 1` at module level to check the Python contract before registration. Older extensions without this declaration still load.

A signal's `evaluate(history, request)` returns one `Observations` batch for the whole range. The engine refuses values dated before they were available. `NaN` means unknown. A sparse event source must either return a `0` for each quiet observation or list `coverage` intervals. Otherwise silence is unknown.

An event can carry a `target` with its identity and original price. The engine copies it to the instant, and it never follows later changes. `forward.target_touched` and custom outcomes read it from `anchors.targets`.

`history` is the read-only input interface:

| Call | Data |
| --- | --- |
| `bars(instrument, timeframe, start, end)` | Completed bars with availability, continuity segment and contract |
| `trades(instrument, start, end)` | Executed crypto trades with aggressor side, up to one day per call |
| `books(instrument, start, end, step)` | Validated crypto books, up to six hours per call. A step without a usable book has no row. See [book validity](#book-validity). |
| `archive(operation, **request)` | Existing [archive commands](plugins.md#service-protocol): futures depth events and books, and incremental crypto book changes |
| `cached(key, load)` | Shares an input between signals of one run |

These cover order flow research such as order lifecycle, aggressive volume, book imbalance and spread. The core has no such signals. Existing top-of-book calculations are in [`book_analytics.py`](../backend/markets/book_analytics.py).

### Book validity

The archive keeps every order book snapshot as it was recorded. [`book_validity.py`](../backend/markets/crypto/book_validity.py) is the one rule for its use:

| State | Meaning | In calculations |
| --- | --- | --- |
| `sample` | Validated: saved within 10 seconds of its exchange time | Used |
| `exchange_clock` | Stale: further from its exchange time than that | Left out |
| `no_exchange_time` | Unknown age: a Kraken snapshot saved without its exchange time, before 21 December 2026, 11:51 UTC | Left out |
| Other states | The feed was starting, stopped or broken | Left out |
| No row | Missing: nothing was recorded | Unknown |

`history.books`, the Crypto flow queries, `sampled-books`, `replay-books`, the combined depth view and the AI liquidity tool return only validated books. `history.books` raises `Unavailable` when a window holds only refused books. `history.books(..., raw=True)`, `replay-coverage` and the Market Depth heatmap show the archive as recorded. The heatmap marks undated snapshots.

For further analysis, `engine.study(registry, history, config)` returns a `Study` with the instants, conditions, frozen prices and outcomes as arrays. `engine.run` summarizes the same object as JSON. These research internals can be used by a locally deployed plugin but are outside the versioned extension contract. Python API v1 covers the registration types, constants and helpers exported by `plugin_api.py`, the scoped `registry.signal`, `registry.outcome` and `registry.execution` calls, and the `history` input methods listed above.

## Limits of the stored data

- No consensus is stored for EIA reports, so `eia.inventory_surprise` has no history. `eia.inventory_change` is a change, not a surprise.
- EIA evidence is a date. Intraday reactions to the release cannot be studied with it.
- CFTC positioning covers WTI only.
- Daily futures and stock prices enter at the next session open, so they do not measure the reaction on the day of a report.
- The stock list holds the instruments collected today. Comparing across it favors companies that survived.
- Strict history starts when receipts were first recorded. Run `coverage` for the current ranges. `timely` counts the bars that were known before the next one was due, and only those support strict signals.
- Crypto trades recorded before receipts were stored have no availability. Reading the current day is slow until its small files are compacted overnight.
- The first study over a Depth Archive range reads every recording. The minute bars are then kept in `state/quantlab_cache/`, which can be deleted.
