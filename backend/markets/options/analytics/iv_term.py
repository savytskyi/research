"""CL ATM implied-volatility term structure across every option expiration (weekly and monthly).

One curve = one stored snapshot run. Each listed expiry of the run gives one point: our own Black-76
ATM IV from filtered option midpoints (the same quote filters, expiry clock, futures forward and rate
chain as the model-free volatility job, options/volatility). IBKR's model IV is only a cross-check.
Nothing is interpolated into a curve: a missing or failed expiry is a gap.

Constant-maturity IV (7/14/30/60/90 days) interpolates the curve linearly in total variance between
the two expiries that bracket the target (options/volatility/metrics.constant_maturity), held flat only
when the nearest expiry is within ``max(flat_min_days, flat_share * target)`` days, and flagged.

Comparison curves are other runs selected by trading date. A date without a snapshot is reported as
missing, never filled from a different date.
"""

from dataclasses import dataclass, field
from datetime import date
import math

from backend.markets.pricing.cme_calendar import previous_session
from ..rates import growth_factor, rate_at
from ..volatility import metrics as m
from . import expected_move
from ..volatility.calculator import atm_volatility
from ..expiration import MONTHLY_CLASS, cutoff_label
from ..volatility.pipeline import (
    SECONDS_PER_YEAR,
    VolatilitySettings,
    expiry_datetime,
    futures_forward,
    parse_time,
    to_quote,
)
from ..volatility.quotes import FROZEN, LIVE, filter_chain
from .formulas import canonical_iv

METHOD_VERSION = "iv-term-2"
GOOD, DEGRADED, INVALID = "good", "degraded", "invalid"
# CME WTI weekly option classes: the letter is the expiry weekday, the digit the week of the month.
WEEKLY_PREFIX = {
    "ML": "Monday",
    "NL": "Tuesday",
    "WL": "Wednesday",
    "XL": "Thursday",
    "LO": "Friday",
}


@dataclass(frozen=True)
class TermSettings:
    tenors: tuple = (7, 14, 30, 60, 90)
    strike_window: float = (
        0.15  # option rows loaded within +/- this share of the expiry's future price
    )
    min_cm_dte_days: float = (
        2.0  # expiries closer than this never enter constant-maturity IV
    )
    near_expiry_days: float = (
        2.0  # points under this are flagged near_expiry (degraded)
    )
    flat_min_days: float = (
        2.0  # no bracket: nearest expiry held flat within max(min, share * target) days
    )
    flat_share: float = 0.25
    wide_bracket_min_days: float = (
        7.0  # bracket wider than max(this, target) days -> wide_bracket flag
    )
    max_atm_relative_spread: float = (
        0.25  # ATM quote (ask - bid) / mid above this -> wide_atm_spread
    )
    max_atm_gap_pct: float = (
        5.0  # bracketing strikes farther apart than this % of F -> sparse_atm_strikes
    )
    max_atm_quote_age_seconds: float = (
        900  # ATM quote this far from the expiry reference time -> stale_atm_quote
    )
    max_underlying_move_pct: float = 1.0
    shape_threshold: float = 1.0  # vol points: |long - short| under this is "flat"; a middle tenor this far above/below both ends is humped/dipped
    percentile_min_observations: int = 20
    compare_sessions: tuple = (
        1,
        5,
    )  # default comparisons: previous session, five sessions back
    volatility: VolatilitySettings = field(default_factory=VolatilitySettings)

    @classmethod
    def from_config(cls, config, symbol="CL"):
        values = dict(config.get("volatility", {}).get("term_structure", {}))
        for key in ("tenors", "compare_sessions"):
            if key in values:
                values[key] = tuple(values[key])
        known = {
            k: v
            for k, v in values.items()
            if k in cls.__dataclass_fields__ and k != "volatility"
        }
        vol = (
            VolatilitySettings.from_config(config, symbol)
            if config.get("underlyings", {}).get(symbol)
            else VolatilitySettings(
                symbol=symbol, option_trading_class=MONTHLY_CLASS.get(symbol, "")
            )
        )
        return cls(**known, volatility=vol)


