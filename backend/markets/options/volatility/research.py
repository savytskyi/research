"""Cross-market volatility monitor and instrument history for the Research UI."""

from bisect import bisect_right
from collections import defaultdict
from contextlib import nullcontext
from datetime import date, timedelta

from backend.common.common import read_json
from backend.markets.equities.volatility_history import equity_iv_series
from backend.markets.pricing.contracts import settlement_history

from . import metrics
from .collection import STATE
from .service import (
    LOOKBACKS,
    equity_closes,
    equity_closes_many,
    summarize,
    term_structure,
    window_start,
)
from .sessions import DAY, Sessions
from .universe import Target, universe

RV_WARMUP = 120 * DAY
NAMES = {
    "CL": "WTI crude oil",
    "NG": "Henry Hub natural gas",
    "GC": "Gold",
    "ES": "E-mini S&P 500",
    "BTC": "Bitcoin",
    "ETH": "Ether",
    "cboe-vix": "Cboe Volatility Index",
    "cboe-ovx": "Cboe Crude Oil ETF Volatility Index",
}


def instrument(target, *, collection_status=None):
    spec = target.spec or {}
    identifier = target.underlying.id
    return dict(
        key=target.key,
        id=identifier,
        kind=target.underlying.kind,
        symbol=spec.get("symbol")
        or (target.item.symbol if target.item else identifier),
        name=spec.get("name")
        or (target.item.name if target.item else NAMES.get(identifier, identifier)),
        sources=target.sources,
        venue=target.item.venue if target.item else None,
        **({"collection_status": collection_status} if collection_status else {}),
    )


def inactive_status(target, active, now):
    if target.retirement(now):
        return "retired"
    if target.key not in active:
        return "disabled"
    return None


def display_name(target):
    row = instrument(target)
    return f"{row['symbol']} {row['name']} {row['key']}".casefold()


def archived_targets(service, existing):
    for underlying, symbol in service.daily.archived_instruments().items():
        key = f"{underlying.kind}:{underlying.id}"
        if key in existing:
            continue
        if not symbol and underlying.id.startswith("cboe-"):
            symbol = underlying.id.removeprefix("cboe-").upper()
        calendar = "CMES" if underlying.kind == "future" else "XNYS"
        yield key, Target(underlying, Sessions(calendar), (), spec={"symbol": symbol})


def has_listed_prices(target):
    return target.item and target.underlying.id not in {"cboe-vix", "cboe-ovx"}


def listed_prices(target, data):
    source = data["price_source"]
    if source:
        source["currency"] = (
            "index" if target.item.kind == "index" else target.item.currency
        )
    return data["closes"], source, True


def price_history(root, service, target, first, last, now, *, chart=False):
    """Use one archived price series. Rolled settlements are chart levels only."""
    warmup = window_start(first, 3) if chart else last - RV_WARMUP
    if has_listed_prices(target):
        return listed_prices(
            target,
            equity_closes(service.equity.store, target.item, warmup, last, now),
        )
    if target.underlying.kind == "crypto":
        db = service.daily.db.storage.database("deribit")
        if db.path.is_file():
            with db.read() as con:
                rows = con.execute(
                    "SELECT day, close FROM deribit_option_spot_daily "
                    "WHERE asset = ? AND day BETWEEN ? AND ? ORDER BY day",
                    [target.underlying.id, warmup, last],
                ).fetchall()
            # The options archive stores completed Kraken spot closes. Trailing
            # RV is descriptive; this price archive does not record editions.
            return (
                dict(rows),
                dict(provider="kraken", basis="archived spot close", currency="USD"),
                True,
            )
    if chart and target.underlying.kind == "future":
        rows = settlement_history(root, target.underlying.id, rank=1)
        return (
            {
                date.fromisoformat(row["date"]): row["settlement"]
                for row in rows
                if first.isoformat() <= row["date"] <= last.isoformat()
            },
            dict(provider="ibkr", basis="rolling front settlement", currency="USD"),
            False,
        )
    return {}, None, False


def primary(summaries, native):
    # Prefer the most recent print, then a documented 30-day measure and fuller
    # coverage. Never stitch methodologies together to produce a longer window.
    eligible = [
        item
        for item in summaries
        if item["series"].kind != "realized"
        and (
            item["series"].tenor_days == 30
            or item["series"] == native
            or item["series"].kind == "volatility_index"
        )
    ]
    return max(
        eligible,
        key=lambda row: (
            row["last"] or row["requested_from"] - DAY,
            row["series"].tenor_days == 30,
            row["observations"],
            row["series"] == native,
        ),
        default=None,
    )


