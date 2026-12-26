"""CL IV rank / 25-delta risk-reversal rank quadrant ("compass"), method ``iv-rr-compass-1``.

Places CL on two axes, each a rank of today's option pricing against CL's OWN history:

    y  IV rank        of the constant-maturity ATM IV   = 100 * (IV - min) / (max - min)   (min-max rank)
       IV percentile  (shown separately, optional y)    = share of daily values below today (ties half)
    x  RR percentile  of the constant-maturity 25-delta risk reversal, RR = IV(25d call) - IV(25d put)
                      0 = among the most negative (put-rich) observations of the window, 100 = most positive

The quadrants describe option PRICING (expensive/cheap vol, call/put-rich skew), not a price forecast.

Inputs are stored results only, nothing new is collected:
  - volatility_points: per monthly LO expiry ATM IV (Black-76 of our own midpoints), DTE, quality
  - volatility_skew:   per expiry 25-delta put/call IV (options/volatility/skew.py, delta-interp-1)
Constant maturity (default 30 days; 7/14/60/90 optional) interpolates linearly in total variance between
the two expiries that bracket the target (metrics.constant_maturity, the same function and, for 30 days,
the same thresholds as the published ``atmIv30d``). The 25-delta put IV and call IV are each interpolated
the same way, from the SAME bracketing expiries, and RR = call - put at the target tenor. Each expiry's
IVs and deltas are measured against its own futures contract; every observation records which futures
and option expiries contributed and with what variance weight.

Daily sampling: one observation per trading date = its last calculation (trading.daily_runs), so days
with more snapshots are not overweighted. Windows count CME sessions (pricing.cme_calendar): 252 sessions
by default. A missing day is a gap, never filled. Pure, no I/O.
"""

from dataclasses import dataclass
from datetime import date
import math

from backend.markets.pricing.cme_calendar import is_session, previous_session

from ..expiration import MONTHLY_CLASS
from . import metrics as m
from .quality import DEGRADED, GOOD, INVALID

METHOD_VERSION = "iv-rr-compass-1"
OK = "ok"

DEFAULT_TENORS = (
    # Short tenors sit inside the monthly LO curve's first gap, so they allow a closer near expiry.
    {"days": 7, "min_dte": 2.0, "max_flat_days": 3.0},
    {"days": 14, "min_dte": 2.0, "max_flat_days": 4.0},
    # 30 days: identical to the published atmIv30d (constant_maturity_min_dte_days / _max_flat_days).
    {"days": 30, "min_dte": 7.0, "max_flat_days": 10.0},
    {"days": 60, "min_dte": 7.0, "max_flat_days": 15.0},
    {"days": 90, "min_dte": 7.0, "max_flat_days": 20.0},
)
DEFAULT_WINDOWS = (
    {
        "id": "252d",
        "label": "252 sessions",
        "sessions": 252,
        "min_observations": 200,
        "tier": "standard",
    },
    {
        "id": "504d",
        "label": "504 sessions",
        "sessions": 504,
        "min_observations": 400,
        "tier": "extended",
    },
    # Available history: usable from 20 daily observations, flagged provisional until it spans 252 sessions.
    {
        "id": "all",
        "label": "All history",
        "sessions": None,
        "min_observations": 20,
        "provisional_below": 252,
    },
)
# Rank tiers (one per IV / RR rank block), so the UI never has to guess how mature a rank is:
#   unavailable   no value on the observation date            -> no rank
#   insufficient  fewer daily values than min_observations     -> no rank
#   provisional   ranked over a short all-history sample (< provisional_below sessions spanned)
#   all_history   ranked over all history once it spans provisional_below sessions
#   standard      ranked in the configured 252-session window
#   extended      ranked in the configured 504-session window
TIERS = (
    "unavailable",
    "insufficient",
    "provisional",
    "all_history",
    "standard",
    "extended",
)
# The horizontal axis is the RR25 PERCENTILE: a position relative to CL's own history, not the sign of RR25
# (RR25 can be positive, calls richer in absolute terms, at a low percentile). Hence "relatively".
QUADRANTS = {
    "top_left": "Expensive volatility / relatively more put-skewed",
    "top_right": "Expensive volatility / relatively more call-skewed",
    "bottom_left": "Cheap volatility / relatively more put-skewed",
    "bottom_right": "Cheap volatility / relatively more call-skewed",
}


