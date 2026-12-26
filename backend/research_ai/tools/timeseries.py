"""Queries, statistics, comparisons and charts of time series."""

from datetime import date, datetime, timedelta
from math import prod
from statistics import fmean, stdev
from typing import Literal

from pydantic import Field

from backend.research_ai import statistics
from backend.research_ai.policy import Data
from backend.research_ai.runner import ToolError
from backend.research_ai.tools.registry import (
    Arguments,
    Day,
    SeriesId,
    tool,
)


class QueryTimeseries(Arguments):
    id: SeriesId
    start: Day | None = None
    end: Day | None = None
    limit: int = Field(
        120, ge=1, le=1000, description="Most recent observations to return"
    )


@tool(
    "Observations of one time series with unit, source, freshness and warnings. Returns the most recent rows of the range.",
    QueryTimeseries,
)
async def query_timeseries(ctx, a):
    series = await ctx.series.load(a.id)
    rows = statistics.window(series.points, a.start, a.end)
    return dict(
        series=series.identity(),
        rows_in_range=len(rows),
        returned=min(len(rows), a.limit),
        truncated=len(rows) > a.limit,
        observations=Data([list(r) for r in rows[-a.limit :]], series.providers),
    )


class AnalyzeSeries(Arguments):
    id: SeriesId
    start: Day | None = Field(
        None,
        description="Start of the sample for the distribution. Default: the whole history",
    )
    end: Day | None = None
    seasonal_years: int = Field(5, ge=2, le=20)


@tool(
    "Statistics of one series: latest value, previous and year-ago change, comparison with the same calendar date in prior years, distribution with percentile and z-score, "
    "and realized volatility for market prices.",
    AnalyzeSeries,
)
async def analyze_series(ctx, a):
    series = await ctx.series.load(a.id)
    points = statistics.window(series.points, a.start, a.end)
    result = dict(
        changes=statistics.changes(points, series.frequency),
        distribution=statistics.distribution(points),
        seasonal=statistics.seasonal(
            statistics.window(series.points, None, a.end),
            series.frequency,
            a.seasonal_years,
        )
        if not series.market
        else None,
    )
    if series.market:
        chain = [p for p in series.chain if (not a.end or p[0] <= a.end)]
        volatility = {}
        for days in (20, 60, 252):
            _, columns, _ = statistics.aligned_changes(
                {"x": chain[-days - 1 :]}, "return"
            )
            returns = [v for _, v in columns["x"]]
            periods = 365 if series.timezone == "every UTC day" else 252
            volatility[f"{days}_returns"] = dict(
                percent=statistics.realized_volatility(returns, periods),
                returns=len(returns),
                annualization=periods,
            )
        result["realized_volatility"] = volatility
    return dict(
        series=series.identity(),
        sample=dict(start=a.start, end=a.end),
        analysis=Data(result, series.providers),
    )


class CompareSeries(Arguments):
    ids: list[SeriesId] = Field(min_length=2, max_length=8)
    days: int = Field(
        90, ge=10, le=7300, description="Calendar days ending at the last common date"
    )
    end: Day | None = None
    transform: Literal["auto", "return", "change", "level"] = Field(
        "auto",
        description="auto: percentage returns for market prices, differences for everything else",
    )


