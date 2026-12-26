"""Publication, positioning, volatility, calendar and cross-market signals."""

from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from backend.analytics.asof.wpsr_archive import levels_by_code
from backend.analytics.positioning_research.data import load_cot
from backend.common.stats import midpoint_percentile
from backend.markets.energy.db import Database
from backend.markets.energy.pit import timestamp
from backend.markets.pricing.bar_editions import day_cutoff
import backend.storage as storage

from .. import data
from .model import EVENT, FEATURE, STATE, Observations, Param, Signal, Unavailable
from .timeline import (
    DAY,
    HOUR,
    NEW_YORK,
    SECOND,
    TIMEFRAMES,
    nanoseconds,
)

WEEKLY = 10 * DAY  # a weekly report stops describing the present after a missed release
PRODUCTS = {
    "crude": ("WCESTUS1", "crude_inventories", "million barrels, excluding SPR"),
    "gasoline": ("WGTSTUS1", "gasoline_inventories", "million barrels"),
    "distillate": ("WDISTUS1", "distillate_inventories", "million barrels"),
    "natural_gas": (None, "gas_storage_change", "Bcf, working gas"),
}
PRODUCT = Param("product", "crude", choices=tuple(PRODUCTS))
DATE_LEVEL = (
    "The day after the archived publication date, at New York midnight. "
    "The archive verifies a day, not a minute."
)


def reports(history, product):
    """[(period, available ns, change)] from original dated EIA editions."""

    def load():
        code = PRODUCTS[product][0]
        if code is None:
            rows = data.eia_releases(history.root, "gas", False)
            return [
                (row["period"], nanoseconds(day_cutoff(row["date"])), row["actual"])
                for row in rows
            ]
        db = Database(history.root)
        if not db.exists():
            return []
        rows, previous = [], None
        for period, published, value in levels_by_code(db, [code])[code]:
            week = datetime.fromisoformat(period)
            joined = previous and week - previous[0] == timedelta(days=7)
            if joined and product == "crude":
                joined = data.comparable(str(previous[0].date()), period)
            change = value - previous[1] if joined else np.nan
            rows.append((period, nanoseconds(day_cutoff(published)), change))
            previous = week, value
        return rows

    rows = history.cached(("eia", product), load)
    rows = [row for row in rows if row[1] <= history.as_of]
    if not rows:
        raise Unavailable(f"No verified EIA {product} editions by the cutoff")
    return rows


def published(rows, value=None, provenance=None):
    """Report rows valid until ten days pass without the next one."""
    period, available, values = zip(*rows)
    available = np.array(available, np.int64)
    return Observations(
        np.array([nanoseconds(day) for day in period], np.int64),
        available,
        np.array(values if value is None else value, float),
        expires=available + WEEKLY,
        coverage=[(int(at), int(at) + WEEKLY) for at in available],
        provenance=provenance or dict(source="EIA archived original editions"),
    )


def inventory_change(history, request):
    return published(reports(history, request.params["product"]))


def inventory_release(history, request):
    rows = reports(history, request.params["product"])
    return published(rows, np.ones(len(rows)))


def recent_inventory(history, request):
    """1 while a qualifying report is younger than the window, else 0."""
    p = request.params
    rows = reports(history, p["product"])
    moves = np.array([-row[2] if p["direction"] == "draw" else row[2] for row in rows])
    begin = np.array([row[1] for row in rows], np.int64)
    close = begin + p["hours"] * HOUR
    # Holiday weeks can put two reports inside one window, so each change of state
    # considers every report that is still young enough.
    times = np.unique(np.concatenate([begin, close]))
    state = np.zeros(len(times))
    for start, stop, move in zip(begin, close, moves):
        young = slice(*np.searchsorted(times, (start, stop)))
        if np.isnan(move):
            state[young] = np.where(state[young] == 1, 1, np.nan)
        elif move > p["minimum"]:
            state[young] = 1
    newest = begin[np.searchsorted(begin, times, "right") - 1]
    return Observations(
        times,
        times,
        state,
        expires=np.maximum(newest + WEEKLY, times),
        provenance=dict(source="EIA archived original editions"),
    )


def surprise(history, request):
    """Actual minus the consensus stored before release. Nothing is estimated."""
    product = request.params["product"]
    metric = PRODUCTS[product][1]
    db = Database(history.root, "events")
    found = (
        db.execute(
            """SELECT reference_period, released_at, actual_attached_at, expected_entered_at,
                actual, expected, expected_source, actual_quality
            FROM events JOIN event_metrics ON id=event_id
            WHERE metric=? AND status='released' AND expected IS NOT NULL
              AND expected_quality='pre_release' AND actual IS NOT NULL
            ORDER BY reference_period""",
            [metric],
        ).fetchall()
        if db.exists()
        else []
    )
    rows = []
    for period, released, attached, entered, actual, expected, _, quality in found:
        if not (released and attached and entered) or quality != "first_release":
            continue
        release = nanoseconds(timestamp(released))
        available = max(release, nanoseconds(timestamp(attached)))
        if nanoseconds(timestamp(entered)) < release and available <= history.as_of:
            rows.append((period, available, actual - expected))
    if not rows:
        raise Unavailable(
            f"No pre-release consensus is stored for {product}. "
            "Use the inventory change, which is not a surprise."
        )
    return published(
        rows, provenance=dict(source="Stored pre-release consensus and first release")
    )


