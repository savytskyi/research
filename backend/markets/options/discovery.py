"""Pure futures/option-chain selection rules (no network)."""

from collections import defaultdict
from datetime import datetime
import logging

from backend.markets.instruments import futures_multiplier_conflict

from .expiration import futures_expiration

log = logging.getLogger(__name__)


def parse_expiry(value):
    text = str(value or "").strip()[:8]
    if len(text) == 8:
        return datetime.strptime(text, "%Y%m%d").date()
    if (
        len(text) == 6
    ):  # contract month only; treat as month end is unsafe, use first day
        return datetime.strptime(text + "01", "%Y%m%d").date()
    raise ValueError(f"Unrecognized IBKR expiry: {value!r}")


def future_expiry(future):
    """Last trading day: lastTradeDateOrContractMonth when it is a full date, else realExpirationDate.

    They differ for BZ (last trade 2026-10-30, realExpirationDate 2026-11-02); a future stops being
    selectable after its last trading day, not its later expiration."""
    return parse_expiry(
        expiry_text(future.last_trade_date, future.real_expiration_date)
    )


def expiry_text(last_trade_date, real_expiration_date):
    text = str(last_trade_date or "").strip()
    return text[:8] if len(text) >= 8 else real_expiration_date or text


# The same rule over futures_contracts rows (alias f), as YYYYMMDD text.
FUTURE_EXPIRY_SQL = (
    "CASE WHEN length(f.last_trade_date) >= 8 THEN substr(f.last_trade_date, 1, 8) "
    "ELSE COALESCE(NULLIF(f.real_expiration_date, ''), f.last_trade_date) END"
)


def select_futures(futures, months, today, trading_class=None):
    """Nearest ``months`` unexpired futures, sorted by actual IBKR expiry (never synthetic CL1!)."""
    unique = {}
    for future in futures:
        if trading_class and future.trading_class != trading_class:
            continue
        if warning := futures_multiplier_conflict(future.symbol, future.multiplier):
            log.warning(
                "Rejected %s future conId %s: %s", future.symbol, future.con_id, warning
            )
            continue
        try:
            expires = future_expiry(future)
        except ValueError:
            continue
        if expires >= today:
            unique.setdefault(future.con_id, future)
    ordered = sorted(
        unique.values(), key=lambda f: (future_expiry(f), f.contract_month, f.con_id)
    )
    return ordered[:months] if months else ordered


def option_months(futures, today, *, last_month=None):
    """YYYYMM lookup keys for reqContractDetails(FOP), from this month through the last selected future.

    IBKR matches the month key against the option's own contract month, which can differ from
    its expiry month (e.g. LOX6 expires in October); the range covers both and results are
    de-duplicated by conId and mapped to futures by underConId afterwards.
    """
    last = last_month or max(
        [future_expiry(f) for f in futures]
        + [parse_expiry(f.contract_month) for f in futures if f.contract_month],
        default=today,
    )
    months, year, month = [], today.year, today.month
    while (year, month) <= (last.year, last.month):
        months.append(f"{year:04d}{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def eligible(contract, spec, today, now=None):
    """Apply the configured chain scope and the contract's last trading instant."""
    classes = set(spec.get("option_trading_classes") or [])
    if classes and contract.trading_class not in classes:
        return False
    timing = futures_expiration(
        spec.get("symbol", contract.symbol),
        contract.trading_class,
        contract.expiry,
        venue=contract.exchange,
        expiration_date=contract.details.get("realExpirationDate"),
    )
    if timing is None or (now is not None and now >= timing.last_trade):
        return False
    expires = timing.last_trade.date()
    horizon = spec.get("max_days_to_expiry")
    return expires >= today and (horizon is None or (expires - today).days <= horizon)


def group_contracts(contracts, futures):
    """Group validated options by (underlying future, trading class, expiry).

    Options whose underlying is not a selected future are excluded; duplicate conIds collapse.
    Returns (groups, rejected) where rejected lists (contract, reason).
    """
    selected = {f.con_id for f in futures}
    groups = defaultdict(dict)
    rejected = []
    for contract in contracts:
        if contract.right not in ("C", "P"):
            rejected.append((contract, f"invalid right {contract.right!r}"))
        elif not contract.con_id:
            rejected.append((contract, "missing conId"))
        elif contract.underlying_con_id not in selected:
            rejected.append((contract, "underlying not selected"))
        else:
            groups[contract.expiry_key][contract.con_id] = contract
    ordered = {}
    for key in sorted(groups, key=lambda k: (k[2], k[1], k[0])):
        ordered[key] = sorted(groups[key].values(), key=lambda c: (c.strike, c.right))
    return ordered, rejected


def limit_expiries(groups, max_per_future, preferred_class=None):
    """Keep the nearest ``max_per_future`` option expiries of each underlying future."""
    if not max_per_future:
        return groups
    kept = defaultdict(int)
    result = {}
    for key in sorted(groups, key=lambda k: (k[1] != preferred_class, k[2], k[1])):
        if kept[key[0]] < max_per_future:
            kept[key[0]] += 1
            result[key] = groups[key]
    return result


def within_strike_range(contracts, reference, pct):
    """Optional configurable restriction; disabled (None) by default."""
    if pct is None or reference is None or reference <= 0:
        return list(contracts)
    low, high = reference * (1 - pct), reference * (1 + pct)
    return [c for c in contracts if low <= c.strike <= high]


def sample_strikes(contracts, reference, limit, range_pct):
    """Keep both rights at each sampled strike, with more resolution near the money."""
    if not limit:
        return contracts
    if reference is None or reference <= 0:
        return []
    strikes = sorted(
        {c.strike for c in contracts},
        key=lambda strike: (abs(strike - reference), strike),
    )
    if len(strikes) <= limit:
        return contracts

    # Reserve symmetric wing targets at fractions of the configured range. This gives
    # dense series such as gold enough width for skew without raising the request cap.
    levels = (limit + 1) // 4 if range_pct else 0
    selected = set(strikes[: limit - 2 * levels])
    for level in range(levels):
        distance = reference * range_pct / 2**level
        for direction in (-1, 1):
            target = reference + direction * distance
            wing = (
                strike for strike in strikes if direction * (strike - reference) > 0
            )
            match = min(wing, key=lambda strike: abs(strike - target), default=None)
            if match is not None:
                selected.add(match)
    for strike in strikes:
        if len(selected) == limit:
            break
        selected.add(strike)
    return [c for c in contracts if c.strike in selected]
