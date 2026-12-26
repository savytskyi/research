"""Reaction maths from cached bars. Pure: no IBKR, no database.

Bars are 1-minute TRADES bars labelled by their START time (IBKR convention), so a bar is complete
at start + 1 minute. A price "at" instant X is the close of the last bar that ENDED at or before X.

  ref      close of the last bar ending at or before T0 (the 10:29 bar for a 10:30 release), at
           most max_pre_staleness minutes old. Its close is the last trade before the release.
  t-30/-5  the same rule at T0-30 / T0-5 (pre-event drift; reported as change vs ref).
  t+k      close of the last bar ending at or before T0+k that STARTED at or after T0 (only trades
           after the release), at most max_post_staleness minutes old.
  settle   first settlement after T0 (session settlement for a 10:30 release; the next session for
           an event after 14:30), from IBKR daily bars of the same contracts; falls back to the
           last synchronized 1-minute close at 14:30 when daily bars are missing (source bar_close).
  next_settle  the following session's settlement, from daily bars only.
  timing   mean CL M1+M2 volume in the first minutes after T0 / median per-minute volume over the
           30 minutes before: a release at T0 shows a burst; a ratio near 1 flags a wrong event time.

Spreads and cracks combine legs only on minutes where EVERY leg has a bar (synchronized
timestamps); a minute with one leg missing is skipped, never forward-filled. Settlements combine
only when every leg has the same source. Missing values stay None with a status; nothing is filled.
"""

from bisect import bisect_right
from datetime import datetime, timedelta
import statistics

from .sessions import (
    SETTLEMENT,
    first_settlement_after,
    next_session,
    settlement_at,
    trading_session,
    utc,
)

BAR = timedelta(minutes=1)
METHOD_VERSION = 2

POINTS = (
    ("t-30", -30),
    ("t-5", -5),
    ("ref", 0),
    ("t+1", 1),
    ("t+5", 5),
    ("t+15", 15),
    ("t+30", 30),
    ("t+60", 60),
    ("settle", None),
    ("next_settle", None),
)
HORIZONS = ("t+1", "t+5", "t+15", "t+30", "t+60", "settle", "next_settle")
PRE_POINTS = ("t-30", "t-5")

INSTRUMENTS = {
    "cl_m1": dict(label="CL M1", legs=(("m1", 1.0),), unit="USD/bbl", outright=True),
    "cl_m2": dict(label="CL M2", legs=(("m2", 1.0),), unit="USD/bbl", outright=True),
    "cl_m1_m2": dict(
        label="CL1-CL2 spread",
        legs=(("m1", 1.0), ("m2", -1.0)),
        unit="USD/bbl",
        outright=False,
    ),
    "ho_crack": dict(
        label="HO crack (42xHO - CL M1)",
        legs=(("ho", 42.0), ("m1", -1.0)),
        unit="USD/bbl",
        outright=False,
    ),
    "rb_crack": dict(
        label="RB crack (42xRB - CL M1)",
        legs=(("rb", 42.0), ("m1", -1.0)),
        unit="USD/bbl",
        outright=False,
    ),
}


def synchronized(spec, legs, intraday):
    """(start times, prices, volumes of the first leg) on minutes where every leg traded."""
    maps = []
    for role, _ in spec["legs"]:
        bars = intraday.get(legs[role]["con_id"]) or []
        maps.append({start: (close, volume) for start, close, volume in bars})
    common = sorted(set.intersection(*(set(m) for m in maps))) if maps else []
    prices = [
        round(
            sum(weight * maps[i][t][0] for i, (_, weight) in enumerate(spec["legs"])),
            10,
        )
        for t in common
    ]
    volumes = [maps[0][t][1] for t in common]
    return common, prices, volumes


def price_at(times, prices, target, max_stale, not_before=None):
    """(price, bar start, stale minutes, status) of the last bar ending at or before ``target``."""
    index = bisect_right(times, target - BAR) - 1
    if index < 0 or (not_before is not None and times[index] < not_before):
        return None, None, None, "missing"
    stale = (target - (times[index] + BAR)).total_seconds() / 60
    if stale > max_stale:
        return None, times[index], round(stale, 3), "stale"
    return prices[index], times[index], round(stale, 3), "ok"


def timing_ratio(times, volumes, anchor, window_minutes):
    """Mean volume over the first minutes after T0 / median per-minute volume over the 30 minutes before.

    A scheduled release that really happened at T0 shows a volume burst; a ratio near 1 suggests the
    event time is wrong. Minutes without a bar count as zero volume."""
    by_start = dict(zip(times, volumes))
    pre = [by_start.get(anchor - BAR * k, 0.0) or 0.0 for k in range(1, 31)]
    post = [by_start.get(anchor + BAR * k, 0.0) or 0.0 for k in range(window_minutes)]
    base = statistics.median(pre)
    if not any(pre) or base <= 0:
        return None
    return round(statistics.fmean(post) / base, 3)


def cl_timing(legs, intraday, anchor, params):
    """Event-time check on combined CL M1 + M2 volume: near expiry M1 is thin and trading has moved to M2."""
    volume = {}
    for role in ("m1", "m2"):
        if role in legs:
            for start, _, v in intraday.get(legs[role]["con_id"]) or []:
                volume[start] = volume.get(start, 0.0) + (v or 0.0)
    times = sorted(volume)
    return timing_ratio(
        times, [volume[t] for t in times], anchor, params["timing_window_minutes"]
    )