@dataclass(frozen=True)
class CompassSettings:
    tenors: tuple = DEFAULT_TENORS
    default_tenor: int = 30
    windows: tuple = DEFAULT_WINDOWS
    default_window: str = "252d"
    trail_sessions: tuple = (5, 20, 60)
    change_sessions: tuple = (1, 5)
    midline: float = 50.0
    wide_bracket_days: float = 7.0  # bracket wider than max(this, tenor) days -> wide_bracket (iv_term convention)

    @classmethod
    def from_config(cls, settings):
        values = dict(settings or {})
        for key in ("tenors", "windows", "trail_sessions", "change_sessions"):
            if key in values:
                values[key] = tuple(values[key])
        return cls(**{k: v for k, v in values.items() if k in cls.__dataclass_fields__})


def _usable(value):
    return (
        value is not None and isinstance(value, (int, float)) and math.isfinite(value)
    )


def _day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


# One observation ---------------------------------------------------------------------------------
def _legs(result, by_dte, target):
    """Contributing expiries of a constant-maturity result with their total-variance weights."""
    legs = result.get("legs") or []
    if len(legs) == 2 and legs[1] != legs[0]:
        t1, t2 = legs
        w2 = (target - t1) / (t2 - t1)
        weights = [1.0 - w2, w2]
    else:
        weights = [1.0] * len(legs)
    out = []
    for dte, weight in zip(legs, weights):
        p = by_dte.get(dte)
        if p is not None:
            out.append(
                dict(
                    contract=p["future_local_symbol"],
                    optionExpiry=p["option_expiry"],
                    optionClass=p.get("option_trading_class") or MONTHLY_CLASS["CL"],
                    dte=dte,
                    weight=weight,
                    futurePrice=p.get("future_price"),
                    quality=p["quality"],
                )
            )
    return out


def tenor_observation(
    points, skews, tenor, wide_bracket_days=CompassSettings.wide_bracket_days
):
    """Constant-maturity ATM IV and 25-delta RR at ``tenor['days']`` from one run's per-expiry results.

    ``points``: volatility_points summaries (dte, atm_volatility, quality, future/option identity).
    ``skews``:  {future con id: volatility_skew row} of the same run.
    """
    days, min_dte, flat = tenor["days"], tenor["min_dte"], tenor["max_flat_days"]
    valid = [p for p in points if p["quality"] != INVALID and _usable(p["dte"])]
    by_dte = {p["dte"]: p for p in valid}
    atm = m.constant_maturity(
        [(p["dte"], p["atm_volatility"]) for p in valid],
        days,
        min_dte=min_dte,
        max_flat_days=flat,
    )
    # Wings: only expiries with BOTH 25-delta sides, so put and call share the same brackets.
    wings = [(p, skews.get(p["future_con_id"])) for p in valid]
    wings = [
        (p, s) for p, s in wings if s and _usable(s["put_iv"]) and _usable(s["call_iv"])
    ]
    put = m.constant_maturity(
        [(p["dte"], s["put_iv"]) for p, s in wings],
        days,
        min_dte=min_dte,
        max_flat_days=flat,
    )
    call = m.constant_maturity(
        [(p["dte"], s["call_iv"]) for p, s in wings],
        days,
        min_dte=min_dte,
        max_flat_days=flat,
    )
    rr_status = put["status"] if put["status"] != OK else call["status"]
    rr = None
    if put["status"] == OK and call["status"] == OK:
        rr = (
            call["value"] - put["value"]
        )  # same legs by construction (identical DTE sets)
        rr_status = OK
    atm_legs, rr_legs = _legs(atm, by_dte, days), _legs(put, by_dte, days)
    flags = sorted(set(atm["flags"]) | set(put["flags"]))
    used = atm_legs + rr_legs
    if any(leg["quality"] == DEGRADED for leg in used):
        flags.append("degraded_input")
    # Expiries much farther apart than the tenor make the interpolated value a blend, not a 30-day quote.
    if any(
        len(legs) == 2
        and legs[1]["dte"] - legs[0]["dte"] > max(wide_bracket_days, days)
        for legs in (atm_legs, rr_legs)
    ):
        flags.append("wide_bracket")
    if (
        atm["status"] == OK
        and rr_status == OK
        and [l["dte"] for l in atm_legs] != [l["dte"] for l in rr_legs]
    ):
        flags.append(
            "rr_legs_differ"
        )  # an expiry had ATM IV but no complete 25-delta skew
    flags = sorted(set(flags))
    quality = None
    if atm["status"] == OK or rr_status == OK:
        quality = DEGRADED if set(flags) - {"rr_legs_differ"} else GOOD
    return dict(
        days=days,
        atmIv=atm["value"],
        atmStatus=atm["status"],
        putIv=put["value"],
        callIv=call["value"],
        rr=rr,
        rrStatus=rr_status,
        quality=quality,
        flags=flags,
        atmLegs=atm_legs,
        rrLegs=rr_legs,
    )


