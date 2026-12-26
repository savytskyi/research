"""WTI futures vs XOP (oil & gas E&P equities): period returns on a common start, for Market Pulse.

Descriptive only. It separates "oil fell" from "oil equities fell more (or less) than oil"; it is not a valuation or
timing signal and draws no buy/sell conclusion.

Series
  WTI  NYMEX CL front-contract daily returns from IBKR daily bars (trading_signals.clprices_ibkr.IbkrContinuousCL, the
       validated research basis): hold contract 1 until ROLL_DAYS (5) CME sessions before its last trade day, then
       contract 2; each daily return compares the same contract on consecutive CME settlement sessions, so a roll adds
       no price gap (roll-adjusted, excess return: no collateral interest). Bars on CME holidays are dropped; bar closes
       equal the settlements (clprices_ibkr ``settlements`` check). ``unadjusted`` is the plain rank-1 (CL1) level
       change, the number usually quoted, which includes the M1/M2 gap when the front contract changes.
  XOP  SPDR S&P Oil & Gas Exploration & Production ETF, NYSE Arca official closes adjusted for distributions and
       splits (pricing/equity_history.py): a total return.

Periods (``PERIODS``): 1W, 1M, 3M, 6M, 1Y back from a common end date, the earlier of the two series' latest sessions,
so both cover the same calendar span. Each series starts at its own last session on or before the anchor (end minus the
period, calendar days or months) and ends at its own last session on or before the end: CME and NYSE calendars differ
(Juneteenth, Good Friday, CME holiday sessions without a settlement), and the closes differ in time (CL settlement
14:30 New York, XOP close 16:00). A period is unavailable for a series whose history does not reach the anchor
(more than MAX_START_LAG_DAYS before its first session) or that misses a daily return inside the window; nothing is
filled. Relative performance is XOP return minus WTI return, in percentage points.

    python -m backend.markets.pricing.wti_xop            # JSON envelope {ok, data} for /api/pricing/wti-xop
"""

from bisect import bisect_right
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from backend.common.paths import ROOT
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION
from backend.storage.path_io import storage_root

XOP = "XOP"
PERIODS = (
    ("1W", "days", 7),
    ("1M", "months", 1),
    ("3M", "months", 3),
    ("6M", "months", 6),
    ("1Y", "months", 12),
)
MAX_START_LAG_DAYS = (
    7  # a start session more than this before the anchor would stretch the period
)
IN_LINE_PP = 0.05  # |relative| below this (percentage points) reads "in line"


# Pure calculations ------------------------------------------------------------------------------------------------
def anchor(end, unit, size):
    """``end`` (ISO) minus ``size`` calendar days or months; a month-end clamps (Mar 31 - 1M = Feb 28/29)."""
    d = date.fromisoformat(end)
    if unit == "days":
        return (d - timedelta(days=size)).isoformat()
    y, m = divmod(d.year * 12 + d.month - 1 - size, 12)
    return date(y, m + 1, min(d.day, monthrange(y, m + 1)[1])).isoformat()


def window(days, returns, start_anchor, end, *, non_positive_days=()):
    """Cumulative return of a daily-return series from its last session on or before ``start_anchor`` to its last
    session on or before ``end``. ``returns[i]`` is the return from ``days[i-1]`` to ``days[i]`` (None = unknown).

    Returns dict(start, end, value, points=[(date, cumulative)], sessions) or dict(reason=...) when unavailable."""
    i0 = bisect_right(days, start_anchor) - 1
    i1 = bisect_right(days, end) - 1
    if i0 < 0:
        first = days[0] if days else None
        if (
            first is None
            or (date.fromisoformat(first) - date.fromisoformat(start_anchor)).days
            > MAX_START_LAG_DAYS
        ):
            return dict(
                reason=f"history starts {first}, after the period start {start_anchor}"
                if first
                else "no data"
            )
        i0 = 0
    if i1 <= i0:
        return dict(reason=f"no session between {start_anchor} and {end}")
    level, points = 1.0, [(days[i0], 0.0)]
    for i in range(i0 + 1, i1 + 1):
        r = returns[i]
        if r is None:
            reason = (
                "percentage returns require strictly positive prices"
                if days[i] in non_positive_days
                else "missing bar"
            )
            return dict(reason=f"no return on {days[i]} ({reason})")
        level *= 1 + r
        points.append((days[i], level - 1))
    return dict(
        start=days[i0], end=days[i1], value=level - 1, points=points, sessions=i1 - i0
    )


