"""Inventory build/draw seasonality: when stocks typically build or draw, and how the latest change compares.

Config: config/inventory_intel.json ``build_draw``. Endpoint ``build_draw``: without
``dataset`` the index of supported datasets; with ``dataset=<id>`` one dataset's seasonal payload.

Datasets are stored stock series only, each in its native geography, product and frequency:

* EIA weekly (energy catalog): US commercial crude, Cushing, PADD 2 and 3 crude, SPR, gasoline, distillates, jet,
  propane, residual fuel, total petroleum incl. SPR, and total petroleum excl. SPR (WTTSTUS1 − WCSSTUS1, same week).
* Eurostat monthly: EU-27 sums of member-state closing stocks on national territory, only in months all 27 report
  (the inventory_intel.eu_crude rules and loader).
* JODI monthly: country closing stocks that pass a coverage test, and the fixed-membership "reporting countries"
  basket of energy/inventories.py. The US comes from EIA only and Europe from Eurostat only, so the same stocks never
  appear twice, and different sources are never added together.

Rules (all tested in tests/test_build_draw.py):

* Change = level(t) − level(t−1) only when t−1 is the previous reporting period (7 days earlier for weekly data, the
  previous month for monthly data). Across a gap the change is missing, never zero and never spread over the gap.
* Calendar slots: weekly = the n-th week ending in the calendar year, (day of year − 1) // 7 + 1, so 1..52, or 53 in
  years with 53 week endings; monthly = the month. A change belongs to the period it ends in.
* Year to date = level − level at the previous year's final period (the last week ending of that year, or December).
* Windows: the N calendar years before the latest observation's year. A slot's average needs at least min_year_share
  of the N years; the percentile band and the latest change's percentile need band_min_years / percentile_min_years
  observations. Week 53 therefore rarely has an average, and the payload says so instead of borrowing week 52.
* Typical build/draw months come from the data: the mean change in each calendar month over the pattern window (for
  weekly data: the average weekly change of the weeks ending in that month, only when all of them are reported). A
  month is called a build (draw) month only when the pattern window is fully available, enough years report it, the
  mean is positive (negative) and at least pattern_share of the years agree in sign.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
import calendar
import math

from backend.markets.energy import inventories
from . import eu_crude, us_detail
from .data import weekly_series
from .seasonal import mean, rank_percentile
from backend.common.stats import quantile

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
UNIT_LABEL = {"mb": "million barrels", "kt": "thousand tonnes"}
JODI_URL = "https://www.jodidata.org/oil/database/data-downloads.aspx"


class InputError(Exception):
    pass


@dataclass
class Dataset:
    id: str
    source: str  # EIA | Eurostat | JODI
    geography: str  # geography id (config) or jodi:<ISO2>
    geography_label: str
    geography_group: str  # region | us_region | aggregate | country
    product: str
    frequency: str  # weekly | monthly
    unit: str  # mb | kt
    label: str
    scope: str
    source_url: str | None
    freshness: str  # config/data_sources.json id
    points: list = field(
        default_factory=list
    )  # [(date, value)] in `unit`, ascending, one per period
    notes: list = field(default_factory=list)
    within: str | None = None

    def descriptor(self):
        first = self.points[0][0].isoformat() if self.points else None
        last = self.points[-1][0].isoformat() if self.points else None
        return dict(
            id=self.id,
            source=self.source,
            geography=self.geography,
            geography_label=self.geography_label,
            geography_group=self.geography_group,
            within=self.within,
            product=self.product,
            frequency=self.frequency,
            unit=self.unit,
            unit_label=UNIT_LABEL[self.unit],
            label=self.label,
            scope=self.scope,
            source_url=self.source_url,
            freshness=self.freshness,
            first=first,
            last=last,
            observations=len(self.points),
        )


# ------------------------------------------------------------------------------------------------ calendar slots
def week_slot(d):
    """n-th week ending of the calendar year: 1..53. Week endings are 7 days apart, so a year's slots are consecutive."""
    return (d.timetuple().tm_yday - 1) // 7 + 1


def slot_of(d, frequency):
    return week_slot(d) if frequency == "weekly" else d.month


def slot_count(frequency):
    return 53 if frequency == "weekly" else 12


def consecutive(a, b, frequency):
    """True when b is the reporting period right after a."""
    if frequency == "weekly":
        return (b - a).days == 7
    return (b.year * 12 + b.month) - (a.year * 12 + a.month) == 1


def is_year_end(d, frequency):
    """The final reporting period of d's year: the last week ending (within the last 7 days) or December."""
    return (
        (date(d.year, 12, 31) - d).days < 7 if frequency == "weekly" else d.month == 12
    )


