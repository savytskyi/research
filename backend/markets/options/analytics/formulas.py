"""Every options-analytics formula, defined once.

Row-level measures exist as SQL fragments, used by every aggregation query, and as Python twins
with the same semantics (tests assert parity). Comparison policies (changes, percentages, volume
spikes) are Python only and are applied to SQL-aggregated values. Nothing here is reimplemented
in the frontend.

NULL policy: a missing input gives a missing result. Missing is never turned into zero, and
percentages/ratios from a zero (or tiny) base are NULL with an explicit flag.
"""

import math

from backend.markets.instruments import FUTURES

from ..values import GREEK_SENTINELS, greek, normalized_delta, number, valid_number_sql

# Canonical IV ------------------------------------------------------------------------------
# Measured on the live CL chain (run 1, 2026-10-12): model_iv was present on every row with
# market data and lay inside [bid_iv, ask_iv] on all 226 rows that had both; bid/ask IVs were
# missing on ~3/4 of the rows (even quoted ones); tick-24 IV was sparse; last_iv follows stale
# trades (92P: last 1.07 vs 0.62/0.67 market). IBKR's model IV is also identical for the call and
# the put of a strike, which keeps the smile continuous through ATM. Hence:
#   1. model_iv                       (IBKR option computation, tick 13)
#   2. (bid_iv + ask_iv) / 2          when both > 0 and not inverted
#   3. implied_volatility             (tick 24)
#   last_iv is never used. Values <= 0 are invalid. Raw columns stay untouched.
IV_SOURCES = ("model", "bid_ask_mid", "tick24")


def _is_finite(value):
    return value is not None and math.isfinite(value)


def canonical_iv(row):
    """(iv, source) from an observation-like mapping; (None, None) when no valid IV exists."""
    model, bid, ask, tick = (
        number(row.get(k))
        for k in ("model_iv", "bid_iv", "ask_iv", "implied_volatility")
    )
    if _is_finite(model) and model > 0:
        return model, "model"
    if _is_finite(bid) and _is_finite(ask) and bid > 0 and ask >= bid:
        return (bid + ask) / 2, "bid_ask_mid"
    if _is_finite(tick) and tick > 0:
        return tick, "tick24"
    return None, None


def _iv_cases_sql(o, model, midpoint, tick):
    def valid(field):
        column = f"{o}.{field}"
        return f"({valid_number_sql(column)} AND {column} > 0)"

    return (
        f"(CASE WHEN {valid('model_iv')} THEN {model} "
        f"WHEN {valid('bid_iv')} AND {valid('ask_iv')} "
        f"AND {o}.ask_iv >= {o}.bid_iv THEN {midpoint} "
        f"WHEN {valid('implied_volatility')} THEN {tick} END)"
    )


def canonical_iv_sql(o="o"):
    return _iv_cases_sql(
        o,
        f"{o}.model_iv",
        f"({o}.bid_iv + {o}.ask_iv) / 2.0",
        f"{o}.implied_volatility",
    )


def iv_source_sql(o="o"):
    return _iv_cases_sql(o, "'model'", "'bid_ask_mid'", "'tick24'")


# Greeks: IBKR model computation, else the mean of the bid and ask computations.
GREEKS = ("delta", "gamma", "theta", "vega")


def canonical_greek(row, name):
    return canonical_greek_with_source(row, name)[0]


def canonical_greek_with_source(row, name, *, long_option=False):
    """Return the canonical Greek and the computation that supplied it."""
    model, bid, ask = (
        greek(name, row.get(f"{source}_{name}")) for source in ("model", "bid", "ask")
    )
    if long_option and name == "gamma":
        model, bid, ask = (
            v if v is not None and v >= 0 else None for v in (model, bid, ask)
        )
    if model is not None:
        return model, "model"
    if bid is not None and ask is not None:
        return (bid + ask) / 2, "bid_ask_mean"
    return None, None


def _greek_cases_sql(name, o, model, midpoint, *, long_option=False):
    def valid(source):
        column = f"{o}.{source}_{name}"
        if name == "delta":
            return f"({column} BETWEEN -1.0 AND 1.0)"
        sign = (
            f" AND {column} >= 0"
            if name == "vega" or (long_option and name == "gamma")
            else ""
        )
        return f"({valid_number_sql(column)} AND {column} != {GREEK_SENTINELS[name]}{sign})"

    return (
        f"(CASE WHEN {valid('model')} THEN {model} "
        f"WHEN {valid('bid')} AND {valid('ask')} THEN {midpoint} END)"
    )


def canonical_greek_sql(name, o="o", magnifier=None, *, long_option=False):
    """Canonical Greek; with ``magnifier`` (an SQL expression) converted to the quote unit (quote_unit_greek)."""
    greek = _greek_cases_sql(
        name,
        o,
        f"{o}.model_{name}",
        f"({o}.bid_{name} + {o}.ask_{name}) / 2.0",
        long_option=long_option,
    )
    if magnifier is None or name == "delta":
        return greek
    return f"({greek} {'/' if name == 'gamma' else '*'} {magnifier})"