# Expiry identity -------------------------------------------------------------------------------
def expiry_kind(trading_class):
    """('monthly' | 'weekly', expiry weekday or None) of a CME WTI option class."""
    if trading_class in MONTHLY_CLASS.values():
        return "monthly", None
    return "weekly", WEEKLY_PREFIX.get(str(trading_class)[:2])


def _dash(yyyymmdd):
    text = str(yyyymmdd)
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}"


# Snapshot runs -----------------------------------------------------------------------------------
def snapshot_runs(db, symbol="CL"):
    """Finished runs with at least one usable expiry, oldest first: id, trading date, times, coverage."""
    rows = db.execute(
        "SELECT r.id, r.trading_date, r.started_at, r.finished_at, r.status, "
        "SUM(s.usable) AS expiries, SUM(CASE WHEN s.usable != 0 AND e.trading_class != ? THEN 1 ELSE 0 END) AS weekly_expiries, "
        "MIN(CASE WHEN s.usable != 0 THEN s.captured_at END) AS first_capture, "
        "MAX(CASE WHEN s.usable != 0 THEN s.captured_at END) AS last_capture "
        "FROM option_snapshot_runs r JOIN option_expiry_snapshots s ON s.run_id = r.id "
        "JOIN option_expiries e ON e.id = s.expiry_id WHERE r.symbol = ? AND r.status IN ('ok', 'partial') "
        "GROUP BY r.id, r.trading_date, r.started_at, r.finished_at, r.status HAVING SUM(s.usable) > 0 ORDER BY r.started_at, r.id",
        (MONTHLY_CLASS.get(symbol), symbol),
    ).fetchall()
    return [
        dict(
            run_id=r["id"],
            trading_date=r["trading_date"],
            started_at=r["started_at"],
            finished_at=r["finished_at"],
            status=r["status"],
            expiries=r["expiries"],
            weekly_expiries=r["weekly_expiries"],
            coverage="full_chain" if r["weekly_expiries"] else "monthly_only",
            first_capture=r["first_capture"],
            last_capture=r["last_capture"],
        )
        for r in rows
    ]


def daily_snapshots(runs):
    """One run per trading date: the latest full-chain run of the date, else its latest run."""
    by_date = {}
    for run in runs:
        by_date.setdefault(run["trading_date"], []).append(run)
    out = {}
    for day, items in by_date.items():
        full = [r for r in items if r["coverage"] == "full_chain"]
        out[day] = (full or items)[-1]
    return dict(sorted(out.items()))


def sessions_back(day, count):
    """The CME session ``count`` sessions before ``day`` (a trading date)."""
    current = date.fromisoformat(str(day)[:10])
    for _ in range(count):
        current = previous_session(current)
    return current.isoformat()


# One curve -----------------------------------------------------------------------------------------
def _load_run(db, run_id, window):
    """Every expiry the run observed with its option rows near the money, and the run's futures quotes."""
    expiries = [
        dict(r)
        for r in db.execute(
            "SELECT e.id AS expiry_id, e.trading_class, e.expiry, e.underlying_con_id, e.declared_strike_count, "
            "f.local_symbol AS future, f.last_trade_date AS future_expiry, s.future_price AS snapshot_future_price, "
            "s.captured_at, s.first_captured_at FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
            "JOIN futures_contracts f ON f.con_id = e.underlying_con_id WHERE s.run_id = ? "
            "ORDER BY e.expiry, f.last_trade_date",
            (run_id,),
        )
    ]  # unusable ones too: shown as explicit gaps
    rows = {}
    for r in db.execute(
        "SELECT c.con_id, c.underlying_con_id, c.expiry_id, c.trading_class, c.expiry, c.strike, c.right, "
        "c.last_trade_time, c.time_zone, o.status, o.captured_at, o.last_tick_at, o.market_data_type, o.bid, o.ask, "
        "o.last, o.volume, o.option_volume, o.open_interest, o.model_iv, o.bid_iv, o.ask_iv, o.implied_volatility "
        "FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id "
        "JOIN option_expiry_snapshots s ON s.run_id = o.run_id AND s.expiry_id = c.expiry_id "
        "WHERE o.run_id = ? AND s.future_price > 0 "
        "AND c.strike BETWEEN s.future_price * (1 - ?) AND s.future_price * (1 + ?) "
        "ORDER BY c.expiry_id, c.strike, c.right",
        (run_id, window, window),
    ):
        rows.setdefault(r["expiry_id"], []).append(dict(r))
    # Reference time = median capture of ALL the expiry's rows, exactly as the volatility job takes it.
    captures = {}
    for expiry_id, captured_at in db.execute(
        "SELECT c.expiry_id, o.captured_at FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id "
        "WHERE o.run_id = ?",
        (run_id,),
    ):
        captures.setdefault(expiry_id, []).append(captured_at)
    for e in expiries:
        e["captures"] = captures.get(e["expiry_id"], [])
    quotes = {}
    for r in db.execute(
        "SELECT * FROM option_underlying_quotes WHERE run_id = ? ORDER BY captured_at, id",
        (run_id,),
    ):
        quotes.setdefault(r["future_con_id"], []).append(dict(r))
    return expiries, rows, quotes