def clean_points(points):
    """[(date, value)] sorted, one value per period; non-finite values dropped (missing, never zero)."""
    by_date = {}
    for d, v in points:
        if v is None or not math.isfinite(v):
            continue
        by_date[d] = float(v)
    return sorted(by_date.items())


def table(points, frequency):
    """{year: {slot: {period, level, change, ytd}}} from [(date, value)].

    change: against the previous reporting period only when it is the adjacent period; ytd: against the previous
    year's final period when that is stored."""
    out, year_end = {}, {}
    prev = None
    for d, v in points:
        change = (
            v - prev[1]
            if prev is not None and consecutive(prev[0], d, frequency)
            else None
        )
        out.setdefault(d.year, {})[slot_of(d, frequency)] = dict(
            period=d, level=v, change=change, ytd=None
        )
        if is_year_end(d, frequency):
            year_end[d.year] = v
        prev = (d, v)
    for y, slots in out.items():
        base = year_end.get(y - 1)
        if base is not None:
            for cell in slots.values():
                cell["ytd"] = cell["level"] - base
    return out


def expected_periods(first, last, frequency):
    """Every reporting period from first to last on the series' cadence."""
    out, d = [], first
    while d <= last:
        out.append(d)
        if frequency == "weekly":
            d += timedelta(days=7)
        else:
            d = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return out


def missing_periods(points, frequency):
    if not points:
        return []
    have = {d for d, _ in points}
    return [
        d
        for d in expected_periods(points[0][0], points[-1][0], frequency)
        if d not in have
    ]


# ------------------------------------------------------------------------------------------------ statistics
def required(n_years, share):
    return max(1, math.ceil(n_years * share - 1e-9))


def window_years(current_year, n):
    return list(range(current_year - n, current_year))


def slot_values(tab, years, slot, key):
    return [
        tab[y][slot][key]
        for y in years
        if slot in tab.get(y, {}) and tab[y][slot][key] is not None
    ]


def window_stats(tab, years, frequency, key, min_n, band_min, band):
    """Per slot over `years`: mean (needs min_n values), the band percentiles (needs band_min) and n."""
    out = dict(mean=[], lo=[], hi=[], n=[])
    for slot in range(1, slot_count(frequency) + 1):
        values = sorted(slot_values(tab, years, slot, key))
        out["n"].append(len(values))
        out["mean"].append(mean(values) if len(values) >= min_n else None)
        ok = len(values) >= band_min
        out["lo"].append(quantile(values, band[0] / 100) if ok else None)
        out["hi"].append(quantile(values, band[1] / 100) if ok else None)
    return out


def year_coverage(tab, year, frequency):
    """Share of the year's regular slots (52 weeks / 12 months) that have a change."""
    slots = tab.get(year, {})
    regular = 52 if frequency == "weekly" else 12
    return (
        sum(
            1
            for s in range(1, regular + 1)
            if s in slots and slots[s]["change"] is not None
        )
        / regular
    )


def window_payload(tab, frequency, current_year, n, cfg):
    years = window_years(current_year, n)
    share = cfg["min_year_share"]
    covered = [y for y in years if year_coverage(tab, y, frequency) >= share]
    need = required(n, share)
    base = dict(
        key=f"{n}Y",
        size=n,
        first=years[0],
        last=years[-1],
        years_used=covered,
        years_missing=[y for y in years if y not in covered],
        min_years=need,
    )
    if len(covered) < need:
        return dict(
            base,
            available=False,
            reason=f"only {len(covered)} of the {n} years {years[0]}–{years[-1]} have changes for at least "
            f"{round(share * 100)}% of their {'weeks' if frequency == 'weekly' else 'months'} (needs {need})",
        )
    band = cfg["band_percentiles"]
    stats = {
        key: window_stats(
            tab, covered, frequency, key, need, cfg["band_min_years"], band
        )
        for key in ("change", "level", "ytd")
    }
    cur = tab.get(current_year, {})
    deviation, ytd_deviation = [], []
    for i, slot in enumerate(range(1, slot_count(frequency) + 1)):
        cell = cur.get(slot)
        m, ym = stats["change"]["mean"][i], stats["ytd"]["mean"][i]
        deviation.append(
            cell["change"] - m
            if cell and cell["change"] is not None and m is not None
            else None
        )
        ytd_deviation.append(
            cell["ytd"] - ym
            if cell and cell["ytd"] is not None and ym is not None
            else None
        )
    return dict(
        base,
        available=True,
        reason=None,
        change=stats["change"],
        level=stats["level"],
        ytd=dict(mean=stats["ytd"]["mean"], n=stats["ytd"]["n"]),
        deviation=deviation,
        ytd_deviation=ytd_deviation,
    )


