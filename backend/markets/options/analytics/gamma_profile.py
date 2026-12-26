"""Gamma profile across hypothetical futures prices (static-IV, Black-76), zero crossings, peaks.

Observed IBKR gamma describes each option at the CURRENT futures price only. The profile instead
RECOMPUTES every option's gamma (Black-76, black76.py) at each price of a grid around the current
price, holding the inputs given by an IV-dynamics model:

    static IV (default)  each option keeps its observed implied volatility at every grid price.
                         "static-IV gamma profile": it does not predict how the surface moves.

Other IV dynamics (sticky strike with a smile, sticky delta / moneyness, ...) plug in as another
``IVModel`` whose ``vol(inputs, prices)`` returns σ per (grid price, option); nothing else changes.

At a hypothetical price P, per option (same units as gamma.py / formulas.py, with P in place of F):

    Γ(P)                    Black-76 gamma with the option's K, T, σ(P), discount
    gross_gamma_exposure    |Γ(P)|·OI·mult·P²·move     USD of delta notional per 1 % move at P
    signed_gex_proxy        +gross (C) / -gross (P)    convention, never dealer gamma
    gamma_oi                Γ(P)·OI                    futures contracts of delta per +1 USD/bbl
    delta_oi                Δ(P)·OI                    futures contracts

Grid: shifts applied to the future's reference price F (mean observation price of the future in
the snapshot, the price the strike profile uses): 'pct' P = F·(1 + s/100) (default -20 % .. +20 %
in 0.25 % steps), 'abs' P = F + s in price units (e.g. ±20 USD in 0.5 steps). The total across
futures is the sum of every future's curve at the SAME shift (a parallel shift of the curve,
in % or in USD); its zero crossings are therefore shifts, not prices.

Zero crossings of the signed proxy: every sign change between adjacent grid points (a run of exact
zeros between opposite signs counts once, at its midpoint; a touch without sign change does not
count). Each bracket is first linearly interpolated, then refined by bisection on the exact
recomputed profile. Primary crossing = the crossing nearest the current price (shift 0); a tie
goes to the lower price. Zero, one or several crossings are all returned.
"""

from dataclasses import dataclass, field
from datetime import timezone
from math import isfinite

import numpy as np

from ..expiration import MONTHLY_CLASS, cutoff_label, row_last_trade
from ..rates import growth_factor
from ..volatility.pipeline import SECONDS_PER_YEAR, parse_time
from . import black76
from . import formulas as f

METHOD_VERSION = "gamma-profile-2"
GRID_MODES = ("pct", "abs")
CURVES = (
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "gamma_oi",
    "delta_oi",
)
REGIMES = ("positive_proxy", "near_zero", "negative_proxy")

UNITS = dict(
    price="futures price units (USD/bbl for CL)",
    shift_pct="percent change of the future's reference price",
    shift="price units added to the future's reference price (grid mode abs)",
    gross_gamma_exposure="USD of delta notional per 1% move at the hypothetical price (|Γ(P)|·OI·mult·P²·move)",
    signed_gex_proxy="same unit, calls +, puts - (convention, not positioning)",
    gamma_oi="futures contracts of delta per +1 USD/bbl at the hypothetical price (Γ(P)·OI)",
    delta_oi="futures contracts (Δ(P)·OI)",
    signed_gex_ratio="signed_gex_proxy / gross_gamma_exposure, dimensionless in [-1, 1]",
)
DEFINITIONS = dict(
    gamma_profile="static-IV gamma profile: Black-76 gamma recomputed at each hypothetical futures price with each "
    "option's observed IV, strike, time to expiry and open interest held fixed. A what-if over the "
    "futures price, not a forecast of the volatility surface or of open interest.",
    signed_gex_zero_level="Futures price (or curve shift, for several futures) where the summed signed GEX proxy of "
    "the profile crosses zero. A gamma_flip_proxy: the signs are a convention (calls +, "
    "puts -), so this is NOT a dealer gamma flip.",
    primary_signed_gex_zero_level="The crossing nearest the current price; ties go to the lower price.",
    gamma_regime="Descriptive state of the observed signed GEX proxy: near_zero when |signed| <= "
    "neutral_ratio x gross, else positive_proxy / negative_proxy. No trading prediction attached.",
)