# Price magnifier -----------------------------------------------------------------------------
# IBKR quotes some futures and their options in a magnified unit. CBOT grains (ZC, ZW, ZS) have
# multiplier 5000 (bushels) and priceMagnifier 100: strikes, bid/ask and the underlying price are in
# US cents/bu, so one quoted unit is worth 5000 / 100 = 50 USD per contract (CME: 1 cent = $50).
# IBKR's option computation (tick 13 and bid/ask computations) is NOT magnified. On the stored ZC chain
# of 2026-12-10 (452 strike, F 452.375 cents): model_und_price 4.5225, model_opt_price 0.0525, gamma
# 3.19 (Black-76 per +1 USD/bu: 3.3), vega 0.0035 and theta -0.0018, all USD/bu. Every other collected
# product (CL, MCL, NG, HG, GC, SI and their futures) has priceMagnifier 1.
# Analytics work in the quote unit: gamma is divided by the magnifier, vega and theta are multiplied by
# it (delta is unitless), and USD values use the point value multiplier / magnifier.
# The magnifier comes from the contract's IBKR details; KNOWN_PRICE_MAGNIFIERS covers rows stored without them.
KNOWN_PRICE_MAGNIFIERS = {
    symbol: spec.price_magnifier
    for symbol, spec in FUTURES.items()
    if spec.price_magnifier != 1
}


def price_magnifier(details, symbol=None):
    """IBKR priceMagnifier from contract details (a mapping), else the known value for ``symbol``, else 1."""
    value = (details or {}).get("priceMagnifier")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        value = None
    if value is not None and math.isfinite(value) and value > 0:
        return value
    return float(KNOWN_PRICE_MAGNIFIERS.get(symbol, 1))


def price_magnifier_sql(c="c"):
    """SQL twin of price_magnifier for a contract row alias with ``details`` and ``symbol`` columns."""
    known = " ".join(
        f"WHEN '{symbol}' THEN {value}"
        for symbol, value in KNOWN_PRICE_MAGNIFIERS.items()
    )
    value = f"TRY_CAST(json_extract_string({c}.details, '$.priceMagnifier') AS DOUBLE)"
    return (
        f"(CASE WHEN isfinite({value}) AND {value} > 0 THEN {value} "
        f"ELSE CASE {c}.symbol {known} ELSE 1.0 END END)"
    )


def quote_unit_greek(value, name, magnifier):
    """An IBKR Greek (per +1 unmagnified price unit) in the quote unit of strikes and prices."""
    if value is None or magnifier is None:
        return None
    if name == "gamma":
        return value / magnifier
    return value if name == "delta" else value * magnifier


def point_value(multiplier, magnifier=1.0):
    """Cash per one quoted price unit per contract (CL 1000, ZC 5000 / 100 = 50). NULL when unknown."""
    multiplier, magnifier = number(multiplier), number(magnifier)
    if multiplier is None or multiplier <= 0 or magnifier is None or magnifier <= 0:
        return None
    return multiplier / magnifier


def row_point_value(row):
    """point_value of an analytics row; rows without a ``price_magnifier`` are unmagnified."""
    return point_value(row.get("multiplier"), row.get("price_magnifier", 1.0))


def canonical_greek_source_sql(name, o="o"):
    """Which computation canonical_greek used: 'model' (IBKR model, tick 13) or 'bid_ask_mean'."""
    return _greek_cases_sql(name, o, "'model'", "'bid_ask_mean'")


# Volume: tick 8 (session volume), else the per-right option volume tick (29/30).
def volume(row):
    return row["volume"] if row.get("volume") is not None else row.get("option_volume")


def volume_sql(o="o"):
    return f"COALESCE({o}.volume, {o}.option_volume)"


def has_data_sql(o="o"):
    """Row carries any market value analytics can use."""
    return (
        f"({o}.open_interest IS NOT NULL OR {volume_sql(o)} IS NOT NULL OR {canonical_iv_sql(o)} IS NOT NULL "
        f"OR {o}.bid IS NOT NULL OR {o}.ask IS NOT NULL)"
    )


# Moneyness ---------------------------------------------------------------------------------
def moneyness(strike, future_price):
    """strike / F. NULL without a positive future price."""
    return (
        strike / future_price
        if strike is not None and future_price is not None and future_price > 0
        else None
    )


def moneyness_pct(strike, future_price):
    m = moneyness(strike, future_price)
    return (m - 1.0) * 100.0 if m is not None else None