def _bracket(chain_rows, forward):
    below = [r for r in chain_rows if r.strike <= forward + 1e-12]
    above = [r for r in chain_rows if r.strike > forward + 1e-12]
    return (below[-1] if below else None), (above[0] if above else None)


def _quote_detail(raw, strike, right, as_of):
    row = raw.get((strike, right))
    if row is None:
        return None
    bid, ask = row["bid"], row["ask"]
    mid = (bid + ask) / 2 if bid is not None and ask is not None else None
    stamp = parse_time(row["last_tick_at"] or row["captured_at"])
    iv, source = canonical_iv(row)
    return dict(
        strike=strike,
        right=right,
        bid=bid,
        ask=ask,
        mid=mid,
        relative_spread=(ask - bid) / mid if mid else None,
        market_data_type=row["market_data_type"],
        quote_at=stamp.isoformat().replace("+00:00", "Z") if stamp else None,
        age_seconds=abs((as_of - stamp).total_seconds()) if stamp else None,
        ibkr_iv=100.0 * iv if iv is not None else None,
        ibkr_iv_source=source,
    )


def _ibkr_atm(lo_detail, hi_detail, lo, hi, forward):
    """IBKR's model IV at the same OTM quotes, interpolated in strike to F (cross-check only)."""
    lo_iv = lo_detail and lo_detail["ibkr_iv"]
    hi_iv = hi_detail and hi_detail["ibkr_iv"]
    if lo is not None and abs(lo - forward) < 1e-12:
        return lo_iv
    if lo_iv is None or hi_iv is None:
        return None
    return lo_iv + (forward - lo) / (hi - lo) * (hi_iv - lo_iv)


def _quote_flags(used, settings):
    flags = []
    if any(
        (u["relative_spread"] or 0) > settings.max_atm_relative_spread for u in used
    ):
        flags.append("wide_atm_spread")
    if any(
        u["age_seconds"] is not None
        and u["age_seconds"] > settings.max_atm_quote_age_seconds
        for u in used
    ):
        flags.append("stale_atm_quote")
    if any(u["market_data_type"] not in (None, LIVE) for u in used):
        flags.append(
            "frozen"
            if any(u["market_data_type"] in (FROZEN, 4) for u in used)
            else "delayed"
        )
    return flags


def _straddle(chain, raw, forward, as_of, settings):
    """Quoted move from the closest eligible same-strike pair, with the lower strike breaking ties."""
    price = forward["price"]
    if not math.isfinite(price) or price <= 0:
        return None
    pair = expected_move.nearest_pair(chain.rows, price)
    if pair is None:
        return None
    distance_pct = 100 * abs(pair.strike - price) / price
    flags = _quote_flags(
        [_quote_detail(raw, pair.strike, right, as_of) for right in ("C", "P")],
        settings,
    )
    if forward["source"] != "midpoint":
        flags.append("forward_fallback")
    if (forward.get("move_pct") or 0) > settings.max_underlying_move_pct:
        flags.append("underlying_moved")
    if distance_pct > settings.max_atm_gap_pct:
        return None
    return expected_move.quoted_move(pair, price, flags)


