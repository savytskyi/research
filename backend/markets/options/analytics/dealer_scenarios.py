"""Dealer gamma scenarios: hypothetical dealer gamma and delta-hedge estimates for one future.

Open interest has no side, so nobody here knows the actual dealer inventory. Two what-if sign models
(the user picks one) assume who holds the open interest:

    A  dealers long calls, short puts    weight C +1, P -1   (= the signed GEX proxy convention)
    B  dealers short calls, long puts    weight C -1, P +1   (the mirror image of A)

Inputs are the measured rows of gamma.measure (IBKR canonical gamma, OI, option multiplier and the
option's OWN underlying futures price), so each option is hedged with the future it exercises into.
Per option (all rows of one future share that future's multiplier):

    gamma_futures   Γ·OI·mult_option / mult_future     futures contracts of delta per +1 price unit (USD/bbl)
    dealer_gamma    w(right)·gamma_futures               the dealers' net, in the same unit
    dealer_gex      w(right)·gross_gamma_exposure        USD of delta notional per 1 % move (gamma.py units)

Local hedge estimate for a small futures move m (default ±1 USD/bbl), first order in gamma:

    dealer option delta change  ≈ Σ dealer_gamma · m
    futures hedge change        ≈ -Σ dealer_gamma · m    (trade that restores delta neutrality)

Net dealer gamma > 0: the hedge trades against the move (sell into rallies, buy dips): stabilizing.
Net dealer gamma < 0: the hedge trades with the move: destabilizing. |net| within ``neutral_ratio`` of
the gross gamma is called near-neutral.

Cross-check (Black-76, static IV): each option's delta is recomputed at F_i and F_i + m with its own
strike, time to expiry, discounting and observed IV held fixed (black76.py), and the scenario-weighted
difference replaces Γ·m. It captures the change of gamma over the move (large near expiry) but, like
the local estimate, ignores changes in implied volatility, time, inventory, existing hedges and other
options or positions. Neither is a forecast of real futures orders.
"""

from dataclasses import dataclass

from functools import partial

import numpy as np

from ..expiration import ET, cutoff_clock
from ..rates import growth_factor
from . import black76
from . import gamma_profile as gp

METHOD_VERSION = "dealer-scenarios-3"
DEFAULT_IV_SHIFT = 1.0
DEFAULT_ELAPSED_DAYS = 1.0
MAX_IV_SHIFT = 20.0
MAX_ELAPSED_DAYS = 30.0
DEFAULT_MOVE = 1.0
SHORT_DATED_DAYS = 2.0  # options this close to expiry make the local (constant-gamma) estimate unreliable


@dataclass(frozen=True)
class DealerScenario:
    id: str
    name: str
    label: str
    description: str
    call_weight: float
    put_weight: float

    def weight(self, right):
        return {"C": self.call_weight, "P": self.put_weight}.get(right)


SCENARIOS = (
    DealerScenario(
        "A",
        "dealers_long_calls_short_puts",
        "A · Dealers long calls, short puts",
        "Hypothetical: dealers hold every call in open interest long and every put short (customers "
        "sell calls, buy puts). Same signs as the Signed GEX Proxy.",
        1.0,
        -1.0,
    ),
    DealerScenario(
        "B",
        "dealers_short_calls_long_puts",
        "B · Dealers short calls, long puts",
        "Hypothetical: dealers hold every call in open interest short and every put long (customers "
        "buy calls, sell puts). The mirror image of A.",
        -1.0,
        1.0,
    ),
)
BY_ID = {s.id: s for s in SCENARIOS}

UNITS = dict(
    gamma_futures="futures contracts of delta per +1 USD/bbl move of the underlying future (Γ·OI·option mult / "
    "futures mult)",
    gamma_barrels="barrels of delta per +1 USD/bbl (gamma_futures · futures multiplier)",
    dealer_gex="USD of delta notional per 1% move of F (w · |Γ|·OI·mult·F²·0.01)",
    hedge_futures="futures contracts to trade (+ buy, - sell) to restore delta neutrality after the move",
    move="USD/bbl added to each option's own underlying futures price",
    vanna="signed futures contracts of inventory delta per +1 volatility point",
    charm="signed futures contracts of inventory delta per elapsed 24-hour day",
    delta_change="signed futures contracts of inventory delta for each modeled IV/time effect",
    neutralizing_hedge="opposite of the modeled inventory delta change, in futures contracts (+buy, -sell)",
    iv_shift="volatility points, 1 point = 0.01 absolute annualized volatility",
    elapsed_days="elapsed 24-hour days using ACT/365",
)
DEFINITIONS = dict(
    scenario="Assumed dealer side of the open interest. Hypothetical: open interest does not show who is long "
    "or short, so these are not actual dealer gamma, and hedge figures are not real futures orders.",
    local_gamma="Hedge change ≈ -(net dealer gamma) x move: gamma held constant over the move (first order).",
    static_iv_check="Black-76 deltas recomputed at F and F + move with each option's IV, strike and expiry fixed; "
    "captures the gamma change across the move, still a static what-if.",
    stabilizing="Conditional on the scenario: IF dealers held that positioning, positive net dealer gamma means "
    "delta hedging would sell rallies and buy dips (dampening small moves).",
    destabilizing="Conditional on the scenario: IF dealers held that positioning, negative net dealer gamma means "
    "delta hedging would buy rallies and sell dips (amplifying small moves).",
    excludes="The price-move estimates hold IV and time fixed. All estimates hold inventory fixed and exclude "
    "existing hedges, other positions and dealer discretion.",
    delta_sensitivity="European Black-76 at fixed futures prices and rate. Reprice IV-only, time-only and "
    "combined shocks directly. At expiry use payoff delta (half at the strike). Downward IV shocks floor "
    "remaining IV at 1%, or the base IV if already lower.",
)