@dataclass(frozen=True)
class ProfileSettings:
    grid: str = "pct"
    range_pct: float = 20.0
    step_pct: float = 0.25
    range_abs: float = 20.0
    step_abs: float = 0.5
    iv_model: str = "static"
    min_hours_to_expiry: float = (
        0.0  # options closer to expiry than this are excluded (0: only expired)
    )
    zone_share: float = (
        0.8  # gross concentration zone: grid prices with gross >= share x global max
    )
    regime_neutral_ratio: float = 0.05  # |signed| <= ratio x gross -> near_zero
    refine_iterations: int = (
        60  # bisection steps per bracket (0 = linear interpolation only)
    )
    move: float = f.DEFAULT_GEX_MOVE
    symbol: str = "CL"
    option_trading_class: str = MONTHLY_CLASS["CL"]
    discounting: str = "premium_paid_upfront"

    def __post_init__(self):
        if self.grid not in GRID_MODES:
            raise ValueError(f"grid must be one of {GRID_MODES}")
        step, span = (
            (self.step_pct, self.range_pct)
            if self.grid == "pct"
            else (self.step_abs, self.range_abs)
        )
        if not step > 0 or not span > 0:
            raise ValueError("profile range and step must be positive")
        if self.iv_model not in IV_MODELS:
            raise ValueError(
                f"Unknown IV model {self.iv_model!r}; known: {', '.join(IV_MODELS)}"
            )

    def cache_config(self):
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


# IV dynamics ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class IVModel:
    """How each option's volatility responds to a hypothetical futures price.

    ``vol(inputs, prices)`` -> σ broadcastable to ``prices`` (grid x options). The static model
    ignores ``prices``; a sticky-delta model would read inputs.strike / prices and a stored smile.
    """

    name: str
    label: str
    description: str

    def vol(self, inputs, prices):
        raise NotImplementedError


class StaticIV(IVModel):
    def vol(self, inputs, prices):
        return inputs.iv


IV_MODELS = {
    m.name: m
    for m in (
        StaticIV(
            "static",
            "static-IV gamma profile",
            "Each option keeps its observed implied volatility (canonical IV: IBKR model IV, else bid/ask mid, "
            "else tick 24) at every hypothetical futures price. The volatility surface is not moved.",
        ),
    )
}


def iv_model_info(model):
    return dict(name=model.name, label=model.label, description=model.description)


# Grid ----------------------------------------------------------------------------------------
def shifts(settings):
    """Grid shifts including 0 exactly: k·step for k = -n..n (pct or price units)."""
    step, span = (
        (settings.step_pct, settings.range_pct)
        if settings.grid == "pct"
        else (settings.step_abs, settings.range_abs)
    )
    n = int(round(span / step))
    return [k * step for k in range(-n, n + 1)]


def shifted_price(reference, shift, mode):
    return reference * (1.0 + shift / 100.0) if mode == "pct" else reference + shift


def shift_of(reference, price, mode):
    if reference is None or price is None:
        return None
    return (price / reference - 1.0) * 100.0 if mode == "pct" else price - reference


# Inputs --------------------------------------------------------------------------------------
@dataclass
class ProfileInputs:
    """Model inputs of the usable rows of one snapshot, as aligned numpy arrays."""

    rows: list
    strike: np.ndarray
    iv: np.ndarray
    years: np.ndarray
    is_call: np.ndarray
    oi: np.ndarray
    mult: np.ndarray
    usd: np.ndarray  # point value: USD per quoted price unit (formulas.row_point_value)
    discount: np.ndarray
    future: np.ndarray  # future_con_id per row
    excluded: dict = field(default_factory=dict)  # reason -> {rows, observed_gross}

    def mask(self, con_id):
        return self.future == con_id


EXCLUSION_REASONS = (
    "no_open_interest",
    "no_multiplier",
    "no_iv",
    "no_future_price",
    "non_positive_future_price",
    "expired",
    "unverified_expiration",
    "invalid_option",
)


def time_to_expiry(row, settings):
    """Years from the observation's capture time to the option expiry cut-off (ACT/365)."""
    return _years_until(row, row_last_trade(row, settings.symbol))


def _years_until(row, expires):
    if expires is None:
        return None
    captured = parse_time(row["captured_at"])
    return (
        expires.astimezone(timezone.utc) - captured
    ).total_seconds() / SECONDS_PER_YEAR


def valid_open_interest(value):
    return value is not None and isfinite(value) and value >= 0 and value % 1 == 0