def latest_summary(tab, frequency, latest, windows, cfg):
    """The latest period's change against each available window, at the same calendar slot."""
    slot = slot_of(latest, frequency)
    cell = tab[latest.year][slot]
    out = dict(
        period=latest.isoformat(),
        slot=slot,
        level=cell["level"],
        change=cell["change"],
        ytd=cell["ytd"],
        change_reason=None
        if cell["change"] is not None
        else "the previous reporting period is not stored",
        windows={},
    )
    for w in windows:
        if not w["available"]:
            out["windows"][w["key"]] = dict(available=False, reason=w["reason"])
            continue
        i = slot - 1
        values = slot_values(tab, w["years_used"], slot, "change")
        m = w["change"]["mean"][i]
        pct, pct_reason = None, None
        if cell["change"] is None:
            pct_reason = "no change for the latest period"
        elif len(values) < cfg["percentile_min_years"]:
            pct_reason = f"{len(values)} years report this {'week' if frequency == 'weekly' else 'month'}; needs {cfg['percentile_min_years']}"
        else:
            pct = rank_percentile(values, cell["change"])
        out["windows"][w["key"]] = dict(
            available=True,
            mean=m,
            n=len(values),
            mean_reason=None
            if m is not None
            else f"only {len(values)} of {w['size']} years report this "
            f"{'week' if frequency == 'weekly' else 'month'} (needs {w['min_years']})",
            difference=cell["change"] - m
            if cell["change"] is not None and m is not None
            else None,
            percentile=pct,
            percentile_reason=pct_reason,
            ytd_mean=w["ytd"]["mean"][i],
            ytd_difference=w["ytd_deviation"][i],
        )
    return out


# ------------------------------------------------------------------------------------------------ typical months
def month_values(tab, frequency, weekday):
    """{year: {month: value}}: the monthly change, or for weekly data the average weekly change of the weeks ending in
    the month, only when every week ending in that month has a change."""
    out = {}
    for y, slots in tab.items():
        by_month = {}
        for cell in slots.values():
            by_month.setdefault(cell["period"].month, []).append(cell["change"])
        for mo, changes in by_month.items():
            if frequency == "monthly":
                if changes[0] is not None:
                    out.setdefault(y, {})[mo] = changes[0]
                continue
            expected = sum(
                1
                for day in range(1, calendar.monthrange(y, mo)[1] + 1)
                if date(y, mo, day).weekday() == weekday
            )
            if len(changes) == expected and all(c is not None for c in changes):
                out.setdefault(y, {})[mo] = sum(changes) / len(changes)
    return out


def ranges(months, kind):
    """Contiguous runs (wrapping December→January) of months whose class is `kind`: [{from, to, months}]."""
    hit = [m["month"] for m in months if m["class"] == kind]
    if not hit:
        return []
    if len(hit) == 12:
        return [dict(start=1, end=12, months=12)]
    runs, run = [], [hit[0]]
    for mo in hit[1:]:
        if mo == run[-1] + 1:
            run.append(mo)
        else:
            runs.append(run)
            run = [mo]
    runs.append(run)
    if len(runs) > 1 and runs[0][0] == 1 and runs[-1][-1] == 12:
        runs[0] = runs.pop() + runs[0]
    return [dict(start=r[0], end=r[-1], months=len(r)) for r in runs]


def patterns(tab, frequency, current_year, weekday, windows, cfg):
    n = cfg["pattern_window"]
    chosen = next((w for w in windows if w["size"] == n and w["available"]), None)
    declared = chosen is not None
    if chosen is None:
        chosen = next(
            (w for w in sorted(windows, key=lambda w: -w["size"]) if w["available"]),
            None,
        )
    if chosen is None:
        return dict(
            available=False,
            declared=False,
            reason="no window has enough history",
            months=[],
            builds=[],
            draws=[],
        )
    values = month_values(tab, frequency, weekday)
    need = required(chosen["size"], cfg["min_year_share"])
    months = []
    for mo in range(1, 13):
        xs = [values[y][mo] for y in chosen["years_used"] if mo in values.get(y, {})]
        m = mean(xs) if len(xs) >= need else None
        share = sum(1 for x in xs if x > 0) / len(xs) if xs else None
        kind = None
        if declared and m is not None:
            if m > 0 and share >= cfg["pattern_share"]:
                kind = "build"
            elif m < 0 and share <= 1 - cfg["pattern_share"]:
                kind = "draw"
            else:
                kind = "mixed"
        months.append(
            dict(
                month=mo,
                label=MONTHS[mo - 1],
                mean=m,
                median=quantile(sorted(xs), 0.5) if len(xs) >= need else None,
                build_share=share,
                n=len(xs),
                current=values.get(current_year, {}).get(mo),
                **{"class": kind},
            )
        )
    reason = (
        None
        if declared
        else (
            f"the {n}-year window is not available; months are shown from the {chosen['key']} "
            f"window but not classified"
        )
    )
    return dict(
        available=True,
        declared=declared,
        reason=reason,
        window=chosen["key"],
        years=chosen["years_used"],
        unit_basis="average weekly change of the weeks ending in the month"
        if frequency == "weekly"
        else "monthly change",
        share=cfg["pattern_share"],
        months=months,
        builds=ranges(months, "build"),
        draws=ranges(months, "draw"),
    )