@tool(
    "Correlation of 2 to 8 series over one window on aligned dates. Changes are taken between consecutive dates that every series observed; futures use roll-adjusted returns. "
    "Reports the aligned dates, sample size, method and each series' own statistics.",
    CompareSeries,
    timeout=100,
)
async def compare_series(ctx, a):
    if len(set(a.ids)) != len(a.ids):
        raise ToolError("invalid", "Each series must be different")
    loaded = await ctx.series.load_all(a.ids)
    transforms = {
        s.id: ("return" if s.market else "change")
        if a.transform == "auto"
        else a.transform
        for s in loaded
    }
    sources = {
        s.id: s.chain
        if s.market and transforms[s.id] == "return"
        else [(d, v, 0) for d, v in s.points]
        for s in loaded
    }
    limits = [
        max((p[0][:10] for p in rows if p[1] is not None), default=None)
        for rows in sources.values()
    ]
    if None in limits:
        raise ToolError("unavailable", "One of the series has no observations")
    end = min([*limits, *([a.end] if a.end else [])])
    start = (date.fromisoformat(end) - timedelta(days=a.days)).isoformat()
    windowed = {
        name: [p for p in rows if start <= p[0][:10] <= end]
        for name, rows in sources.items()
    }
    used, columns, common = statistics.aligned_changes(windowed, transforms)
    if len(used) < 3:
        raise ToolError(
            "unavailable",
            f"Only {len(used)} aligned observations between {start} and {end}",
        )
    providers = {p for s in loaded for p in s.providers}
    stats = {}
    for s in loaded:
        values = [v for _, v in columns[s.id]]
        stats[s.id] = dict(
            mean=fmean(values),
            standard_deviation=stdev(values),
            cumulative_return_percent=100 * (prod(1 + v for v in values) - 1)
            if transforms[s.id] == "return"
            else None,
        )
    return dict(
        series=[dict(s.identity(), transform=transforms[s.id]) for s in loaded],
        window=dict(
            start=start,
            end=end,
            calendar_days=a.days,
            common_dates=len(common),
            first_common_date=common[0],
            last_common_date=common[-1],
            aligned_observations=len(used),
            observations_per_series={
                name: len([p for p in rows if p[1] is not None])
                for name, rows in windowed.items()
            },
        ),
        results=Data(
            dict(correlations=statistics.correlations(columns), statistics=stats),
            tuple(providers),
        ),
        method="Pearson and Spearman correlation of changes between consecutive common dates, so a weekend move of a 24/7 market is one change matched with the next session of the others. "
        "Closing times differ between markets. Correlation is not causation.",
    )


class ChartSeries(Arguments):
    id: SeriesId
    label: str | None = Field(None, max_length=80)
    axis: Literal["left", "right"] = "left"


class CreateChart(Arguments):
    title: str = Field(max_length=140)
    series: list[ChartSeries] = Field(min_length=1, max_length=6)
    kind: Literal["timeseries", "seasonality", "histogram", "scatter"] = Field(
        "timeseries",
        description="scatter plots the second series against the first; seasonality overlays calendar years of one series",
    )
    start: Day | None = None
    end: Day | None = None
    rebase: bool = Field(
        False,
        description="Rebase each series to 100 at the start, to compare performance",
    )


@tool(
    "Draw an interactive chart of stored series for the user. The chart uses stored data; you receive only a summary. Use it when a picture helps.",
    CreateChart,
)
async def create_chart(ctx, a):
    if a.kind == "scatter" and len(a.series) != 2:
        raise ToolError("invalid", "A scatter chart needs exactly two series")
    if a.kind in ("seasonality", "histogram") and len(a.series) != 1:
        raise ToolError("invalid", f"A {a.kind} chart needs exactly one series")
    loaded = await ctx.series.load_all([s.id for s in a.series])
    datasets, rows, summary = {}, [], []
    for index, (wanted, series) in enumerate(zip(a.series, loaded)):
        points = [(d, v) for d, v in statistics.window(series.points, a.start, a.end)]
        if not any(v is not None for _, v in points):
            raise ToolError(
                "unavailable", f"{series.id} has no observations in this range"
            )
        key = f"inline:{index}"
        base = next(v for _, v in points if v is not None)
        if a.rebase and base <= 0:
            raise ToolError(
                "invalid", f"{series.id} starts at {base}, so it cannot be rebased"
            )
        values = [
            None if v is None else 100 * v / base if a.rebase else v for _, v in points
        ]
        datasets[key] = Data(
            dict(
                kind="series",
                meta=dict(
                    id=key,
                    title=wanted.label or series.title,
                    source=series.source,
                    unit="index, start = 100" if a.rebase else series.unit or "",
                    frequency=series.frequency,
                    timeBasis="observation date",
                    notes=[series.basis],
                ),
                time=[
                    int(
                        datetime.fromisoformat(d[:10] + "T00:00:00+00:00").timestamp()
                        * 1000
                    )
                    for d, _ in points
                ],
                value=values,
            ),
            series.providers,
        )
        rows.append(
            dict(
                id=f"s{index}",
                dataset=key,
                label=wanted.label or series.title,
                axis=wanted.axis,
            )
        )
        summary.append(
            dict(
                id=series.id,
                title=series.title,
                unit=series.unit,
                observations=len(points),
                first=points[0][0],
                latest=points[-1][0],
            )
        )
    return dict(
        chart=dict(title=a.title, kind=a.kind, series=rows, datasets=datasets),
        plotted=Data(summary, ()),
    )
