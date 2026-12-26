"""US petroleum inventory detail: seasonal charts of stored EIA weekly ending stocks.

Each chart is a configured sum (and difference) of EIA series (config/inventory_intel.json ``us_detail``) for the same
week ending. A week that any component lacks is left out and listed; nothing is filled or interpolated. Series that
already hold SPR barrels are marked ``includes_spr`` and every chart's net SPR count must be 0 or 1, so the SPR is
never counted twice (for example commercial crude + SPR + WCRSTUS1).

Rows are the latest year's week endings (SeasonalSeries.chart slots). Each calendar year's line takes, per slot, its
own week ending nearest the same calendar date (+/- align_tolerance_days, the Inventory Intelligence alignment), so
53-week years never shift the season. An extra edge slot before the first and after the last week ending holds an
older year's 53rd week (no average there). An observation that still matches no slot of its own year (in a leap
year a week can fall between two slots) is listed in ``unplaced`` rather than moved. The five-year average is the mean of the aligned week in
each of the prior five years, all five required. Values stay in thousand barrels (kb).

Total petroleum (group ``total_petroleum``) is EIA's crude oil and petroleum products aggregate WTTSTUS1 (Table 1 "Total
Stocks"), optionally minus the SPR (WCSSTUS1) for the excluding-SPR view. It is not Big Four: it also holds fuel ethanol,
residual fuel, propane/propylene, other oils and unfinished oils. ``validate`` rejects a total petroleum chart built
from anything but the aggregate, so a product sum can never stand in for it.

Middle distillates (group ``middle_distillates``): kerosene-type jet fuel (WKJSTUS1), distillate fuel oil (WDISTUS1) and
their sum. EIA publishes no combined series; the two categories do not overlap (distillate is diesel and heating oil of
every sulfur grade, jet is reported separately), so the sum counts no barrel twice. ``validate`` allows only those two
series, each at most once and never subtracted, so a sulfur-grade subtotal or a broader kerosene/aviation category
cannot slip in.
"""

from datetime import date, timedelta

from .data import Obs
from .seasonal import SeasonalSeries, shift_year


def spr_count(chart, series_cfg):
    """Net number of times the SPR enters the chart: + for added, - for subtracted SPR-inclusive series."""
    return sum(series_cfg[k]["includes_spr"] for k in chart["add"]) - sum(
        series_cfg[k]["includes_spr"] for k in chart.get("subtract", [])
    )


def validate(detail_cfg):
    series = detail_cfg["series"]
    for chart in detail_cfg["charts"]:
        unknown = [
            k for k in chart["add"] + chart.get("subtract", []) if k not in series
        ]
        if unknown:
            raise ValueError(f"{chart['id']}: unknown series {', '.join(unknown)}")
        n = spr_count(chart, series)
        if n not in (0, 1):
            raise ValueError(f"{chart['id']}: SPR counted {n} times")
        if chart["group"] == "total_petroleum":
            total = detail_cfg["total_petroleum"]
            if chart["add"] != [total["aggregate"]] or any(
                k != total["spr"] for k in chart.get("subtract", [])
            ):
                raise ValueError(
                    f"{chart['id']}: total petroleum must be {series[total['aggregate']]['id']}"
                    f" (optionally minus {series[total['spr']]['id']}), not a sum of product series"
                )
        if chart["group"] == "middle_distillates":
            allowed = detail_cfg["middle_distillates"]["allowed"]
            ids = [series[k]["id"] for k in chart["add"]]
            if (
                chart.get("subtract")
                or not ids
                or len(set(ids)) != len(ids)
                or any(series[k]["id"] != allowed.get(k) for k in chart["add"])
            ):
                raise ValueError(
                    f"{chart['id']}: middle distillates must be {' and/or '.join(allowed.values())}, "
                    f"each added at most once, got {formula(chart, series)}"
                )


def formula(chart, series_cfg):
    text = " + ".join(series_cfg[k]["id"] for k in chart["add"])
    return text + "".join(
        f" − {series_cfg[k]['id']}" for k in chart.get("subtract", [])
    )