def expiry_point(expiry, rows, futures_quotes, settings, rates):
    """ATM IV of one expiry in one run; never raises for bad market data."""
    vol = settings.volatility
    kind, weekday = expiry_kind(expiry["trading_class"])
    base = dict(
        expiry_id=expiry["expiry_id"],
        trading_class=expiry["trading_class"],
        expiry=_dash(expiry["expiry"]),
        kind=kind,
        weekday=weekday,
        future=expiry["future"],
        future_con_id=expiry["underlying_con_id"],
        future_expiry=expiry["future_expiry"],
        atm_iv=None,
        implied_move=None,
        straddle_move=None,
        quality=INVALID,
        flags=[],
    )
    if not rows:
        return dict(base, status="no_quotes_near_money")
    captured = sorted(
        parse_time(c)
        for c in (expiry.get("captures") or [r["captured_at"] for r in rows])
    )
    as_of = captured[
        len(captured) // 2
    ]  # median capture: robust to late retries (as the volatility job)
    expires_at = expiry_datetime(expiry["expiry"], vol, expiry["trading_class"])
    if expires_at is None:
        return dict(base, status="unverified_expiration")
    years = (expires_at - as_of).total_seconds() / SECONDS_PER_YEAR
    base.update(
        as_of=as_of.isoformat().replace("+00:00", "Z"),
        expires_at=expires_at.isoformat(),
        years=years,
        dte=years * 365.0,
        capture_start=captured[0].isoformat().replace("+00:00", "Z"),
        capture_end=captured[-1].isoformat().replace("+00:00", "Z"),
    )
    if (
        captured[-1] >= expires_at
        or years * SECONDS_PER_YEAR <= vol.min_time_to_expiry_hours * 3600
    ):
        return dict(base, status="options_expired")
    forward = futures_forward(futures_quotes, as_of, (captured[0], captured[-1]))
    base.update(
        future_price=forward["price"],
        future_price_source=forward["source"],
        future_quote_at=forward.get("quote_at"),
        underlying_move_pct=forward.get("move_pct"),
    )
    if forward["price"] is None:
        return dict(base, status="no_forward")
    if forward["price"] <= 0:
        return dict(base, status="non_positive_future_price")
    rate = rate_at(rates, as_of, years)
    growth = growth_factor(vol.discounting, rate.rate, years)
    chain = filter_chain([to_quote(r) for r in rows], vol.quotes, as_of)
    atm = atm_volatility(forward["price"], years, growth, chain.rows)
    lo, hi = _bracket(chain.rows, forward["price"])
    raw = {(float(r["strike"]), r["right"]): r for r in rows}
    at_strike = lo is not None and abs(lo.strike - forward["price"]) < 1e-12
    used = []
    if atm.method == "k0_straddle":
        used = [_quote_detail(raw, lo.strike, right, as_of) for right in ("P", "C")]
    elif atm.method in ("interpolated", "single_strike"):
        bracket = (
            ((lo, "P"),)
            if at_strike and lo and (lo.call is not None or lo.put is not None)
            else ((lo, "P"), (hi, "C"))
        )
        for row, preferred in bracket:
            if row is None:
                continue
            price_p, price_c = row.put, row.call
            right = (
                preferred
                if (price_p if preferred == "P" else price_c) is not None
                else ("C" if preferred == "P" else "P")
            )
            if (price_p if right == "P" else price_c) is not None:
                used.append(_quote_detail(raw, row.strike, right, as_of))
    used = [u for u in used if u]
    lo_d = next((u for u in used if lo is not None and u["strike"] == lo.strike), None)
    hi_d = next((u for u in used if hi is not None and u["strike"] == hi.strike), None)
    ibkr = (
        _ibkr_atm(lo_d, hi_d, lo and lo.strike, hi and hi.strike, forward["price"])
        if atm.method != "single_strike"
        else None
    )
    flags = []
    if atm.volatility is None:
        status = "no_atm_quote"
    else:
        status = "ok"
        if atm.method == "single_strike":
            flags.append("single_strike")
        if years * 365.0 < settings.near_expiry_days:
            flags.append("near_expiry")
        if forward["source"] != "midpoint":
            flags.append("forward_fallback")
        if (forward.get("move_pct") or 0) > settings.max_underlying_move_pct:
            flags.append("underlying_moved")
        flags.extend(_quote_flags(used, settings))
        if (
            lo is not None
            and hi is not None
            and not at_strike
            and 100.0 * (hi.strike - lo.strike) / forward["price"]
            > settings.max_atm_gap_pct
        ):
            flags.append("sparse_atm_strikes")
    quality = INVALID if status != "ok" else DEGRADED if flags else GOOD
    return dict(
        base,
        status=status,
        quality=quality,
        flags=flags,
        atm_iv=atm.volatility,
        atm_method=atm.method,
        implied_move=expected_move.implied_move(
            forward["price"], atm.volatility / 100, years
        )
        if atm.volatility is not None
        else None,
        straddle_move=_straddle(chain, raw, forward, as_of, settings),
        rate=rate.rate,
        rate_source=rate.source,
        rate_fallback=rate.fallback,
        strikes=dict(below=lo and lo.strike, above=hi and hi.strike),
        quotes=used,
        quote_exclusions=dict(chain.rejected),
        quotes_accepted=chain.accepted,
        ibkr_atm_iv=ibkr,
        ibkr_difference=(atm.volatility - ibkr)
        if atm.volatility is not None and ibkr is not None
        else None,
    )


