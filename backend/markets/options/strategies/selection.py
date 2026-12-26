"""Contract selection and leg construction shared by the strategy families."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import Decimal
from itertools import product

from ..domain import OptionQuote, StrategyLeg
from .config import Mode, Pricing
from .economics import decimal, leg_price


@dataclass(frozen=True)
class Expiry:
    dte: int
    calls: dict[Decimal, OptionQuote]
    puts: dict[Decimal, OptionQuote]

    def side(self, right):
        return self.calls if right == "C" else self.puts


@dataclass(frozen=True)
class Structure:
    legs: tuple[StrategyLeg, ...]
    width: Decimal | None = None  # cash-equivalent gross wing width
    price_ratio: Decimal | None = None


def structure(rules, *positions, width=None, price_ratio=None):
    return Structure(
        tuple(
            StrategyLeg(quote.contract, Decimal(rules.size * qty))
            for quote, qty in positions
        ),
        width,
        price_ratio,
    )


def between(value, minimum, maximum):
    if minimum is None and maximum is None:
        return True
    if isinstance(value, Decimal):
        minimum = decimal(minimum) if minimum is not None else None
        maximum = decimal(maximum) if maximum is not None else None
    return (
        value is not None
        and (minimum is None or value >= minimum)
        and (maximum is None or value <= maximum)
    )


def delta(quote):
    value = getattr(quote.greeks, "delta", None)
    if (
        value is None
        or abs(value) > 1
        or (value < 0 if quote.contract.right == "C" else value > 0)
    ):
        return None
    return abs(value)


def iv(quote):
    value = getattr(quote.greeks, "implied_volatility", None)
    return value if value is not None and value > 0 else None


def offset(strike, spot):
    if spot is None or not spot:
        return None
    return float((strike - spot) / abs(spot))


def near_spot(strike, spot, rules, direction=1):
    move = offset(strike, spot)
    move = move * direction if move is not None else None
    below = rules.max_strike_below
    return between(move, -below if below is not None else None, rules.max_strike_above)


def selected(quote, spot, rules):
    move = offset(quote.contract.strike, spot)
    distance = move if move is None or quote.contract.right == "C" else -move
    if rules.require_otm and (distance is None or distance < 0):
        return False
    current = delta(quote)
    delta_ok = between(current, rules.min_delta, rules.max_delta)
    strike_ok = between(distance, rules.min_otm, None)
    if rules.select_by == "strike":
        return strike_ok
    if rules.select_by == "both":
        return strike_ok and delta_ok
    if rules.select_by == "either":
        return delta_ok or rules.min_otm is not None and strike_ok
    return delta_ok


def wing_candidates(side, center, rules, direction):
    """Use sorted strikes to bound each wing lookup before combining structures."""
    if not side:
        return
    strikes = list(side)
    multiplier = side[strikes[0]].contract.point_value
    lower = decimal(rules.min_width or 0) * 100 / multiplier
    upper = (
        decimal(rules.max_width) * 100 / multiplier
        if rules.max_width is not None
        else None
    )
    if direction > 0:
        first = max(bisect_right(strikes, center), bisect_left(strikes, center + lower))
        last = len(strikes) if upper is None else bisect_right(strikes, center + upper)
    else:
        first = 0 if upper is None else bisect_left(strikes, center - upper)
        last = min(bisect_left(strikes, center), bisect_right(strikes, center - lower))
    for strike in strikes[first:last]:
        yield side[strike], abs(strike - center) * multiplier * rules.size


def paired(expiry, *, straddle):
    if straddle:
        for strike, put in expiry.puts.items():
            call = expiry.calls.get(strike)
            if call:
                yield put, call
    else:
        yield from product(expiry.puts.values(), expiry.calls.values())


def same_expiry(mode: Mode, expiry: Expiry, spot, check):
    rules, family = mode.rules, mode.family
    if family in {
        "naked",
        "long",
        "credit",
        "debit",
        "ratio_spread",
        "ratio_backspread",
        "butterfly",
        "short_butterfly",
    }:
        side = expiry.side(mode.right)
        direction = 1 if mode.right == "C" else -1
        for strike, quote in side.items():
            check()
            if family in {"butterfly", "short_butterfly"}:
                if near_spot(strike, spot, rules):
                    sign = 1 if family == "butterfly" else -1
                    for (low, low_width), (high, high_width) in product(
                        wing_candidates(side, strike, rules, -1),
                        wing_candidates(side, strike, rules, 1),
                    ):
                        yield structure(
                            rules,
                            (low, sign),
                            (quote, -2 * sign),
                            (high, sign),
                            width=max(low_width, high_width),
                        )
                continue
            if not selected(quote, spot, rules):
                continue
            if family in {"naked", "long"}:
                yield structure(rules, (quote, 1 if family == "long" else -1))
                continue
            quantities = {
                "credit": (-1, 1),
                "debit": (1, -1),
                "ratio_spread": (1, -rules.ratio),
                "ratio_backspread": (-1, rules.ratio),
            }
            anchor, wing = quantities[family]
            for other, width in wing_candidates(side, strike, rules, direction):
                if family != "credit" or selected(other, spot, rules):
                    yield structure(rules, (quote, anchor), (other, wing), width=width)
        return

    if family in {"iron_condor", "iron_butterfly"}:
        butterfly = family == "iron_butterfly"
        strikes = sorted(expiry.calls.keys() | expiry.puts.keys())
        atm = (
            min(strikes, key=lambda strike: abs(strike - spot))
            if strikes and spot is not None
            else None
        )
        for put, call in paired(expiry, straddle=butterfly):
            check()
            p, c = put.contract.strike, call.contract.strike
            if butterfly:
                if not near_spot(p, spot, rules):
                    continue
            elif (
                spot is None
                or not p < c
                or not p <= spot <= c
                or not all(selected(quote, spot, rules) for quote in (put, call))
            ):
                continue
            if not butterfly and rules.max_bullish_center is not None:
                center = (p + c) / 2
                if center != atm and not between(
                    offset(center, spot), 0, rules.max_bullish_center
                ):
                    continue
            for (low, lw), (high, hw) in product(
                wing_candidates(expiry.puts, p, rules, -1),
                wing_candidates(expiry.calls, c, rules, 1),
            ):
                yield structure(
                    rules, (low, 1), (put, -1), (call, -1), (high, 1), width=max(lw, hw)
                )
        return

    straddle = family.endswith("straddle")
    long = family.startswith("long")
    sign = 1 if long else -1
    for put, call in paired(expiry, straddle=straddle):
        check()
        p, c = put.contract.strike, call.contract.strike
        if straddle:
            if not near_spot(p, spot, rules):
                continue
        else:
            if spot is None or not spot or not p < c or not p <= spot <= c:
                continue
            if not between(
                float((c - p) / abs(spot)),
                rules.min_strangle_width,
                rules.max_strangle_width,
            ):
                continue
            if not all(selected(quote, spot, rules) for quote in (put, call)):
                continue
        yield structure(rules, (put, sign), (call, sign))


def calendar_ratio(near, far, reverse=False):
    """Compare the actual bid of the sale to the ask of the purchase."""
    short, long = (far, near) if reverse else (near, far)

    def leg_total(quotes, direction):
        prices = [
            leg_price(quote, Decimal(direction), Pricing.NATURAL) for quote in quotes
        ]
        if any(price is None for price in prices):
            return None
        return sum(
            price * quote.contract.point_value
            for price, quote in zip(prices, quotes, strict=True)
        )

    sale = leg_total(short, -1)
    cost = leg_total(long, 1)
    if sale is None or cost is None:
        return None
    return sale / cost if reverse else cost / sale


def calendar_side(mode, near, far, right, spot, check):
    rules, family = mode.rules, mode.family
    reverse = family == "reverse_calendar"
    diagonal = family == "diagonal"
    near_side = near.side(right)
    direction = 1 if right == "C" else -1
    for strike, back in far.side(right).items():
        check()
        move = offset(strike, spot)
        if diagonal:
            if not near_spot(strike, spot, rules, direction):
                continue
            fronts = (q for k, q in near_side.items() if (k - strike) * direction > 0)
        else:
            if rules.min_otm is not None and not between(
                move * direction if move is not None else None, rules.min_otm, None
            ):
                continue
            front = near_side.get(strike)
            fronts = (front,) if front else ()
        for front in fronts:
            check()
            ratio = calendar_ratio((front,), (back,), reverse)
            if not between(ratio, rules.min_price_ratio, rules.max_price_ratio):
                continue
            front_iv, back_iv = iv(front), iv(back)
            if not between(front_iv, rules.min_near_iv, None) or not between(
                back_iv, rules.min_far_iv, rules.max_far_iv
            ):
                continue
            if family == "ratio_calendar" and (front_iv is None or back_iv is None):
                continue
            if reverse and (front_iv is None or back_iv is None or back_iv <= front_iv):
                continue
            if diagonal:
                front_delta, back_delta = delta(front), delta(back)
                if (
                    front_delta is None
                    or back_delta is None
                    or back_delta <= front_delta
                ):
                    continue
            yield front, back, ratio


def time_spreads(mode, near, far, spot, check):
    rules, family = mode.rules, mode.family
    if near.dte >= far.dte or not between(
        far.dte / near.dte, rules.min_expiry_ratio, None
    ):
        return
    if mode.right:
        for front, back, ratio in calendar_side(
            mode, near, far, mode.right, spot, check
        ):
            weights = {
                "reverse_calendar": (1, -1),
                "ratio_calendar": (-rules.ratio, 1),
            }
            a, b = weights.get(family, (-1, 1))
            yield structure(rules, (front, a), (back, b), price_ratio=ratio)
        return

    if family == "double_calendar":
        puts = list(calendar_side(mode, near, far, "P", spot, check))
        for cn, cf, cr in calendar_side(mode, near, far, "C", spot, check):
            for pn, pf, pr in puts:
                check()
                if pn.contract.strike < cn.contract.strike and all(
                    leg_price(back, Decimal(1), rules.pricing) is not None
                    and leg_price(front, Decimal(-1), rules.pricing) is not None
                    and leg_price(back, Decimal(1), rules.pricing)
                    > leg_price(front, Decimal(-1), rules.pricing)
                    for front, back in ((pn, pf), (cn, cf))
                ):
                    yield structure(
                        rules, (pn, -1), (cn, -1), (pf, 1), (cf, 1), price_ratio=pr + cr
                    )
        return

    for pn, cn in paired(near, straddle=True):
        check()
        strike = pn.contract.strike
        if not near_spot(strike, spot, rules):
            continue
        if family == "calendar_straddle":
            pairs = ((far.puts.get(strike), far.calls.get(strike)),)
        else:
            pairs = paired(far, straddle=False)
        for pf, cf in pairs:
            check()
            if pf is None or cf is None:
                continue
            if family == "diagonal_butterfly" and (
                not pf.contract.strike < strike < cf.contract.strike
                or not all(
                    between(delta(quote), None, rules.max_far_delta)
                    for quote in (pf, cf)
                )
            ):
                continue
            ratio = calendar_ratio((pn, cn), (pf, cf))
            width = None
            if family == "diagonal_butterfly" and ratio is not None:
                ratio = 1 / ratio
                width = (
                    max(strike - pf.contract.strike, cf.contract.strike - strike)
                    * pn.contract.point_value
                    * rules.size
                )
            if between(ratio, rules.min_price_ratio, rules.max_price_ratio):
                yield structure(
                    rules,
                    (pn, -1),
                    (cn, -1),
                    (pf, 1),
                    (cf, 1),
                    price_ratio=ratio,
                    width=width,
                )