# Windows and ranks ---------------------------------------------------------------------------------
def sessions_back(day, count):
    current = _day(day)
    for _ in range(count):
        current = previous_session(current)
    return current


def window_start(as_of, sessions):
    """First session of a window of ``sessions`` CME sessions ending at ``as_of`` (inclusive); None = all."""
    if not sessions:
        return None
    end = _day(as_of)
    while not is_session(end):
        end = previous_session(end)
    return sessions_back(end, sessions - 1)


def sessions_between(start, end):
    """CME sessions in [start, end]."""
    day, start, count = _day(end), _day(start), 0
    if not is_session(day):
        day = previous_session(day)
    while day >= start:
        count += 1
        day = previous_session(day)
    return count


def window_stats(history, as_of, window):
    """IV-rank-style statistics of the value on ``as_of`` within a session window of daily ``[(date, value)]``.

    rank       = 100 * (current - min) / (max - min); None when max == min (``flat_history``)
    percentile = 100 * (count(v < current) + 0.5 * count(v == current)) / n   (current included)
    """
    start = window_start(as_of, window.get("sessions"))
    days = (
        (_day(as_of) - start).days + 1 if start else None
    )  # (as_of - days, as_of] == [start, as_of]
    result = m.rank_and_percentile(
        history,
        as_of=as_of,
        days=days,
        min_observations=window.get("min_observations", 1),
    )
    span_start = start or (_day(result["start"]) if result["start"] else None)
    span = sessions_between(span_start, as_of) if span_start else 0
    result = dict(
        result,
        id=window["id"],
        label=window.get("label", window["id"]),
        sessions=window.get("sessions"),
        windowStart=span_start.isoformat() if span_start else None,
        sessionsSpanned=span,
        coverage=(result["observations"] / span) if span else None,
    )
    below = window.get("provisional_below")
    result["provisional"] = bool(below and span < below)
    result["tier"] = rank_tier(result, window)
    return result


def rank_tier(stats, window):
    """Maturity of one rank block (see TIERS). Only ``ok`` / ``flat_history`` blocks carry a ranked value."""
    if stats["status"] == "no_current_value":
        return "unavailable"
    if stats["status"] not in (OK, "flat_history"):
        return "insufficient"
    if stats.get("provisional"):
        return "provisional"
    if window.get("tier"):
        return window["tier"]
    sessions = window.get("sessions")
    if not sessions:
        return "all_history"
    return "extended" if sessions > 252 else "standard"


def _rank_block(stats):
    keys = (
        "id",
        "label",
        "status",
        "rank",
        "percentile",
        "min",
        "max",
        "current",
        "observations",
        "required",
        "windowStart",
        "end",
        "sessions",
        "sessionsSpanned",
        "coverage",
        "provisional",
        "tier",
    )
    out = {k: stats.get(k) for k in keys}
    out["start"] = stats.get("start")
    return out


def quadrant(iv_axis, rr_axis, midline=50.0):
    if not (_usable(iv_axis) and _usable(rr_axis)):
        return None
    vertical = "top" if iv_axis >= midline else "bottom"
    horizontal = "right" if rr_axis >= midline else "left"
    return f"{vertical}_{horizontal}"