def constant_maturity(points, days, settings):
    """Constant-maturity ATM IV at ``days`` from usable points (monthly preferred on a shared expiry date)."""
    by_expiry = {}
    for p in points:
        if p["quality"] == INVALID or p.get("dte") is None:
            continue
        held = by_expiry.get(p["expiry"])
        if held is None or (held["kind"] != "monthly" and p["kind"] == "monthly"):
            by_expiry[p["expiry"]] = p
    usable = sorted(by_expiry.values(), key=lambda p: p["dte"])
    flat = max(settings.flat_min_days, settings.flat_share * days)
    out = m.constant_maturity(
        [(p["dte"], p["atm_iv"]) for p in usable],
        days,
        min_dte=settings.min_cm_dte_days,
        max_flat_days=flat,
    )
    legs = [next(p for p in usable if p["dte"] == t) for t in out.get("legs", [])]
    out["legs"] = [
        dict(
            expiry=p["expiry"],
            trading_class=p["trading_class"],
            future=p["future"],
            dte=p["dte"],
            atm_iv=p["atm_iv"],
            quality=p["quality"],
        )
        for p in legs
    ]
    out["flags"] = list(out.get("flags", []))
    if any(p["quality"] == DEGRADED for p in legs):
        out["flags"].append("degraded_leg")
    if len(legs) == 2 and legs[1]["dte"] - legs[0]["dte"] > max(
        settings.wide_bracket_min_days, days
    ):
        out["flags"].append(
            "wide_bracket"
        )  # e.g. 7D from a 2-day and a 34-day expiry (monthly-only snapshot)
    return out


def curve(db, run, settings, rates):
    expiries, rows, quotes = _load_run(db, run["run_id"], settings.strike_window)
    points = [
        expiry_point(
            e,
            rows.get(e["expiry_id"], []),
            quotes.get(e["underlying_con_id"], []),
            settings,
            rates,
        )
        for e in expiries
    ]
    points.sort(
        key=lambda p: (
            p.get("dte") if p.get("dte") is not None else math.inf,
            p["kind"] != "monthly",
        )
    )
    valid = [p for p in points if p["quality"] != INVALID]
    as_of = [p["as_of"] for p in valid]
    return dict(
        run,
        points=points,
        valid_points=len(valid),
        as_of_start=min(as_of, default=None),
        as_of_end=max(as_of, default=None),
        constant_maturity={
            str(d): constant_maturity(points, d, settings) for d in settings.tenors
        },
    )


