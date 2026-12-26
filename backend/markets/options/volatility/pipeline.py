"""Stored options snapshot -> WTI futures implied-volatility curve (no IBKR access).

``calculate_curve`` takes the dictionary returned by VolatilityStore.load_snapshot, so the same
code runs right after a live collection and for backfills from any earlier snapshot run.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from ..expiration import MONTHLY_CLASS, futures_last_trade

from ..discovery import expiry_text
from ..rates import growth_factor, rate_at
from ..values import iso, reference_price
from .calculator import (
    StripPolicy,
    atm_volatility,
    forward_variance,
    model_free_variance,
)
from .quality import DEGRADED, GOOD, INVALID, QualityPolicy, assess
from .quotes import OptionQuote, QuotePolicy, filter_chain

log = logging.getLogger("options.volatility")
METHOD_VERSION = "vix-style-1"
SECONDS_PER_YEAR = 365.0 * 86400.0


@dataclass(frozen=True)
class VolatilitySettings:
    contracts: int = 6
    option_trading_class: str = MONTHLY_CLASS["CL"]
    discounting: str = "premium_paid_upfront"
    symbol: str = "CL"
    min_time_to_expiry_hours: float = 1.0
    store_strip: bool = True
    store_chain: bool = True  # per-strike filtered midpoints and exclusion reasons
    quotes: QuotePolicy = field(default_factory=QuotePolicy)
    strip: StripPolicy = field(default_factory=StripPolicy)
    quality: QualityPolicy = field(default_factory=QualityPolicy)

    @classmethod
    def from_config(cls, config, symbol, contracts=None):
        base = config.get("volatility", {})
        spec = config["underlyings"][symbol].get("volatility", {})
        return cls(
            contracts=int(contracts or base.get("contracts", 6)),
            symbol=symbol,
            option_trading_class=spec.get(
                "option_trading_class",
                config["underlyings"][symbol].get(
                    "monthly_option_class", MONTHLY_CLASS.get(symbol, "")
                ),
            ),
            discounting=spec.get(
                "discounting", base.get("discounting", "premium_paid_upfront")
            ),
            min_time_to_expiry_hours=base.get("min_time_to_expiry_hours", 1.0),
            store_strip=base.get("diagnostics", {}).get("store_strip", True),
            store_chain=base.get("diagnostics", {}).get("store_chain", True),
            quotes=QuotePolicy.from_config(base.get("quotes")),
            strip=StripPolicy.from_config(base.get("strip")),
            quality=QualityPolicy.from_config(base.get("quality")),
        )


@dataclass
class CurveResult:
    points: list
    forwards: list
    excluded: list  # [{future, reason}]
    as_of: str | None
    status: str  # ok | partial | failed


# Parsing helpers ---------------------------------------------------------------------
def parse_time(value):
    """ISO timestamp from the store; naive values are UTC."""
    if not value:
        return None
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def expiry_datetime(expiry, settings, trading_class=None):
    """Last trading instant of the selected futures option series."""
    return futures_last_trade(
        settings.symbol, trading_class or settings.option_trading_class, expiry
    )


def to_quote(observation):
    return OptionQuote(
        strike=float(observation["strike"]),
        right=observation["right"],
        bid=observation["bid"],
        ask=observation["ask"],
        last=observation["last"],
        volume=observation["option_volume"]
        if observation["option_volume"] is not None
        else observation["volume"],
        open_interest=observation["open_interest"],
        quote_time=parse_time(
            observation["last_tick_at"] or observation["captured_at"]
        ),
        market_data_type=observation["market_data_type"],
        con_id=observation["con_id"],
    )


def futures_forward(quotes, as_of=None, window=None):
    """F synchronized with the option quotes: the valid bid/ask midpoint captured closest to ``as_of``;
    else last/mark/close of the closest quote (degraded). ``move_pct`` is the midpoint range within
    ``window`` (the expiry's capture span), i.e. how far F moved while its options were captured."""
    if not quotes:
        return dict(price=None, source=None)

    def distance(quote):
        return (
            abs((parse_time(quote["captured_at"]) - as_of).total_seconds())
            if as_of
            else 0.0
        )

    mids = [
        (q, (q["bid"] + q["ask"]) / 2)
        for q in quotes
        if q["bid"] is not None and q["ask"] is not None and q["ask"] >= q["bid"]
    ]
    if as_of is None:
        chosen = mids[-1][0] if mids else quotes[-1]
    else:
        chosen = (
            min((q for q, _ in mids), key=distance)
            if mids
            else min(quotes, key=distance)
        )
    price, source = reference_price(chosen)
    values = [
        m
        for q, m in mids
        if window is None or window[0] <= parse_time(q["captured_at"]) <= window[1]
    ]
    move = (
        100.0 * (max(values) - min(values)) / price
        if price is not None and price > 0 and len(values) > 1 and min(values) > 0
        else None
    )
    return dict(
        price=price,
        source=source,
        bid=chosen["bid"],
        ask=chosen["ask"],
        last=chosen["last"],
        quote_at=chosen["captured_at"],
        move_pct=move,
    )


# Calculation -------------------------------------------------------------------------
def candidates(snapshot, settings):
    """Selected futures in expiry order, each with its option expiry of the configured class."""
    observations, expiries = {}, {}
    for o in snapshot["observations"]:
        if o["trading_class"] == settings.option_trading_class:
            observations.setdefault((o["underlying_con_id"], o["expiry"]), []).append(o)
    for e in snapshot["expiries"]:
        expiries[(e["underlying_con_id"], e["expiry"])] = e
    result, excluded = [], []
    for future in snapshot["futures"]:
        keys = sorted(k for k in observations if k[0] == future["con_id"])
        if not keys:
            excluded.append(
                dict(future=future["local_symbol"], reason="no_option_expiry")
            )
            continue
        for key in keys:
            rows = observations[key]
            # Reference time = median capture time: robust to a few contracts retried much later.
            captured = sorted(parse_time(o["captured_at"]) for o in rows)
            as_of = captured[len(captured) // 2]
            expires_at = expiry_datetime(key[1], settings)
            if expires_at is None:
                excluded.append(
                    dict(
                        future=future["local_symbol"],
                        reason="unverified_expiration",
                        expiry=key[1],
                    )
                )
                continue
            if (
                captured[-1] >= expires_at
                or (expires_at - as_of).total_seconds()
                <= settings.min_time_to_expiry_hours * 3600
            ):
                excluded.append(
                    dict(
                        future=future["local_symbol"],
                        reason="options_expired",
                        expiry=key[1],
                    )
                )
                continue
            result.append(
                dict(
                    future=future,
                    expiry=key[1],
                    rows=rows,
                    as_of=as_of,
                    expires_at=expires_at,
                    expiry_meta=expiries.get(key, {}),
                    forward=futures_forward(
                        snapshot["underlying_quotes"].get(future["con_id"], []),
                        as_of,
                        (captured[0], captured[-1]),
                    ),
                )
            )
            break
    return sorted(
        result, key=lambda c: (c["expires_at"], c["future"]["con_id"])
    ), excluded


def calculate_point(candidate, chain, rank, settings, rate_provider):
    """``chain`` is filter_chain() of the candidate's quotes at its as-of time."""
    future, forward = candidate["future"], candidate["forward"]
    as_of, expires_at = candidate["as_of"], candidate["expires_at"]
    years = (expires_at - as_of).total_seconds() / SECONDS_PER_YEAR
    rate = rate_at(rate_provider, as_of, years)
    growth = growth_factor(settings.discounting, rate.rate, years)
    result = model_free_variance(
        forward["price"], years, growth, chain.rows, settings.strip
    )
    atm = atm_volatility(forward["price"], years, growth, chain.rows)
    listed = candidate["expiry_meta"].get("declared_strike_count")
    retrieved = len(chain.rows)
    quality, flags = assess(
        result,
        forward_source=forward["source"],
        market_data_types=chain.market_data_types,
        stale=chain.stale,
        quoted=chain.accepted,
        dte=years * 365.0,
        range_limited=bool(listed and retrieved < listed),
        underlying_move_pct=forward.get("move_pct"),
        policy=settings.quality,
    )
    if forward["price"] is not None and forward["price"] <= 0:
        flags.append("non_positive_future_price")
    if (
        rate.fallback
    ):  # informational: the rate barely moves the index, but it is not a market rate
        flags.append("rate_fallback")
    used = [s.strike for s in result.strip]
    diagnostics = dict(
        quote_exclusions=dict(chain.rejected),
        strip_exclusions=dict(result.excluded),
        truncated_low=result.truncated_low,
        truncated_high=result.truncated_high,
        correction=result.correction,
        market_data_types={str(k): v for k, v in chain.market_data_types.items()},
        underlying_move_pct=forward.get("move_pct"),
        rate_as_of=rate.as_of,
        ibkr_last_trade_time=candidate["rows"][0].get("last_trade_time"),
        ibkr_time_zone=candidate["rows"][0].get("time_zone"),
        quoted_strikes=sum(r.call is not None or r.put is not None for r in chain.rows),
    )
    if settings.store_strip:
        diagnostics["strip"] = [
            [s.strike, s.kind, round(s.price, 6), s.delta_k, s.contribution]
            for s in result.strip
        ]
    if settings.store_chain:  # [strike, call mid, put mid, call exclusion, put exclusion]; raw quotes stay in option_observations
        diagnostics["chain"] = [
            [r.strike, r.call, r.put, r.call_reason, r.put_reason] for r in chain.rows
        ]
    return dict(
        tenor_rank=rank,
        future_con_id=future["con_id"],
        future_local_symbol=future["local_symbol"],
        future_expiry=expiry_text(
            future.get("last_trade_date"), future.get("real_expiration_date")
        ),
        option_trading_class=settings.option_trading_class,
        option_expiry=candidate["expiry"],
        expires_at=iso(expires_at),
        as_of=iso(as_of),
        time_to_expiry_years=years,
        dte=years * 365.0,
        future_bid=forward.get("bid"),
        future_ask=forward.get("ask"),
        future_last=forward.get("last"),
        future_price=forward["price"],
        future_price_source=forward["source"],
        future_quote_at=forward.get("quote_at"),
        rate=rate.rate,
        rate_source=rate.source,
        growth_factor=growth,
        k0=result.k0,
        variance=result.variance,
        implied_volatility=result.implied_volatility if quality != INVALID else None,
        atm_volatility=atm.volatility if quality != INVALID else None,
        atm_method=atm.method,
        put_variance=result.put_variance,
        call_variance=result.call_variance,
        put_share=result.put_share,
        call_share=result.call_share,
        strikes_listed=listed,
        strikes_retrieved=retrieved,
        strikes_quoted=diagnostics["quoted_strikes"],
        strikes_used=result.strikes_used,
        puts_used=result.puts_used,
        calls_used=result.calls_used,
        lowest_strike_used=min(used) if used else None,
        highest_strike_used=max(used) if used else None,
        status=result.status,
        quality=quality,
        flags=flags,
        diagnostics=diagnostics,
    )


def calculate_forwards(points):
    """Forward variance for now -> first expiry and each consecutive pair of points."""
    forwards, previous = [], None
    for point in points:
        usable = point["quality"] != INVALID
        if previous is None:
            result = forward_variance(
                0.0,
                None,
                point["time_to_expiry_years"],
                point["variance"] if usable else None,
            )
            qualities = [point["quality"]]
        else:
            prev_usable = previous["quality"] != INVALID
            result = forward_variance(
                previous["time_to_expiry_years"],
                previous["variance"] if prev_usable else None,
                point["time_to_expiry_years"],
                point["variance"] if usable else None,
            )
            qualities = [previous["quality"], point["quality"]]
        flags = [] if result.status == "ok" else [result.status]
        quality = (
            INVALID
            if result.status != "ok" or INVALID in qualities
            else DEGRADED
            if DEGRADED in qualities
            else GOOD
        )
        forwards.append(
            dict(
                tenor_rank=point["tenor_rank"],
                near_con_id=previous and previous["future_con_id"],
                near_local_symbol=previous and previous["future_local_symbol"],
                far_con_id=point["future_con_id"],
                far_local_symbol=point["future_local_symbol"],
                t1=previous["time_to_expiry_years"] if previous else 0.0,
                t2=point["time_to_expiry_years"],
                variance1=previous["variance"] if previous else None,
                variance2=point["variance"],
                forward_variance=result.variance,
                forward_volatility=result.volatility,
                status=result.status,
                quality=quality,
                flags=flags,
            )
        )
        previous = point
    return forwards


def calculate_curve(snapshot, settings, rate_provider):
    selected, excluded = candidates(snapshot, settings)
    points = []
    for candidate in selected:
        if len(points) >= settings.contracts:
            break
        # Non-tradable: neither a futures price nor a single usable option quote.
        chain = filter_chain(
            [to_quote(o) for o in candidate["rows"]],
            settings.quotes,
            candidate["as_of"],
        )
        if candidate["forward"]["price"] is None and not chain.accepted:
            excluded.append(
                dict(
                    future=candidate["future"]["local_symbol"], reason="no_market_data"
                )
            )
            continue
        points.append(
            calculate_point(candidate, chain, len(points) + 1, settings, rate_provider)
        )
    forwards = calculate_forwards(points)
    valid = sum(p["quality"] != INVALID for p in points)
    status = (
        "failed"
        if not valid
        else "ok"
        if valid == len(points) == settings.contracts
        else "partial"
    )
    as_of = max((p["as_of"] for p in points), default=None)
    return CurveResult(points, forwards, excluded, as_of, status)


def log_point(point, forward):
    def fmt(value, pattern):
        return "n/a" if value is None else pattern.format(value)

    log.info(
        "%s (%s %s) future %s [%s] DTE %s | strikes retrieved %s quoted %s used %s | K0 %s | variance %s | "
        "IV %s | ATM %s | puts %s calls %s | fwd %s | %s %s",
        point["future_local_symbol"],
        point["option_trading_class"],
        point["option_expiry"],
        fmt(point["future_price"], "{:.2f}"),
        point["future_price_source"],
        fmt(point["dte"], "{:.1f}"),
        point["strikes_retrieved"],
        point["strikes_quoted"],
        point["strikes_used"],
        fmt(point["k0"], "{:g}"),
        fmt(point["variance"], "{:.5f}"),
        fmt(point["implied_volatility"], "{:.1f}%"),
        fmt(point["atm_volatility"], "{:.1f}%"),
        fmt(point["put_share"], "{:.0f}%"),
        fmt(point["call_share"], "{:.0f}%"),
        fmt(forward and forward["forward_volatility"], "{:.1f}%"),
        point["quality"],
        ",".join(point["flags"]),
    )
    log.debug(
        "%s quote exclusions %s strip exclusions %s",
        point["future_local_symbol"],
        point["diagnostics"]["quote_exclusions"],
        point["diagnostics"]["strip_exclusions"],
    )