def prepare(rows, settings, rate, *, valuation_at=None):
    """ProfileInputs from raw snapshot rows (gamma_store.snapshot_rows, with ``iv``).

    ``rate`` is a rates.RateQuote (continuously compounded). Rows are excluded, with the reason
    and the observed gross exposure they carry, when OI, multiplier, IV or F is missing or the
    option expires within ``min_hours_to_expiry``. OI = 0 stays in (a real zero).
    """
    kept, excluded = [], {}
    for r in rows:
        reason = None
        if r.get("qualification_issue"):
            reason = r["qualification_issue"]
        elif not valid_open_interest(r.get("open_interest")):
            reason = "no_open_interest"
        elif not black76.positive_finite(r.get("multiplier")):
            reason = "no_multiplier"
        elif r.get("future_price") is None or not isfinite(r["future_price"]):
            reason = "no_future_price"
        elif r["future_price"] <= 0:
            reason = "non_positive_future_price"
        elif not black76.positive_finite(r.get("iv")):
            reason = "no_iv"
        elif not black76.positive_finite(r.get("strike")) or r.get("right") not in (
            "C",
            "P",
        ):
            reason = "invalid_option"
        else:
            expires_at = valuation_at or row_last_trade(r, settings.symbol)
            years = _years_until(r, expires_at)
            if years is None:
                reason = "unverified_expiration"
            elif years * 365.0 * 24.0 <= settings.min_hours_to_expiry or years <= 0:
                reason = "expired"
        if reason:
            slot = excluded.setdefault(reason, dict(rows=0, observed_gross=None))
            slot["rows"] += 1
            gross = r.get("gross_gamma_exposure")
            if gross is not None:
                slot["observed_gross"] = (slot["observed_gross"] or 0.0) + gross
            continue
        kept.append(dict(r, years=years, expires_at=expires_at))
    years = np.array([r["years"] for r in kept], dtype=float)
    discount = np.array(
        [1.0 / growth_factor(settings.discounting, rate.rate, t) for t in years],
        dtype=float,
    )
    return ProfileInputs(
        rows=kept,
        strike=np.array([r["strike"] for r in kept], dtype=float),
        iv=np.array([r["iv"] for r in kept], dtype=float),
        years=years,
        is_call=np.array([r["right"] == "C" for r in kept], dtype=bool),
        oi=np.array([r["open_interest"] for r in kept], dtype=float),
        mult=np.array([r["multiplier"] for r in kept], dtype=float),
        usd=np.array([f.row_point_value(r) for r in kept], dtype=float),
        discount=discount,
        future=np.array([r["future_con_id"] for r in kept], dtype=np.int64),
        excluded=excluded,
    )


# Evaluation ----------------------------------------------------------------------------------
def _subset(inputs, mask):
    return ProfileInputs(
        rows=None,
        strike=inputs.strike[mask],
        iv=inputs.iv[mask],
        years=inputs.years[mask],
        is_call=inputs.is_call[mask],
        oi=inputs.oi[mask],
        mult=inputs.mult[mask],
        usd=inputs.usd[mask],
        discount=inputs.discount[mask],
        future=inputs.future[mask],
    )


def curves_at(inputs, prices, settings):
    """Summed curves of ``inputs`` at each price in ``prices`` (1-D) -> {curve: np.ndarray}."""
    prices = np.asarray(prices, dtype=float)
    if inputs.strike.size == 0:
        zeros = np.zeros(prices.shape)
        return {c: zeros.copy() for c in CURVES}
    p = prices[:, None]
    vol = IV_MODELS[settings.iv_model].vol(inputs, p)
    gam = black76.gamma_array(p, inputs.strike, inputs.years, vol, inputs.discount)
    dlt = black76.delta_array(
        p, inputs.strike, inputs.years, vol, inputs.is_call, inputs.discount
    )
    gross = np.abs(gam) * inputs.oi * inputs.usd * p * p * settings.move
    calls = np.where(inputs.is_call, gross, 0.0).sum(axis=1)
    puts = np.where(inputs.is_call, 0.0, gross).sum(axis=1)
    return dict(
        gross_gamma_exposure=calls + puts,
        call_gross_gamma_exposure=calls,
        put_gross_gamma_exposure=puts,
        signed_gex_proxy=calls - puts,
        gamma_oi=(gam * inputs.oi).sum(axis=1),
        delta_oi=(dlt * inputs.oi).sum(axis=1),
    )


def signed_at(inputs, price, settings):
    return float(curves_at(inputs, [price], settings)["signed_gex_proxy"][0])