class DailyRates:
    """Memoize the flat rate per valuation cutoff across expiries."""

    def __init__(self, provider):
        self.provider, self.memo = provider, {}

    def rate(self, on_date, tenor_years):
        if on_date not in self.memo:
            self.memo[on_date] = self.provider.rate(on_date, tenor_years)
        return self.memo[on_date]

    def rate_at(self, cutoff, tenor_years, *, on_date):
        key = (cutoff, on_date)
        if key not in self.memo:
            self.memo[key] = rate_at(
                self.provider, cutoff, tenor_years, on_date=on_date
            )
        return self.memo[key]


# Comparisons -----------------------------------------------------------------------------------------
def _cm_value(curve_, days):
    block = curve_ and curve_["constant_maturity"].get(str(days))
    return block["value"] if block and block.get("status") == "ok" else None


def attach_changes(latest, others, settings):
    """Per latest point and comparison: same-expiry change and same-maturity change (the comparison curve
    interpolated in total variance at the point's DTE, bracketed only: never extrapolated)."""
    for point in latest["points"]:
        point["changes"] = {}
        if point["atm_iv"] is None:
            continue
        for key, other in others.items():
            if other is None:
                continue
            same = next(
                (
                    p
                    for p in other["points"]
                    if p["expiry_id"] == point["expiry_id"] and p["atm_iv"] is not None
                ),
                None,
            )
            maturity = m.constant_maturity(
                [
                    (p["dte"], p["atm_iv"])
                    for p in other["points"]
                    if p["quality"] != INVALID
                ],
                point["dte"],
                min_dte=0.0,
                max_flat_days=0.0,
            )
            point["changes"][key] = dict(
                same_expiry=point["atm_iv"] - same["atm_iv"] if same else None,
                previous_same_expiry=same["atm_iv"] if same else None,
                same_maturity=point["atm_iv"] - maturity["value"]
                if maturity.get("status") == "ok"
                else None,
                previous_same_maturity=maturity["value"]
                if maturity.get("status") == "ok"
                else None,
            )


def shape(cm, threshold):
    """upward | flat | inverted | humped | dipped from the available constant-maturity tenors.

    The slope is the longest available tenor minus the shortest. A middle tenor at least ``threshold`` vol points
    above both endpoints makes the curve humped (below both: dipped), whatever the endpoint slope; otherwise
    |slope| under ``threshold`` is flat, else upward or inverted. ``peak`` / ``trough`` name the extreme middle tenor
    and ``excess`` its distance from the nearer endpoint (vol points, positive).
    """
    points = [(d, v) for d, v in cm if v is not None]
    if len(points) < 2 or points[0][0] == points[-1][0]:
        short, long = (points[0] if points else None), (points[-1] if points else None)
        return dict(
            status="insufficient",
            shape=None,
            short=short and short[0],
            long=long and long[0],
            slope=None,
        )
    short, long, middle = points[0], points[-1], points[1:-1]
    slope = long[1] - short[1]
    out = dict(
        status="ok",
        short=short[0],
        long=long[0],
        slope=slope,
        threshold=threshold,
        peak=None,
        trough=None,
        excess=None,
    )
    high = max(middle, key=lambda p: p[1], default=None)
    low = min(middle, key=lambda p: p[1], default=None)
    if high is not None and high[1] - max(short[1], long[1]) >= threshold:
        return dict(
            out, shape="humped", peak=high[0], excess=high[1] - max(short[1], long[1])
        )
    if low is not None and min(short[1], long[1]) - low[1] >= threshold:
        return dict(
            out, shape="dipped", trough=low[0], excess=min(short[1], long[1]) - low[1]
        )
    return dict(
        out,
        shape="flat"
        if abs(slope) < threshold
        else "upward"
        if slope > 0
        else "inverted",
    )


def _diff(a, b):
    return a - b if a is not None and b is not None else None