def summary_for(series, rows, target, now, lookback, closes):
    result = summarize(series, rows, target.sessions, now, lookback, closes=closes)
    day = result["last"]
    dates = target.sessions.dates(
        result["requested_from"] - 14 * DAY, result["expected"]
    )
    previous = dict(zip(dates[1:], dates))
    before = next(
        (row.close for row in rows if row.session_date == previous.get(day)), None
    )
    observation = next((row for row in reversed(rows) if row.session_date == day), None)
    return dict(
        result,
        change=result["iv"] - before
        if observation is not None and before is not None
        else None,
        available_at=observation.available_at if observation else None,
        provenance=observation.provenance if observation else None,
    )


def evaluate(
    root, service, target, histories, now, lookback, *, chart=False, prices=None
):
    expected = target.sessions.latest(now)
    first = window_start(expected, LOOKBACKS[lookback])
    closes, source, comparable = (
        prices
        if prices is not None
        else price_history(root, service, target, first, expected, now, chart=chart)
    )
    summaries = [
        summary_for(
            series,
            rows,
            target,
            now,
            lookback,
            closes if comparable and closes else None,
        )
        for series, rows in histories.items()
    ]
    native = equity_iv_series(target.item) if target.item else None
    return primary(summaries, native), summaries, closes, source, comparable


def monitor(root, service, catalog, now, lookback, query=""):
    targets = universe(root, catalog, now=now)
    active = set(targets)
    archive = {}
    terms = query.casefold().split()
    if terms:
        available = universe(root, catalog, selection="available")
        archive = dict(archived_targets(service, {}))
        available = {**archive, **available}
        targets = {
            key: target
            for key, target in available.items()
            if all(word in display_name(target) for word in terms)
        }
    windows = {
        key: (window_start(end, LOOKBACKS[lookback]), end)
        for key, target in targets.items()
        for end in [target.sessions.latest(now)]
    }
    # One query per table, and one database at a time: a lease held while waiting for
    # the next database could block scheduled writes and other pages.
    spans = {
        target.underlying: (first - 14 * DAY, end)
        for key, target in targets.items()
        for first, end in [windows[key]]
    }
    histories = service.daily.monitor_histories(spans, as_of=now)
    native = {
        target.underlying: series
        for target in targets.values()
        if target.item and (series := equity_iv_series(target.item))
    }
    listed = {
        key: target for key, target in targets.items() if has_listed_prices(target)
    }
    equity = service.equity.store.db
    with equity.read() if equity.path.is_file() else nullcontext():
        rows = service.equity.volatility_histories(
            {series: spans[underlying] for underlying, series in native.items()},
            as_of=now,
        )
        for underlying, series in native.items():
            histories[underlying][series] = rows[series]
        closes = equity_closes_many(
            service.equity.store,
            [
                (target.item, windows[key][1] - RV_WARMUP, windows[key][1])
                for key, target in listed.items()
            ],
            now,
        )
    prices = {
        key: listed_prices(target, data)
        for (key, target), data in zip(listed.items(), closes, strict=True)
    }
    for key, target in targets.items():
        if target.underlying.kind == "crypto":
            prices[key] = price_history(root, service, target, *windows[key], now)
    status = read_json(root / STATE, {}) or {}
    rows = []
    for key, target in targets.items():
        selected, summaries, *_ = evaluate(
            root,
            service,
            target,
            histories[target.underlying],
            now,
            lookback,
            prices=prices.get(key, ({}, None, False)),
        )
        if (
            key not in active
            and key not in archive
            and (not selected or not selected["last"])
        ):
            continue
        rv = next((row["realized"] for row in summaries if row["realized"]), None)
        if rv is None or rv["value"] is None:
            measured = max(
                (
                    row
                    for row in summaries
                    if row["series"].kind == "realized"
                    and row["series"].tenor_days == 30
                    and row["last"] is not None
                ),
                key=lambda row: row["last"],
                default=None,
            )
            if measured:
                rv = dict(
                    value=measured["iv"],
                    end=measured["last"],
                    series=measured["series"],
                )
        rows.append(
            dict(
                instrument(
                    target, collection_status=inactive_status(target, active, now)
                ),
                summary=selected,
                realized=rv,
                expected=windows[key][1],
                collection=status.get("instruments", {}).get(key)
                if key in active
                else None,
            )
        )
    return dict(lookback=lookback, lookbacks=list(LOOKBACKS), rows=rows)