def combine(components, start=None):
    """[(sign, SeriesData)] -> (points, missing): the signed sum for every week ending all components report.

    `missing` lists week endings from `start` to the last common week that are absent from at least one component
    (including weeks absent from all), so gaps are reported rather than bridged. released_at is the latest of the
    components' release instants for that week."""
    maps = [(sign, {p.period: p for p in data.points}) for sign, data in components]
    common = sorted(set.intersection(*(set(m) for _, m in maps)))
    points = []
    for period in common:
        obs = [(sign, m[period]) for sign, m in maps]
        released = [o.released_at for _, o in obs if o.released_at]
        points.append(
            Obs(
                period,
                sum(sign * o.value for sign, o in obs),
                max(released) if released else None,
            )
        )
    missing = []
    if points:
        kept = [p.period for p in points if start is None or p.period >= start]
        for a, b in zip(kept, kept[1:]):
            d = date.fromisoformat(a) + timedelta(days=7)
            while d.isoformat() < b:
                missing.append(d.isoformat())
                d += timedelta(days=7)
    return points, missing


def chart_payload(chart, points, missing, detail_cfg, seasonal_cfg):
    years_avg = detail_cfg["average_years"]
    s = SeasonalSeries(
        points,
        "weekly",
        tolerance_days=seasonal_cfg["align_tolerance_days"],
        neighbour_weeks=seasonal_cfg["percentile_neighbour_weeks"],
    )
    i = len(s.points) - 1
    latest, d = s.points[i], s.dates[i]
    year = d.year
    # Every stored year is a line; the page decides how many to draw. The reference statistics below never depend on it.
    first = max(detail_cfg.get("history_first_year") or 0, s.dates[0].year)
    years = list(range(first, year + 1))
    chart_rows, short = s.chart(year, years_avg, seasonal_cfg["quantile_min_years"])
    # Edge slots one week before the first and after the last week ending hold older years' 53rd weeks (for example
    # 30 December 2022 when the latest year ends on 25 December); they have no average and are kept only when used.
    first_slot, last_slot = (
        date.fromisoformat(chart_rows[0]["slot"]),
        date.fromisoformat(chart_rows[-1]["slot"]),
    )
    edges = [
        dict(
            slot=(first_slot - timedelta(days=7)).isoformat(),
            week=0,
            label="year start",
            edge=True,
        )
    ]
    edges.append(
        dict(
            slot=(last_slot + timedelta(days=7)).isoformat(),
            week=chart_rows[-1]["week"] + 1,
            label="year end",
            edge=True,
        )
    )
    rows, placed = [], set()
    for r in [edges[0], *chart_rows, edges[1]]:
        slot = date.fromisoformat(r["slot"])
        values, periods = {}, {}
        for y in years:
            j = s.find(shift_year(slot, year - y))
            # Only the line's own calendar year: a week ending across New Year is never moved into another year's line.
            if (
                j is not None
                and s.dates[j].year == y
                and s.dates[j] <= d
                and j not in placed
            ):
                values[str(y)], periods[str(y)] = s.values[j], s.points[j].period
                placed.add(j)
        if r.get("edge") and not values:
            continue
        rows.append(
            dict(
                slot=r["slot"],
                week=r["week"],
                label=r["label"],
                values=values,
                periods=periods,
                average=r.get("mean"),
                average_min=r.get("min"),
                average_max=r.get("max"),
                edge=bool(r.get("edge")),
            )
        )
    unplaced = [
        p.period
        for j, p in enumerate(s.points)
        if p.period[:4] >= str(first) and j not in placed
    ]
    observed = {y: sum(1 for p in s.points if p.period[:4] == str(y)) for y in years}
    previous = s.previous(i)
    level = s.seasonal_level(d, latest.value, years_avg)
    # Percentile sample: the aligned week +/- neighbours in each of the average_years completed calendar years before the
    # latest week's year (the same years as `reference`), never the latest week's own year or a sixth year back.
    pct = s.seasonal_percentile(d, latest.value, years_avg, completed_years=True)
    # Year on year: the aligned week ending a year earlier (nearest the same calendar date, +/- tolerance), never a
    # fixed 52-week offset, so 53-week years do not shift the comparison.
    k = s.find(shift_year(d, 1))
    year_ago = s.points[k] if k is not None and s.dates[k].year == year - 1 else None
    return dict(
        available=True,
        years=[y for y in years if observed[y]],
        missing_years=[y for y in years if not observed[y]],
        rows=rows,
        unplaced=unplaced,
        average_years=list(range(year - years_avg, year)),
        average_weeks_unavailable=short,
        # The fixed reference window behind average, average_min/max, deviation and percentile: the average_years calendar
        # years before the latest week's year. Display overlays never change it.
        reference=dict(
            years=list(range(year - years_avg, year)),
            percentile_basis=pct.get("basis"),
            neighbour_weeks=seasonal_cfg["percentile_neighbour_weeks"],
        ),
        history_start=s.points[0].period,
        missing_weeks=missing,
        latest=dict(
            period=latest.period,
            released_at=latest.released_at,
            value=latest.value,
            previous_period=s.points[previous].period if previous is not None else None,
            change=s.change(i),
            average=level.get("average"),
            deviation=level.get("deviation"),
            deviation_pct=level.get("deviation_pct"),
            average_reason=level.get("reason"),
            percentile=pct.get("percentile"),
            percentile_basis=pct.get("basis"),
            percentile_reason=pct.get("reason"),
            percentile_years=list(range(year - years_avg, year)),
            percentile_n=pct.get("n"),
            percentile_min=pct.get("minimum"),
            percentile_max=pct.get("maximum"),
            year_ago_period=year_ago.period if year_ago else None,
            year_ago_value=year_ago.value if year_ago else None,
            year_change=latest.value - year_ago.value if year_ago else None,
            year_change_pct=(latest.value - year_ago.value) / abs(year_ago.value) * 100
            if year_ago and year_ago.value
            else None,
            year_change_reason=None
            if year_ago
            else f"no {year - 1} week ending within {seasonal_cfg['align_tolerance_days']} days of {shift_year(d, 1)}",
        ),
    )