def _sum(values):
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def gamma_futures(row, futures_multiplier):
    """Futures contracts of delta per +1 price unit of one row (Γ·OI·option mult / futures mult); None when
    gamma, OI or a multiplier is missing."""
    goi, mult = row.get("gamma_oi"), row.get("multiplier")
    if goi is None or not mult or not futures_multiplier:
        return None
    return goi * mult / futures_multiplier


def hedge_regime(net, gross, neutral_ratio):
    """'stabilizing' / 'destabilizing' / 'near_neutral' from the net dealer gamma and the gross gamma."""
    if net is None or not gross:
        return None
    if abs(net) <= neutral_ratio * gross:
        return "near_neutral"
    return "stabilizing" if net > 0 else "destabilizing"


def hedge_from_delta_change(dealer_delta_change, move, futures_multiplier):
    """Futures trade restoring delta neutrality after the dealers' option delta changed by ``dealer_delta_change``."""
    if dealer_delta_change is None:
        return None
    hedge = -dealer_delta_change
    action = "none" if hedge == 0 else "buy" if hedge > 0 else "sell"
    return dict(
        move=move,
        dealer_delta_change=dealer_delta_change,
        hedge_futures=hedge,
        hedge_barrels=hedge * futures_multiplier if futures_multiplier else None,
        action=action,
        with_move=None if hedge == 0 else (hedge > 0) == (move > 0),
    )


def local_hedge(net_gamma_futures, move, futures_multiplier):
    """First-order (local gamma) estimate: dealer delta changes by net gamma x move."""
    return hedge_from_delta_change(
        None if net_gamma_futures is None else net_gamma_futures * move,
        move,
        futures_multiplier,
    )


def _delta(inputs, prices, *, years=None, iv=None, discount=None):
    return black76.delta_array(
        prices,
        inputs.strike,
        inputs.years if years is None else years,
        inputs.iv if iv is None else iv,
        inputs.is_call,
        inputs.discount if discount is None else discount,
    )


def _sensitivity_changes(inputs, price, base, scale, settings, rate, shock, model=None):
    iv_shift, elapsed_days = shock
    remaining = np.maximum(inputs.years - elapsed_days / 365.0, 0)
    expired = remaining == 0
    new_iv = np.maximum(
        inputs.iv + iv_shift / 100, np.minimum(inputs.iv, black76.MIN_SCENARIO_IV)
    )
    discount = np.array(
        [1 / growth_factor(settings.discounting, rate.rate, t) for t in remaining]
    )
    payoff_call = np.where(
        price == inputs.strike, 0.5, (price > inputs.strike).astype(float)
    )
    terminal = payoff_call - (~inputs.is_call)

    delta = (
        partial(_delta, inputs, price)
        if model is None
        else partial(model.delta, price, inputs.strike, inputs.is_call)
    )

    def advanced(iv):
        return np.where(
            expired,
            terminal,
            delta(
                years=np.where(expired, inputs.years, remaining),
                iv=iv,
                discount=discount,
            ),
        )

    iv_only = delta(years=inputs.years, iv=new_iv, discount=inputs.discount) - base
    time_only = advanced(inputs.iv) - base if elapsed_days else np.zeros_like(base)
    combined = advanced(new_iv) - base if elapsed_days else iv_only
    effective_rate = rate.rate if settings.discounting == "premium_paid_upfront" else 0
    if model is None:
        vanna, charm = black76.delta_sensitivities_array(
            price,
            inputs.strike,
            inputs.years,
            inputs.iv,
            base,
            inputs.discount,
            effective_rate,
        )
    else:
        vanna, charm = model.sensitivities(delta, inputs.years, inputs.iv)
    changes = dict(
        vanna=vanna * scale / 100,
        charm=charm * scale / 365,
        iv_delta_change=iv_only * scale,
        time_delta_change=time_only * scale,
        combined_delta_change=combined * scale,
        interaction_delta_change=(combined - iv_only - time_only) * scale,
        hedge_futures=-combined * scale,
    )
    return changes, dict(
        iv_shift=iv_shift,
        elapsed_days=elapsed_days,
        discounting=settings.discounting,
        expiry_cutoff=dict(
            time=cutoff_clock(r["expires_at"] for r in inputs.rows),
            timezone=ET.key,
        ),
        rows_used=len(inputs.rows),
        known_oi=float(inputs.oi.sum()),
        rows_reaching_expiry=int(expired.sum()),
        rows_iv_floored=int((~expired & (new_iv > inputs.iv + iv_shift / 100)).sum()),
        excluded=inputs.excluded,
    )