def seasonal_stocks(history, request):
    rows = history.cached(
        "eia-seasonal", lambda: data.eia_observations(history.root, "crude", False)
    )
    rows = [
        (row["period"], nanoseconds(day_cutoff(row["date"])), row["value"])
        for row in rows
    ]
    rows = [row for row in rows if row[1] <= history.as_of]
    if not rows:
        raise Unavailable("No verified seasonal crude history by the cutoff")
    return published(rows)


def positioning(history, request):
    if history.strict:
        raise Unavailable(
            "CFTC history has reconstructed release dates. Choose reconstructed availability."
        )
    try:
        reports = [row for row in load_cot(history.root, "wti") if row["decision"]]
    except FileNotFoundError as error:
        raise Unavailable("No stored CFTC positioning") from error
    rows, previous = [], None
    for row in reports:
        net = row["mm"][0] - row["mm"][1]
        share = 100 * net / row["oi"]
        value = share
        if request.params["measure"] == "weekly_change":
            recent = previous and (
                datetime.fromisoformat(row["date"])
                - datetime.fromisoformat(previous[0])
            ) <= timedelta(days=9)
            value = net - previous[1] if recent else np.nan
        previous = row["date"], net
        at = nanoseconds(day_cutoff(row["available"]))
        if at <= history.as_of:
            rows.append((row["date"], at, value))
    if not rows:
        raise Unavailable("No CFTC positioning by the cutoff")
    return published(
        rows, provenance=dict(source="CFTC disaggregated futures, current vintage")
    )


VOLATILITY = {
    "futures:CL": ("future", "CL"),
    "futures:NG": ("future", "NG"),
    "futures:GC": ("future", "GC"),
    "depth:CME:ES": ("future", "ES"),
    "binance:spot:BTCUSDT": ("crypto", "BTC"),
}


def volatility_series(history, instrument, tenor):
    """First known edition per session of the single longest series. Methods are never mixed."""
    key = VOLATILITY.get(history.resolve(instrument))
    db = storage.for_root(history.root).database("options")
    if key is None or not db.path.exists():
        raise Unavailable(f"No stored implied volatility for {instrument}")
    with db.read() as con:
        rows = con.execute(
            """SELECT provider, method, reference, session_date, available_at, "close"
            FROM option_daily_volatility
            WHERE underlying_kind=? AND underlying_id=? AND tenor_days=?
              AND kind IN ('implied', 'volatility_index')
            QUALIFY row_number() OVER (PARTITION BY provider, method, reference, session_date
                ORDER BY available_at)=1
            ORDER BY session_date""",
            [*key, tenor],
        ).fetchall()
    series = defaultdict(list)
    for provider, method, reference, day, at, close in rows:
        known = nanoseconds(at)
        if known <= history.as_of:
            series[provider, method, reference].append((day.isoformat(), known, close))
    if not series:
        raise Unavailable(f"No {tenor}-day implied volatility for {instrument}")
    name = max(sorted(series), key=lambda item: len(series[item]))
    return name, series[name]


def implied_volatility(history, request):
    p = request.params
    name, rows = volatility_series(history, request.instrument, p["tenor_days"])
    session = np.array([nanoseconds(row[0]) for row in rows], np.int64)
    # A later session's value may arrive in a backfill after a newer one.
    closing = session + (
        DAY
        if "crypto" in VOLATILITY[history.resolve(request.instrument)]
        else 22 * HOUR
    )
    recorded = np.array([row[1] for row in rows], np.int64)
    available = np.maximum(closing, recorded) if history.strict else closing
    value = np.array([row[2] for row in rows], float)
    if p["measure"] == "percentile":
        level, value = value, np.full(len(rows), np.nan)
        first = np.searchsorted(session, session - 365 * DAY, "right")
        for i in range(len(rows)):
            window = level[first[i] : i + 1]
            if len(window) >= p["minimum_sessions"]:
                value[i] = midpoint_percentile(level[i], window.tolist())
        available = np.maximum.accumulate(available)
    return Observations(
        closing,
        available,
        value,
        expires=available + 5 * DAY,
        provenance=dict(zip(("source", "method", "reference"), name)),
    )


