"""25-delta skew from the stored smile of one volatility point (method ``delta-interp-1``).

Input is what the volatility calculation already stored per futures contract: F, T, the premium
growth factor and ``diagnostics.chain`` = [strike, call mid, put mid, call exclusion, put exclusion]
(filtered midpoints of our own quotes; IBKR model IVs are never used). Pure, no I/O.

Method
------
1. Smile: OTM options only. Puts at K <= F, calls at K >= F (an ITM option is never used, even
   when quoted). Black-76 IV of each accepted midpoint (calculator.black76_implied_vol).
2. Delta: Black-76 *forward* delta with the strike's own IV, premium-unadjusted and undiscounted:
   call N(d1), put N(d1) - 1. (Discounting would move a 25-delta point by < 0.1 delta for CL.)
3. 25-delta IV per side: linear interpolation of IV in delta between the two neighbouring OTM
   strikes that bracket the target, walking away from ATM. No extrapolation. A side is unavailable
   when the wing never reaches 25 delta (``not_bracketed``), the bracketing strikes are more than
   ``max_delta_gap`` apart in delta (``sparse_strikes``, interpolation would be unreliable), or delta
   is not monotonic before the target (``non_monotonic_delta``, an inconsistent smile).

Sign convention (vol points, IV in percent)
-------------------------------------------
    risk reversal  RR  = IV(25d call) - IV(25d put)
                         negative: puts richer than calls (downside skew); positive: upside/call skew
    butterfly      fly = (IV(25d call) + IV(25d put)) / 2 - ATM IV
                         positive: wings richer than ATM (smile convexity)
ATM IV is the point's own Black-76 ATM IV at the forward (calculator.atm_volatility).
"""

from dataclasses import dataclass
import math

from ..analytics.black76 import delta as black76_delta
from .calculator import black76_implied_vol
from .quality import INVALID

METHOD_VERSION = "delta-interp-1"
EPSILON = 1e-9


@dataclass(frozen=True)
class SkewPolicy:
    target_delta: float = 0.25
    max_delta_gap: float = (
        0.2  # max |delta| distance between the two bracketing strikes
    )

    @classmethod
    def from_config(cls, settings):
        return cls(
            **{
                k: v
                for k, v in (settings or {}).items()
                if k in cls.__dataclass_fields__
            }
        )


def smile(chain, forward, years, growth):
    """OTM smile points ``[{strike, right, price, iv, delta}]`` (iv decimal) from stored chain rows."""
    if not all(
        v is not None and math.isfinite(v) and v > 0 for v in (forward, years, growth)
    ):
        return []
    discount = 1.0 / growth
    points = []
    for strike, call, put, *_ in chain or []:
        for right, price in (("P", put), ("C", call)):
            otm = (
                strike <= forward + EPSILON
                if right == "P"
                else strike >= forward - EPSILON
            )
            if not otm or price is None:
                continue
            iv = black76_implied_vol(price, forward, strike, years, discount, right)
            if iv is None:
                continue
            points.append(
                dict(
                    strike=strike,
                    right=right,
                    price=price,
                    iv=iv,
                    delta=black76_delta(forward, strike, years, iv, right),
                )
            )
    return points


def wing_iv(points, right, target, max_delta_gap=SkewPolicy.max_delta_gap):
    """IV (decimal) at |delta| = ``target`` on one wing. Returns (iv, status, bracket)."""
    side = sorted(
        (p for p in points if p["right"] == right),
        key=lambda p: p["strike"],
        reverse=right == "P",
    )
    if len(side) < 2:
        return None, "not_bracketed", None
    previous = None
    for near, far in zip(side, side[1:]):  # walking away from ATM: |delta| falls
        d_near, d_far = abs(near["delta"]), abs(far["delta"])
        if d_far > d_near + EPSILON or (
            previous is not None and d_near > previous + EPSILON
        ):
            return None, "non_monotonic_delta", None
        previous = d_near
        if d_far - EPSILON <= target <= d_near + EPSILON:
            bracket = [
                [near["strike"], round(near["delta"], 6), near["iv"]],
                [far["strike"], round(far["delta"], 6), far["iv"]],
            ]
            if d_near - d_far > max_delta_gap + EPSILON:
                return None, "sparse_strikes", bracket
            weight = 0.0 if d_near == d_far else (d_near - target) / (d_near - d_far)
            return near["iv"] + weight * (far["iv"] - near["iv"]), "ok", bracket
    return None, "not_bracketed", None


def skew(point, policy=SkewPolicy()):
    """25-delta put/call IV, risk reversal and butterfly (vol points) for one stored volatility point."""
    result = dict(
        method_version=METHOD_VERSION,
        target_delta=policy.target_delta,
        put_iv=None,
        call_iv=None,
        atm_iv=point.get("atm_volatility"),
        risk_reversal=None,
        butterfly=None,
        put_status=None,
        call_status=None,
        status="unavailable",
        diagnostics={},
    )
    chain = (point.get("diagnostics") or {}).get("chain")
    if point.get("quality") == INVALID:
        return dict(
            result,
            put_status="invalid_curve",
            call_status="invalid_curve",
            status="invalid_curve",
        )
    if not chain:
        return dict(
            result, put_status="no_smile", call_status="no_smile", status="no_smile"
        )
    points = smile(
        chain,
        point.get("future_price"),
        point.get("time_to_expiry_years"),
        point.get("growth_factor"),
    )
    put, result["put_status"], put_bracket = wing_iv(
        points, "P", policy.target_delta, policy.max_delta_gap
    )
    call, result["call_status"], call_bracket = wing_iv(
        points, "C", policy.target_delta, policy.max_delta_gap
    )
    result["diagnostics"] = dict(
        put_bracket=put_bracket,
        call_bracket=call_bracket,
        smile_points=len(points),
        forward=point.get("future_price"),
        years=point.get("time_to_expiry_years"),
    )
    result["put_iv"] = None if put is None else 100.0 * put
    result["call_iv"] = None if call is None else 100.0 * call
    if put is None and call is None:
        return result
    if put is None or call is None:
        return dict(result, status="partial")
    result["risk_reversal"] = result["call_iv"] - result["put_iv"]
    atm = result["atm_iv"]
    if atm is not None and math.isfinite(atm):
        result["butterfly"] = (result["call_iv"] + result["put_iv"]) / 2 - atm
    return dict(result, status="ok" if result["butterfly"] is not None else "no_atm")