# Gamma and delta exposure ------------------------------------------------------------------
# Units, verified on the live CL chain (run 1, 2026-10-12):
#   IBKR delta/gamma describe ONE option on ONE futures contract, per 1 price unit of the future
#   (USD/bbl for CL, priceMagnifier 1). On 464 rows with gamma > 1e-4, model_gamma divided by
#   Black-76 gamma (phi(d1) / (F sigma sqrt T), from IBKR's own model_iv and model_und_price) has
#   median 0.996; deltas lie in [-1, 1]. So the contract multiplier (1000 bbl for CL; one CL option
#   exercises into one CL future) is NOT inside IBKR's Greeks and is applied exactly once below.
#   Γ = IBKR gamma (canonical_greek: model, else bid/ask mean) in the quote unit (see "Price
#   magnifier"), sign untouched; F = the observation's underlying reference price; move = 0.01;
#   mult = contract multiplier in the measures in contracts or barrels, and the point value
#   (multiplier / priceMagnifier, USD per quoted price unit) in every USD measure. Both are the IBKR
#   multiplier for every product with priceMagnifier 1.
#
#   gamma_oi                    Γ·OI                      futures contracts of delta per +1 USD/bbl
#   abs_gamma_oi                |Γ|·OI                    same unit, sign-free
#   delta_change_1usd_bbl       Γ·OI·mult                 barrels of delta per +1 USD/bbl
#   delta_notional_change_1usd  Γ·OI·mult·F               USD of delta notional per +1 USD/bbl
#   gamma_notional_1pct         Γ·OI·mult·F²·move         USD of delta notional per 1% move of F
#   gross_gamma_exposure        |Γ|·OI·mult·F²·move       same unit, every option counts positively
#   gamma_curvature_pnl_1pct    ½·Γ·OI·mult·(move·F)²     USD second-order P&L of HOLDING the OI long, 1% move
#   signed_gex_proxy            +gross (C) / -gross (P)   gamma_notional unit; a CONVENTION (see gamma.py)
#   delta_oi                    Δ·OI                      futures contracts of delta
#   delta_notional              Δ·OI·mult·F               USD of delta notional
#
# Long vanilla options have Γ ≥ 0 (IBKR reports tiny negative noise, ~-1e-13, on deep wings), so
# gamma_oi ≈ abs_gamma_oi and gamma_notional_1pct ≈ gross_gamma_exposure. None of these says who
# holds the options: open interest has no side. Dealer-sign assumptions live in gamma.SCENARIOS.
# Missing Γ, Δ, OI, multiplier or F gives NULL (never 0). OI = 0 gives a real 0.
DEFAULT_GEX_MOVE = 0.01


def _product(*values):
    if any(v is None for v in values):
        return None
    out = 1.0
    for v in values:
        out *= v
    return out


def gamma_oi(gamma, open_interest):
    return _product(gamma, open_interest)


def abs_gamma_oi(gamma, open_interest):
    return _product(abs(gamma) if gamma is not None else None, open_interest)


def delta_change_1usd_bbl(gamma, open_interest, multiplier):
    return _product(gamma, open_interest, multiplier)


def delta_notional_change_1usd(gamma, open_interest, multiplier, future_price):
    return _product(gamma, open_interest, multiplier, future_price)


def gamma_notional_1pct(
    gamma, open_interest, multiplier, future_price, move=DEFAULT_GEX_MOVE
):
    return _product(gamma, open_interest, multiplier, future_price, future_price, move)


def gross_gamma_exposure(
    gamma, open_interest, multiplier, future_price, move=DEFAULT_GEX_MOVE
):
    return gamma_notional_1pct(
        abs(gamma) if gamma is not None else None,
        open_interest,
        multiplier,
        future_price,
        move,
    )


def gamma_curvature_pnl_1pct(
    gamma, open_interest, multiplier, future_price, move=DEFAULT_GEX_MOVE
):
    if future_price is None:
        return None
    return _product(
        0.5, gamma, open_interest, multiplier, move * future_price, move * future_price
    )


def signed_gex_proxy(gross, right):
    if gross is None or right not in ("C", "P"):
        return None
    return gross if right == "C" else -gross


def delta_oi(delta, open_interest):
    return _product(normalized_delta(delta), open_interest)


def delta_notional(delta, open_interest, multiplier, future_price):
    return _product(normalized_delta(delta), open_interest, multiplier, future_price)


# SQL twins. ``magnifier`` is an SQL expression (price_magnifier_sql) and ``point_value`` the USD per
# quoted price unit (multiplier / magnifier); gamma is converted to the quote unit first.
def gamma_oi_sql(o="o", magnifier=None):
    return f"({canonical_greek_sql('gamma', o, magnifier)} * {o}.open_interest)"


def _gamma_dollar_sql(gamma, o, point_value, move):
    return f"({gamma} * {o}.open_interest * {point_value} * {o}.underlying_price * {o}.underlying_price * {float(move)!r})"