# Zero crossings ------------------------------------------------------------------------------
def zero_crossings(xs, ys, evaluate=None, iterations=0):
    """Sign changes of ys over ascending xs. Each crossing: x (refined when ``evaluate`` is given),
    interpolated_x, bracket, direction ('negative_to_positive' / 'positive_to_negative' as x rises)
    and method ('bisection', 'linear' or 'grid_zero')."""
    out, last = [], None  # last = index of the previous nonzero value
    for i, y in enumerate(ys):
        if y is None or np.isnan(y):
            last = None  # a gap breaks the bracket: never interpolate across missing values
            continue
        if y == 0:
            continue
        if last is not None and (ys[last] > 0) != (y > 0):
            direction = "negative_to_positive" if y > 0 else "positive_to_negative"
            if (
                i - last > 1
            ):  # exact zeros in between: crossing at the middle of the zero run
                x = (xs[last + 1] + xs[i - 1]) / 2.0
                out.append(
                    dict(
                        x=x,
                        interpolated_x=x,
                        bracket=[xs[last], xs[i]],
                        direction=direction,
                        method="grid_zero",
                    )
                )
            else:
                x0, x1, y0, y1 = xs[last], xs[i], ys[last], y
                linear = x0 + (x1 - x0) * (0.0 - y0) / (y1 - y0)
                x, method = linear, "linear"
                if evaluate is not None and iterations > 0:
                    x, method = _bisect(evaluate, x0, x1, y0, iterations), "bisection"
                out.append(
                    dict(
                        x=x,
                        interpolated_x=linear,
                        bracket=[x0, x1],
                        direction=direction,
                        method=method,
                    )
                )
        last = i
    return out


def _bisect(evaluate, lo, hi, y_lo, iterations):
    for _ in range(iterations):
        mid = (lo + hi) / 2.0
        y = evaluate(mid)
        if y == 0:
            return mid
        if (y > 0) == (y_lo > 0):
            lo, y_lo = mid, y
        else:
            hi = mid
    return (lo + hi) / 2.0


def primary_crossing(crossings, current):
    """Crossing nearest ``current``; ties go to the lower level."""
    if not crossings or current is None:
        return None
    return min(crossings, key=lambda c: (abs(c["x"] - current), c["x"]))


# Gross peaks ---------------------------------------------------------------------------------
def gross_peaks(xs, ys, zone_share):
    """Global maximum, interior local maxima (a plateau counts once, at its first point) and
    concentration zones (contiguous x ranges with y >= zone_share x global max)."""
    values = [y for y in ys if y is not None and not np.isnan(y)]
    if not values or max(values) <= 0:
        return dict(global_max=None, local_maxima=[], zones=[])
    top = max(values)
    g = next(i for i, y in enumerate(ys) if y == top)  # first = lowest x on ties
    edge = lambda i: i in (0, len(ys) - 1)
    local = []
    for i in range(1, len(ys) - 1):
        yi, prev = ys[i], ys[i - 1]
        if (
            yi is None
            or prev is None
            or np.isnan(yi)
            or np.isnan(prev)
            or not yi > prev
        ):
            continue  # not rising into i (also skips the inside of a plateau)
        j = i + 1
        while j < len(ys) and ys[j] == yi:
            j += 1  # first point after a plateau starting at i
        if j < len(ys) and ys[j] is not None and not np.isnan(ys[j]) and yi > ys[j]:
            local.append(dict(x=xs[i], value=yi, share_of_global_max=yi / top))
    zones, start = [], None
    for i, y in enumerate(list(ys) + [None]):
        inside = y is not None and not np.isnan(y) and y >= zone_share * top
        if inside and start is None:
            start = i
        elif not inside and start is not None:
            peak = max(range(start, i), key=lambda k: (ys[k], -k))
            zones.append(
                dict(
                    low=xs[start],
                    high=xs[i - 1],
                    peak=xs[peak],
                    peak_value=ys[peak],
                    at_grid_edge=edge(start) or edge(i - 1),
                )
            )
            start = None
    return dict(
        global_max=dict(x=xs[g], value=top, at_grid_edge=edge(g)),
        local_maxima=local,
        zones=zones,
    )


# Regime --------------------------------------------------------------------------------------
def signed_ratio(signed, gross):
    return signed / gross if signed is not None and gross else None