def change(history, as_of, sessions):
    """Value on ``as_of`` minus the value ``sessions`` CME sessions earlier; a missing base date is reported."""
    values = dict((d if isinstance(d, str) else d.isoformat(), v) for d, v in history)
    base = sessions_back(as_of, sessions).isoformat()
    current, previous = values.get(str(as_of)[:10]), values.get(base)
    if not _usable(current):
        return dict(sessions=sessions, base=base, value=None, status="no_current_value")
    if not _usable(previous):
        return dict(sessions=sessions, base=base, value=None, status="missing_base")
    return dict(
        sessions=sessions,
        base=base,
        value=current - previous,
        baseValue=previous,
        status=OK,
    )


def axes(iv_history, rr_history, as_of, window, midline=50.0):
    iv, rr = (
        window_stats(iv_history, as_of, window),
        window_stats(rr_history, as_of, window),
    )
    y = iv["rank"] if iv["status"] == OK else None
    x = (
        rr["percentile"]
        if rr["status"] in (OK, "flat_history") and rr["observations"] >= rr["required"]
        else None
    )
    return (
        iv,
        rr,
        dict(
            ivRank=y,
            ivPercentile=iv["percentile"]
            if iv["status"] in (OK, "flat_history")
            else None,
            rrPercentile=x,
            rrRank=rr["rank"] if rr["status"] == OK else None,
            quadrant=quadrant(y, x, midline),
        ),
    )


# Assembly ------------------------------------------------------------------------------------------
def _compact_legs(legs):
    return [
        [l["contract"], l["optionExpiry"], round(l["dte"], 2), round(l["weight"], 4)]
        for l in legs
    ]


def build(daily, summaries, skews, settings=CompassSettings()):
    """The ``compass`` block of the published volatility JSON.

    daily:     trading.daily_runs(...) -- the last calculation of each trading date, oldest first
    summaries: {run id: volatility_points summaries}; skews: {run id: {future con id: skew row}}
    """
    tenors = []
    for tenor in settings.tenors:
        series, latest_obs = [], None
        for run in daily:
            obs = tenor_observation(
                summaries.get(run["id"], []),
                skews.get(run["id"]) or {},
                tenor,
                settings.wide_bracket_days,
            )
            series.append(
                dict(
                    date=run["trading_date"],
                    runId=run["id"],
                    timestamp=run["as_of"],
                    atmIv=obs["atmIv"],
                    atmStatus=obs["atmStatus"],
                    putIv=obs["putIv"],
                    callIv=obs["callIv"],
                    rr=obs["rr"],
                    rrStatus=obs["rrStatus"],
                    quality=obs["quality"],
                    flags=obs["flags"],
                    atmLegs=_compact_legs(obs["atmLegs"]),
                    rrLegs=_compact_legs(obs["rrLegs"]),
                )
            )
            if run is daily[-1]:
                latest_obs = obs
        tenors.append(_tenor_block(tenor, series, latest_obs, settings))
    latest = daily[-1] if daily else None
    return dict(
        methodVersion=METHOD_VERSION,
        status="ok" if daily else "no_data",
        tradingDate=latest and latest["trading_date"],
        timestamp=latest and latest["as_of"],
        runId=latest and latest["id"],
        snapshotRunId=latest and latest.get("snapshot_run_id"),
        defaultTenor=settings.default_tenor,
        defaultWindow=settings.default_window,
        midline=settings.midline,
        trailSessions=list(settings.trail_sessions),
        windows=[dict(w) for w in settings.windows],
        quadrants=QUADRANTS,
        instruments=[dict(symbol="CL", label="WTI (NYMEX CL, LO options)")],
        sampling="One observation per trading date: its last volatility calculation. The latest date updates with "
        "each new calculation until the session ends.",
        conventions=CONVENTIONS,
        tenors=tenors,
    )