def returns_from_levels(levels):
    """Daily returns of a level series [(date, level)] sorted by date; the first is None."""
    days = [d for d, _ in levels]
    out = [None] + [
        b / a - 1 if a and a > 0 and b is not None and b > 0 else None
        for (_, a), (_, b) in zip(levels, levels[1:])
    ]
    return days, out


def describe(wti, xop):
    """Neutral one-line reading of two period returns (fractions). Never a recommendation."""
    rel = (xop - wti) * 100
    if abs(rel) < IN_LINE_PP:
        gap = "XOP moved in line with WTI"
    else:
        gap = f"XOP {'outperformed' if rel > 0 else 'underperformed'} WTI by {abs(rel):.1f} pp"
    if wti < 0 and xop < 0:
        move = "Both fell"
    elif wti > 0 and xop > 0:
        move = "Both rose"
    elif wti < 0 <= xop:
        move = "WTI fell while XOP did not"
    elif xop < 0 <= wti:
        move = "XOP fell while WTI did not"
    else:
        move = "Both unchanged"
    return f"{move}; {gap}."


def compare(wti, xop, end=None, periods=PERIODS):
    """Per period: each series' window, the relative performance in pp and the merged normalized points.

    ``wti``/``xop``: dict(days, returns) plus optional per-day lists (``contract``, ``rank1``) for WTI."""
    w_last = last_wti_session(wti)
    x_last = last_with_return(xop)
    if not w_last or not x_last:
        return dict(end=None, periods=[], reason="WTI" if not w_last else "XOP")
    end = end or min(w_last, x_last)
    out = []
    for key, unit, size in periods:
        start = anchor(end, unit, size)
        w, x = (
            window(
                wti["days"],
                wti["returns"],
                start,
                end,
                non_positive_days=wti.get("non_positive_days", ()),
            ),
            window(xop["days"], xop["returns"], start, end),
        )
        item = dict(
            key=key,
            anchor=start,
            end=end,
            wti=series_view(w, wti),
            xop=series_view(x, xop),
        )
        if "value" in w and "value" in x:
            item["relative_pp"] = round((x["value"] - w["value"]) * 100, 4)
            item["reading"] = describe(w["value"], x["value"])
            item["points"] = merge_points(w["points"], x["points"])
        else:
            item["relative_pp"] = None
            item["reading"] = None
            item["points"] = []
        out.append(item)
    return dict(end=end, periods=out)


def last_wti_session(series):
    latest_return = last_with_return(series)
    latest_signed = max(series.get("non_positive_days", ()), default=None)
    return max(
        (day for day in (latest_return, latest_signed) if day is not None), default=None
    )


def last_with_return(series):
    return next(
        (
            d
            for d, r in zip(reversed(series["days"]), reversed(series["returns"]))
            if r is not None
        ),
        None,
    )


def series_view(w, series):
    if "value" not in w:
        return dict(reason=w["reason"])
    view = dict(
        start=w["start"],
        end=w["end"],
        return_pct=round(w["value"] * 100, 4),
        sessions=w["sessions"],
    )
    if "contract" in series:  # WTI: held contracts, rolls and the unadjusted CL1 change
        index = {d: i for i, d in enumerate(series["days"])}
        i0, i1 = index[w["start"]], index[w["end"]]
        held = series["contract"]
        view["contract_start"], view["contract_end"] = held[i0], held[i1]
        view["rolls"] = [
            dict(date=series["days"][i], **{"from": held[i - 1], "to": held[i]})
            for i in range(i0 + 1, i1 + 1)
            if held[i] != held[i - 1]
        ]
        rank1 = series.get("rank1") or {}
        a, b = rank1.get(w["start"]), rank1.get(w["end"])
        view["cl1_start"], view["cl1_end"] = a, b
        view["unadjusted_return_pct"] = (
            round((b / a - 1) * 100, 4)
            if a is not None and b is not None and a > 0 and b > 0
            else None
        )
    return view


def merge_points(wp, xp):
    """Union of the two calendars; a series without a session on a date has null there (not filled)."""
    rows = {}
    for key, points in (("wti", wp), ("xop", xp)):
        for d, v in points:
            rows.setdefault(d, dict(date=d, wti=None, xop=None))[key] = round(
                v * 100, 4
            )
    return [rows[d] for d in sorted(rows)]


