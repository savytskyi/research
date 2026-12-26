"""Bounded read-only IBKR futures volatility capture."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
import json
import logging
from math import isfinite

from backend.markets.equities.broker import BrokerDeferred
from backend.markets.equities.option_chains import qualify_listed_options
from backend.markets.equities.providers import Unavailable
from backend.markets.options.discovery import (
    future_expiry,
    option_months,
    parse_expiry,
    select_futures,
)
from backend.markets.options.market_data_lock import hold
from backend.markets.options.models import GatewayError
from backend.markets.instruments import future_options

from .observations import VolatilityObservation, VolatilitySeries
from ..expiration import futures_expiration
from .providers import interpolated, live_mid, live_option_iv, option_dte

WAIT = {"min_wait": 3, "quiet": 2, "timeout": 9}
LINES_WAIT_SECONDS = 90
log = logging.getLogger(__name__)


def futures_snapshot(root, feed, target, day, now):
    if not target.sessions.captures(day, now):
        raise Unavailable("Outside the live futures capture window")
    if feed is None:
        raise Unavailable("IBKR is unavailable")
    spec = target.spec
    # The futures curve job starts on the same quarter hour and holds the lines
    # for a few minutes. Wait once per run; later targets defer immediately.
    # Reserve the request budget only once this run holds the lines.
    wait = 0 if getattr(feed, "lines_busy", False) else LINES_WAIT_SECONDS
    with hold(root, "historical volatility futures", wait_seconds=wait) as lease:
        feed.lines_wait_seconds = (
            getattr(feed, "lines_wait_seconds", 0) + lease.waited_seconds
        )
        if not lease.acquired:
            feed.lines_busy = True
            raise BrokerDeferred(f"IBKR market-data lines held by {lease.describe()}")
        if not target.sessions.captures(day, datetime.now(UTC)):
            raise Unavailable(
                "Live futures capture window elapsed while acquiring lines"
            )
        feed.request(("volatility_future", target.underlying.id))
        futures = [
            f
            for f in select_futures(
                feed.gateway.futures(spec),
                0,
                day,
                spec.get("trading_class", spec["symbol"]),
            )
            if f.multiplier == spec["multiplier"] and (future_expiry(f) - day).days >= 7
        ][:4]
        if not futures:
            return []
        rows = feed.gateway.snapshot(
            [f.con_id for f in futures], "" if spec["symbol"] == "CL" else "106", WAIT
        )
        native = native_futures_iv(target, futures, rows, day)
        result = [native] if native is not None else []
        if not spec.get("option_classes"):
            return result
        marks = {
            con_id: mid
            for con_id, row in rows.items()
            if (mid := live_mid(row.raw or {})) is not None
        }
        if not marks:
            return result
        try:
            points, legs = near_money_points(feed.gateway, spec, day, futures, marks)
        except GatewayError:
            if result:
                return result
            raise
        captured = datetime.now(UTC)
        if not target.sessions.captures(day, captured):
            return result
        fixed = interpolated(
            target,
            points,
            day=day,
            observed=captured,
            available=captured,
            collected=captured,
            method="ibkr_fop_near_atm_bid_ask_iv_total_variance_v1",
            reference=f"{spec['symbol']}:{','.join(spec['option_classes'])}",
            provenance=dict(legs=legs),
        )
        if spec["symbol"] == "CL" and not any(
            row.series.tenor_days == target.tenor_days for row in fixed
        ):
            log.warning(
                "CL strict %s-day IV has no qualifying bracket; live legs in days: %s",
                target.tenor_days,
                [round(dte, 3) for dte, _ in points],
            )
        return result + fixed


def native_futures_iv(target, futures, rows, day):
    """Use the nearest eligible delivery with a valid live broker IV print."""
    symbol = target.spec["symbol"]
    if symbol == "CL":
        # The CL coverage target is strict fixed-tenor IV.
        return None
    front = futures[0]
    for future in futures:
        row = rows.get(future.con_id)
        if row is None:
            continue
        raw = row.raw or {}
        value = raw.get("impliedVolatility")
        if (
            raw.get("marketDataType") != 1
            or value is None
            or not isfinite(value)
            or not 0 < value < 5
        ):
            continue
        rule = "front_min7d" if future == front else "nearest_quoted_min7d"
        return VolatilityObservation(
            VolatilitySeries(
                target.underlying,
                "ibkr",
                "implied",
                "ibkr_generic_tick_106",
                f"{symbol}:{rule}",
                30,
            ),
            day,
            row.captured_at,
            value,
            observed_at=row.captured_at,
            collected_at=row.captured_at,
            provenance=json.dumps(
                dict(
                    con_id=future.con_id,
                    contract=future.local_symbol,
                    front_con_id=front.con_id,
                )
            ),
        )
    return None


def supplemental_options(gateway, spec, future, mark, now, cutoffs):
    """Qualify two nearby ATM pairs when monthly index futures options cannot bracket 30 days."""
    from ib_async import FuturesOption

    spec_exchange = spec["exchange"]
    listed = gateway._request(
        "listed futures option definitions",
        lambda: gateway.ib.reqSecDefOptParamsAsync(
            spec["symbol"], spec_exchange, "FUT", future.con_id
        ),
    )
    choices = []
    for chain in listed or ():
        if chain.exchange != spec_exchange or chain.tradingClass not in cutoffs:
            continue
        if str(chain.multiplier) != str(int(spec["multiplier"])):
            continue
        for expiry in chain.expirations:
            expiry_rule = futures_expiration(
                spec["symbol"], chain.tradingClass, expiry, venue=spec_exchange
            )
            if expiry_rule is not None:
                dte = (expiry_rule.last_trade - now).total_seconds() / 86400
                if 7 <= dte <= 65:
                    choices.append((dte, expiry, chain))
    templates = []
    for lower in (True, False):
        selected = min(
            (v for v in choices if (v[0] <= 30) == lower),
            key=lambda v: (abs(v[0] - 30), v[1], v[2].tradingClass),
            default=None,
        )
        if selected is None:
            continue
        _, expiry, chain = selected
        strikes = sorted(
            (strike for strike in chain.strikes if abs(strike / mark - 1) <= 0.03),
            key=lambda strike: abs(strike - mark),
        )[:3]
        templates.extend(
            FuturesOption(
                spec["symbol"],
                expiry,
                strike,
                right,
                exchange=spec_exchange,
                currency=spec["currency"],
                tradingClass=chain.tradingClass,
                multiplier=chain.multiplier,
            )
            for strike in strikes
            for right in ("C", "P")
        )
    contracts, _ = qualify_listed_options(
        gateway, gateway.contracts[future.con_id], templates, security_type="FOP"
    )
    return contracts


def near_money_points(gateway, spec, day, futures, marks):
    by_expiry = defaultdict(list)

    def enroll(options):
        for option in options:
            if (
                option.underlying_con_id in marks
                and option.multiplier == spec["multiplier"]
                and futures_expiration(
                    spec["symbol"],
                    option.trading_class,
                    option.expiry,
                    venue=spec["exchange"],
                )
                is not None
                and 7 <= (parse_expiry(option.expiry) - day).days <= 105
                and abs(option.strike / marks[option.underlying_con_id] - 1) <= 0.03
            ):
                by_expiry[
                    option.expiry, option.underlying_con_id, option.trading_class
                ].append(option)

    for month in option_months(futures, day, last_month=day + timedelta(days=105)):
        enroll(
            gateway.option_contracts(
                spec, month, trading_classes=spec["option_classes"]
            )
        )
    rule = future_options(spec["symbol"])
    days = [(parse_expiry(expiry) - day).days for expiry, _, _ in by_expiry]
    if (
        rule
        and rule.class_cutoffs_et
        and not (min(days, default=31) <= 30 <= max(days, default=29))
    ):
        future = next(future for future in futures if future.con_id in marks)
        enroll(
            supplemental_options(
                gateway,
                spec,
                future,
                marks[future.con_id],
                datetime.now(UTC),
                dict(rule.class_cutoffs_et),
            )
        )
    pairs = {}
    for key, chain in sorted(by_expiry.items()):
        by_strike = defaultdict(dict)
        for option in chain:
            by_strike[option.strike][option.right] = option
        both = [
            strike
            for strike, by_right in by_strike.items()
            if {"C", "P"} <= by_right.keys()
        ]
        if both:
            strike = min(both, key=lambda strike: abs(strike - marks[key[1]]))
            pairs[key] = [by_strike[strike][right] for right in ("C", "P")]
        if len(pairs) == 12:
            break
    if not pairs:
        return [], []
    deliveries = {key[1] for key in pairs}
    quotes = gateway.snapshot(
        [*sorted(deliveries), *(o.con_id for pair in pairs.values() for o in pair)],
        "",
        WAIT,
    )
    # A single expiry may map to multiple deliveries. Those legs are ambiguous.
    delivery_counts = defaultdict(set)
    for expiry, delivery, option_class in pairs:
        delivery_counts[expiry].add((delivery, option_class))
    points, legs = [], []
    for (expiry, delivery, option_class), pair in pairs.items():
        if len(delivery_counts[expiry]) != 1:
            continue
        fresh_mark = live_mid(quotes[delivery].raw or {})
        if fresh_mark is None or abs(pair[0].strike / fresh_mark - 1) > 0.03:
            continue
        values = [live_option_iv(quotes[o.con_id].raw or {}) for o in pair]
        if all(value is not None for value in values):
            observed = max(quotes[o.con_id].captured_at for o in pair)
            dte = option_dte(pair[0], observed, spec)
            if dte is None or dte <= 0:
                continue
            points.append((dte, sum(values) / len(values)))
            legs.append(
                dict(
                    expiry=expiry,
                    delivery=delivery,
                    options=[o.con_id for o in pair],
                    trading_class=option_class,
                    underlying_mid=fresh_mark,
                    strike=pair[0].strike,
                    dte=dte,
                )
            )
    return points, legs
