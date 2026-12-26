# Options margin research

Strategy Finder and standalone Margin Comparison use the same in-memory margin service. The option-chain provider and the preview brokers are selected independently. Each broker must resolve the exact normalized listing, including the underlying delivery, series, currency, expiry, strike, multiplier, exercise style, settlement and deliverable. The request keeps the same signed quantities and assumed limit prices at every broker. A missing or ambiguous listing, unsupported preview shape, or rejected limit produces an unavailable result for that broker.

## Strategy Finder

Add a `margin` object to a [Strategy Finder preset](options-strategy-engine.md). For example:

```json
{
  "provider": "ibkr",
  "instruments": [{"key": "stock:301", "min_strike": "180", "max_strike": "240"}],
  "strategies": ["naked_put", "credit_put"],
  "margin": {
    "mode": "broker_comparison",
    "brokers": ["ibkr", "saxo"],
    "comparison_currency": "USD",
    "shortlist_per_strategy": 12,
    "preview_limit_per_broker": 40,
    "filters": {"max_initial_capital": "4500", "min_return_on_margin": "0.025"}
  }
}
```

- `theoretical` calculates capital locally. The model uses fully funded expiration loss for supported bounded positions and gross strike collateral for a cash-secured short put. Net premium affects maximum loss and does not reduce the gross strike reserve. Mixed expirations, unsupported payout terms and unbounded losses can leave capital unavailable.
- `automatic` uses theoretical capital for eligible bounded structures with no uncovered short contracts. It requests previews for uncovered or otherwise unsupported structures.
- `broker_comparison` requests previews from selected brokers for shortlisted candidates and also reports available theoretical economics.

The scanner first applies the strategy's quote, structure and financial criteria. It then tests margin filters on the locally ranked shortlist per instrument, strategy and transaction currency. Rows retain the strategy's normal ranking. With margin filters enabled, the shortlist can be larger than the requested output limit. The scan limits preview attempts per broker and reuses identical priced trades inside that scan. Set `filters.broker` to require one selected broker's estimate. Without that field, at least one estimate from the active mode must pass all thresholds. Return thresholds are decimals, so `0.025` means 2.5%.

## Standalone Margin Comparison

Save a preset with the options universe and the shared `margin` settings.

```json
{
  "provider": "ibkr",
  "instruments": [{"key": "stock:301", "min_strike": "180", "max_strike": "240"}],
  "target_dte": 45,
  "expiration_tolerance": 10,
  "target_delta": "0.30",
  "rights": ["P", "C"],
  "quantity": 1,
  "margin": {"mode": "broker_comparison", "brokers": ["ibkr", "saxo"]}
}
```

```sh
python -m backend.markets.options.strategies /path/to/short-options.json --short-options --progress
```

The scanner picks the listed expiration nearest the target within the tolerance, preferring the earlier expiration on a tie. It chooses the priced contract closest to the signed target delta for each side. If usable Greeks are absent and an underlying reference price is available, it picks the nearest out-of-the-money strike, including at the money. If no such strike is quoted, it picks the nearest priced strike. The row gives the selection method and the reference price and source for either fallback. If option quotes omit the underlying price, IBKR and Saxo can request a quote for the exact underlying. The reference can be delayed or based on the last available close. Set `allow_strike_fallback` to false to require delta. The default assumed sell price is the displayed bid. `pricing: "midpoint"` is available. Broker-rejected prices remain unavailable at that broker.

## Read the results

- Premium is signed cash in the transaction currency after quantity and multiplier. Positive values are credits. Theoretical maximum loss and capital use the transaction currency and the stated expiration payoff assumptions.
- Broker rows retain the original amounts and reporting currency, with the account currency when independently identified. IBKR reports incremental changes to account initial and maintenance margin. Saxo reports side-specific precheck impacts and may return a generic margin field. The latter is reported separately. Both previews are account-dependent and can reflect existing positions, offsets and account configuration.
- The comparison currency defaults to the transaction currency. Provide `fx_rates` entries with `source_currency`, `target_currency`, `rate` and `source` to use an explicit rate or its inverse. Each rate is in target units per source unit. Supplied rates take precedence. A Saxo rate is usable only for the transaction currency and the independently identified account currency. When a conversion is unavailable, the original amounts remain available and the affected normalized amounts or ratios are omitted.
- Return on margin is gross short-option premium or maximum expiration profit divided by positive initial capital or initial margin impact, in the same currency. An account margin reduction or zero impact has no return ratio. Annualization is simple, using 365 divided by days to a single future expiration. These figures describe the assumed trade, before commissions, financing and taxes.
- JSON output is temporary. Neither workflow persists estimates to DuckDB.

## Provider setup and preview safety

- IBKR uses the existing gateway and market-data connection lock. Configure `IBKR_MARGIN_ACCOUNT` in the runtime environment if the session has multiple managed accounts. The dedicated preview session reads the account margin currency and verifies the serialized What-If flag before a packet can reach the socket. The general order wire path remains blocked. A gateway that rejects What-If under its read-only policy returns an unavailable result. See the [IBKR margin API](https://interactivebrokers.github.io/tws-api/margin.html) and the [provider setup guide](data-sources.md).
- Saxo uses a runtime OAuth session, discovers a unique eligible account, and qualifies standard US equity and ETF option roots from reference data. Set `SAXO_ACCOUNT_KEY` to choose among eligible accounts. The only trading API POST endpoints are the fixed [single-option precheck](https://www.developer.saxo/openapi/referencedocs/trade/v2/orders/post__trade__precheck) and [multi-leg precheck](https://www.developer.saxo/openapi/referencedocs/trade/v2/orders/post__trade__multileg_precheck), with redirects disabled.
- IBKR accepts whole-quantity single options through the guarded TWS protocol. SMART combo What-If requires a newer TWS API and separately verified serialization.
- Saxo can request one precheck for two to four exact standard stock or ETF option legs. Compatible terms and whole quantities are required. If the response lacks a usable whole-strategy margin impact or supplies ambiguous direction, the estimate is unavailable. Theoretical capital remains available independently for eligible structures.