def _sensitivity_contributions(inputs, scenario, changes):
    weights = np.where(inputs.is_call, scenario.call_weight, scenario.put_weight)
    signed = {k: v * weights for k, v in changes.items()}

    def aggregate(index):
        return {k: float(v[index].sum()) for k, v in signed.items()}

    strikes, expiries = {}, {}
    for i, row in enumerate(inputs.rows):
        strikes.setdefault(row["strike"], []).append(i)
        identity = row["option_expiry"], row["trading_class"], row["expiry_id"]
        expiries.setdefault(identity, []).append(i)
    return dict(
        total=aggregate(slice(None)),
        strikes=[dict(strike=k, **aggregate(i)) for k, i in sorted(strikes.items())],
        expiries=[
            dict(option_expiry=e, trading_class=c, expiry_id=key, **aggregate(i))
            for (e, c, key), i in sorted(expiries.items())
        ],
    )


def sensitivity_scenarios(
    rows, settings, rate, hedge_multiplier, *, model_for=None, valuation_at=None
):
    """Run the same OI weighting and shocks for a single qualified underlying."""
    inputs = gp.prepare(rows, settings, rate, valuation_at=valuation_at)
    if not inputs.rows:
        return None, {}, inputs.excluded
    price = np.array([r["future_price"] for r in inputs.rows])
    model = model_for(inputs) if model_for else None
    base = (
        _delta(inputs, price)
        if model is None
        else model.delta(
            price, inputs.strike, inputs.is_call, years=inputs.years, iv=inputs.iv
        )
    )
    changes, coverage = _sensitivity_changes(
        inputs,
        price,
        base,
        inputs.oi * inputs.mult / hedge_multiplier,
        settings,
        rate,
        (DEFAULT_IV_SHIFT, DEFAULT_ELAPSED_DAYS),
        model,
    )
    coverage["total_known_oi"] = _sum(
        r["open_interest"]
        for r in rows
        if gp.valid_open_interest(r.get("open_interest"))
    )
    return (
        coverage,
        {s.id: _sensitivity_contributions(inputs, s, changes) for s in SCENARIOS},
        inputs.excluded,
    )


def _strike_rows(rows, futures_multiplier):
    by = {}
    for r in rows:
        s = by.setdefault(
            r["strike"],
            dict(
                strike=r["strike"],
                distance_pct=r.get("distance_pct"),
                call_gamma_futures=None,
                put_gamma_futures=None,
                call_gross_gamma_exposure=None,
                put_gross_gamma_exposure=None,
            ),
        )
        side = "call" if r["right"] == "C" else "put"
        for key, value in (
            (f"{side}_gamma_futures", gamma_futures(r, futures_multiplier)),
            (f"{side}_gross_gamma_exposure", r.get("gross_gamma_exposure")),
        ):
            if value is not None:
                s[key] = (s[key] or 0.0) + value
        if s["distance_pct"] is None:
            s["distance_pct"] = r.get("distance_pct")
    return [by[k] for k in sorted(by)]


def _weighted(scenario, call, put):
    parts = [
        scenario.call_weight * call if call is not None else None,
        scenario.put_weight * put if put is not None else None,
    ]
    return _sum(parts)