def history_points(rows, target, first, end, lookback, now):
    """Show ranks only when every required edition was available at the time."""
    editions = defaultdict(list)
    for row in rows:
        editions[row.session_date].append(row)
    visible = [day for day in editions if first <= day <= end]
    if not visible:
        return []
    plot_start, plot_end = min(visible), max(visible)
    available = {
        day: [row.available_at for row in versions]
        for day, versions in editions.items()
    }

    def as_of(session, cutoff):
        index = bisect_right(available.get(session, ()), cutoff)
        return editions[session][index - 1] if index else None

    dates = target.sessions.dates(window_start(first, LOOKBACKS[lookback]), end)
    start_index = 0
    points = []
    for position, day in enumerate(dates):
        if day < plot_start:
            continue
        if day > plot_end:
            break
        versions = editions.get(day)
        rank = percentile = None
        if versions:
            start = window_start(day, LOOKBACKS[lookback])
            while dates[start_index] < start:
                start_index += 1
            cutoff = min(
                now,
                target.sessions.bounds(day)[1]
                + timedelta(minutes=target.sessions.grace_minutes),
            )
            sample = [
                as_of(session, cutoff) for session in dates[start_index : position + 1]
            ]
            if all(item is not None for item in sample):
                ranks = metrics.rank_and_percentile(
                    [(item.session_date, item.close) for item in sample],
                    as_of=day,
                    min_observations=2,
                )
                rank, percentile = ranks["rank"], ranks["percentile"]
        points.append((day, versions[-1].close if versions else None, rank, percentile))
    included = {point[0] for point in points}
    points.extend(
        (day, rows[-1].close, None, None)
        for day, rows in editions.items()
        if first <= day <= end and day not in included
    )
    return sorted(points)


def detail(root, service, target, now, lookback, *, collection_status=None):
    end = target.sessions.latest(now)
    first = window_start(end, LOOKBACKS[lookback])
    start = window_start(first, LOOKBACKS[lookback])
    editions = {}
    if service.daily.db.path.is_file():
        with service.daily.db.read():
            editions = {
                series: service.daily.volatility_history(
                    series, start=start, end=end, as_of=now, editions=True
                )
                for series in service.daily.series(target.underlying)
            }
    native = equity_iv_series(target.item) if target.item else None
    if native:
        editions[native] = service.equity.volatility_history(
            native, start=start, end=end, as_of=now
        )
    histories = {
        series: list({row.session_date: row for row in rows}.values())
        for series, rows in editions.items()
    }
    selected, summaries, closes, source, comparable = evaluate(
        root, service, target, histories, now, lookback, chart=True
    )
    chart_series = [
        dict(
            summary=row,
            points=history_points(
                editions[row["series"]], target, first, end, lookback, now
            ),
        )
        for row in summaries
        if any(first <= point.session_date <= end for point in editions[row["series"]])
    ]
    # Keep one coherent curve per latest series capture, including a stale curve
    # if it is the most recent one actually available.
    captures = defaultdict(list)
    for series, rows in histories.items():
        if (
            series.kind == "implied"
            and series.tenor_days
            and rows
            and rows[-1].session_date >= first
        ):
            captures[series.provider, series.method, series.reference].extend(rows[-1:])
    curves = [
        curve
        for points in captures.values()
        for curve in term_structure(
            points, session=max(row.session_date for row in points), as_of=now
        )
    ]
    sessions = target.sessions.dates(first - 120 * DAY, end)
    previous = dict(zip(sessions[1:], sessions))
    recorded_rv = next(
        (
            histories[row["series"]]
            for row in sorted(
                summaries, key=lambda row: row["observations"], reverse=True
            )
            if row["series"].kind == "realized"
            and row["series"].tenor_days == 30
            and row["observations"]
        ),
        [],
    )
    rv_source = (
        source if comparable else (recorded_rv[-1].series if recorded_rv else None)
    )
    if comparable:
        realized = [
            (
                day,
                metrics.realized_volatility(
                    [(d, closes.get(d)) for d in sessions[i - 30 : i + 1]],
                    30,
                    trading_days=target.sessions.annual_sessions,
                    previous=previous.__getitem__,
                )["value"],
            )
            for i, day in enumerate(sessions)
            if i >= 30 and day >= first
        ]
        realized = [
            (day, value / 100 if value is not None else None) for day, value in realized
        ]
    else:
        realized = [
            (row.session_date, row.close)
            for row in recorded_rv
            if row.session_date >= first
        ]
    return dict(
        instrument=instrument(target, collection_status=collection_status),
        primary=selected["series"] if selected else None,
        lookback=lookback,
        lookbacks=list(LOOKBACKS),
        series=chart_series,
        realized=realized,
        realized_source=rv_source,
        prices=sorted((day, close) for day, close in closes.items() if day >= first),
        price_source=source,
        term_structure=curves,
    )