def summary(latest, previous, week, settings):
    tenors = settings.tenors
    cm = [(d, _cm_value(latest, d)) for d in tenors]
    short = next(
        (d for d in tenors if _cm_value(latest, d) is not None and d <= 14), None
    )
    return dict(
        tenors=[
            dict(
                days=d,
                **{
                    k: latest["constant_maturity"][str(d)].get(k)
                    for k in ("value", "status", "legs", "flags")
                },
                previous_day=_cm_value(previous, d),
                previous_week=_cm_value(week, d),
                change_day=_diff(_cm_value(latest, d), _cm_value(previous, d)),
                change_week=_diff(_cm_value(latest, d), _cm_value(week, d)),
            )
            for d in tenors
        ],
        spreads=[
            dict(
                id=f"{a}-{b}",
                short=a,
                long=b,
                value=_diff(_cm_value(latest, a), _cm_value(latest, b)),
                previous_day=_diff(_cm_value(previous, a), _cm_value(previous, b)),
                previous_week=_diff(_cm_value(week, a), _cm_value(week, b)),
            )
            for a, b in ((7, 30), (30, 60))
        ],
        short_term_change_day=dict(
            days=short,
            value=_diff(_cm_value(latest, short), _cm_value(previous, short))
            if short
            else None,
        ),
        thirty_day_change_week=dict(
            days=30, value=_diff(_cm_value(latest, 30), _cm_value(week, 30))
        ),
        shape=shape(cm, settings.shape_threshold),
    )


def percentiles(history, latest_date, settings):
    """Percentile of each tenor's latest value within the daily history (one snapshot per trading date)."""
    out = {}
    for d in settings.tenors:
        series = [(row["trading_date"], row["cm"].get(str(d))) for row in history]
        out[str(d)] = m.rank_and_percentile(
            series,
            as_of=latest_date,
            days=None,
            min_observations=settings.percentile_min_observations,
        )
    return out