def settlement(
    spec, legs, daily, session, *, anchor, now, times, prices, intraday_session, params
):
    """(price, observed_at, source, status, stale) of one settlement for an instrument."""
    at = settlement_at(session, params["settlement_clock"])
    if at + timedelta(minutes=params.get("settle_delay_minutes", 30)) > now:
        return None, at, None, "pending", None
    for role, _ in spec["legs"]:
        if utc_text(legs[role]["expires_at"]) < at:
            return None, at, None, "expired", None
    values = [
        daily.get(legs[role]["con_id"], {}).get(session) for role, _ in spec["legs"]
    ]
    if all(v is not None for v in values):
        price = round(
            sum(weight * v for (_, weight), v in zip(spec["legs"], values)), 10
        )
        return price, at, "daily_bar", "ok", None
    if session == intraday_session:
        price, start, stale, status = price_at(
            times, prices, at, params["max_post_staleness_minutes"], not_before=anchor
        )
        if price is not None:
            return price, start + BAR, "bar_close", status, stale
        return None, at, None, status, stale
    return None, at, None, "missing", None


def utc_text(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def instrument_reaction(name, legs, intraday, daily, anchor, now, params):
    spec = INSTRUMENTS[name]
    roles = [role for role, _ in spec["legs"]]
    base = dict(
        instrument=name,
        legs=[legs[r] for r in roles if r in legs],
        points=[],
        ref_price=None,
        ref_at=None,
        timing_ratio=None,
    )
    if any(r not in legs for r in roles):
        return dict(
            base,
            status="no_contracts",
            reason=f"no listed {'/'.join(r.upper() for r in roles if r not in legs)} "
            "contract for the CL M1 delivery month in the catalog",
        )
    if any(not intraday.get(legs[r]["con_id"]) for r in roles):
        missing = [
            legs[r]["local_symbol"]
            for r in roles
            if not intraday.get(legs[r]["con_id"])
        ]
        return dict(
            base,
            status="no_bars",
            reason=f"no cached 1-minute bars for {', '.join(missing)} on the event session",
        )
    times, prices, _ = synchronized(spec, legs, intraday)
    ref, ref_start, ref_stale, ref_status = price_at(
        times, prices, anchor, params["max_pre_staleness_minutes"]
    )
    base.update(timing_ratio=cl_timing(legs, intraday, anchor, params))
    if ref is None:
        return dict(
            base,
            status="no_reference",
            reason=f"no synchronized pre-release bar within "
            f"{params['max_pre_staleness_minutes']} minutes of T0 ({ref_status})",
        )
    base.update(ref_price=ref, ref_at=ref_start + BAR)
    settle_session = first_settlement_after(anchor, params["settlement_clock"])
    sessions = {"settle": settle_session, "next_settle": next_session(settle_session)}
    intraday_session = trading_session(anchor)
    points = []
    for point, offset in POINTS:
        stale, source = None, "bar_close"
        if offset is None:
            price, observed, source, status, stale = settlement(
                spec,
                legs,
                daily,
                sessions[point],
                anchor=anchor,
                now=now,
                times=times,
                prices=prices,
                intraday_session=intraday_session,
                params=params,
            )
            target = settlement_at(sessions[point], params["settlement_clock"])
        elif point == "ref":
            target, price, observed, stale, status = (
                anchor,
                ref,
                ref_start + BAR,
                ref_stale,
                "ok",
            )
        else:
            target = anchor + BAR * offset
            if offset > 0 and target > now:
                price, start, stale, status = None, None, None, "pending"
            elif offset > 0:
                price, start, stale, status = price_at(
                    times,
                    prices,
                    target,
                    params["max_post_staleness_minutes"],
                    not_before=anchor,
                )
            else:
                price, start, stale, status = price_at(
                    times, prices, target, params["max_pre_staleness_minutes"]
                )
            observed = start + BAR if start is not None else None
        change = None if price is None else round(price - ref, 10)
        pct = (
            round(100.0 * change / ref, 8)
            if change is not None and spec["outright"] and ref > 0 and price > 0
            else None
        )
        points.append(
            dict(
                point=point,
                offset_minutes=offset,
                target_at=target,
                price=price,
                observed_at=observed if price is not None else None,
                change=change,
                pct=pct,
                stale_minutes=stale,
                source=source if price is not None else None,
                status=status,
                session=sessions.get(point),
            )
        )
    return dict(
        base,
        status="ok",
        reason=None,
        points=points,
        settle_session=settle_session,
        next_settle_session=sessions["next_settle"],
    )


def event_reactions(legs, intraday, daily, anchor, now, params, instruments=None):
    """Reaction records for every instrument of one event. ``intraday``: {conId: [(start, close, volume)]}
    sorted by start; ``daily``: {conId: {session date: close}}."""
    anchor, now = utc(anchor), utc(now)
    params = {"settlement_clock": SETTLEMENT, **params}
    expires = utc_text(legs["m1"]["expires_at"]) if "m1" in legs else None
    days = round((expires - anchor).total_seconds() / 86400, 4) if expires else None
    result = []
    for name in instruments or INSTRUMENTS:
        record = instrument_reaction(name, legs, intraday, daily, anchor, now, params)
        record["front_days_to_expiry"] = days
        record["session_date"] = trading_session(anchor)
        result.append(record)
    return result