def gamma_notional_1pct_sql(
    o="o", point_value="mult", move=DEFAULT_GEX_MOVE, magnifier=None
):
    return _gamma_dollar_sql(
        canonical_greek_sql("gamma", o, magnifier), o, point_value, move
    )


def gross_gamma_exposure_sql(
    o="o", point_value="mult", move=DEFAULT_GEX_MOVE, magnifier=None
):
    return _gamma_dollar_sql(
        f"ABS({canonical_greek_sql('gamma', o, magnifier)})", o, point_value, move
    )


def signed_gex_proxy_sql(
    o="o", c="c", point_value="mult", move=DEFAULT_GEX_MOVE, magnifier=None
):
    return f"(CASE {c}.right WHEN 'C' THEN 1 WHEN 'P' THEN -1 END * {gross_gamma_exposure_sql(o, point_value, move, magnifier)})"


# Changes -----------------------------------------------------------------------------------
def change(current, base):
    """current - base; NULL when either side is NULL (missing history is not zero)."""
    return current - base if current is not None and base is not None else None


def pct_change(current, base):
    """Percent change; NULL when either side is NULL or the base is zero (see change_flag)."""
    if current is None or base is None or base == 0:
        return None
    return (current - base) / abs(base) * 100.0


def change_flag(current, base):
    """Why a change/percentage is or is not available."""
    if base is None:
        return "no_base"
    if current is None:
        return "no_current"
    if base == 0:
        return "zero_to_zero" if current == 0 else "from_zero"
    return None


def oi_change(current, base):
    return dict(
        change=change(current, base),
        pct=pct_change(current, base),
        flag=change_flag(current, base),
    )


def iv_change(current, base):
    """Decimal difference and volatility points: 0.47 -> 0.54 is +0.07 / +7 vol points."""
    diff = change(current, base)
    flag = "no_base" if base is None else "no_current" if current is None else None
    return dict(
        change=diff, vol_points=diff * 100.0 if diff is not None else None, flag=flag
    )


# Volume ------------------------------------------------------------------------------------
def mean(values):
    present = [v for v in values if v is not None]
    return (sum(present) / len(present) if present else None), len(present)


def volume_spike(current, baseline_mean, baseline_count, *, min_periods, min_baseline):
    """current / trailing mean. Returns (ratio, flag).

    NULL when the current volume is missing, fewer than ``min_periods`` baseline values exist
    ('insufficient_history'), or the baseline mean is zero ('zero_baseline') or below
    ``min_baseline`` contracts ('low_baseline'): a ratio against ~0 is noise, not a spike.
    """
    if current is None:
        return None, "no_current"
    if baseline_mean is None or baseline_count < min_periods:
        return None, "insufficient_history"
    if baseline_mean == 0:
        return None, "zero_baseline"
    if baseline_mean < min_baseline:
        return None, "low_baseline"
    return current / baseline_mean, None


def volume_oi_ratio(volume_value, open_interest):
    """volume / OI, only for a positive OI."""
    if volume_value is None or open_interest is None or open_interest <= 0:
        return None
    return volume_value / open_interest


def put_call_ratio(put_value, call_value):
    if put_value is None or call_value is None or call_value <= 0:
        return None
    return put_value / call_value


# OTM smile ---------------------------------------------------------------------------------
# Below F the put IV, above F the call IV. Within +/- atm_band (moneyness units) of F the two
# are blended linearly by distance, w_call = 0.5 + (K/F - 1) / (2 * band), so the curve is
# continuous and K = F is the call/put average. A missing side inside the band falls back to
# the side that exists (source records it); outside the band only the OTM side is used.
def smile_point(strike, future_price, call_iv, put_iv, atm_band):
    """(iv, source) with source 'C', 'P' or 'blend'; (None, None) when the required side is missing."""
    m = moneyness(strike, future_price)
    if m is None:
        return None, None
    w_call = 1.0 if m > 1 else 0.0 if m < 1 else 0.5
    if atm_band and atm_band > 0:
        w_call = min(1.0, max(0.0, 0.5 + (m - 1.0) / (2.0 * atm_band)))
    if 0.0 < w_call < 1.0:
        if call_iv is not None and put_iv is not None:
            return w_call * call_iv + (1.0 - w_call) * put_iv, "blend"
        if call_iv is not None:
            return call_iv, "C"
        return (put_iv, "P") if put_iv is not None else (None, None)
    if w_call == 1.0:
        return (call_iv, "C") if call_iv is not None else (None, None)
    return (put_iv, "P") if put_iv is not None else (None, None)


def interpolate_at(points, x):
    """Linear interpolation of sorted [(x, y)] at x; NULL outside the range (no extrapolation)."""
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    if len(points) == 1 and points[0][0] == x:
        return points[0][1]
    return None
