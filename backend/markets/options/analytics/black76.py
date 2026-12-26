"""Black-76 Greeks for options on futures (scalar and numpy-vectorized).

Black-76 prices a European option on a futures price F (no spot, no carry, no dividend yield):

    d1 = (ln(F/K) + σ²T/2) / (σ√T),   d2 = d1 - σ√T,   D = discount factor
    call = D·(F·N(d1) - K·N(d2)),     put = D·(K·N(-d2) - F·N(-d1))
    delta_call = D·N(d1),   delta_put = -D·N(-d1) = D·(N(d1) - 1)
    gamma = D·φ(d1) / (F·σ·√T)        (identical for calls and puts)

Conventions (same as options/volatility/calculator.black76_price):
  * F, K in price units (USD/bbl for CL); Greeks are per ONE option on ONE future per +1 price
    unit of F: the contract multiplier is not inside them (matches IBKR).
  * σ is a decimal annual volatility (0.40 = 40 %), T years (ACT/365 in seconds).
  * D = 1 / growth_factor(discounting, r, T) from options/rates.py: e^{-rT} for CME NYMEX LO
    (premium paid up front), 1 for futures-style margined options. A spot Black-Scholes formula
    would instead use e^{-qT} with a carry term and a spot delta; neither applies to a future.

Invalid inputs (F, K, σ or T not positive/finite) give NaN in the vector functions and None in
the scalar ones: never 0, so a row without a usable model input is visibly missing.
"""

import math

import numpy as np

MIN_SCENARIO_IV = 0.01
SQRT_2PI = math.sqrt(2.0 * math.pi)


def positive_finite(*values):
    return all(v is not None and math.isfinite(v) and v > 0 for v in values)


def d1(forward, strike, years, vol):
    if not positive_finite(forward, strike, years, vol):
        return None
    sd = vol * math.sqrt(years)
    return (math.log(forward / strike) + 0.5 * sd * sd) / sd


def gamma(forward, strike, years, vol, discount=1.0):
    """Black-76 gamma of one option (calls and puts share it)."""
    x = d1(forward, strike, years, vol)
    if x is None or discount is None:
        return None
    return (
        discount
        * math.exp(-0.5 * x * x)
        / SQRT_2PI
        / (forward * vol * math.sqrt(years))
    )


def delta(forward, strike, years, vol, right, discount=1.0):
    x = d1(forward, strike, years, vol)
    if x is None or discount is None or right not in ("C", "P"):
        return None
    n = 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))
    return discount * (n if right == "C" else n - 1.0)


# Vectorized ----------------------------------------------------------------------------------
_erf = np.frompyfunc(
    math.erf, 1, 1
)  # numpy has no erf and scipy is not a dependency (~0.1 s per 1.5M values)


def norm_cdf_array(x):
    return 0.5 * (1.0 + _erf(np.asarray(x, dtype=float) / math.sqrt(2.0)).astype(float))


def d1_array(forward, strike, years, vol):
    """Broadcasting d1; NaN where any input is not positive and finite."""
    forward, strike, years, vol = (
        np.asarray(v, dtype=float) for v in (forward, strike, years, vol)
    )
    ok = (
        (forward > 0)
        & (strike > 0)
        & (years > 0)
        & (vol > 0)
        & np.isfinite(forward * strike * years * vol)
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        sd = vol * np.sqrt(years)
        out = (np.log(forward / strike) + 0.5 * sd * sd) / sd
    return np.where(ok, out, np.nan)


def gamma_array(forward, strike, years, vol, discount=1.0):
    """Broadcasting Black-76 gamma (see module docstring)."""
    x = d1_array(forward, strike, years, vol)
    forward, years, vol = (np.asarray(v, dtype=float) for v in (forward, years, vol))
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        return (
            np.asarray(discount, dtype=float)
            * np.exp(-0.5 * x * x)
            / SQRT_2PI
            / (forward * vol * np.sqrt(years))
        )


def delta_array(forward, strike, years, vol, is_call, discount=1.0):
    """Broadcasting Black-76 delta; ``is_call`` boolean array (False = put)."""
    x = d1_array(forward, strike, years, vol)
    n = np.where(np.isnan(x), np.nan, norm_cdf_array(np.nan_to_num(x)))
    return np.asarray(discount, dtype=float) * np.where(is_call, n, n - 1.0)


def delta_sensitivities_array(
    forward, strike, years, vol, delta, discount, effective_rate
):
    """Long-option Vanna per unit IV and Charm per elapsed ACT/365 year.

    The continuously compounded effective rate is zero for undiscounted futures-style margin.
    Inputs are aligned arrays from the base Black-76 valuation.
    """
    x = d1_array(forward, strike, years, vol)
    d2 = x - vol * np.sqrt(years)
    discounted_density = discount * np.exp(-0.5 * x * x) / SQRT_2PI
    return (
        -discounted_density * d2 / vol,
        effective_rate * delta + discounted_density * d2 / (2 * years),
    )