def regime(signed, gross, neutral_ratio):
    """positive_proxy / near_zero / negative_proxy from the signed GEX PROXY only; None without gamma."""
    ratio = signed_ratio(signed, gross)
    if ratio is None:
        return None
    if abs(ratio) <= neutral_ratio:
        return "near_zero"
    return "positive_proxy" if ratio > 0 else "negative_proxy"


# Profiles ------------------------------------------------------------------------------------
def _points(grid, prices, curves):
    return [
        dict(shift=s, price=p, **{c: float(curves[c][i]) for c in CURVES})
        for i, (s, p) in enumerate(zip(grid, prices))
    ]


def _with_price(crossing, reference, mode):
    """Crossing in a single future's price space: x is a price; add shift and distance."""
    price = crossing["x"]
    return dict(
        crossing,
        price=price,
        distance=price - reference,
        distance_pct=(price / reference - 1.0) * 100.0,
        shift=shift_of(reference, price, mode),
    )


def _observed(rows):
    gross = [
        r["gross_gamma_exposure"]
        for r in rows
        if r.get("gross_gamma_exposure") is not None
    ]
    signed = [
        r["signed_gex_proxy"] for r in rows if r.get("signed_gex_proxy") is not None
    ]
    return dict(
        gross_gamma_exposure=sum(gross) if gross else None,
        signed_gex_proxy=sum(signed) if signed else None,
    )


def future_profile(inputs, con_id, reference, all_rows, settings):
    """Profile of one future on its own price axis."""
    sub = _subset(inputs, inputs.mask(con_id))
    grid = shifts(settings)
    prices = [shifted_price(reference, s, settings.grid) for s in grid]
    keep = [i for i, p in enumerate(prices) if p > 0]
    grid, prices = [grid[i] for i in keep], [prices[i] for i in keep]
    curves = curves_at(sub, prices, settings)
    now = {c: float(v[0]) for c, v in curves_at(sub, [reference], settings).items()}
    crossings = [
        _with_price(c, reference, settings.grid)
        for c in zero_crossings(
            prices,
            list(curves["signed_gex_proxy"]),
            lambda p: signed_at(sub, p, settings),
            settings.refine_iterations,
        )
    ]
    primary = primary_crossing(crossings, reference)
    peaks = gross_peaks(
        prices, list(curves["gross_gamma_exposure"]), settings.zone_share
    )
    for item in [peaks["global_max"], *peaks["local_maxima"]]:
        if item:
            item.update(
                price=item["x"],
                distance=item["x"] - reference,
                shift=shift_of(reference, item["x"], settings.grid),
            )
    used_rows = [r for r in inputs.rows if r["future_con_id"] == con_id]
    observed_used = _observed(used_rows)
    observed_all = _observed(all_rows)
    return dict(
        reference_price=reference,
        points=_points(grid, prices, curves),
        at_current=dict(price=reference, **now),
        signed_gex_ratio_at_current=signed_ratio(
            now["signed_gex_proxy"], now["gross_gamma_exposure"]
        ),
        signed_gex_zero_levels=crossings,
        primary_signed_gex_zero_level=primary,
        gross_gamma_peaks=peaks,
        observed_at_current=observed_used,
        model_to_observed_gross=(
            now["gross_gamma_exposure"] / observed_used["gross_gamma_exposure"]
            if observed_used["gross_gamma_exposure"]
            else None
        ),
        coverage=_coverage(len(all_rows), len(used_rows), observed_used, observed_all),
    )


def _coverage(rows, used, observed_used, observed_all):
    return dict(
        rows=rows,
        used=used,
        excluded_rows=rows - used,
        used_share_of_observed_gross=(
            observed_used["gross_gamma_exposure"] / observed_all["gross_gamma_exposure"]
            if observed_used["gross_gamma_exposure"] is not None
            and observed_all["gross_gamma_exposure"]
            else None
        ),
    )