def _tenor_block(tenor, series, latest_obs, settings):
    iv_history = [(r["date"], r["atmIv"]) for r in series]
    rr_history = [(r["date"], r["rr"]) for r in series]
    as_of = series[-1]["date"] if series else None
    windows, trails = [], {}
    observed = [r["date"] for r in series if _usable(r["atmIv"]) or _usable(r["rr"])]
    trail_dates = observed[-max(settings.trail_sessions or (0,)) :] if observed else []
    for window in settings.windows:
        if as_of is None:
            continue
        iv, rr, current = axes(iv_history, rr_history, as_of, window, settings.midline)
        windows.append(
            dict(
                id=window["id"],
                label=window.get("label", window["id"]),
                iv=_rank_block(iv),
                rr=_rank_block(rr),
                current=current,
            )
        )
        # Point-in-time trail: each day ranked within ITS OWN trailing window (what was known that day).
        trail = []
        for day in trail_dates:
            _, _, point = axes(iv_history, rr_history, day, window, settings.midline)
            trail.append(dict(date=day, **point))
        trails[window["id"]] = trail
    changes = None
    if as_of is not None:
        changes = dict(
            atmIv=[change(iv_history, as_of, k) for k in settings.change_sessions],
            rr=[change(rr_history, as_of, k) for k in settings.change_sessions],
        )
    usable_dates = [
        r["date"] for r in series if _usable(r["atmIv"]) or _usable(r["rr"])
    ]
    latest = None
    if latest_obs is not None and series:
        latest = dict(
            series[-1], atmLegs=latest_obs["atmLegs"], rrLegs=latest_obs["rrLegs"]
        )
    return dict(
        days=tenor["days"],
        minDte=tenor["min_dte"],
        maxFlatDays=tenor["max_flat_days"],
        latest=latest,
        windows=windows,
        trails=trails,
        changes=changes,
        history=dict(
            observations=len(usable_dates),
            ivObservations=sum(_usable(v) for _, v in iv_history),
            rrObservations=sum(_usable(v) for _, v in rr_history),
            start=usable_dates[0] if usable_dates else None,
            end=usable_dates[-1] if usable_dates else None,
        ),
        series=series,
    )


CONVENTIONS = dict(
    ovx="OVX context in Chart A comes from metrics.daily (Cboe OVX, USO ETF options): an external benchmark, "
    "never part of any rank. It is unavailable without an entitled source.",
    rr="RR25 = IV(25-delta call) - IV(25-delta put), vol points. Positive: calls richer than puts; negative: puts richer. "
    "25-delta = Black-76 forward delta (undiscounted), OTM options only, IV interpolated linearly in delta between the "
    "two bracketing strikes, never extrapolated (options/volatility/skew.py).",
    constant_maturity="ATM IV, 25-delta put IV and 25-delta call IV are each interpolated linearly in total variance "
    "(sigma^2 * t) between the two monthly LO expiries bracketing the tenor; RR is call minus put at the "
    "tenor. Put and call always use the same expiries. Nearest expiry held flat only within maxFlatDays.",
    iv_rank="IV rank = (IV - min) / (max - min) x 100 over the window (min-max position). Not the same as IV percentile.",
    iv_percentile="IV percentile = share of daily values in the window below today (ties count half, today included).",
    rr_percentile="RR percentile = the same percentile on the daily RR25: 0 = among the most negative (most put-skewed) "
    "observations of the window, 100 = among the most positive (most call-skewed). It is relative: RR25 "
    "can be positive (calls richer than puts) at a low percentile (less call-rich than usual).",
    rank_tier="Rank tiers: insufficient (fewer daily values than the window needs: no rank), provisional (all-history "
    "rank over fewer than 252 sessions: a short sample, one unusual week can move it a lot), standard "
    "(252-session window), extended (504-session window).",
    window="Windows count CME sessions ending at the observation date. A session without a stored calculation is a "
    "gap (it lowers coverage), never filled. Ranks need min_observations daily values in the window.",
    trail="Each trail point is ranked within its own trailing window as of that date (point-in-time), not re-ranked "
    "against today's window.",
    interpretation="Quadrants describe how CL options are priced relative to their own history, not where the price "
    "is going. In oil, call skew often appears around supply risk and put skew around demand/recession "
    "risk; neither is a directional signal by itself.",
)
