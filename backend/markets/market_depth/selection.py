"""Current contract recommendations and seven-day archive windows."""

from datetime import date, datetime, time, timedelta, timezone

from backend.markets.pricing import cme_calendar as cme

from .coverage import CHICAGO, SESSION_RULE

WEEK = timedelta(days=6)
MONTH_CODES = "FGHJKMNQUVXZ"


def trading_day(now, session_rule):
    """Use the archive's trading-date convention at the evening session boundary."""
    if session_rule != SESSION_RULE:
        return now.astimezone(timezone.utc).date()
    local = now.astimezone(CHICAGO)
    day = local.date()
    if local.hour >= 17 and local.weekday() in (6, 0, 1, 2, 3):
        return day + timedelta(days=1)
    return day


def default_window(today, latest):
    """The week that ends on the latest recorded trading date."""
    end = latest or today
    return dict(from_date=end - WEEK, through=end)


def delivery_month(contract):
    """Resolve the delivery year and month of an outright contract.

    Resolve short year codes relative to the recording, never relative to the current
    year. Require a plausible year near the archived observations.
    """
    code = contract.delivery_code
    if not code or not contract.latest_date:
        return None
    month, digits = MONTH_CODES.index(code[0]) + 1, code[1:]
    year = next(
        (
            y
            for y in range(contract.latest_date.year - 1, contract.latest_date.year + 4)
            if str(y).endswith(digits)
        ),
        None,
    )
    if year is None or (len(digits) == 1 and year > contract.latest_date.year + 1):
        return None
    return year, month


def expiry(contract):
    """Resolve supported outright contracts using the exchange's last-trade rules."""
    delivery = delivery_month(contract)
    if delivery is None:
        return None
    year, month = delivery
    if (
        contract.exchange == "CME"
        and contract.root in ("ES", "NQ", "MES", "MNQ")
        and month % 3 == 0
    ):
        # CME quarterly equity index futures terminate at 08:30 Chicago.
        day = cme.nth_weekday(year, month, 4, 3)
        if cme.holiday(day):
            day = cme.previous_session(day)
        return datetime.combine(day, time(8, 30), CHICAGO)
    if contract.exchange == "NYMEX" and contract.root == "CL":
        # NYMEX CL rule 200102.F. Count back from the prior business day
        # when the 25th of the preceding month is a holiday or weekend.
        previous_month = date(year, month, 1) - timedelta(days=1)
        day = previous_month.replace(day=25)
        if not cme.is_session(day):
            day = cme.previous_session(day)
        for _ in range(3):
            day = cme.previous_session(day)
        return datetime.combine(day, time(13, 30), CHICAGO)
    return None


def last_trading_date(contract, expires):
    """The last date a contract can trade: its known expiry, or the end of its delivery month."""
    if expires:
        return expires.date()
    delivery = delivery_month(contract)
    if delivery is None:
        return None
    year, month = delivery
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def recommend(candidates, activity):
    """Keep the front unless the next eligible contract has stronger recent evidence."""
    front = candidates[0]
    if len(candidates) < 2:
        return front["id"]
    following = candidates[1]
    near = activity.get(front["id"], (0, 0))
    next_month = activity.get(following["id"], (0, 0))
    # Compare measured depth coverage and captured quantity over the same date window.
    if next_month[0] and (
        not near[0] or (next_month[0] >= near[0] / 2 and next_month[1] > near[1] * 1.25)
    ):
        return following["id"]
    return front["id"]


def selection_catalog(contracts, activity, now):
    by_instrument = {}
    rows = []
    for contract, rule, first in contracts:
        today = trading_day(now, rule)
        window = default_window(today, contract.latest_date)
        expires = expiry(contract)
        row = dict(
            id=contract.id,
            **window,
            current_date=today,
            earliest_date=first,
            expires_at=expires.astimezone(timezone.utc).isoformat()
            if expires
            else None,
            last_trading_date=last_trading_date(contract, expires),
            expired=expires is not None and expires <= now,
        )
        rows.append(row)
        if expires and expires > now:
            by_instrument.setdefault(f"{contract.exchange}:{contract.root}", []).append(
                row
            )
    automatic = {
        key: recommend(sorted(items, key=lambda row: row["expires_at"]), activity)
        for key, items in by_instrument.items()
    }
    return rows, automatic


def closed_dates(first, last, rule):
    if rule != SESSION_RULE:
        return []
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return [
        day
        for day in days
        if day.weekday() >= 5 or cme.holiday(day) in cme.FULL_CLOSURE
    ]