# ------------------------------------------------------------------------------------------------ heat table
def last_weekday(y, m, weekday):
    d = date(y, m, calendar.monthrange(y, m)[1])
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def prev_month(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def month_rows(points, frequency, weekday):
    """[{year, values[12], weeks[12], status[12], total, total_status}] for the monthly heat table.

    Month change = month-end level − previous month-end level. Weekly data: the month-end level is the last week ending
    in the month (it must be that exact week; any earlier week would shorten the period), so a month covers 4 or 5
    weeks. Monthly data: the change between adjacent months. The month in progress (weekly data) is provisional:
    latest week − previous month-end. Year total = December-end − previous December-end; the current year is the
    year to date (provisional). status: complete | provisional | None (missing, never zero)."""
    level = dict(points)
    latest = points[-1][0]
    ends = {}
    for y in range(points[0][0].year - 1, latest.year + 1):
        for m in range(1, 13):
            d = last_weekday(y, m, weekday) if frequency == "weekly" else date(y, m, 1)
            if d in level:
                ends[(y, m)] = d
    rows = []
    for y in range(points[0][0].year, latest.year + 1):
        values, weeks, status = [None] * 12, [None] * 12, [None] * 12
        for m in range(1, 13):
            prev = ends.get(prev_month(y, m))
            end = ends.get((y, m))
            if (
                end is None
                and frequency == "weekly"
                and (y, m) == (latest.year, latest.month)
                and latest > (prev or latest)
            ):
                end, kind = latest, "provisional"
            else:
                kind = "complete"
            if prev is None or end is None:
                continue
            values[m - 1] = level[end] - level[prev]
            weeks[m - 1] = (end - prev).days // 7 if frequency == "weekly" else None
            status[m - 1] = kind
        base = ends.get((y - 1, 12))
        total, total_status = None, None
        if base is not None and (y, 12) in ends:
            total, total_status = level[ends[(y, 12)]] - level[base], "complete"
        elif base is not None and y == latest.year:
            total, total_status = level[latest] - level[base], "provisional"
        rows.append(
            dict(
                year=y,
                values=values,
                weeks=weeks,
                status=status,
                total=total,
                total_status=total_status,
            )
        )
    return rows


def column_stats(columns, need):
    """columns: [[(year, value)]] -> per column mean/median/build share (need >= `need` values), extremes and n."""
    out = dict(
        mean=[],
        median=[],
        build_share=[],
        draw_share=[],
        largest_build=[],
        largest_draw=[],
        n=[],
    )
    for col in columns:
        xs = sorted(v for _, v in col)
        ok = len(xs) >= need
        out["n"].append(len(xs))
        out["mean"].append(mean(xs) if ok else None)
        out["median"].append(quantile(xs, 0.5) if ok else None)
        out["build_share"].append(sum(1 for v in xs if v > 0) / len(xs) if ok else None)
        out["draw_share"].append(sum(1 for v in xs if v < 0) / len(xs) if ok else None)
        hi = max(col, key=lambda c: c[1]) if col else None
        lo = min(col, key=lambda c: c[1]) if col else None
        out["largest_build"].append(
            dict(year=hi[0], value=hi[1]) if hi and hi[1] > 0 else None
        )
        out["largest_draw"].append(
            dict(year=lo[0], value=lo[1]) if lo and lo[1] < 0 else None
        )
    return out


def heat_table(tab, points, frequency, current_year, windows, cfg):
    """Year × period tables of builds (+) and draws (−): weekly (weekly data only) and monthly, with window statistics."""
    weekday = points[-1][0].weekday()
    months = month_rows(points, frequency, weekday)
    by_year = {r["year"]: r for r in months}
    stats = dict(weekly={}, monthly={})
    deviation = dict(weekly={}, monthly={})
    cur = by_year.get(current_year)
    for w in windows:
        if not w["available"]:
            continue
        need = w["min_years"]
        years = w["years_used"]
        month_cols = [
            [
                (y, by_year[y]["values"][m])
                for y in years
                if y in by_year and by_year[y]["status"][m] == "complete"
            ]
            for m in range(12)
        ]
        totals = [
            (y, by_year[y]["total"])
            for y in years
            if y in by_year and by_year[y]["total_status"] == "complete"
        ]
        ms = column_stats(month_cols + [totals], need)
        stats["monthly"][w["key"]] = ms
        deviation["monthly"][w["key"]] = [
            cur["values"][m] - ms["mean"][m]
            if cur and cur["status"][m] == "complete" and ms["mean"][m] is not None
            else None
            for m in range(12)
        ]
        if frequency == "weekly":
            week_cols = [
                [
                    (y, tab[y][s]["change"])
                    for y in years
                    if s in tab.get(y, {}) and tab[y][s]["change"] is not None
                ]
                for s in range(1, 54)
            ]
            stats["weekly"][w["key"]] = column_stats(week_cols + [totals], need)
            deviation["weekly"][w["key"]] = w["deviation"]
    return dict(
        months=months,
        stats=stats,
        deviation=deviation,
        month_basis="change from the last week ending of the previous month to the last week ending of the month (4 or 5 weeks)"
        if frequency == "weekly"
        else "change from the previous month",
    )


# ------------------------------------------------------------------------------------------------ analysis
def r3(v):
    return None if v is None else round(v, 3)


def rounded(obj):
    if isinstance(obj, float):
        return r3(obj)
    if isinstance(obj, list):
        return [rounded(v) for v in obj]
    if isinstance(obj, dict):
        return {k: rounded(v) for k, v in obj.items()}
    return obj


def period_end(d, frequency):
    return (
        d
        if frequency == "weekly"
        else date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    )


def analyse(ds, cfg, today, stale_after_days):
    points = clean_points(ds.points)
    if len(points) < 2:
        raise InputError(f"{ds.id}: fewer than two stored observations")
    f = ds.frequency
    tab = table(points, f)
    latest = points[-1][0]
    current_year = latest.year
    windows = [window_payload(tab, f, current_year, n, cfg) for n in cfg["windows"]]
    gaps = missing_periods(points, f)
    weekday = latest.weekday()
    years = []
    for y in sorted(tab):
        slots = tab[y]
        years.append(
            dict(
                year=y,
                level=[
                    slots[s]["level"] if s in slots else None
                    for s in range(1, slot_count(f) + 1)
                ],
                change=[
                    slots[s]["change"] if s in slots else None
                    for s in range(1, slot_count(f) + 1)
                ],
                ytd=[
                    slots[s]["ytd"] if s in slots else None
                    for s in range(1, slot_count(f) + 1)
                ],
                coverage=year_coverage(tab, y, f),
                periods=len(slots),
            )
        )
    age = (today - period_end(latest, f)).days
    payload = dict(
        ds.descriptor(),
        notes=list(ds.notes),
        change_unit=f"{ds.unit}/{'week' if f == 'weekly' else 'month'}",
        slots=slot_count(f),
        current_year=current_year,
        slot_dates=[slot_label(s, f) for s in range(1, slot_count(f) + 1)],
        years=years,
        windows=windows,
        latest=latest_summary(tab, f, latest, windows, cfg),
        pattern=patterns(tab, f, current_year, weekday, windows, cfg),
        table=heat_table(tab, points, f, current_year, windows, cfg),
        gaps=dict(
            count=len(gaps),
            recent=[d.isoformat() for d in gaps[-6:]],
            in_windows=sum(
                1 for d in gaps if d.year >= current_year - max(cfg["windows"])
            ),
        ),
        freshness=dict(
            age_days=age,
            stale_after_days=stale_after_days,
            stale=age > stale_after_days,
        ),
        band_percentiles=cfg["band_percentiles"],
        default_window=f"{cfg['default_window']}Y",
    )
    if f == "weekly" and any(53 in tab[y] for y in tab):
        payload["notes"].append(
            "Week 53 exists only in years with 53 week endings; its average and band need as many "
            "years as any other week, so it is usually blank."
        )
    return rounded(payload)


def slot_label(slot, frequency):
    """Approximate calendar position of a slot (for axis labels): the 7-day span the slot's week endings fall in."""
    if frequency == "monthly":
        return MONTHS[slot - 1]
    start = date(2001, 1, 1) + timedelta(days=(slot - 1) * 7)
    return f"{MONTHS[start.month - 1]} {start.day}" if slot < 53 else "Dec 31"


# ------------------------------------------------------------------------------------------------ dataset loaders
def eia_datasets(load, cfg):
    """EIA weekly series from the energy catalog (kb → million barrels)."""
    geos = cfg["geographies"]
    out = []
    for spec in cfg["eia"]:
        main = weekly_series(load(spec["series"]), "kb")
        if main is None:
            continue
        components = [(1, main)] + [
            (-1, weekly_series(load(sid), "kb")) for sid in spec.get("subtract", [])
        ]
        if any(data is None for _, data in components):
            continue
        if len(components) > 1:
            obs, _ = us_detail.combine(components)
        else:
            obs = main.points
        geo = geos[spec["geography"]]
        out.append(
            Dataset(
                id=spec["id"],
                source="EIA",
                geography=spec["geography"],
                geography_label=geo["label"],
                geography_group=geo["group"],
                within=geo.get("within"),
                product=spec["product"],
                frequency="weekly",
                unit="mb",
                label=spec["label"],
                scope=spec["scope"],
                source_url=main.source_url,
                freshness=spec["freshness"],
                points=[(date.fromisoformat(o.period), o.value / 1000) for o in obs],
            )
        )
    return out


def eurostat_datasets(root, cfg, product=None):
    """EU-27 member-state sums (complete months only) per configured product."""
    eu_cfg = cfg["eu_crude"]
    spec = cfg["build_draw"]["eurostat"]
    geo = cfg["build_draw"]["geographies"]["eu27"]
    out = []
    for p in spec["products"]:
        if product and p["product"] != product:
            continue
        members_cfg = dict(eu_cfg, product=p["siec"])
        data = eu_crude.load_members(
            root,
            members_cfg,
            flows=[spec["flow"]],
            cache_name=f"build_draw_eurostat_{p['siec']}.json",
        )
        absent = [m for m in eu_cfg["members"] if not data[m]["available"]]
        if absent:
            continue
        by_member = {
            m: {
                per: v for per, (v, _) in data[m]["flows"].get(spec["flow"], {}).items()
            }
            for m in eu_cfg["members"]
        }
        complete, incomplete = eu_crude.aggregate(by_member, eu_cfg["members"])
        if not complete:
            continue
        scale = (
            (lambda kt: eu_crude.kt_to_mb(kt, eu_cfg["barrels_per_tonne"]))
            if p["unit"] == "mb"
            else (lambda kt: kt)
        )
        last = complete[-1][0]
        notes = []
        pending = [r for r in incomplete if r["period"] > last]
        inside = [r for r in incomplete if complete[0][0] < r["period"] < last]
        if pending:
            notes.append(
                f"{pending[0]['period']}–{pending[-1]['period']}: {pending[-1]['reported']} of 27 members reported; "
                "shown once all 27 report."
            )
        if inside:
            notes.append(
                f"{len(inside)} month(s) inside the history lack at least one member and are missing "
                f"(e.g. {inside[-1]['period']}: {', '.join(inside[-1]['missing'][:5])})."
            )
        if p["unit"] == "mb":
            notes.append(
                f"Converted from thousand tonnes at {eu_cfg['barrels_per_tonne']} bbl/t ({eu_cfg['factor_source']})."
            )
        out.append(
            Dataset(
                id=f"eurostat_eu27_{p['product']}",
                source="Eurostat",
                geography="eu27",
                geography_label=geo["label"],
                geography_group=geo["group"],
                product=p["product"],
                frequency="monthly",
                unit=p["unit"],
                label=p["label"],
                source_url=eu_crude.SOURCE_URL,
                freshness="eurostat",
                notes=notes,
                scope=f"Sum of the 27 EU member states' Eurostat nrg_stk_oilm {p['siec']} closing stocks on national "
                f"territory ({spec['flow']}: every holder, incl. emergency stocks), months all 27 report.",
                points=[
                    (date.fromisoformat(f"{per}-01"), scale(kt)) for per, kt in complete
                ],
            )
        )
    return out


def jodi_values(row):
    """{YYYY-MM: kb} for one JODI series: nulls dropped; zeros dropped when the series reports any non-zero stock."""
    values = {
        p: v
        for p, v, _ in row["observations"]
        if v is not None and math.isfinite(v) and v >= 0
    }
    if any(v > 0 for v in values.values()):
        values = {p: v for p, v in values.items() if v > 0}
    return values


def jodi_listing(values, newest, jcfg):
    """None when the series is listed, else the reason it is not."""
    if not values or not newest:
        return "no reported stocks"
    newest_year = int(newest[:4])
    years = range(newest_year - jcfg["listing_years"], newest_year)
    months = [f"{y}-{m:02d}" for y in years for m in range(1, 13)]
    have = sum(1 for p in months if values.get(p, 0) > 0)
    need = required(len(months), jcfg["listing_share"])
    if have < need:
        return f"{have} of {len(months)} months {years[0]}–{years[-1]} reported (needs {need})"
    lag = (int(newest[:4]) * 12 + int(newest[5:7])) - (
        int(max(values)[:4]) * 12 + int(max(values)[5:7])
    )
    if lag > jcfg["max_lag_months"]:
        return f"latest {max(values)} is {lag} months behind {newest}"
    return None


def jodi_datasets(catalog, cfg, product=None, country=None):
    """(datasets, unlisted): listed JODI country series and the reporting-country baskets; unlisted with reasons."""
    bd = cfg["build_draw"]
    jcfg = bd["jodi"]
    codes = {p: c for p, c in jcfg["codes"].items() if product is None or p == product}
    rows = catalog.jodi_stocks(list(codes.values())) if codes else []
    rows = [r for r in rows if r.get("unit") == "kb"]
    newest = {}  # per JODI code, so a listing never depends on which other products were loaded
    for r in rows:
        for p, v, _ in r["observations"]:
            if v is not None and p > newest.get(r["code"], ""):
                newest[r["code"]] = p
    if not newest:
        return [], []
    by_code = {c: p for p, c in codes.items()}
    out, unlisted = [], []
    for row in rows:
        c = row["country"]
        if not c or c in jcfg["exclude_countries"] or (country and c != country):
            continue
        prod = by_code[row["code"]]
        values = jodi_values(row)
        reason = jodi_listing(values, newest.get(row["code"]), jcfg)
        name = inventories._name(c)
        if reason:
            unlisted.append(dict(country=c, name=name, product=prod, reason=reason))
            continue
        out.append(
            Dataset(
                id=f"jodi_{c}_{prod}",
                source="JODI",
                geography=f"jodi:{c}",
                geography_label=name,
                geography_group="country",
                product=prod,
                frequency="monthly",
                unit="mb",
                label=f"{name} {next(x['label'] for x in bd['products'] if x['id'] == prod).lower()}",
                scope=f"JODI {row['code']} end-month closing stocks reported by {name}; every holder, not commercial-only. "
                "Zero values in a series that otherwise reports stocks are treated as not reported.",
                source_url=JODI_URL,
                freshness="jodi",
                points=[
                    (date.fromisoformat(f"{p}-01"), v / 1000)
                    for p, v in sorted(values.items())
                ],
            )
        )
    if country is None:
        geo = bd["geographies"]["jodi_reporting"]
        for prod, basket_product in jcfg["basket_products"].items():
            if prod not in codes:
                continue
            basket_rows = [
                r
                for r in rows
                if r["code"] in inventories.BASKET_PRODUCTS[basket_product]["codes"]
            ]
            basket = inventories.jodi_basket(
                basket_rows, basket_product, jcfg["basket_window"]
            )
            if not basket.get("available"):
                unlisted.append(
                    dict(
                        country=None,
                        name=geo["label"],
                        product=prod,
                        reason="; ".join(basket["warnings"]),
                    )
                )
                continue
            members = basket["countries"]
            notes = [
                f"{len(members)} countries report every month {basket['start']}..{basket['end']}: "
                + ", ".join(m["name"] for m in members)
                + ". Not a world or regional total."
            ] + list(basket["warnings"])
            out.append(
                Dataset(
                    id=f"jodi_reporting_{prod}",
                    source="JODI",
                    geography="jodi_reporting",
                    geography_label=geo["label"],
                    geography_group=geo["group"],
                    product=prod,
                    frequency="monthly",
                    unit="mb",
                    label=f"JODI reporting countries ({len(members)}) {basket['label'].lower()}",
                    scope=f"Sum of JODI {'/'.join(basket['codes'])} closing stocks over one fixed set of {len(members)} countries "
                    "that report every month of the period (energy/inventories.py basket). Includes the US.",
                    source_url=JODI_URL,
                    freshness="jodi",
                    notes=notes,
                    points=[
                        (date.fromisoformat(f"{t['period']}-01"), t["value"])
                        for t in basket["totals"]
                    ],
                )
            )
    return out, unlisted


# ------------------------------------------------------------------------------------------------ endpoint
def parse_id(dataset_id):
    if dataset_id.startswith("eia_"):
        return "EIA", {}
    if dataset_id.startswith("eurostat_eu27_"):
        return "Eurostat", dict(product=dataset_id[len("eurostat_eu27_") :])
    if dataset_id.startswith("jodi_reporting_"):
        return "JODI", dict(product=dataset_id[len("jodi_reporting_") :])
    if dataset_id.startswith("jodi_") and len(dataset_id) > 8 and dataset_id[7] == "_":
        return "JODI", dict(country=dataset_id[5:7], product=dataset_id[8:])
    return None, {}


def gap_rows(cfg, datasets, unlisted):
    """Combinations the dashboard does not show, and why (fixed facts plus what the data checks found)."""
    rows = [
        dict(
            scope="US weekly propane before 2015",
            reason="WPRSTUS1 (excl. propylene at terminals) starts 2015-01-02; older EIA propane series are not collected.",
        ),
        dict(
            scope="US PADD 1/4/5 crude and regional products",
            reason="Not collected (only PADD 2, PADD 3 and Cushing crude are).",
        ),
        dict(
            scope="EU weekly stocks (ARA)",
            reason="Insights Global / PJK ARA stocks are licensed; not collected.",
        ),
        dict(
            scope="Singapore, Fujairah weekly products",
            reason="Licensed or redistribution-restricted.",
        ),
        dict(
            scope="EU-27 products in barrels",
            reason="Eurostat reports tonnes; no product density is assumed, so products stay in kt.",
        ),
        dict(
            scope="World / global inventories",
            reason="No observed world stock series; JODI reporting countries are a fixed basket, not a world total.",
        ),
        dict(
            scope="China",
            reason="No observed crude or product stock level in JODI with enough coverage; the China balance is a model residual (china_balance).",
        ),
        dict(
            scope="JODI US, Eurostat member states",
            reason="The same stocks are shown once: the US from EIA (weekly), Europe as the Eurostat EU-27 sum; countries from JODI.",
        ),
    ]
    listed_eu = {d.product for d in datasets if d.source == "Eurostat"}
    for p in cfg["build_draw"]["eurostat"]["products"]:
        if p["product"] not in listed_eu:
            rows.append(
                dict(
                    scope=f"EU-27 {p['product']}",
                    reason="No month is reported by all 27 members, or a member snapshot is missing.",
                )
            )
    return rows + [
        dict(scope=f"JODI {u['name']} {u['product']}", reason=u["reason"])
        for u in unlisted
        if u["country"] is None
    ]


def build_index(root, cfg, inputs):
    bd = cfg["build_draw"]
    datasets = eia_datasets(lambda sid: inputs.eia(f"build_draw:{sid}", sid), bd)
    datasets += eurostat_datasets(root, cfg)
    jodi, unlisted = jodi_datasets(inputs.catalog, cfg)
    datasets += jodi
    return dict(
        datasets=[d.descriptor() for d in datasets],
        products=bd["products"],
        geographies=[dict(id=k, **v) for k, v in bd["geographies"].items()],
        windows=[f"{n}Y" for n in bd["windows"]],
        default_window=f"{bd['default_window']}Y",
        gaps=gap_rows(cfg, datasets, unlisted),
        jodi_unlisted=sorted(unlisted, key=lambda u: (u["name"] or "", u["product"])),
        rules=dict(
            min_year_share=bd["min_year_share"],
            band_percentiles=bd["band_percentiles"],
            band_min_years=bd["band_min_years"],
            percentile_min_years=bd["percentile_min_years"],
            pattern_window=bd["pattern_window"],
            pattern_share=bd["pattern_share"],
        ),
    )


def build_dataset(root, cfg, inputs, dataset_id, today):
    bd = cfg["build_draw"]
    source, sel = parse_id(dataset_id)
    if source == "EIA":
        spec = next((s for s in bd["eia"] if s["id"] == dataset_id), None)
        candidates = (
            eia_datasets(
                lambda sid: inputs.eia(f"build_draw:{sid}", sid), dict(bd, eia=[spec])
            )
            if spec
            else []
        )
    elif source == "Eurostat":
        candidates = eurostat_datasets(root, cfg, sel["product"])
    elif source == "JODI":
        candidates, _ = jodi_datasets(
            inputs.catalog, cfg, sel.get("product"), sel.get("country")
        )
    else:
        candidates = []
    ds = next((d for d in candidates if d.id == dataset_id), None)
    if ds is None:
        raise KeyError(dataset_id)
    return analyse(ds, bd, today, bd["stale_after_days"][ds.source])