# Entry point -------------------------------------------------------------------------------------------
def term_structure(
    db, rates, settings, *, symbol="CL", run_id=None, compare=None, ovx=None
):
    """Latest (or ``run_id``) curve, comparison curves, summary metrics, history percentiles and catalog.

    ``compare``: list of tokens, each ``-N`` (N sessions before the latest trading date, the daily snapshot
    of that date), ``YYYY-MM-DD`` (daily snapshot of that date) or ``run:<id>``. Defaults to -1, -5.
    ``ovx``: optional {date: value} external benchmark (Cboe OVX); reported, never mixed into CL IV.
    """
    rates = rates if isinstance(rates, DailyRates) else DailyRates(rates)
    runs = snapshot_runs(db, symbol)
    if not runs:
        return dict(
            status="no_data",
            symbol=symbol,
            method_version=METHOD_VERSION,
            runs=[],
            curves=[],
        )
    by_id = {r["run_id"]: r for r in runs}
    catalog_daily = daily_snapshots(runs)
    if run_id is not None and run_id not in by_id:
        raise LookupError(f"snapshot run {run_id} not found or not usable")
    latest_run = by_id[run_id] if run_id is not None else runs[-1]
    latest_date = latest_run["trading_date"]

    def capture_order(run):
        return run["last_capture"], run["run_id"]

    daily = daily_snapshots(
        r for r in runs if capture_order(r) <= capture_order(latest_run)
    )
    tokens = list(compare) if compare else [f"-{n}" for n in settings.compare_sessions]
    cache = {}

    def build(run):
        if run["run_id"] not in cache:
            cache[run["run_id"]] = curve(db, run, settings, rates)
        return cache[run["run_id"]]

    latest = dict(build(latest_run), key="latest", label="Latest", requested=None)
    comparisons = []
    for token in tokens:
        if token.startswith("run:"):
            target = by_id.get(int(token[4:]))
            requested = dict(kind="run", run_id=int(token[4:]))
            label = f"Run {token[4:]}"
        else:
            if token.startswith("-"):
                day = sessions_back(latest_date, int(token[1:]))
                n = int(token[1:])
                label = "Previous session" if n == 1 else f"{n} sessions earlier"
                requested = dict(kind="sessions_back", sessions=n, trading_date=day)
            else:
                day = date.fromisoformat(token).isoformat()
                label = day
                requested = dict(kind="date", trading_date=day)
            target = catalog_daily.get(day)
        if target is not None and capture_order(target) > capture_order(latest_run):
            target = None
            requested["reason"] = "after_current_capture"
        if target is not None and target["run_id"] == latest_run["run_id"]:
            target = None
            requested["reason"] = "same_as_latest"
        if target is None:
            comparisons.append(
                dict(
                    key=token,
                    label=label,
                    requested=requested,
                    status="missing",
                    reason=requested.get("reason", "no_snapshot_on_date"),
                    nearest_earlier=_nearest_earlier(
                        daily, requested.get("trading_date")
                    ),
                )
            )
            continue
        comparisons.append(
            dict(
                build(target), key=token, label=label, requested=requested, status="ok"
            )
        )
    attach_changes(
        latest, {c["key"]: c for c in comparisons if c["status"] == "ok"}, settings
    )
    previous = next(
        (c for c in comparisons if c["key"] == "-1" and c["status"] == "ok"), None
    )
    week = next(
        (c for c in comparisons if c["key"] == "-5" and c["status"] == "ok"), None
    )
    if previous is None and "-1" not in tokens:
        previous = _daily_curve(daily, sessions_back(latest_date, 1), build, latest_run)
    if week is None and "-5" not in tokens:
        week = _daily_curve(daily, sessions_back(latest_date, 5), build, latest_run)
    history = []
    for day, run in daily.items():
        if day > latest_date:
            continue
        c = (
            latest if day == latest_date else build(run)
        )  # the selected snapshot stands for its own date
        history.append(
            dict(
                trading_date=day,
                run_id=c["run_id"],
                coverage=c["coverage"],
                cm={str(d): _cm_value(c, d) for d in settings.tenors},
            )
        )
    latest["status"] = "ok"
    ovx_block = None
    if ovx is not None:
        ovx_block = dict(
            latest=_ovx_on(ovx, latest_date),
            comparisons={
                c["key"]: _ovx_on(ovx, c["trading_date"])
                for c in comparisons
                if c["status"] == "ok"
            },
        )
    return dict(
        status="ok",
        symbol=symbol,
        method_version=METHOD_VERSION,
        latest=latest,
        comparisons=comparisons,
        summary=summary(latest, previous, week, settings),
        summary_basis=dict(
            previous_day=previous
            and dict(run_id=previous["run_id"], trading_date=previous["trading_date"]),
            previous_week=week
            and dict(run_id=week["run_id"], trading_date=week["trading_date"]),
        ),
        percentiles=percentiles(history, latest_date, settings),
        history=history,
        ovx=ovx_block,
        runs=[
            dict(
                r,
                daily=catalog_daily.get(r["trading_date"], {}).get("run_id")
                == r["run_id"],
            )
            for r in runs
        ],
        settings=dict(
            tenors=list(settings.tenors),
            strike_window=settings.strike_window,
            min_cm_dte_days=settings.min_cm_dte_days,
            near_expiry_days=settings.near_expiry_days,
            flat_min_days=settings.flat_min_days,
            flat_share=settings.flat_share,
            wide_bracket_min_days=settings.wide_bracket_min_days,
            shape_threshold=settings.shape_threshold,
            percentile_min_observations=settings.percentile_min_observations,
            max_atm_relative_spread=settings.max_atm_relative_spread,
            max_atm_gap_pct=settings.max_atm_gap_pct,
            max_atm_quote_age_seconds=settings.max_atm_quote_age_seconds,
            quote_filters=dict(vars(settings.volatility.quotes))
            | dict(
                accepted_market_data_types=list(
                    settings.volatility.quotes.accepted_market_data_types
                )
            ),
            expiry_cutoff=cutoff_label(
                parse_time(point.get("expires_at")) for point in latest["points"]
            ),
        ),
    )


def _daily_curve(daily, day, build, latest_run):
    run = daily.get(day)
    return (
        build(run)
        if run is not None and run["run_id"] != latest_run["run_id"]
        else None
    )


def _nearest_earlier(daily, day):
    if day is None:
        return None
    earlier = [d for d in daily if d < day]
    return (
        dict(trading_date=earlier[-1], run_id=daily[earlier[-1]]["run_id"])
        if earlier
        else None
    )


def _ovx_on(ovx, day):
    """OVX close on the trading date, else the latest earlier close (its date is reported)."""
    usable = sorted((d, v) for d, v in ovx.items() if v is not None and d <= str(day))
    if not usable:
        return None
    d, v = usable[-1]
    return dict(date=d, value=v, same_date=d == str(day))
