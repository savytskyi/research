# QuantLab strategies and backtests

`backend/analytics/quantlab/strategies` tests trading rules built from the [registered signals](quantlab-signals.md) on stored prices. It is research only. It places no orders.

- **Strategies** builds rules, saves versions and shows the result of a run. **Create strategy** in Signal Research starts one from a studied signal.
- **Backtests** lists completed runs and compares strategies across instruments and timeframes. There is no parameter search.

```sh
python -m backend.analytics.quantlab.signals catalog
python -m backend.analytics.quantlab.signals backtest request.json
```

`catalog` lists the conventional examples under `templates` and the execution models under `executions`.

```json
{
  "name": "MACD above the 200-day average",
  "strategy": {
    "instrument": "CL", "timeframe": "1d", "availability": "reconstructed", "from": "2025-01-01", "out_of_sample_from": "2026-06-01",
    "long": {
      "entry": {"all": [
        {"signal": "technical.macd_cross", "params": {"direction": "up"}, "within": "bars:3"},
        {"any": [{"signal": "technical.rsi", "op": "<", "value": 40}, {"signal": "technical.rsi", "timeframe": "1w", "op": "crosses_above", "value": 50}]}
      ]},
      "exit": {"any": [{"signal": "technical.macd_cross", "params": {"direction": "down"}}]}
    },
    "risk": {"stop_loss": {"type": "atr", "value": 2}, "take_profit": {"type": "percent", "value": 8}, "max_holding": "sessions:20"},
    "sizing": {"type": "risk", "value": 1}, "capital": 100000
  }
}
```

The result repeats the strategy with every default filled in, which is itself a valid strategy. The same strategy, `as_of`, inputs and code give the same `result_sha256`.

## Rules

- Groups hold `all` (AND) or `any` (OR), up to three levels and 16 conditions. A condition is true, false or unknown, and unknown never trades.
- An **event** or crossing counts at the decision after it became known. `within` keeps it valid longer, as elapsed time (`3d`) or bars of its timeframe (`bars:5`). A **state** or number uses its latest value.
- A number is compared with `value` or with `other`, a second numeric signal. `crosses_above` and `crosses_below` are events.
- Each condition can have its own `timeframe`. Higher-timeframe values are used only after their bar closes.
- `trigger` is `change` by default: enter when the conditions begin to hold. `always` enters again whenever they hold and no position is open.
- One position is held at a time. An entry is skipped when long and short hold together or the exit already holds.

| Sizing | Meaning |
| --- | --- |
| `units` | Fixed units or contracts |
| `capital` | Fixed amount |
| `equity` | Percent of current equity |
| `risk` | Percent of equity lost if the stop fills at its level |

Sizes round down to the contract or lot size. `limits.max_exposure_pct` (default 100) and `limits.max_units` cap them.

## Execution

| Situation | Treatment |
| --- | --- |
| Signal | Uses values computed by the open of a price bar and fills at that open. A signal from a bar's close fills at the next open. Filling at the same close is not offered. |
| Stop loss | Rests from the entry, so it can fill inside the entry bar. Fills at its level, or at the open when the price gapped past it. Pays slippage. |
| Take profit | Fills at its level or a better open. Pays no slippage. |
| Stop and target in one bar | The open decides if it is already past one. Otherwise finer stored bars decide. Without them, the stop is assumed and the trade is marked. |
| Futures roll | Trades the raw prices of dated contracts. A roll sells the old contract and buys the next at their own opens, with costs on both. Stops move by the difference. `roll: "exit"` closes instead. |
| No price joins two contracts | The position closes at the old contract's last bar. |
| Missing prices | Longer than `max_gap` (default `1d`), the position closes at the last known price, which is marked as not executable. Shorter gaps are marked on the trade. |

Continuous prices are used for indicators only. They never fill an order.

Costs without a value use these defaults, and the result states them:

| Market | Commission per fill | Slippage |
| --- | --- | --- |
| Futures | 2.50 per contract | 1 tick |
| Crypto | 10 bps | 2 bps |
| Stocks and ETFs | 0.005 per share | 2 bps |

## Results

A run is kept in `reports/quantlab/backtests/`: a summary and a compressed result with every trade. Saved strategies are in `reports/quantlab/strategies/`. Both are private to the installation and outside the source.

- Returns, Sharpe and Sortino use daily equity, a zero risk-free rate, and 252 sessions or 365 days a year. They are left out below 20 trading days.
- Drawdown is measured between bar closes. Moves inside a bar can be deeper.
- Buy and hold invests all capital at the first open with the same costs and rolls.
- With `out_of_sample_from`, both periods are reported separately. A trade belongs to the period it entered. Choose the date before looking at results.
- Each trade keeps its fills, contracts, costs, exit reason and the value of every condition.

`limits` lists what the data cannot support, as `insufficient`, `warning` or `info`: too few trades or days, fills above 5% of a bar's volume, assumed exits and missing prices.

Costs of holding depend on what the position is:

| Position | Holding cost |
| --- | --- |
| Perpetual future | Each stored funding settlement after the entry and up to the exit: position value at the published mark, or the last price, times the recorded rate. Longs pay a positive rate and shorts receive it. Results flag incomplete or unverifiable funding coverage for the strategy and buy-and-hold benchmark. Intervals between recorded settlements cannot establish a venue's schedule. |
| Dated future | None. The roll is traded at both contracts' own prices. |
| Spot, stock | None for a long position. The cost of borrowing for a short position is unknown and stated as a limit. |

Exposure is limited by position value. Margin calls and liquidation are not simulated. A bar whose worst price would have used up the capital marks the result insufficient.

Not modeled: margin, interest, borrowing costs, dividends, market impact and partial fills. Inverse crypto contracts are refused. Indexes cannot be traded, so their results are marked insufficient.

| API | Result |
| --- | --- |
| `POST /api/quantlab/signals/backtest` | `202` with a job ID, in the same queue as signal research |
| `GET`, `DELETE /api/quantlab/signals/jobs/<id>` | Progress and result, or cancel |
| `GET`, `POST /api/quantlab/strategies` | Saved strategies with their versions |
| `PATCH`, `DELETE /api/quantlab/strategies/<id>` | Rename, add a version or delete |
| `GET /api/quantlab/backtests` | Run summaries |
| `GET`, `DELETE /api/quantlab/backtests/<id>` | One full run |

## Extension interface

Signals registered by a [plugin](plugins.md#quantlab-extensions) work in strategies without further code. A plugin can also register an execution model:

```python
from backend.analytics.quantlab.plugin_api import ExecutionModel, Param


def register(registry):
    registry.execution(
        ExecutionModel(
            id="my-plugin.half_spread",
            description="…",
            price=price,
            params=(Param("spread", 0.02, "Quoted spread"),),
        )
    )


def price(history, order):
    """The fill price, or None to refuse the order."""
    return order.price + order.side * order.params["spread"] / 2
```

`order` holds the side, quantity, trigger price, time, contract terms and price bars. `history` is the read-only signal input, so a model can read recorded books. `backtest.run(registry, history, strategy)` returns a result without saving it, for research inside a plugin's own jobs.

## Why not an existing engine

VectorBT is distributed under the Commons Clause, which conflicts with this project's licence. Backtrader runs a Python loop over every bar and indicator. Neither knows contract identity, when a value became available, or gaps in stored data, and those decide most of the correctness here. The simulator is a small event loop that skips the bars without a position or an entry signal.
