# Options analytics API (`/api/options/*`)

Ready-to-plot endpoints over the stored IBKR futures-options snapshots and the [analytics layer](../backend/markets/options/analytics/). The frontend never queries single options, rebuilds
smiles, computes GEX or changes, or resolves snapshot dates.

```
GET /api/options/<endpoint>?…   (frontend/server/routes/markets.ts → frontend/server/options/optionsAnalytics.ts)
  └─ python -m backend.markets.options.api <endpoint> '<json params>'   (backend/markets/options/api.py: validation + response shape)
       └─ backend.markets.options.analytics.OptionsAnalytics            (every formula, snapshot resolution, SQL)
```

`backend.markets.options.api` does no arithmetic. It validates parameters, calls `OptionsAnalytics`, selects
fields, and attaches snapshot metadata. The TS layer only forwards parameters. It caches a
response until its inputs change, and gzips it. The inputs are the collected data, the day,
`config/options.json` and the rate files that config names. The collected-data version is the
`backend.markets.options.data.commit` marker (storage lock dir), touched after every committed write of collected data. A request
reads on one read-only connection; the derived caches it materializes (snapshot catalog, gamma summaries, profiles
and trace) are short separate write transactions on the `derived` channel, so they do not invalidate responses
(`backend.markets.options.analytics.session`). Python is `$PYTHON`, else `.venv/bin/python`, else `python3`. `$OPTIONS_DB` (a
legacy `backend.markets.options.sqlite3` path) selects the storage root (`backend.markets.options.store`).

## Routes and parameters

Expiry-scoped routes take `future` (local symbol `CLZ6` or conId), `expiry` (`YYYYMMDD` or
`YYYY-MM-DD`) and, only when the same expiry date exists in two trading classes, `class` (e.g.
`LO`). `as_of` (ISO datetime) replays: the latest completed snapshot at/before it is "current".
`compare` = `prior` (the completed snapshot immediately before current, same day allowed) | `previous` (latest snapshot of the previous trading date) | `1w` | `1m` | `YYYY-MM-DD` (latest snapshot with trading date ≤ it) |
ISO datetime (latest snapshot captured ≤ it). A non-preset target is reported as key `custom`.

| Route | Parameters (default) | Returns |
| --- | --- | --- |
| `futures` | `symbol` (CL), `on` (today) | futures nearest first: `con_id`, `local_symbol`, `contract_month`, `last_trade_date`, `position` (1 = front among unexpired at `on`), `position_label` (front/second/…/expired), `tracked` (in latest finished run), expiry coverage, `latest_captured_at` |
| `expiries` | `future`, `on` | option expiries of the future: class, expiry, `dte`, `monthly`, contract and snapshot counts, `latest_snapshot` with completeness |
| `snapshots` | expiry, `start`/`end` (trading dates), `limit` (100, ≤1000), `cursor`, `include_incomplete` (0), `as_of` | catalogued snapshots newest first with completeness and `run` metadata; `presets` = resolved current/previous/1W/1M; `next_cursor` (keyset) |
| `smile` | expiry, `compare` (`previous,1w,1m`, ≤6), `mode` (`otm`/`calls`/`puts`/`both`), `x` (`strike`/`moneyness`), `as_of` | `series[]`: `current` + each comparison, each with its resolved `snapshot`, `requested_date/at`, `status`, `reason`, `duplicate_of`, `future_price`, `atm_iv`, `curves.{otm|calls|puts}[]` of `{x, strike, moneyness_pct, iv, quoted, source_right|iv_source}`; per-right points add `model_iv`, `bid_iv`, `ask_iv`, `open_interest`, `volume`, OTM points list them per used contract in `contracts[]` |
| `oi` | expiry, `compare` (previous), `strike_min`/`strike_max`, `as_of` | per strike `{call,put,total}_oi`, `_oi_compare`, `_oi_change`, `_oi_change_pct`, `_oi_change_flag` |
| `volume` | expiry, `strike_min`/`strike_max`, `as_of` | per strike `{call,put,total}_volume`, `_volume_avg` (trailing mean), `_volume_avg_count`, `_volume_spike`, `_volume_spike_flag`, `_volume_oi`; `baseline` (trading dates used) |
| `gex` | expiry, `compare` (previous), `strike_min`/`strike_max`, `as_of` | per strike `call_gamma`, `put_gamma`, `{call,put,total}_{gamma_oi,gross_gamma_exposure,signed_gex_proxy}` plus `_compare` and `_change`; `definitions` |
| `chain` | expiry, `strike_min`/`strike_max`, `as_of` | one row per contract (strike × C/P): OI, `oi_change_{prior,previous,1w,1m}` (+ `_flag`), volume, `volume_avg`, `volume_spike` (+ `_flag`), IV, `iv_change_vol_points_{prior,previous,1w,1m}`, delta, gamma, gamma OI, gross GEX, signed GEX proxy; `snapshots` holds current/prior/previous/1w/1m |
| `movers` | expiry, `side` (`combined`/`calls`/`puts`), `against` (prior/previous/1w/1m), `metrics` (`oi_increase,oi_decrease,volume,volume_spike,iv_increase,iv_decrease,gross_gamma`; also `oi`, `signed_gex_abs`), `limit` (10, ≤50), `as_of` | `rankings.<metric>` = `{label, field, status, rows[]}`; status `ok` / `empty` / `no_data` (no current snapshot) / `no_comparison` / `insufficient_history` |
| `strike-history` | expiry, `strike`, `right` (C/P), `start`/`end` | `points[]` oldest first: date, capture time, F, OI, volume, IV, Greeks, gamma OI, gross GEX, signed GEX proxy; `coverage` (expiry snapshots vs observed) |
| `heatmap` | expiry, `metric` (`oi`, `oi_change`, `volume`, `volume_spike`, `iv`, `iv_change`, `gamma_oi`, `gross_gamma_exposure`, `signed_gex_proxy`), `side` (combined), `granularity` (`daily`/`snapshot`), `start`/`end`, `strike_min`/`strike_max` | `dates[]`, `strikes[]`, `values[strike][date]`, `columns[]` (run, capture time, F, completeness), `unit`, `value_range` |
| `overview` | expiry, `compare` (previous), `top` (5, ≤20), `as_of` | `freshness` (latest completed snapshot of the expiry regardless of `as_of`, `age_hours`, `expected_window` = the most recent ended schedule window, `stale` = the latest snapshot predates its start (a due snapshot is missing; nights and weekends are not stale), `snapshots` count, `history` = more than one, `last_attempt` / `last_success` of the scheduled sync), `summary` (F, ATM IV, call/put/total OI and volume, put/call ratios, gamma OI, gross GEX with its call/put split, signed GEX proxy), the same for `comparison`, `changes`, `coverage` counts, `top.{oi,volume,gross_gamma}` strikes |