# Loading ----------------------------------------------------------------------------------------------------------
def load_wti(root=ROOT, db_path=None):
    """dict(days, returns, contract, rank1, prices, fetched_at) from the stored CL bars (ibkr.duckdb, read-only, never
    created), or None without bars. ``db_path``: a root or a legacy options.sqlite3 path naming one (clprices_ibkr)."""
    import backend.storage as storage
    from backend.markets.pricing.clprices_ibkr import (
        IBKR_DATABASE,
        IbkrContinuousCL,
        bars_available,
        load_bars,
        sessions,
    )

    source = db_path or Path(root)
    if not bars_available(source):
        return None
    closes, contracts, _ = load_bars(source)
    if not closes:
        return None
    first = min(min(v) for v in closes.values())
    last = max(max(v) for v in closes.values())
    cl = IbkrContinuousCL(closes, sessions(first, last), contracts)
    with storage.for_root(storage_root(source)).read(IBKR_DATABASE) as con:
        fetched = con.execute(
            "SELECT MAX(fetched_at) FROM futures_daily_bars WHERE product = 'CL'"
        ).fetchone()[0]
    return dict(
        days=cl.days,
        returns=cl.returns,
        non_positive_days=[
            d
            for d, dollars, ret in zip(cl.days, cl.usd, cl.returns)
            if dollars is not None and ret is None
        ],
        contract=cl.contract,
        prices=cl.prices,
        rank1=dict(cl.ranks[1]),
        fetched_at=fetched,
    )


def load_xop(root=ROOT):
    from backend.markets.pricing.equity_history import read_snapshot

    snap = read_snapshot(root, XOP)
    if not snap or not snap.get("bars"):
        return None, snap
    days, returns = returns_from_levels([(r["date"], r["close"]) for r in snap["bars"]])
    return dict(days=days, returns=returns), snap


def build(root=ROOT, db_path=None, now=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    wti = load_wti(root, db_path)
    xop, snap = load_xop(root)
    state = {}
    try:
        state = json.loads((root / "state/equity_history.json").read_text())
    except (OSError, ValueError):
        pass
    meta = dict(
        generated_at=now.isoformat(timespec="seconds"),
        wti=dict(
            label="WTI crude futures (NYMEX CL)",
            basis="Front contract, rolled 5 CME sessions before its last trade day; same-contract daily returns "
            "chained (roll-adjusted, no collateral interest). IBKR daily bar closes, which equal the CME "
            "settlements (14:30 New York).",
            source="ibkr_futures_history",
            roll_method_version=LISTED_ROLL_VERSION,
            fetched_at=wti and wti["fetched_at"],
            last_session=wti and last_wti_session(wti),
            latest=wti
            and dict(
                date=wti["days"][-1],
                contract=wti["contract"][-1],
                price=wti["prices"][-1],
                cl1=wti["rank1"].get(wti["days"][-1]),
            ),
        ),
        xop=dict(
            label="XOP ETF (SPDR S&P Oil & Gas Exploration & Production)",
            basis=(snap or {}).get("basis")
            or "IBKR ADJUSTED_LAST daily closes (total return).",
            source="ibkr_equities",
            fetched_at=(snap or {}).get("fetched_at"),
            last_session=(snap or {}).get("last_session"),
            latest=dict(date=snap["bars"][-1]["date"], close=snap["bars"][-1]["close"])
            if snap and snap.get("bars")
            else None,
            collection=dict(
                status=state.get("status"),
                checked_at=state.get("checked_at"),
                last_ok_at=state.get("last_ok_at"),
                error=state.get("error")
                or next(
                    (
                        i.get("error")
                        for i in (state.get("symbols") or {}).values()
                        if i.get("error")
                    ),
                    None,
                ),
            ),
        ),
    )
    if not wti or not xop:
        missing = [
            name for name, s in (("WTI CL bars", wti), ("XOP closes", xop)) if not s
        ]
        return dict(
            meta,
            available=False,
            reason=f"No {' or '.join(missing)} stored yet",
            periods=[],
            end=None,
        )
    result = compare(wti, xop)
    return dict(meta, available=bool(result["periods"]), **result)


def main(argv=None):
    try:
        data = build()
        print(json.dumps(dict(ok=True, data=data), allow_nan=False))
    except Exception as error:  # an envelope, so the web layer reports the reason
        print(
            json.dumps(
                dict(ok=False, status=500, error=f"{type(error).__name__}: {error}")
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