def build(load, cfg):
    """`load(series_id)` returns stored SeriesData or None. Returns every configured chart, available or not."""
    detail = cfg["us_detail"]
    validate(detail)
    series_cfg = detail["series"]
    start = (
        f"{detail['history_first_year']}-01-01"
        if detail.get("history_first_year")
        else None
    )
    loaded = {k: load(v["id"]) for k, v in series_cfg.items()}
    charts = []
    for chart in detail["charts"]:
        keys = chart["add"] + chart.get("subtract", [])
        base = dict(
            id=chart["id"],
            group=chart["group"],
            title=chart["title"],
            unit="kb",
            formula=formula(chart, series_cfg),
            note=chart.get("note"),
            includes_spr=spr_count(chart, series_cfg) == 1,
            components=[
                dict(
                    key=k,
                    series_id=series_cfg[k]["id"],
                    label=series_cfg[k]["label"],
                    sign=-1 if k in chart.get("subtract", []) else 1,
                )
                for k in keys
            ],
        )
        absent = [
            series_cfg[k]["id"] for k in keys if not loaded[k] or not loaded[k].points
        ]
        if absent:
            charts.append(
                dict(
                    base,
                    available=False,
                    reason=f"not in the energy catalog: {', '.join(absent)}",
                )
            )
            continue
        units = {loaded[k].unit for k in keys}
        if units != {"kb"}:
            charts.append(
                dict(
                    base,
                    available=False,
                    reason=f"components are not all in thousand barrels: {', '.join(sorted(units))}",
                )
            )
            continue
        breaks = [b for k in keys for b in loaded[k].breaks]
        components = [(1, loaded[k]) for k in chart["add"]] + [
            (-1, loaded[k]) for k in chart.get("subtract", [])
        ]
        points, missing = combine(components, start)
        cut = max((b["period"] for b in breaks), default=None)
        if cut:
            points = [p for p in points if p.period >= cut]
        if not points:
            charts.append(
                dict(
                    base,
                    available=False,
                    reason="no week ending is reported by every component",
                )
            )
            continue
        payload = chart_payload(
            chart,
            points,
            [m for m in missing if not cut or m >= cut],
            detail,
            cfg["seasonal"],
        )
        charts.append(dict(base, **payload, breaks=breaks))
    sources = [
        dict(
            key=k,
            series_id=v["id"],
            label=v["label"],
            includes_spr=v["includes_spr"],
            title=loaded[k].title if loaded[k] else None,
            start=loaded[k].points[0].period
            if loaded[k] and loaded[k].points
            else None,
            end=loaded[k].points[-1].period if loaded[k] and loaded[k].points else None,
            source_url=loaded[k].source_url if loaded[k] else None,
        )
        for k, v in series_cfg.items()
    ]
    drawn = [c["years"][0] for c in charts if c.get("years")]
    return dict(
        first_year=min(drawn) if drawn else None,
        average_years=detail["average_years"],
        charts=charts,
        sources=sources,
    )
