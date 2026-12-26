"""WTI crude (NYMEX CL) seasonality: monthly return heatmap, calendar-day seasonal paths and window statistics.

Descriptive history only. Nothing here is a forecast or a trading signal; every statistic carries its sample count.

Series (one roll-adjusted CL front-contract return series, two price sources, never spliced as levels)
  1985 → 2024-04-05  EIA "Cushing, OK Crude Oil Future Contract 1-3" daily settlements (RCLC1..3) through
                     trading_signals.clprices.ContinuousCL (the validated research basis).
  2024-10-16 → now   IBKR per-contract daily bars (futures_daily_bars; closes equal the CME settlements) through
                     trading_signals.clprices_ibkr.IbkrContinuousCL, the same method on the same NYMEX calendar.
  Both: contract n = n-th listed contract by delivery month whose last trade day (NYMEX rule: 3 business days before
  the 25th of the month before delivery, 4 when the 25th is not a business day) is not before the session; hold
  contract 1 until the close ROLL_DAYS (5) sessions before its last trade day, then contract 2. Every daily return
  compares the SAME contract on two consecutive sessions, so a roll adds no price gap. Chaining these returns is
  identical to a ratio (proportional) back-adjusted continuous series; ``adjusted`` is that series, anchored at the
  held contract's actual settlement on the last session of each unbroken segment.

Gaps are never filled. 2024-04-08 → 2024-10-15 has no front-contract price: EIA discontinued the ranks on
2024-04-05 and IBKR no longer lists the contracts that were front then (CLK4..CLX4, past its two-year expired window).
Any month, year or seasonal path touching a session without a return is incomplete and is left out of statistics.

Negative prices. CLK20 settled at −$37.63 on 2020-04-20, one session before its last trade day. The held contract is
never within 5 sessions of its last trade, so the series held CLM20 then (positive throughout); a percentage return
is defined only when the held contract's price is positive on both sessions, otherwise the session has no return
(the month becomes incomplete, shown, not clipped). ``front_nonpositive`` lists every rank-1 settlement <= 0 and
the month cells that contain one carry a note.

Calendar alignment of the seasonal chart: each year is normalised to 0 % at the previous year's final settlement
(so the 31 Dec value equals the table's annual return), and every calendar day Jan 1 … Dec 31 (366 slots, Feb 29
included) takes the cumulative return as of the last session on or before that day: weekends, holidays and Feb 29
in non-leap years carry the previous close; nothing is interpolated. Window averages use only years whose path is
complete, so the set of years behind an average never changes inside the year.

    python -m backend.markets.pricing.seasonality                    # JSON envelope {ok, data} for /api/pricing/seasonality
    python -m backend.markets.pricing.seasonality --exclude 2020     # {ok, data: comparison} with that year left out
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sys
from zoneinfo import ZoneInfo
from backend.common.paths import ROOT
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION
from backend.storage.path_io import storage_root

NEW_YORK = ZoneInfo("America/New_York")
MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
WINDOWS = (("5Y", 5), ("10Y", 10), ("15Y", 15), ("30Y", 30), ("ALL", None))
MIN_BAND_YEARS = 5  # fewer complete years than this: no 25th-75th percentile band
MAX_SESSION_GAP_DAYS = 7  # consecutive sessions further apart than this break the chain (no multi-week returns)
# Leap-year calendar: 366 slots "MM-DD" from 01-01 to 12-31.
SLOTS = tuple(
    (date(2024, 1, 1) + timedelta(days=i)).strftime("%m-%d") for i in range(366)
)
KNOWN_GAP = dict(
    start="2024-04-08",
    end="2024-10-15",
    reason="EIA discontinued its CL contract ranks on 2024-04-05, and IBKR no longer lists the contracts that "
    "were front then (CLK4–CLX4 expired more than two years ago); no free licensed front-month history "
    "covers these sessions.",
)


@dataclass
class Series:
    """One continuous CL return series: ``returns[i]`` is the held contract's return from ``days[i-1]`` to ``days[i]``
    (None = unknown); ``contract[i]``/``prices[i]`` are the contract held after the close of ``days[i]`` and its
    settlement; ``rank1`` maps day -> raw front settlement; ``source[i]`` names the price source."""

    days: list
    returns: list
    contract: list
    prices: list
    source: list
    rank1: dict


# Series ---------------------------------------------------------------------------------------------------------------
def combine(eia, ibkr):
    """EIA sessions through its last day, then IBKR sessions after it. Each source keeps its own same-contract returns;
    nothing is spliced, so a session whose held contract is in neither source has no return."""
    days, returns, contract, prices, source, rank1 = [], [], [], [], [], {}
    cut = eia.days[-1] if eia and eia.days else ""
    for name, s in (("eia", eia), ("ibkr", ibkr)):
        if not s:
            continue
        for i, d in enumerate(s.days):
            if name == "ibkr" and d <= cut:
                continue
            days.append(d)
            returns.append(s.returns[i])
            contract.append(s.contract[i])
            prices.append(s.prices[i])
            source.append(name)
            if s.ranks[1].get(d) is not None:
                rank1[d] = s.ranks[1][d]
    if days:
        returns[0] = None
    for i in range(
        1, len(days)
    ):  # a multi-week hole is a break even if both ends share a contract
        if (
            date.fromisoformat(days[i]) - date.fromisoformat(days[i - 1])
        ).days > MAX_SESSION_GAP_DAYS:
            returns[i] = None
    return Series(days, returns, contract, prices, source, rank1)


def adjusted_levels(s):
    """Ratio back-adjusted level per session: anchored at the held settlement on the last session of each unbroken
    segment, divided back by each same-contract return. None where the held contract has no price."""
    out = [None] * len(s.days)
    level = None
    for i in range(len(s.days) - 1, -1, -1):
        if level is None:
            level = s.prices[i]
        out[i] = level
        if i and level is not None and s.returns[i] is not None:
            level = level / (1 + s.returns[i])
        else:
            level = None  # below a break, restart at the then-held settlement
    return out


def gaps(s):
    """Runs of sessions without a return between the first and last session that has one."""
    have = [i for i, r in enumerate(s.returns) if r is not None]
    if not have:
        return []
    out, start = [], None
    for i in range(have[0], have[-1] + 1):
        if s.returns[i] is None and start is None:
            start = i
        elif s.returns[i] is not None and start is not None:
            out.append(dict(start=s.days[start], end=s.days[i - 1], sessions=i - start))
            start = None
    return out


def gap_reason(s, i):
    d = s.days[i]
    if KNOWN_GAP["start"] <= d <= KNOWN_GAP["end"]:
        return f"No front-contract CL price on {d}: {KNOWN_GAP['reason']}"
    if (
        i
        and (date.fromisoformat(d) - date.fromisoformat(s.days[i - 1])).days
        > MAX_SESSION_GAP_DAYS
    ):
        return f"No sessions between {s.days[i - 1]} and {d}"
    held = s.contract[i - 1] if i else None
    return f"No return on {d}: the held contract {held or '(unknown)'} has no positive settlement on both sessions"


# Months and years ---------------------------------------------------------------------------------------------------
def month_key(d):
    return d[:7]


def last_cme_session(year, month):
    from backend.markets.pricing import cme_calendar

    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    while not cme_calendar.is_session(end):
        end -= timedelta(days=1)
    return end.isoformat()


def window_return(s, i0, i1):
    """Compounded return from session i0's close to session i1's close, or (None, first index without a return)."""
    level = 1.0
    for j in range(i0 + 1, i1 + 1):
        r = s.returns[j]
        if r is None:
            return None, j
        level *= 1 + r
    return level - 1, None


def month_cells(s, today=None):
    """{(year, month): cell}. A cell is the compounded return from the previous month's last session to this month's
    last session. ``status``: complete | provisional (month not finished, or still the latest month) | missing."""
    adjusted = adjusted_levels(s)
    last_index = {}
    for i, d in enumerate(s.days):
        last_index[month_key(d)] = i
    if not s.days:
        return {}
    first_y, first_m = int(s.days[0][:4]), int(s.days[0][5:7])
    last_d = s.days[-1]
    ly, lm = int(last_d[:4]), int(last_d[5:7])
    if today:
        ty, tm = today.year, today.month
        if (ty, tm) > (ly, lm):
            ly, lm = ty, tm
    cells = {}
    y, m = first_y, first_m
    while (y, m) <= (ly, lm):
        key = f"{y}-{m:02d}"
        prev_key = f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"
        i1, i0 = last_index.get(key), last_index.get(prev_key)
        cell = dict(year=y, month=m)
        if i1 is None or i0 is None:
            cell.update(
                status="missing",
                value=None,
                reason="No sessions in this month"
                if i1 is None
                else "No session in the previous month to start from",
            )
            if i1 is None and (y, m) == (ly, lm):
                cell["reason"] = "No session yet this month"
        else:
            value, broken = window_return(s, i0, i1)
            finished = last_cme_session(y, m) <= last_d
            if value is None:
                cell.update(status="missing", value=None, reason=gap_reason(s, broken))
            else:
                cell.update(
                    status="complete" if finished else "provisional",
                    value=round(value * 100, 4),
                )
            cell.update(detail(s, adjusted, i0, i1))
        cells[(y, m)] = cell
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return cells


def detail(s, adjusted, i0, i1):
    """The price observations behind a cell: start/end session, held contract and its settlement, adjusted levels,
    rolls inside, front settlements <= 0 inside."""
    end_contract = s.contract[i1 - 1] if i1 > i0 else s.contract[i1]
    end_price = None
    if i1 > i0 and s.prices[i1 - 1] is not None and s.returns[i1] is not None:
        end_price = s.prices[i1 - 1] * (
            1 + s.returns[i1]
        )  # the contract that earned the last return, at i1
    elif i1 == i0:
        end_price = s.prices[i1]
    rolls = [
        dict(date=s.days[j], **{"from": s.contract[j - 1], "to": s.contract[j]})
        for j in range(i0 + 1, i1 + 1)
        if s.contract[j] != s.contract[j - 1] and s.contract[j - 1]
    ]
    nonpositive = [
        dict(date=s.days[j], price=s.rank1[s.days[j]])
        for j in range(i0 + 1, i1 + 1)
        if s.rank1.get(s.days[j]) is not None and s.rank1[s.days[j]] <= 0
    ]
    out = dict(
        start=s.days[i0],
        end=s.days[i1],
        sessions=i1 - i0,
        start_contract=s.contract[i0],
        start_price=_r(s.prices[i0], 2),
        end_contract=end_contract,
        end_price=_r(end_price, 2),
        start_adjusted=_r(adjusted[i0], 4),
        end_adjusted=_r(adjusted[i1], 4),
        source=sorted({s.source[j] for j in range(i0, i1 + 1)}),
    )
    if rolls:
        out["rolls"] = rolls
    if nonpositive:
        out["front_nonpositive"] = nonpositive
    month_end = last_cme_session(int(s.days[i1][:4]), int(s.days[i1][5:7]))
    if s.days[i1] < month_end <= s.days[-1]:
        out["end_note"] = (
            f"The source has no price on {month_end}, a weekday after its last session of the month "
            f"({s.days[i1]}); any move on that day falls in the next month."
        )
    return out


def year_cells(cells, s, today=None):
    """{year: cell}: compounded return from the previous year's last session to this year's last session (= the
    year-end prices; not a sum of months). Complete only when all 12 months are complete."""
    out = {}
    index = {d: i for i, d in enumerate(s.days)}

    def span(
        present,
    ):  # from the previous year's last session to the last session covered (the year-end prices)
        value, _ = window_return(
            s, index[present[0]["start"]], index[present[-1]["end"]]
        )
        return round(value * 100, 4)

    years = sorted({y for y, _ in cells})
    for y in years:
        months = [cells.get((y, m)) for m in range(1, 13)]
        present = [c for c in months if c is not None]
        cell = dict(year=y)
        missing = [c for c in present if c["status"] == "missing"]
        if len(present) == 12 and all(c["status"] == "complete" for c in present):
            cell.update(status="complete", value=span(present))
        elif (
            not missing
            and present
            and present[0]["month"] == 1
            and (
                len(present) < 12 or any(c["status"] == "provisional" for c in present)
            )
        ):
            # the year in progress: complete months plus the provisional current month, compounded
            cell.update(
                status="provisional",
                value=span(present),
                through=present[-1].get("end"),
            )
        else:
            first_missing = missing[0] if missing else None
            cell.update(
                status="missing",
                value=None,
                reason=(
                    f"{MONTHS[first_missing['month'] - 1]} {y} is incomplete"
                    if first_missing
                    else "The year is not covered from January"
                ),
            )
        if present and "start" in present[0]:
            cell.update(
                start=present[0]["start"],
                start_price=present[0].get("start_price"),
                start_contract=present[0].get("start_contract"),
            )
        if present and "end" in present[-1]:
            cell.update(
                end=present[-1]["end"],
                end_price=present[-1].get("end_price"),
                end_contract=present[-1].get("end_contract"),
            )
        out[y] = cell
    return out


def _compound(values):
    level = 1.0
    for v in values:
        level *= 1 + v / 100
    return round((level - 1) * 100, 4)


def _r(x, n):
    return None if x is None else round(x, n)


# Statistics ---------------------------------------------------------------------------------------------------------
def median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def percentile(xs, q):
    """Linear-interpolation percentile (numpy's default), q in [0, 100]."""
    xs = sorted(xs)
    if not xs:
        return None
    pos = (len(xs) - 1) * q / 100
    lo = math.floor(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def stats(pairs):
    """Summary of [(year, value %)] — complete observations only. Mean, median, % positive / negative, best, worst, N."""
    pairs = [(y, v) for y, v in pairs if v is not None]
    n = len(pairs)
    if not n:
        return dict(
            n=0,
            mean=None,
            median=None,
            positive_pct=None,
            negative_pct=None,
            best=None,
            worst=None,
        )
    values = [v for _, v in pairs]
    best = max(pairs, key=lambda p: (p[1], -p[0]))
    worst = min(pairs, key=lambda p: (p[1], p[0]))
    return dict(
        n=n,
        mean=round(sum(values) / n, 4),
        median=round(median(values), 4),
        positive_pct=round(100 * sum(v > 0 for v in values) / n, 2),
        negative_pct=round(100 * sum(v < 0 for v in values) / n, 2),
        best=dict(year=best[0], value=best[1]),
        worst=dict(year=worst[0], value=worst[1]),
    )


def window_years(key, size, first_year, current_year):
    """Calendar years of a window: the ``size`` complete years before the current one, or all complete years.
    Unavailable (None) when the history does not reach the window's first year."""
    last = current_year - 1
    if size is None:
        return list(range(first_year, last + 1)) or None
    start = current_year - size
    return list(range(start, last + 1)) if start >= first_year else None


def window_stats(years, cells, ycells, paths):
    """Per-month and annual statistics over ``years`` (complete cells only), with the years that lack a value, and the
    seasonal path statistics over years whose daily path is complete."""
    months = []
    for m in range(1, 13):
        pairs = [
            (y, cells[(y, m)]["value"])
            for y in years
            if (y, m) in cells and cells[(y, m)]["status"] == "complete"
        ]
        missing = [
            y
            for y in years
            if (y, m) not in cells or cells[(y, m)]["status"] != "complete"
        ]
        months.append(dict(month=m, **stats(pairs), missing_years=missing))
    pairs = [
        (y, ycells[y]["value"])
        for y in years
        if y in ycells and ycells[y]["status"] == "complete"
    ]
    annual = dict(
        **stats(pairs),
        missing_years=[
            y for y in years if y not in ycells or ycells[y]["status"] != "complete"
        ],
    )
    complete = [y for y in years if y in paths and paths[y]["complete"]]
    path = path_stats([paths[y]["values"] for y in complete])
    return dict(
        months=months,
        annual=annual,
        ranking=ranking(months),
        path=dict(
            years=complete,
            excluded=[
                dict(year=y, reason=(paths[y]["reason"] if y in paths else "no data"))
                for y in years
                if y not in complete
            ],
            **path,
        ),
    )


def path_stats(rows):
    """Mean and 25th/75th percentile of cumulative returns at each of the 366 slots (band only with enough years)."""
    n = len(rows)
    if not n:
        return dict(n=0, mean=None, p25=None, p75=None)
    mean, p25, p75 = [], [], []
    for k in range(len(SLOTS)):
        col = [r[k] for r in rows]
        mean.append(round(sum(col) / n, 2))
        if n >= MIN_BAND_YEARS:
            p25.append(round(percentile(col, 25), 2))
            p75.append(round(percentile(col, 75), 2))
    return dict(n=n, mean=mean, p25=p25 or None, p75=p75 or None)


def ranking(months):
    """Strongest / weakest month by mean, most consistently positive / negative by share (ties: larger |mean|)."""
    rows = [m for m in months if m["n"]]
    if not rows:
        return None
    pick = lambda key, sign: max(rows, key=lambda m: (m[key], sign * m["mean"]))
    view = lambda m: dict(
        month=m["month"],
        mean=m["mean"],
        median=m["median"],
        positive_pct=m["positive_pct"],
        negative_pct=m["negative_pct"],
        n=m["n"],
    )
    return dict(
        strongest=view(max(rows, key=lambda m: m["mean"])),
        weakest=view(min(rows, key=lambda m: m["mean"])),
        most_positive=view(pick("positive_pct", 1)),
        most_negative=view(pick("negative_pct", -1)),
    )


# Seasonal paths -----------------------------------------------------------------------------------------------------
def year_paths(s, current_year, data_through):
    """{year: dict(values=[366 cumulative % or None], complete, reason)} — base = previous year's last session."""
    by_year = {}
    for i, d in enumerate(s.days):
        by_year.setdefault(int(d[:4]), []).append(i)
    out = {}
    for y in sorted(by_year):
        prev = by_year.get(y - 1)
        if not prev:
            continue  # no base close
        base = prev[-1]
        level, points, broken, reason = 1.0, [], None, None
        for j in range(base + 1, by_year[y][-1] + 1):
            r = s.returns[j]
            if r is None:
                broken, reason = s.days[j], gap_reason(s, j)
                break
            level *= 1 + r
            points.append((s.days[j], (level - 1) * 100))
        dates = [p[0] for p in points]
        values = []
        stop = broken or (data_through if y == current_year else None)
        for slot in SLOTS:
            day = f"{y}-{slot}"
            if (broken and day >= broken) or (y == current_year and day > data_through):
                values.append(None)
                continue
            k = bisect_right(dates, day) - 1
            values.append(round(points[k][1], 2) if k >= 0 else 0.0)
        complete = (
            broken is None
            and y < current_year
            and last_cme_session(y, 12) <= data_through
        )
        if not complete and reason is None:
            reason = (
                "Current year (provisional)"
                if y == current_year
                else "Year not finished in the data"
            )
        out[y] = dict(
            values=values,
            complete=complete,
            reason=reason,
            through=stop and min(stop, data_through),
        )
    return out


# Assembly -----------------------------------------------------------------------------------------------------------
def analyse(s, today, exclude=None):
    """Everything the page shows for one series (pure; ``today`` is the New York date)."""
    data_through = s.days[-1] if s.days else None
    current_year = today.year
    cells = month_cells(s, today)
    ycells = year_cells(cells, s, today)
    paths = year_paths(s, current_year, data_through) if data_through else {}
    complete_years = [y for y, c in ycells.items() if c["status"] == "complete"]
    first_year = min(complete_years) if complete_years else current_year
    windows = []
    for key, size in WINDOWS:
        years = window_years(key, size, first_year, current_year)
        item = dict(
            key=key,
            label="All" if size is None else key,
            size=size,
            available=years is not None,
        )
        if years is None:
            item["reason"] = (
                "No complete calendar years in the data."
                if size is None
                else f"History starts {first_year}; {size} complete years would need {current_year - size}."
            )
        else:
            item.update(
                first=years[0],
                last=years[-1],
                years=len(years),
                **window_stats(years, cells, ycells, paths),
            )
        windows.append(item)
    rows = []
    for y in sorted(ycells, reverse=True):
        if y < first_year - 1 and ycells[y]["status"] == "missing":
            continue  # pre-history years without a complete month are not shown
        rows.append(
            dict(
                year=y,
                months=[cells.get((y, m)) for m in range(1, 13)],
                annual=ycells[y],
                path=paths.get(y, {}).get("values"),
                path_complete=paths.get(y, {}).get("complete", False),
                path_reason=paths.get(y, {}).get("reason"),
            )
        )
    rows = [r for r in rows if any(c and c["status"] != "missing" for c in r["months"])]
    result = dict(
        today=today.isoformat(),
        today_slot=today.strftime("%m-%d"),
        current_year=current_year,
        current_month=today.month,
        data_through=data_through,
        first_year=first_year,
        slots=list(SLOTS),
        windows=windows,
        rows=rows,
    )
    if exclude is not None:
        result["comparison"] = comparison(
            s, today, exclude, cells, ycells, paths, first_year
        )
    return result


def comparison(s, today, exclude, cells, ycells, paths, first_year):
    """Window statistics with one year left out (the data are untouched), for the windows that contain it."""
    out = dict(exclude=exclude, windows=[])
    for key, size in WINDOWS:
        years = window_years(key, size, first_year, today.year)
        if years is None or exclude not in years:
            out["windows"].append(dict(key=key, applies=False))
            continue
        out["windows"].append(
            dict(
                key=key,
                applies=True,
                first=years[0],
                last=years[-1],
                **window_stats(
                    [y for y in years if y != exclude], cells, ycells, paths
                ),
            )
        )
    return out


def series_meta(s, eia, ibkr, fetched_at, first_year=None):
    since = (
        f"{first_year - 1}-12-01" if first_year else ""
    )  # fragments before the first complete year are unused

    def span(name):
        idx = [
            i
            for i, src in enumerate(s.source)
            if src == name and s.returns[i] is not None and s.days[i] >= since
        ]
        return (
            dict(first=s.days[idx[0]], last=s.days[idx[-1]], sessions=len(idx))
            if idx
            else None
        )

    nonpositive = [
        dict(
            date=d,
            front=v,
            held=s.contract[s.days.index(d)],
            held_price=_r(s.prices[s.days.index(d)], 2),
        )
        for d, v in sorted(s.rank1.items())
        if v <= 0 and d in set(s.days)
    ]
    held = [(p, d) for p, d, r in zip(s.prices, s.days, s.returns) if p is not None]
    i = len(s.days) - 1
    latest = (
        dict(
            date=s.days[i],
            contract=s.contract[i],
            price=_r(s.prices[i], 2),
            front=s.rank1.get(s.days[i]),
        )
        if i >= 0
        else None
    )
    return dict(
        label="WTI crude oil futures (NYMEX CL), front contract, roll-adjusted",
        roll_days=5,
        segments=[
            dict(
                source="eia",
                label="EIA Cushing crude oil futures contracts 1–3 (RCLC1–RCLC3), daily settlements",
                **(span("eia") or {}),
            ),
            dict(
                source="ibkr",
                label="IBKR daily bars per listed CL contract (closes equal CME settlements)",
                roll_method_version=LISTED_ROLL_VERSION,
                **(span("ibkr") or {}),
            ),
        ],
        gaps=[dict(g, reason=gap_reason(s, s.days.index(g["start"]))) for g in gaps(s)],
        latest=latest,
        held_min=dict(price=min(held)[0], date=min(held)[1]) if held else None,
        front_nonpositive=nonpositive,
        calendar_check=dict(
            spread_rule=getattr(eia, "spread_verification", {}).get("rule"),
            spread_shifted_earlier=getattr(eia, "spread_verification", {}).get(
                "one_session_earlier"
            ),
            spread_shifted_later=getattr(eia, "spread_verification", {}).get(
                "one_session_later"
            ),
        ),
        fetched_at=fetched_at,
    )


def load_series(root=ROOT, db_path=None):
    """EIA continuous CL, the IBKR continuous CL from ibkr.duckdb (futures_daily_bars, read-only, never created) and
    the latest bar fetch time. ``db_path``: a root or a legacy options.sqlite3 path naming one (clprices_ibkr)."""
    import backend.storage as storage
    from backend.markets.pricing.clprices import ContinuousCL
    from backend.markets.pricing.clprices_ibkr import (
        IBKR_DATABASE,
        IbkrContinuousCL,
        bars_available,
        load_bars,
        sessions,
    )

    root = Path(root)
    eia = ContinuousCL(root)
    ibkr, fetched = None, None
    source = db_path or root
    if bars_available(source):
        closes, contracts, _ = load_bars(source)
        if closes:
            first = min(min(v) for v in closes.values())
            last = max(max(v) for v in closes.values())
            ibkr = IbkrContinuousCL(closes, sessions(first, last), contracts)
        with storage.for_root(storage_root(source)).read(IBKR_DATABASE) as con:
            fetched = con.execute(
                "SELECT MAX(fetched_at) FROM futures_daily_bars WHERE product = 'CL'"
            ).fetchone()[0]
    return eia, ibkr, fetched


def build(root=ROOT, db_path=None, now=None, exclude=None):
    now = now or datetime.now(timezone.utc)
    eia, ibkr, fetched = load_series(root, db_path)
    s = combine(eia, ibkr)
    today = now.astimezone(NEW_YORK).date()
    result = analyse(s, today, exclude)
    if exclude is not None:
        return result["comparison"]
    return dict(
        generated_at=now.isoformat(timespec="seconds"),
        series=series_meta(s, eia, ibkr, fetched, result["first_year"]),
        **result,
    )


def main(argv=None):
    argv = list(argv or [])
    try:
        exclude = None
        if "--exclude" in argv:
            exclude = int(argv[argv.index("--exclude") + 1])
            if not 1900 <= exclude <= 2100:
                raise ValueError("exclude must be a calendar year")
        print(json.dumps(dict(ok=True, data=build(exclude=exclude)), allow_nan=False))
    except FileNotFoundError:
        # A first sync may not have published the EIA contract ranks yet.
        # Deliver the envelope to Node, which rejects nonzero process exits.
        print(
            json.dumps(
                dict(
                    ok=False,
                    status=503,
                    error="WTI seasonality inputs are not published yet",
                )
            )
        )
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
