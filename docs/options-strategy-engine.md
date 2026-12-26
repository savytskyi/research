# Options strategy engine

Strategy Finder evaluates normalized option chains and produces in-memory research results. A scan resolves its instrument keys against the Research catalog, collects the union of the selected expiration windows once per instrument, and reuses the result for all selected modes. Provider fallback operates on whole chains and preserves the exact contract identity. Progress events identify the current instrument and strategy. Cancellation returns completed instruments and stops at the next collection or evaluation checkpoint.

## Run a scan

Save a local JSON preset. This example restricts discovery to a strike range for a reviewed equity instrument.

```json
{
  "provider": "ibkr",
  "instruments": [
    {"key": "stock:301", "min_strike": "180", "max_strike": "240"}
  ],
  "strategies": ["credit_put", "calendar_call", "overpriced_options", "put_call_ratio"],
  "volatility_regime": "mid_iv",
  "volatility_lookback": "1Y",
  "overrides": {
    "credit_put": {"pricing": "bid_ask", "min_credit": 100, "min_iv_percentile": 40}
  }
}
```

```sh
python -m backend.markets.options.strategies /path/to/preset.json --progress
```

The command writes results to stdout and progress to stderr. Preset files belong to the caller. The engine does not store scan results.

Use `kind:catalog-id` for equities and `future:PRODUCT:YYYYMM` for an exact configured futures delivery. Each instrument can specify strike bounds, listing series and a known next earnings date. Narrow broad windows for providers with a qualification or snapshot limit. Use `fallback` for an ordered list of configured alternative providers. Provider capability or collection errors appear with the affected instrument. Add the optional [margin settings](options-margin.md) to estimate capital or compare selected brokers.

The `MODES` registry in `backend.markets.options.strategies.config` lists the 33 trade modes and two diagnostics, along with their defaults. `StrategyRules` defines the validated override fields. Volatility, ratios and distances use decimals such as `0.25` for 25%. IV rank and percentiles use a 0–100 scale. Cash filters require matching `cash_currency` and apply to the stated position size. Wing widths use the 100-multiplier equivalent. A wing-width setting of 5 means 500 currency units of strike difference per contract, including for futures options.

Python callers can use `new_research_scanner()` or inject providers, a resolver and a history reader into `StrategyScanner`. For offline use, pass a normalized `OptionChain`, its local valuation date and optional `ResearchContext` directly to `StrategyEngine`.

## Interpret a result

- A positive net premium is a credit. A negative net premium is a debit. The midpoint estimate requires a valid two-sided market for every leg. The bid/ask estimate buys at the ask and sells at the bid. Legs can be delayed, frozen or indicative, as shown on each result. A bid/ask estimate is a leg-by-leg snapshot and carries no execution or size guarantee.
- Exact expiration metrics apply to recognized linear deliverables with consistent currencies, underlying, series and expiration. They use contract quantities and multipliers, and assume every leg reaches expiration. For futures options the calculator allows negative settlement prices. Early exercise, assignment timing, funding and trading costs can affect realized results. Mixed expirations and unsupported payout terms have an explicit payoff status and no exact maximum profit, loss or breakeven. Broker margin is outside these calculations.
- Historical rank, percentile and realized volatility use the shared volatility service. Futures IV may be a rolling product series, identified separately from the exact delivery used for realized volatility. The scanner can use the completed session close as a labeled reference price when a snapshot does not contain one. Turn on `require_history` to require sufficient history for technical filters, or turn off `use_technical_filters` to omit the chart-based screens. Explicit IV and RV range filters require usable observations.
- Candidate ordering is specific to the strategy and quote currency. Examples include credit divided by gross wing width for credit verticals, return on actual expiration risk for butterflies, and observed quote ratios for calendars.
- Overpriced-options detection requires a bid IV and a comparable reference model price and IV from the provider. It reports the bid/model disagreement, costs, and any same-expiration defined-risk hedge found at bid/ask prices. Put/call volume reports coverage for both sides. A zero or unavailable denominator yields an unavailable ratio. Both diagnostics produce observations.