def total_profile(inputs, references, all_rows, settings):
    """All selected futures shifted together by the same shift (pct or abs); x = shift."""
    grid = shifts(settings)
    subs = {c: _subset(inputs, inputs.mask(c)) for c in references}
    valid = [
        i
        for i, s in enumerate(grid)
        if all(shifted_price(ref, s, settings.grid) > 0 for ref in references.values())
    ]
    grid = [grid[i] for i in valid]

    def at(shift_values):
        out = {c: np.zeros(len(shift_values)) for c in CURVES}
        for con_id, ref in references.items():
            part = curves_at(
                subs[con_id],
                [shifted_price(ref, s, settings.grid) for s in shift_values],
                settings,
            )
            for c in CURVES:
                out[c] += part[c]
        return out

    curves = at(grid)
    now = {c: float(v[0]) for c, v in at([0.0]).items()}
    crossings = [
        dict(c, shift=c["x"])
        for c in zero_crossings(
            grid,
            list(curves["signed_gex_proxy"]),
            lambda s: float(at([s])["signed_gex_proxy"][0]),
            settings.refine_iterations,
        )
    ]
    peaks = gross_peaks(grid, list(curves["gross_gamma_exposure"]), settings.zone_share)
    observed_used = _observed(inputs.rows)
    observed_all = _observed(all_rows)
    return dict(
        axis="shift",
        points=[
            dict(shift=s, **{c: float(curves[c][i]) for c in CURVES})
            for i, s in enumerate(grid)
        ],
        at_current=dict(shift=0.0, **now),
        signed_gex_ratio_at_current=signed_ratio(
            now["signed_gex_proxy"], now["gross_gamma_exposure"]
        ),
        signed_gex_zero_levels=crossings,
        primary_signed_gex_zero_level=primary_crossing(crossings, 0.0),
        gross_gamma_peaks=peaks,
        observed_at_current=observed_used,
        model_to_observed_gross=(
            now["gross_gamma_exposure"] / observed_used["gross_gamma_exposure"]
            if observed_used["gross_gamma_exposure"]
            else None
        ),
        coverage=_coverage(
            len(all_rows), len(inputs.rows), observed_used, observed_all
        ),
    )


def scenario_profile(profile, call_weight, put_weight, mode):
    """A future profile (future_profile) re-signed by a dealer scenario's side weights:
    call_contribution = w_C x call gross, put_contribution = w_P x put gross, signed_gex = their sum.
    Weights (+1, -1) give the signed proxy itself, whose bisection-refined crossings are reused; other
    weights are crossed on the grid (linear interpolation, the same zero_crossings rules)."""
    reference = profile["reference_price"]

    def signed(point):
        call, put = (
            call_weight * point["call_gross_gamma_exposure"],
            put_weight * point["put_gross_gamma_exposure"],
        )
        return dict(call_contribution=call, put_contribution=put, signed_gex=call + put)

    points = [
        dict(
            price=p["price"],
            shift=p["shift"],
            gross_gamma_exposure=p["gross_gamma_exposure"],
            call_gross_gamma_exposure=p["call_gross_gamma_exposure"],
            put_gross_gamma_exposure=p["put_gross_gamma_exposure"],
            **signed(p),
        )
        for p in profile["points"]
    ]
    if (call_weight, put_weight) == (1.0, -1.0):
        crossings, primary = (
            profile["signed_gex_zero_levels"],
            profile["primary_signed_gex_zero_level"],
        )
    else:
        crossings = [
            _with_price(c, reference, mode)
            for c in zero_crossings(
                [p["price"] for p in points], [p["signed_gex"] for p in points]
            )
        ]
        primary = primary_crossing(crossings, reference)
    now = profile["at_current"]
    return dict(
        points=points,
        zero_crossings=crossings,
        nearest_zero_crossing=primary,
        at_current=dict(
            price=reference,
            gross_gamma_exposure=now["gross_gamma_exposure"],
            call_gross_gamma_exposure=now["call_gross_gamma_exposure"],
            put_gross_gamma_exposure=now["put_gross_gamma_exposure"],
            **signed(now),
        ),
    )


def meta(settings, rate, priced_rows=()):
    return dict(
        method_version=METHOD_VERSION,
        label=IV_MODELS[settings.iv_model].label,
        iv_model=iv_model_info(IV_MODELS[settings.iv_model]),
        pricing_model="black76",
        grid=dict(
            mode=settings.grid,
            range=settings.range_pct if settings.grid == "pct" else settings.range_abs,
            step=settings.step_pct if settings.grid == "pct" else settings.step_abs,
            unit="percent" if settings.grid == "pct" else "price",
        ),
        rate=dict(
            rate=rate.rate, source=rate.source, as_of=rate.as_of, fallback=rate.fallback
        ),
        discounting=settings.discounting,
        move=settings.move,
        option_expiry_cutoff=cutoff_label(r["expires_at"] for r in priced_rows),
        min_hours_to_expiry=settings.min_hours_to_expiry,
        zone_share=settings.zone_share,
        regime_neutral_ratio=settings.regime_neutral_ratio,
        units=UNITS,
        definitions=DEFINITIONS,
    )