def evaluate(
    rows,
    *,
    futures_multiplier,
    neutral_ratio,
    move=DEFAULT_MOVE,
    settings=None,
    rate=None,
    years_of=None,
    sensitivity_shock=None,
):
    """Both scenarios over measured rows (gamma.measure) of ONE future.

    ``settings`` (gamma_profile.ProfileSettings) and ``rate`` (rates.RateQuote) enable the Black-76 static-IV
    check; without them it is omitted. ``years_of(row)`` gives years to expiry for the short-dated share."""
    moves = (abs(move), -abs(move))
    futures_gamma = [(r, gamma_futures(r, futures_multiplier)) for r in rows]
    calls = _sum(v for r, v in futures_gamma if r["right"] == "C")
    puts = _sum(v for r, v in futures_gamma if r["right"] == "P")
    gross_futures = _sum(abs(v) for _, v in futures_gamma if v is not None)
    gross_gex = _sum(r.get("gross_gamma_exposure") for r in rows)
    signed_proxy = _sum(r.get("signed_gex_proxy") for r in rows)
    with_gamma = sum(v is not None for _, v in futures_gamma)

    short = None
    if years_of is not None and gross_futures:
        near = 0.0
        for r, v in futures_gamma:
            if v is None:
                continue
            try:
                years = years_of(r)
            except (KeyError, TypeError, ValueError):
                continue
            if years is not None and years * 365.0 <= SHORT_DATED_DAYS:
                near += abs(v)
        short = near / gross_futures

    inputs = None
    price_changes = {}
    sensitivity, changes = None, None
    if settings is not None and rate is not None:
        inputs = gp.prepare(rows, settings, rate)
        if inputs.rows and futures_multiplier:
            price = np.array([r["future_price"] for r in inputs.rows])
            base = _delta(inputs, price)
            scale = inputs.oi * inputs.mult / futures_multiplier
            price_changes = {
                m: (_delta(inputs, price + m) - base) * scale for m in moves
            }
            if sensitivity_shock is not None:
                changes, sensitivity = _sensitivity_changes(
                    inputs, price, base, scale, settings, rate, sensitivity_shock
                )
                sensitivity["total_known_oi"] = _sum(
                    r["open_interest"]
                    for r in rows
                    if gp.valid_open_interest(r.get("open_interest"))
                )

    strikes = _strike_rows(rows, futures_multiplier)
    out = []
    for s in SCENARIOS:
        net = _weighted(s, calls, puts)
        call_gex = _sum(
            r.get("gross_gamma_exposure") for r in rows if r["right"] == "C"
        )
        put_gex = _sum(r.get("gross_gamma_exposure") for r in rows if r["right"] == "P")
        item = dict(
            id=s.id,
            name=s.name,
            label=s.label,
            description=s.description,
            call_weight=s.call_weight,
            put_weight=s.put_weight,
            hypothetical=True,
            net_gamma_futures=net,
            net_gamma_barrels=net * futures_multiplier if net is not None else None,
            call_gamma_futures=s.call_weight * calls if calls is not None else None,
            put_gamma_futures=s.put_weight * puts if puts is not None else None,
            net_dealer_gex=_weighted(s, call_gex, put_gex),
            net_to_gross=net / gross_futures
            if net is not None and gross_futures
            else None,
            regime=hedge_regime(net, gross_futures, neutral_ratio),
            hedges=[
                dict(
                    local=local_hedge(net, m, futures_multiplier),
                    static_iv=_static_hedge(
                        inputs, price_changes.get(m), s, m, futures_multiplier
                    ),
                )
                for m in moves
            ],
            strikes=[
                dict(
                    strike=k["strike"],
                    distance_pct=k["distance_pct"],
                    dealer_gamma_futures=_weighted(
                        s, k["call_gamma_futures"], k["put_gamma_futures"]
                    ),
                    dealer_gex=_weighted(
                        s, k["call_gross_gamma_exposure"], k["put_gross_gamma_exposure"]
                    ),
                    call_dealer_gex=(
                        s.call_weight * k["call_gross_gamma_exposure"]
                        if k["call_gross_gamma_exposure"] is not None
                        else None
                    ),
                    put_dealer_gex=(
                        s.put_weight * k["put_gross_gamma_exposure"]
                        if k["put_gross_gamma_exposure"] is not None
                        else None
                    ),
                )
                for k in strikes
            ],
        )
        if changes is not None:
            item["delta_sensitivity"] = _sensitivity_contributions(inputs, s, changes)
        out.append(item)
    return dict(
        scenarios=out,
        gross_gamma_futures=gross_futures,
        gross_gamma_exposure=gross_gex,
        call_gamma_futures=calls,
        put_gamma_futures=puts,
        signed_gex_proxy=signed_proxy,
        moves=list(moves),
        short_dated_gamma_share=short,
        rows=len(rows),
        rows_with_gamma=with_gamma,
        static_iv=None
        if inputs is None
        else dict(rows_used=len(inputs.rows), excluded=inputs.excluded),
        delta_sensitivity=sensitivity,
    )


def _static_hedge(inputs, changes, scenario, move, futures_multiplier):
    if changes is None or not np.isfinite(changes).all():
        return None
    weights = np.where(inputs.is_call, scenario.call_weight, scenario.put_weight)
    change = float((weights * changes).sum())
    return hedge_from_delta_change(change, move, futures_multiplier)