Heatmap range: default `start` = 180 days (`daily`) / 14 days (`snapshot`) before `end` (default:
latest snapshot's trading date). The limit is 730 / 31 days. Only `snapshots` is paginated. The
other routes return one expiry's aggregated strikes (a few hundred rows at most).

## Response examples (synthetic fixture, trimmed)

`GET /api/options/smile?future=CLZ6&expiry=20261117&compare=1w,2026-08-01`

```json
{"status": "ok", "expiry": {"expiry_id": 1, "future": "CLZ6", "future_con_id": 1001, "future_expiry": "20261120",
  "trading_class": "LO", "expiry": "20261117", "multiplier": 1000.0},
 "mode": "otm", "x_mode": "strike", "x_label": "Strike", "atm_band": 0.01,
 "series": [
  {"key": "current", "label": "Current", "status": "ok", "requested_at": "latest", "reason": null, "duplicate_of": null,
   "snapshot": {"run_id": 4, "trading_date": "2026-10-12", "captured_at": "2026-10-12T20:00:00.000Z", "future_price": 95.0,
                "contracts": 6, "with_oi": 5, "completeness": {"data": 1.0, "oi": 0.8333, "volume": 1.0, "iv": 1.0, "gamma": 0.8333}},
   "future_price": 95.0, "atm_iv": 0.455,
   "curves": {"otm": [{"x": 90.0, "strike": 90.0, "moneyness_pct": -5.2632, "iv": 0.52, "source_right": "P", "quoted": false},
                      {"x": 95.0, "strike": 95.0, "moneyness_pct": 0.0, "iv": 0.455, "source_right": "blend", "quoted": false}]}},
  {"key": "1w", "label": "1W", "status": "ok", "requested_date": "2026-10-05", "snapshot": {"trading_date": "2026-10-05", "…": "…"},
   "future_price": 95.0, "atm_iv": 0.38, "curves": {"otm": ["…"]}},
  {"key": "2026-08-01", "status": "no_data", "requested_date": "2026-08-01", "snapshot": null,
   "reason": "no completed snapshot at or before the requested date", "atm_iv": null, "curves": {"otm": []}}],
 "warnings": ["2026-08-01: no completed snapshot at or before the requested date (requested 2026-08-01)"]}
```

`GET /api/options/oi?future=CLZ6&expiry=20261117&compare=1w`

```json
{"status": "ok", "expiry": {"…": "…"}, "future_price": 95.0,
 "snapshots": {"current": {"preset": "current", "status": "ok", "requested_at": "latest", "snapshot": {"…": "…"}},
               "comparison": {"preset": "1w", "key": "1w", "status": "ok", "requested_date": "2026-10-05", "snapshot": {"…": "…"}}},
 "warnings": [], "notes": ["CME open interest is published once per day: …"],
 "strikes": [{"strike": 95.0, "moneyness_pct": 0.0,
   "call_oi": 200.0, "call_oi_compare": 80.0, "call_oi_change": 120.0, "call_oi_change_pct": 150.0, "call_oi_change_flag": null,
   "put_oi": 100.0, "put_oi_compare": 80.0, "put_oi_change": 20.0, "put_oi_change_pct": 25.0, "put_oi_change_flag": null,
   "total_oi": 300.0, "total_oi_compare": 160.0, "total_oi_change": 140.0, "total_oi_change_pct": 87.5, "total_oi_change_flag": null}]}
```

`GET /api/options/heatmap?future=CLZ6&expiry=20261117&metric=oi_change&start=2026-10-05`

```json
{"status": "ok", "metric": "oi_change", "side": "combined", "granularity": "daily", "unit": "contracts",
 "range": {"start": "2026-10-05", "end": null},
 "dates": ["2026-10-05", "2026-10-09", "2026-10-12"],
 "columns": [{"run_id": 2, "trading_date": "2026-10-05", "captured_at": "2026-10-05T20:00:00.000Z", "future_price": 95.0,
              "completeness": {"data": 1.0, "oi": 1.0, "volume": 1.0, "iv": 1.0, "gamma": 1.0}}, "…"],
 "strikes": [90.0, 95.0, 100.0],
 "values": [[60.0, 20.0, 130.0], [60.0, 20.0, 120.0], [60.0, 20.0, null]],
 "value_range": {"min": 20.0, "max": 130.0}, "definitions": null}
```

`GET /api/options/overview?future=CLZ6&expiry=20261117`

```json
{"status": "ok", "dte": 36, "snapshots": {"current": {"…": "…"}, "comparison": {"…": "…"}}, "warnings": [],
 "summary": {"future_price": 95.0, "atm_iv": 0.455, "call_oi": 610.0, "put_oi": 400.0, "total_oi": 1010.0,
             "put_call_oi_ratio": 0.6557, "call_volume": 101.0, "put_volume": 85.0, "total_volume": 186.0,
             "put_call_volume_ratio": 0.8416, "gamma_oi": 36.1, "gross_gamma_exposure": 3258025.0, "signed_gex_proxy": 1092025.0},
 "comparison": {"call_oi": 270.0, "…": "…"}, "changes": {"call_oi": 340.0, "atm_iv": 0.065, "…": "…"},
 "coverage": {"contracts": 6, "call_oi": 3, "put_oi": 2, "call_volume": 3, "put_volume": 3, "gamma": 5},
 "top": {"oi": [{"rank": 1, "strike": 90.0, "moneyness_pct": -5.2632, "value": 310.0, "call": 10.0, "put": 300.0,
                 "signed_gex_proxy": -532475.0}, "…"], "volume": ["…"], "gross_gamma": ["…"]},
 "definitions": {"signed_gex_proxy": "+gross for calls, -gross for puts. … this is NOT dealer gamma.", "…": "…"}}
```

## Data quality

- Every expiry-scoped response has `snapshots` (or `series` / `columns` / `points`) with the
  **resolved** snapshot: `run_id`, `trading_date`, `captured_at`, `future_price`, coverage counts
  and `completeness` (share of the expiry's rows with data / OI / volume / IV / gamma).
- A missing comparison gives `status: "no_data"`, `snapshot: null`, a `reason`, the
  `requested_date`/`requested_at`, and an entry in `warnings`. Its values are `null` with flag
  `no_base`. Nothing is substituted silently. A comparison that resolves to an older date (e.g. 1M →
  nearest earlier snapshot) reports both the requested and the resolved date. Smile series that
  resolve to the same run carry `duplicate_of`. A comparison that resolves to the current snapshot
  (changes all zero), or to a later one (a target after a replayed `as_of`), is also listed in `warnings`.
- Strike rows are the strikes observed in the current snapshot. A strike seen only in the
  comparison snapshot (not collected now) is not listed: its ΔOI is unknown, not −OI.
- NULL is never turned into 0. Combined (call + put) strike values are NULL when one side lacks the
  value. Overview totals sum the contracts that have a value, and `coverage` gives the counts.
- `signed_gex_proxy` is a sign convention (+calls, −puts), **not dealer gamma**. The `definitions`
  block says so in every gamma response.
- Prices, strikes, F and Greeks are in the contract's quote unit; USD values use the point value
  `multiplier / priceMagnifier` (IBKR contract details). CBOT grains (ZC, ZW, ZS) are quoted in US cents/bu
  with multiplier 5000 and priceMagnifier 100 (1 cent = 50 USD per contract), while IBKR computes their Greeks
  per USD/bu: gamma is divided and vega/theta multiplied by the magnifier when read
  (`analytics/formulas.py`, "Price magnifier"). Every other collected product has priceMagnifier 1.
- An expiry with no completed snapshot returns `status: "no_data"` with empty arrays (HTTP 200).
- No database yet: HTTP 200 `{"status": "unavailable", "detail": "…"}`. The database is never
  created by a read.

## Gamma / GEX routes (`/api/options/gamma-*`)

`backend.markets.options.gamma_api`, registered in `backend.markets.options.api`. Same contract: validation, field selection and
pivoting only. Every number comes from the gamma engine:
`gamma_profile`, `gamma_compare`, `gamma_contributions`, `gamma_term_structure`, `gamma_price_profile`,
`gamma_series`, `gamma_flip_history`, `gamma_heatmap`. Field names are the engine's (`gross_gamma_exposure`,
`call_gross_gamma_exposure`, `signed_gex_proxy`, `delta_oi` = delta exposure in futures contracts,
`delta_notional` in USD, ...) and every response carries their `units`.

Common parameters: `symbol` (CL); `future` (actual contract, local symbol or conId) **or** `rank` (1 = front
at the snapshot, ≤ 12); `expiry` (`YYYYMMDD`, or `all` / absent = all expiries of the future summed per
strike) with `class` when ambiguous; `run` (a snapshot run id) or `as_of` (replay: latest run at/before it), else
the latest run; `scope` = `full` (default: full-chain runs only) |
`any` (also narrowed runs such as the volatility job). `compare` = `previous,1w,1m` plus at most one custom
date or datetime (key `custom`).

| Route | Parameters (default) | Returns |
| --- | --- | --- |
| `gamma-strikes` | future\|rank, expiry (all), strike_min/max, as_of | per strike: `moneyness`, `moneyness_pct`, call/put/total OI, `call_gamma`/`put_gamma` (raw IBKR gamma; one expiry only, NULL when summed), call/put/total `gamma_oi`, call/put/total gross, `signed_gex_proxy`, call/put/total `delta_oi`, `delta_notional`, `contracts`/`with_exposure`/`complete`; `future_price`, `totals` |
| `gamma-compare` | future\|rank, expiry, compare (previous,1w,1m), strike_min/max | `series[]` (current + each comparison): `requested_date/at`, `actual_date`, resolved `snapshot`, `contract`, `contract_rank` at that snapshot, `option_expiry`, `future_price`, `coverage`, `points[]` per strike; comparisons add `changes[]` per strike (`presence`, `*_change`) and `summary_changes` |
| `gamma-contracts` | as_of | one row per future ordered by rank (`label` "Front · CLX6"): price, option OI, futures OI, gross / call / put / signed / `gamma_oi` / delta, `largest_gross_gamma_strike`, `call_wall`, `put_wall`, `gross_wall`, `gamma_flip_proxy`, `distance_to_gamma_flip(_pct)`, regime, expiries, `coverage`; tracked contracts without options get a `no_data` row; `total` |
| `gamma-contributions` | as_of, top (all) | `contracts[]`, each `measures.{gross, signed, call gross, put gross, delta_oi, delta_notional}` = `{value, share_of_total, share_of_absolute}`; `totals`; `others` with `top` |
| `gamma-expiry-contributions` | future\|rank, as_of | the same per real option expiry of one future (`expiry_kind`: monthly / weekly_friday / ...) |
| `gamma-term` | as_of, depth (6) | one slot per rank 1…depth with the actual symbol; a rank whose contract has no options is `no_data` (NULL measures); `total` |
| `gamma-profile` | future\|rank, expiry (all), scenario (`calls_positive_puts_negative`), grid (pct\|abs), range, step, as_of | static-IV Black-76 profile: `points[]` = `{price, shift, gross_gamma_exposure, call_/put_gross_gamma_exposure, call_contribution, put_contribution, signed_gex}` under the scenario; `future_price`, `at_current`, `zero_crossings`, `nearest_zero_crossing`, `gross_gamma_max`, `gross_gamma_zones`, `rate`, `model_check`, `profile_coverage` (excluded rows by reason). Grid ≤ 2001 points |
| `gamma-flip-history` | future\|rank, start/end, granularity (daily) | `points[]`: date, contract, rank, price, `gamma_flip_proxy`, `distance_to_gamma_flip(_pct)`, all crossings, `signed_gex_at_current` (observed) and `_model`, regime, `gamma_flip_change`, `coverage`; `roll_markers` |
| `gamma-series` | future\|rank, start/end, granularity (daily) | `points[]`: gross / signed / call / put / OI / delta, `call_wall`, `put_wall`, `gross_wall`, `gamma_flip_proxy`, `change_from_previous`, `rank_change` (contract view), `roll_event` + `old/new_contract` (rank view), `coverage`; `roll_markers[]` |
| `gamma-snapshot-heatmap` | future (`front` = rolling, or an actual contract), expiry/class (contract only), days (1, **5**, 10, 20 CME sessions), end, unit (`usd_1pct` \| `futures_1usd`), range_pct (20; strikes around the latest F), strike_min/max, iv_expiry/iv_class | multi-day heatmap of panel 10: `sessions[]` (holidays, `expected_windows`, `price_range`), `columns[]` (one per full-chain snapshot: capture times, contract, F, roll, OI session + `oi_new` + `oi_base`, coverage, totals, distance bands, levels, `change` split, `implied_move`, `quotes`), `strikes[]`, `layers[name][strike][column]` (`call`, `put`, `call_oi`, `put_oi`, `call_oi_change`, `put_oi_change`, `gross_change`, `expiries` bit mask), `expiries[]`, `schedule`, `warnings` |
| `gamma-calendar` | future (**`all`** = every future, front-equivalent axis, or an actual contract), kind (**all** \| weekly \| monthly) or expiry/class, days (7, 14, **30**, 45, 60), range_pct (**20**) or price_min + price_max, step (auto), iv_shift (−10, −5, **0**, 5, 10 vol points), unit (`usd_1pct` \| `futures_1usd`), compare (**none** \| previous), run/as_of | calendarized surface of panel 11: `rows[]` (axis prices), `columns[]` (snapshot + calendar days: session/holiday, live contracts / OI share, expiring), `calls`/`puts[column][row]` (gross per side; sign applied by the client with `scenarios[]` A/B), `dominant`, `reference_line`, `flips`, `implied_move`, `peaks`, `expiry_steps`, `expiries[]`, `futures[]` (ratio to axis), `levels`, `at_reference` (model vs observed IBKR), `model`, `assumptions`, optional `comparison` (total / OI / IV / contract-set layers + exact headline) |
| `gamma-heatmap` | future (no rank), expiry (all), metric (`gross_gamma_exposure`), granularity, start/end, strike_min/max | `dates[]`, `strikes[]`, `values[strike][date]`, `columns[]` (run, time, F, coverage), `unit`, `value_range`. Metrics: gross, signed, call/put gross, gamma OI (call/put/combined), OI, delta OI, and `gross_gamma_exposure_change` / `signed_gex_proxy_change` / `gamma_oi_change` vs the previous column. Range: default 90 days (daily) / 14 (snapshot), limit 365 / 31 |
| `gamma-walls` | future\|rank, expiry (all), compare (previous,1w,1m), top (5, ≤ 20) | `current` and `comparisons[]`: `call_wall`, `put_wall`, `gross_wall` (strike, value, share, distance), `largest_gross_gamma_strike`, `top_strikes[]`; comparisons add `moves.{call_wall,put_wall,largest_gross_gamma_strike}` = `{current, base, change}` |
| `gamma-oi-changes` | future (no rank), expiry (all), side (`all`\|`calls`\|`puts`), compare (one of prior, previous, 1w, 1m, a date or a datetime; default previous), limit (10, ≤ 50), unit (`usd_1pct`\|`futures_1usd`), sort (`gamma`\|`oi`), as_of | daily option OI and gross gamma exposure changes matched by IBKR option conId: `increases[]` / `decreases[]` (strike, right, expiry, `dte`, `oi_base`, `oi_current`, `oi_change`, `oi_change_pct`, `gamma_base`, `gamma_current`, `gamma_status`, `gex_base`, `gex_current`, `gex_change`, `gex_change_oi`, `gex_change_reprice`, `future_price_base`, `future_price_current`, `volume_current`, `volume_base`, `option_con_id`), `strikes[]` (call / put net, added, removed, call / put / signed `gex_*`), `expiries[]` (every expiry of the future: added / removed per side, `expired_oi`, `no_base_*`, `state`), `totals`, `comparison`, `compatibility`, `source`. `status = incompatible` when the base is not an earlier trading date |
| `gamma-dealer-scenarios` | future or rank, expiry (all), class, move (1, in (0, 20] USD/bbl), iv_shift (CL, default +1 point), elapsed_days (CL, default 1), as_of / run, scope | hypothetical dealer gamma of one future (`backend.markets.options.analytics.dealer_scenarios`): `scenarios[]` A (dealers long calls, short puts) and B (short calls, long puts) with `net_gamma_futures` (futures contracts of delta per +1 USD/bbl = Γ·OI·option mult / futures mult), `net_gamma_barrels`, `net_dealer_gex` (USD /1%), `net_to_gross`, `regime` (`stabilizing` / `destabilizing` / `near_neutral` within `neutral_ratio` of gross), `hedges[]` per ±move (`local`: hedge ≈ −net gamma × move; `static_iv`: Black-76 deltas repriced at each option's own F ± move, IV / strike / expiry fixed; each `hedge_futures` + buy, − sell, `with_move`), `strikes[]` (`dealer_gex`, `call_dealer_gex`, `put_dealer_gex`, `dealer_gamma_futures`); `reference.signed_gex_proxy` (equals scenario A by construction); `short_dated_gamma_share`; CL `delta_sensitivity` contributions and coverage, described below |
| `iv-term-structure` | run (latest), compare (≤ 4 of `-N` sessions back 1..60, `YYYY-MM-DD`, `run:<id>`; default `-1,-5`), symbol | ATM IV per weekly and monthly expiry of one snapshot run and its comparisons (`backend.markets.options.analytics.iv_term`): `latest`/`comparisons[]` (`points[]` with `atm_iv` in percent, DTE, class, kind, future, quality/flags, quotes used, IBKR cross-check, `implied_move`, `straddle_move`, `changes` same expiry / same maturity; a date without a snapshot is `status: missing` with `nearest_earlier`, never substituted), `summary` (7–90D constant-maturity IV, spreads, changes, shape), `percentiles`, `history`, `ovx` (separate external benchmark), `runs` |
| `gamma-oi-coverage` | future (no rank), days (10, ≤ 60), as_of | per weekday (newest first) the latest usable run of that trading date: `oi_trading_date` (previous CME session; null on a holiday without a snapshot), `holiday` (CME holiday name or null), `run_id`, `full_chain`, `state` (`complete`\|`partial`\|`no_snapshot`\|`holiday`), expected / collected expiries, `expected`, `requested`, `captured` (with OI), `missing`, `coverage`, and `expiries[]` with the same per option expiry (`collected`\|`not_collected`). Missing is never zero OI |

Rules the routes keep from the engine:

- **Rank vs contract.** `rank` resolves to the actual contract at the current snapshot. Comparisons
  (`gamma-compare`, `gamma-walls`) stay on that contract and report its `contract_rank` at each base. A rank
  series rolls: each roll is in `roll_markers` and on the point (`roll_event`), and its changes are NULL with
  flag `roll`. The heatmap takes no rank: one price axis needs one contract.
- **One current snapshot.** Every one-snapshot route resolves the run once (`gamma_snapshot`) and reads
  only it. A contract absent from that run is `no_data`; no route falls back to an older run that still
  had it.
- **Price axis.** Strike data is per future (or per expiry). Curve totals (`gamma-contracts.total`,
  contributions) have no strikes, walls or single price.

### CL vanna, charm and hedge scenarios

In Dealer Gamma Scenarios, `iv_shift` accepts −20 through +20 volatility points and `elapsed_days` accepts
0 through 30 elapsed 24-hour days, including fractional days. A point adds 0.01 to decimal annualized IV.
The IV/time projection holds each option's own futures price, open interest, strike and snapshot rate fixed.
European Black-76 uses the existing canonical IV, premium discounting and ACT/365 clock from observation capture
to the series last-trading cutoff in the [expiration audit](option-expirations.md). For an option reaching expiry,
the time and combined projections use unchanged-futures payoff delta (call 1/0, put 0/−1, half-delta at the strike).
Downward shocks stop at 1% IV or the observed IV if it was already below 1%.

Vanna is the long-option derivative `∂Δ/∂σ`. Charm is `−∂Δ/∂T`, including the change in discounting.
The response scales these by 0.01 and 1/365 respectively, then applies the scenario sign × OI × option multiplier /
futures multiplier. The reported `vanna` is signed inventory delta in futures contracts per vol point and
`charm` is in futures contracts per elapsed day. `iv_delta_change`, `time_delta_change` and
`combined_delta_change` use direct repricing in futures contracts. Their interaction is combined minus IV-only
minus time-only. `hedge_futures` is the exact opposite of combined inventory delta change, with positive
meaning buy. The price-shock estimates in `hedges[]` use their original fixed-IV, fixed-time assumptions.

Scenario A assumes dealers hold calls long and puts short. B assumes the opposite. OI gives position size without
dealer side. All hedge amounts are theoretical delta neutralizers. Each scenario returns total, strike and
expiry contributions. Expiry identity includes date, trading class and catalog ID within the selected futures
contract. The response-level `delta_sensitivity` includes priced rows, priced and total known OI, exclusions,
rows reaching expiry and live rows hitting the IV floor. Eligibility uses the gamma profile's pricing input
checks and includes qualifying options with missing observed gamma. A missing projection indicates no usable
model inputs. The chart applies the selected strike window to the display, while totals cover the full selection.

### CL expected move

The expected move is the one-sigma calculation for a given futures mark, ATM IV and ACT/365
horizon. The existing gamma heatmap and calendar cone use this calculation with their own snapshot/ATM inputs.
The term-structure point `implied_move` uses that point's own exact futures price and filtered-midpoint Black-76
ATM IV. The formula is `F × (ATM IV / 100) × √T`. Differences in snapshot anchors,
expiry clocks and ATM quote selection can produce different values across views.

The separate `straddle_move` is the sum of the filtered bid/ask midpoints for the nearest available same-strike
call and put on that expiry and exact future, with the lower strike breaking ties. It includes the strike,
distance from F in percent, and the contributing quote quality flags. It is absent when there is no eligible pair.
Both amplitudes are in USD/bbl. The quoted straddle represents a premium, and the one-sigma move is a model estimate.

### Chain analytics

Stored commodity chains and the on-demand Options → Chains view return an `analytics` object for the
selected expiry and strike range. Scenario A/B use the CL inventory signs and calculation engine with
a +1 volatility-point, one-day shock. Vanna and charm use qualified IV and reported option OI, including
explicit zeros. The quoted straddle can be available independently. Its legs share the underlying, series,
expiry and strike. Eligible bids are positive, spreads are uncrossed and no wider than 25% of midpoint,
and the pair is within 5% of the underlying mark. The ±1σ formula is price × annualized ATM IV × √(ACT/365 years).

| Chain | Exercise and pricing | Multiplier and time convention |
| --- | --- | --- |
| NG ON | American, exact NG delivery. European Black-76 approximation. | 10,000 MMBtu. 14:30 ET settlement mark on the listed expiry date. |
| GC OG, SI SO, HG HXE | American, each tied to its exact COMEX futures delivery. European Black-76 approximation. | 100 troy oz, 5,000 troy oz, 25,000 lb. Listed expiry at 13:30, 13:25 and 13:00 ET respectively. |
| ZC OZC, ZW OZW, ZS OZS | American, exact CBOT delivery. European Black-76 approximation. | 5,000 bu and 14:20 ET on the listed expiry, with moves in US cents/bu. |
| SPX/SPXW, NDX/NDXP, RUT/RUTW | European, cash-settled on the listed index. Black–Scholes with continuous dividend yield. | $100 per index point. AM uses the opening settlement horizon. PM uses the regular or shortened session close. |
| Standard US stocks and ETFs, including SPY, QQQ and IWM | American, physical delivery of the exact listed stock or fund. Binomial delta with early exercise and a continuous dividend-yield approximation. | 100 shares and the regular or shortened underlying market close. |

Futures sensitivities use broker model IV. Their implied moves invert qualified bid/ask midpoints with
Black-76. Equity-chain implied moves use broker model IV at a qualified ATM pair. Equity sensitivities
also require the broker's model underlying price and dividend present value from the existing quote.
The equity models hold the inferred continuous yield fixed through a shock. A prior-session open-interest
observation can contribute to the scenario. The response exposes priced rows, known OI coverage,
exclusions and the configured rate source. Live and delayed chains can qualify independently.
Unknown series, mismatched multipliers or underlyings, unqualified feeds, invalid IV and missing OI
produce unavailable values for the affected analytics.

Specification references stand behind the expiry and product terms above.
[CME natural gas](https://www.cmegroup.com/markets/energy/natural-gas/natural-gas/specs/options),
[CME metals](https://www.cmegroup.com/markets/metals/metals-product-guide),
[CME grains](https://www.cmegroup.com/trading/agricultural/files/grain-and-oilseed-futures-options-fact-card.pdf),
[Cboe SPX](https://www.cboe.com/tradable-products/sp-500/spx-options/spx-specifications/),
[Cboe RUT](https://www.cboe.com/tradable_products/ftse_russell/russell_2000_index_options),
[Nasdaq NDX](https://www.nasdaq.com/products/north-american-markets/nasdaq-100-options-xnd-ndx),
[OCC ETF options](https://www.theocc.com/clearance-and-settlement/clearing/etf-options),
[IBKR option model inputs](https://www.interactivebrokers.com/docs/tws-api/protobuf/tick-option-computation).

### Data quality (`quality`)

One-snapshot routes: `snapshot_timestamp`, `snapshot` (run, trading date, first/last capture, run status,
`full_chain`), `coverage` = `{contracts, with_oi, with_gamma, with_exposure, oi_coverage, gamma_coverage,
exposure_coverage, complete}` (`gamma.coverage`: an exposure needs gamma, OI, multiplier and F),
`contracts_included`, `missing_contracts`, `expiries_included`, `missing_expiries`, `complete`, `warnings`.
Time series and the heatmap carry `coverage` and `missing_expiries` on every point / column, and `quality` = `{points, incomplete_points, complete,
first/last_snapshot, contracts_included, warnings}` (the first 10 warnings, then a count).

Incomplete data never looks complete:

- A total built from partial OI or gamma has `complete: false` and a warning that names the contract or
  expiry ("CLZ6 20261117 LO: gamma exposure from 5 of 6 option contracts (OI on 6, gamma on 5); totals are
  partial"). Strike rows carry their own `contracts` / `with_exposure` / `complete`.
- A contract that the snapshot's own collection run selected (`selected_futures` of that run, not of the
  latest run) that is live on the snapshot date but has no options in it (e.g. every expiry failed) is listed
  in `missing_contracts`. A run that recorded no selection falls back to the latest run's selection and
  says so in `warnings`. It forces `complete: false`, gets a `no_data` row in
  `gamma-contracts` and `gamma-term`, and is named in `warnings`.
- An option expiry of an included contract that the run should hold but has no data for (failed or not
  captured) is listed in `missing_expiries` (`gamma_store.missing_expiries`). It forces `complete: false` on
  any all-expiries total. An expiry counts as expected when it was catalogued before the run ended and expires
  on or after the run's trading date, which matches the collector's eligibility rule.
- A partial run, a narrowed run (`scope=any`), a missing or same-run comparison, and rows the price
  profile excludes (`no_open_interest`, `no_iv`, ...) are each a warning.

### Scenario metadata (`scenario`)

Every response with a signed figure has `scenario = {id, name, label, description, basis: 'assumption',
hypothetical: true, positioning: 'inferred_not_observed', positioning_observed: false, note}`. The default
is `calls_positive_puts_negative`, which equals `signed_gex_proxy`. `gamma-profile` also takes
`dealers_short_all` / `dealers_long_all`: the per-side curves are re-signed by the scenario's side weights
(`gamma.side_weights`, `gamma_profile.scenario_profile`). Under the default, the bisection-refined crossings
are reused. Other scenarios are crossed on the grid. A scenario whose weight reads more than the option
right (`Scenario.by_right = False`) is rejected (400): the profile has only per-side curves.

The routes call `gamma_price_profile` / `gamma_term_structure` with the configured rate chain
(`config/options.json → volatility.rates`), so `rate.fallback` is true only when the scheduled H.15 dataset is stale or
missing.

## Errors

JSON `{"error": "<message>"}`:

| HTTP | When |
| --- | --- |
| 400 | unknown or repeated parameter, missing `future`/`expiry`/`strike`/`right`/`metric`, malformed date/datetime/number, value not in the allowed set, limits exceeded, heatmap range too large or reversed, ambiguous expiry (message lists the trading classes: pass `class`) |
| 404 | unknown endpoint, unknown future, no such expiry on the future, no contract at that strike/right |
| 500 | Python failure (last stderr line in the message) or invalid output |

## Contract checks

The [Python API tests](../tests/test_options_api.py) and
[gamma API tests](../tests/test_options_gamma_api.py) cover fixture responses,
validation and historical comparison. The [Node adapter tests](../frontend/tests/optionsAnalytics.test.ts)
cover validation, status forwarding and response caching.

## Historical comparison coverage

Expiry overview, Gamma Compare, Gamma history and the observed snapshot heatmap report exposure changes from qualified pairs of the same option contract. Displayed snapshot levels sum observed values. Comparison coverage counts eligible pairs and gives reasons for exclusions, including absent contracts, missing measurements, different inputs and expiration by the exchange cutoff. The snapshot heatmap reports OI-driven change and repricing on the paired exposure set. Gamma Calendar compares modeled exposure on qualified pairs and displays one-sided coverage separately.

Earlier exports from these comparisons can show false changes when capture coverage differed. Historical replay can also have included a later capture in a custom expiry, gamma or IV-term comparison. These views recalculate from the archived observations on request. Saved QuantLab CL options studies preserve their original results and carry a comparison version on new runs.