def calendar(history, request):
    """The New York calendar hour. It is known in advance and never missing."""
    start = request.start // HOUR * HOUR
    times = np.arange(start, request.end, HOUR, dtype=np.int64)
    field = request.params["field"]
    read = dict(
        month=lambda t: t.month,
        weekday=lambda t: t.isoweekday(),
        day_of_month=lambda t: t.day,
        day_of_year=lambda t: t.timetuple().tm_yday,
        hour=lambda t: t.hour,
    )[field]
    value = [
        read(datetime.fromtimestamp(t // SECOND, NEW_YORK)) for t in times.tolist()
    ]
    return Observations(
        times, times, np.array(value, float), expires=times + HOUR,
        provenance=dict(source="America/New_York calendar"),
    )  # fmt: skip


def price_spread(history, request):
    """Compare two markets on bars that closed at the same instant."""
    p = request.params
    if not p["other"]:
        raise Unavailable("Choose the other instrument")
    a, b = (
        history.bars(name, request.timeframe, request.start - 10 * DAY, request.end)
        for name in (request.instrument, p["other"])
    )
    ends, i, j = np.intersect1d(a.end, b.end, return_indices=True)
    if not len(ends):
        raise Unavailable("The two instruments have no simultaneous completed bars")
    left, right = a.close[i], b.close[j]
    positive = (left > 0) & (right > 0)
    known = np.maximum(a.available[i], b.available[j])
    return Observations(
        ends,
        known,
        np.where(positive, 10_000 * (left / np.where(positive, right, 1) - 1), np.nan),
        expires=np.maximum(np.minimum(a.expires[i], b.expires[j]), known),
        provenance=dict(source=a.provenance["source"], other=b.provenance["source"]),
    )


def register(registry):
    eia = dict(
        category="fundamental",
        dependencies=("eia",),
        availability=DATE_LEVEL,
        history="Archived WPSR editions from 2012 and gas storage editions from 2012",
    )
    units = "; ".join(f"{name}: {row[2]}" for name, row in PRODUCTS.items())
    for definition in (
        Signal("eia.inventory_change", FEATURE, description="Weekly change in the originally published stocks. This is a change, not a surprise. Petroleum changes compare two first-published levels, so they can differ from a headline that uses the revised prior week", evaluate=inventory_change, params=(PRODUCT,), unit=units, **eia),
        Signal("eia.inventory_release", EVENT, description="A weekly inventory report became usable", evaluate=inventory_release, params=(PRODUCT,), **eia),
        Signal("eia.recent_inventory", STATE, description="A report with a draw or build larger than the minimum became usable within the window", evaluate=recent_inventory, params=(PRODUCT, Param("direction", "draw", choices=("draw", "build")), Param("minimum", 0.0, "Smallest move in report units", minimum=0, maximum=1000), Param("hours", 48, "Window after the report became usable", minimum=1, maximum=168)), **eia),
        Signal("eia.crude_seasonal_deviation", FEATURE, description="Commercial crude stocks against the five-year seasonal average known at release", evaluate=seasonal_stocks, unit="million barrels", **dict(eia, category="seasonality")),
        Signal("eia.inventory_surprise", FEATURE, description="First released change minus the consensus stored before release", evaluate=surprise, params=(PRODUCT,), unit=units, **dict(eia, dependencies=("eia", "consensus"), availability="The later of publication and local receipt", history="Only releases with a consensus entered before publication")),
        Signal("cftc.managed_money", FEATURE, "positioning", "WTI managed money net position or its weekly change", positioning, params=(Param("measure", "net_share", "Net as % of open interest, or change in contracts", choices=("net_share", "weekly_change")),), instruments=("futures:CL",), unit="% or contracts", dependencies=("cot",), availability="Reconstructed release day, usable from the next New York midnight", history="Current-vintage reports from 2006. Reconstructed mode only"),
        Signal("volatility.implied", FEATURE, "volatility", "Constant-maturity implied volatility or its one-year percentile", implied_volatility, params=(Param("tenor_days", 30, minimum=1, maximum=365), Param("measure", "level", choices=("level", "percentile")), Param("minimum_sessions", 60, "Fewest sessions in a percentile", minimum=20, maximum=250)), instruments=tuple(VOLATILITY), unit="annualized volatility as stored, or 0-100", dependencies=("options",), availability="First recorded edition", history="One stored provider series per instrument and tenor"),
        Signal("calendar.field", FEATURE, "calendar", "New York month, weekday (Monday is 1), day or hour", calendar, params=(Param("field", "weekday", choices=("month", "weekday", "day_of_month", "day_of_year", "hour")),), dependencies=(), availability="Known in advance", history="Unlimited"),
        Signal("cross.price_spread", FEATURE, "cross-market", "Close against another instrument's simultaneous close, without currency conversion", price_spread, params=(Param("other", "", "Instrument ID"),), timeframes=tuple(TIMEFRAMES), unit="basis points", dependencies=("bars",), availability="The later close of the two bars"),
    ):  # fmt: skip
        registry.signal(definition)
