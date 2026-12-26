"""Option repricing for the stress tests: Black-76 on the futures price, the model the options stack already uses.

Reused, not reimplemented: ``black76_price`` / ``black76_implied_vol`` (options/volatility/calculator.py, the same
functions behind our ATM IV) and ``growth_factor`` (options/rates.py: e^{rT} for NYMEX premium-paid-up-front options).

Conventions (identical to the rest of the options stack):
  * F, K in USD/bbl; one option on ONE futures contract; the multiplier (bbl per contract) is applied by the caller.
  * sigma is a decimal annual volatility; T is ACT/365 in seconds to the option series cutoff.
  * A vol shock is in absolute vol points (+10 = +0.10), applied parallel to every option (sticky-strike: each option
    keeps its own IV and only shifts by the shock; the smile does not move with the price).
  * At or after expiry an option is worth its intrinsic value at the scenario price.

Limitation (disclosed in the API): NYMEX LO and weekly CL options are American-style; Black-76 is European. Early
exercise value is small for out-of-the-money futures options but not zero for deep in-the-money ones.
"""

import math

from backend.markets.options.rates import growth_factor
from backend.markets.options.volatility.calculator import (
    black76_implied_vol,
    black76_price,
)

YEAR_SECONDS = 365.0 * 86400.0
DAY_YEARS = 1.0 / 365.0


def years_between(start, end):
    return (end - start).total_seconds() / YEAR_SECONDS


def intrinsic(forward, strike, right):
    return max(forward - strike, 0.0) if right == "C" else max(strike - forward, 0.0)


def option_value(
    forward, strike, years, vol, right, discounting="premium_paid_upfront", rate=0.0
):
    """Black-76 value of one option per bbl; intrinsic at or after expiry. None when an input is unusable."""
    if (
        forward is None
        or strike is None
        or right not in ("C", "P")
        or not (math.isfinite(forward) and math.isfinite(strike))
    ):
        return None
    if years is None:
        return None
    if years <= 0:
        return intrinsic(forward, strike, right)
    if forward <= 0 or strike <= 0 or vol is None or not math.isfinite(vol) or vol <= 0:
        return None
    discount = 1.0 / growth_factor(discounting, rate, years)
    return black76_price(forward, strike, years, discount, vol, right)


def implied_vol(
    price, forward, strike, years, right, discounting="premium_paid_upfront", rate=0.0
):
    """Decimal Black-76 IV of a quoted price, None outside no-arbitrage bounds or without time value."""
    if price is None or forward is None or years is None or years <= 0:
        return None
    discount = 1.0 / growth_factor(discounting, rate, years)
    return black76_implied_vol(price, forward, strike, years, discount, right)


def shocked_vol(vol, shock_points, floor):
    """Absolute vol-point shock with a floor so a large negative shock never produces a zero or negative vol."""
    if vol is None:
        return None
    return max(vol + shock_points / 100.0, floor)


def model_greeks(
    forward,
    strike,
    years,
    vol,
    right,
    discounting="premium_paid_upfront",
    rate=0.0,
    bump=0.05,
):
    """Per-option Black-76 Greeks by central finite differences of ``option_value`` (same units as IBKR):
    delta per +1 USD/bbl, gamma per +1 USD/bbl, theta USD/bbl per calendar day, vega USD/bbl per vol point.
    Finite differences keep the Greeks consistent with exactly the function used to reprice the scenarios."""

    def value(f=forward, t=years, v=vol):
        return option_value(f, strike, t, v, right, discounting, rate)

    base = value()
    if base is None:
        return None
    if years <= 0:
        delta = payoff_delta(forward, strike, right)
        return dict(value=base, delta=delta, gamma=0.0, theta=0.0, vega=0.0)
    bump = min(bump, forward / 2)
    up, down = value(f=forward + bump), value(f=forward - bump)
    if up is None or down is None:
        return None
    later = value(t=max(years - DAY_YEARS, 0.0))
    v_up, v_down = vol + 0.005, max(vol - 0.005, 1e-6)
    vega_up, vega_down = value(v=v_up), value(v=v_down)
    vega_span = (v_up - v_down) * 100.0
    return dict(
        value=base,
        delta=(up - down) / (2 * bump),
        gamma=(up - 2 * base + down) / (bump * bump),
        theta=None if later is None else later - base,
        vega=None
        if vega_up is None or vega_down is None or vega_span <= 0
        else (vega_up - vega_down) / vega_span,
    )


def payoff_delta(forward, strike, right):
    if forward == strike:
        return 0.5 if right == "C" else -0.5
    return float(forward > strike) if right == "C" else -float(forward < strike)


def scenario_greeks(forward, strike, years, vol, right, discounting, rate, bump):
    """Scenario value, delta and gamma, including the zero-price continuation."""
    if strike is None or right not in ("C", "P") or (years > 0 and strike <= 0):
        return None
    if years > 0 and forward > 0:
        return model_greeks(forward, strike, years, vol, right, discounting, rate, bump)
    discount = 1.0 / growth_factor(discounting, rate, max(years, 0.0))
    return dict(
        value=discount * intrinsic(forward, strike, right),
        delta=discount * payoff_delta(forward, strike, right),
        gamma=0.0,
    )
