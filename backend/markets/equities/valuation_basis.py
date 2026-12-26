"""Match shares, cash distributions and prices on a verified split basis."""

from datetime import date, datetime, timedelta
from fractions import Fraction
from math import isfinite, prod
from zoneinfo import ZoneInfo

from backend.common.us_equity_calendar import us_equity_hours

from .actions import split_date, split_ratio

DAY = timedelta(days=1)
NEW_YORK = ZoneInfo("America/New_York")


def day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def usable_on(available_on, accepted_at=None):
    """First date whose regular close may use a filing. A bare date waits a day."""
    filed = date.fromisoformat(available_on)
    if accepted_at is None:
        return filed + DAY
    accepted = datetime.fromisoformat(accepted_at)
    public = max(filed, accepted.astimezone(NEW_YORK).date())
    hours = us_equity_hours(public)
    return public if hours and accepted < hours[1] else public + DAY


def splits_by_date(actions, cutoff=None):
    if actions is None:
        return None
    evidence, splits = {}, {}
    for action in actions:
        if action["kind"] != "split":
            continue
        if "after" in action:  # Dated only to an interval by split_evidence.
            interval = day(action["after"]), day(action["by"])
            terms = split_ratio(action["ratio"])
            splits[interval] = Fraction(*terms) if terms else None, interval[1]
            continue
        effective = split_date(action)
        terms = split_ratio(action.get("ratio"))
        known = day(action["available_on"]) if "available_on" in action else effective
        observations = evidence.setdefault(effective, [])
        if known and (cutoff is None or known <= cutoff):
            observations.append((Fraction(*terms) if terms else None, known))
    for effective, observations in evidence.items():
        ratios = {ratio for ratio, _ in observations}
        first = min((known for _, known in observations), default=None)
        splits[effective] = (ratios.pop() if len(ratios) == 1 else None, first)
    return splits


def factors_between(splits, start, end):
    if start is None or end is None or start > end:
        return None
    if start == end:
        return []
    if splits is None or None in splits:
        return None
    terms = []
    for effective, (ratio, known) in splits.items():
        after, by = (
            effective if isinstance(effective, tuple) else (effective - DAY, effective)
        )
        if end <= after or start >= by:
            continue
        # A date inside the interval could fall on either side of the split.
        if start > after or end < by or ratio is None or known is None or known > end:
            return None
        terms.append(ratio)
    return terms


def statement_units(period, field, cutoff, splits):
    """Align shares or EPS once, verifying comparative restatements against the original."""
    value = period["metrics"].get(field)
    end = day(period["end"])
    filed = day(period.get("available_on") or period.get("filed"))
    if (
        value is None
        or not isfinite(value)
        or end is None
        or filed is None
        or not end <= filed <= cutoff
    ):
        return None
    if field == "shares" and (
        value <= 0 or cutoff < (day(period.get("usable_on")) or filed + DAY)
    ):
        return None

    def convert(amount, terms):
        factor = prod(terms)
        return amount * factor if field == "shares" else amount / factor

    if f"{field}_basis_date" in period:
        basis = day(period[f"{field}_basis_date"])
        if basis is None or basis < end:
            return None
    else:
        source = day(period.get(f"{field}_available_on", str(filed)))
        terms = factors_between(splits, end, source)
        if terms is None or source > filed:
            return None
        basis = end
        if terms:
            original = period.get(f"original_{field}") or {}
            if (
                factors_between(splits, end, day(original.get("available_on"))) != []
                or original.get("value") is None
            ):
                return None
            if value != convert(original["value"], terms):
                return None
            basis = source
    terms = factors_between(splits, basis, cutoff)
    return float(convert(value, terms)) if terms is not None else None


def share_units(period, price_day, splits):
    return statement_units(period, "shares", price_day, splits)


def session_price(bar, price_day, splits):
    price = bar["close"]
    if price_day is None or price is None or not isfinite(price) or price <= 0:
        return None
    if bar.get("basis") == "unadjusted":
        return price
    if bar.get("basis") == "split_adjusted":
        # The archive can have been rebased after the session being valued.
        # Without a contemporaneous price, only use it if the units stayed the same.
        basis = day(bar.get("basis_date"))
        if basis is not None:
            if basis <= price_day:
                terms = factors_between(splits, basis, price_day)
                return float(price / prod(terms)) if terms is not None else None
            if factors_between(splits, price_day, basis) == []:
                return price
    return None


def session_bar(bar, splits):
    """Undo the splits a later archive applied, restoring the price that traded."""
    if bar.get("basis") != "split_adjusted":
        return bar
    price_day, basis = day(bar["date"]), day(bar.get("basis_date"))
    terms = factors_between(splits, price_day, basis)
    if terms is None or bar["close"] is None:
        return bar
    return dict(bar, close=float(bar["close"] * prod(terms)), basis="unadjusted")


def valuation_inputs(period, bar, splits):
    price_day = day(bar["date"])
    price = session_price(bar, price_day, splits)
    shares = share_units(period, price_day, splits) if price is not None else None
    cap = price * shares if shares is not None else None
    return price, shares, cap


def market_cap(period, bar, splits):
    return valuation_inputs(period, bar, splits)[2]


def dividend_total(actions, splits, price_day):
    if actions is None:
        return None
    year_ago = price_day - timedelta(days=365)
    covered = False
    distributions = {}
    for action in actions:
        if action["kind"] != "dividend":
            continue
        paid = day(action["date"])
        if paid is None:
            return None
        if paid > price_day:
            continue
        available = day(action.get("available_on", action["date"]))
        if paid <= year_ago:
            covered |= available is not None and available <= price_day
            continue
        if available is None or available > price_day:
            return None
        basis = day(action.get("amount_basis_date"))
        if "amount_basis_date" not in action:
            ex_date = day(action.get("ex_date"))
            basis = ex_date or day(action.get("record"))
            if (
                not ex_date
                and factors_between(splits, day(action.get("declared")), basis) != []
            ):
                return None
            if action.get("amount_basis") != "unadjusted":
                return None
        terms = factors_between(splits, basis, price_day)
        amount = action.get("amount")
        if terms is None or amount is None or not isfinite(amount) or amount < 0:
            return None
        key = (
            paid,
            action.get("ex_date") or action.get("record"),
            action.get("description", ""),
        )
        adjusted = amount / prod(terms)
        if key in distributions and distributions[key] != adjusted:
            return None
        distributions[key] = adjusted
    return sum(distributions.values()) if covered else None
