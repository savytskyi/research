"""Align earnings releases with regular trading sessions and observed option prices."""

from bisect import bisect_left
from collections import defaultdict
from datetime import UTC, date, datetime
import json
from statistics import fmean

from backend.common.reaction_stats import summarize

from .catalog import research_config
from .earnings import DAY, NY, issuer_events, result_rows
from .market import SECTORS, change
from .providers import Window
from .fundamentals import next_earnings, period_at, read_actions
from .sessions import US_LISTINGS, latest_daily_session, regular_hours
from .volatility import analytics, exchange_days, history

HORIZONS = (1, 3, 5, 10, 20)


def event_sessions(day, timing, sessions):
    first = bisect_left(sessions, day)
    if first < len(sessions) and sessions[first] == day:
        if timing not in ("before_market", "after_market"):
            return None
        first += timing == "after_market"
    return first if 2 <= first < len(sessions) else None


def returns(series, sessions, index, complete):
    before, prior = sessions[index - 1], sessions[index - 2]
    base = series.get(before)
    return dict(
        previous=change(base, series.get(prior)),
        **{
            str(n): change(series.get(sessions[index + n - 1]), base)
            if index + n <= len(sessions) and sessions[index + n - 1] <= complete
            else None
            for n in HORIZONS
        },
    )


def expected_move(snapshot, react):
    """Match a standard, fresh call/put pair at the nearest observed strike."""
    spot = snapshot["underlying_price"]
    if not spot or spot <= 0 or snapshot["underlying_status"] != "real-time":
        return None
    pairs = defaultdict(dict)
    for row in snapshot["rows"]:
        bid, ask = row["bid"], row["ask"]
        if (
            row["status"] != "real-time"
            or row["multiplier"] != 100
            or row["expiry"] < react
            or bid is None
            or ask is None
            or not 0 < bid <= ask
        ):
            continue
        key = (row["expiry"], row["strike"], row["trading_class"], row["exchange"])
        pairs[key][row["right"]] = (bid + ask) / 2
    valid = [
        key
        for key, pair in pairs.items()
        if pair.keys() == {"C", "P"} and abs(key[1] / spot - 1) <= 0.03
    ]
    if not valid:
        return None
    expiry, strike, *contract = min(
        valid, key=lambda key: (key[0], abs(key[1] - spot), *key[1:])
    )
    legs = pairs[expiry, strike, *contract]
    return dict(
        percent=100 * sum(legs.values()) / spot,
        expiry=str(expiry),
        strike=strike,
        snapshot=snapshot["captured_at"].isoformat(),
    )


def observed_move(con, item, sessions, index, now):
    from .options_api import snapshot

    if "ibkr" not in item.references:
        return None
    before, first = sessions[index - 1], sessions[index]
    earliest = sessions[max(0, index - 3)]
    start, _ = regular_hours(item, earliest)
    _, end = regular_hours(item, before)
    if start >= now:
        return None
    rows = con.execute(
        """
        SELECT captured_at FROM equity_option_snapshots
        WHERE instrument_id = ? AND captured_at BETWEEN ? AND ? AND underlying_con_id = ?
            AND underlying_status = 'real-time'
        ORDER BY captured_at DESC LIMIT 10
    """,
        [item.id, start, min(end, now), int(item.references["ibkr"].value)],
    ).fetchall()
    for (timestamp,) in rows:
        day = timestamp.astimezone(NY).date()
        if day not in sessions[max(0, index - 3) : index]:
            continue
        candidate = snapshot(con, item.id, timestamp)
        if candidate and (move := expected_move(candidate, first)):
            return move
    return None


def price_series(con, keys):
    rows = con.execute(
        """
        SELECT instrument_id, provider, reference, session, session_date, close
        FROM equity_latest_bars
        WHERE instrument_id IN (SELECT unnest(?)) AND interval = '1d'
          AND basis = 'split_adjusted' AND origin = 'historical' AND close > 0
    """,
        [keys],
    ).fetchall()
    prices = defaultdict(lambda: defaultdict(dict))
    for key, provider, ref, session, day, close in rows:
        prices[key][provider, ref, session][day] = close
    return prices


def results_for(series, sessions, index, complete):
    # Pick a single provider series per event. Compare matching exchange sessions.
    candidates = []
    for (provider, ref, calendar), close in series.items():
        observed = returns(close, sessions, index, complete)
        if any(value is not None for value in observed.values()):
            candidates.append((observed, provider, ref, calendar))
    if not candidates:
        return None
    values, provider, *_ = max(
        candidates,
        key=lambda row: (
            row[0]["1"] is not None,
            sum(value is not None for value in row[0].values()),
            row[1] == "ibkr",
            row[1] == "fmp",
            row[2:],
        ),
    )
    return dict(values, provider=provider)


def volatility_for(points, before, first):
    pre, post = points.get(str(before)), points.get(str(first))
    crush = post["iv"] - pre["iv"] if pre and post else None
    return dict(before=pre, after=post, change=crush)


def company_data(root, catalog, store, key, now, refresh=None):
    item = catalog[key]
    today = now.astimezone(NY).date()
    issuer = issuer_events(root).get(key, {})
    config = research_config(root / "config").get(key, {})
    result = dict(
        id=key,
        symbol=item.symbol,
        name=item.name,
        currency=item.currency,
        upcoming=None,
        rows=[],
        summary={"n": 0},
        expected=None,
    )
    if not store.db.path.exists():
        result["upcoming"] = next_earnings(config, [], today, issuer=issuer)
        return 200, result
    with store.db.read() as con:
        record = con.execute(
            "SELECT profile FROM equity_company_profiles WHERE instrument_id = ?", [key]
        ).fetchone()
        profile = json.loads(record[0]) if record else {}
        periods = [
            period
            for (details,) in con.execute(
                """
            SELECT details FROM equity_company_periods
            WHERE instrument_id = ? AND frequency = 'quarterly' ORDER BY period_end
        """,
                [key],
            ).fetchall()
            if (period := period_at(details)) is not None
        ]
        result.update(
            upcoming=next_earnings(
                {**profile, **config}, periods, today, issuer=issuer
            ),
            rows=result_rows(
                item, profile, periods, issuer, read_actions(con, key).get(key)
            ),
        )
        dated = [
            row
            for row in result["rows"]
            if row.get("date") and row["date"] <= str(today)
        ]
        first_day = min(
            (date.fromisoformat(row["date"]) for row in dated), default=today
        )
        sessions = list(exchange_days(first_day - 10 * DAY, today + 150 * DAY))
        anchors = {}
        for row in dated:
            day = date.fromisoformat(row["date"])
            index = event_sessions(day, row.get("session"), sessions)
            if index is not None:
                anchors[row["period_end"]] = index
        if not anchors and not result["upcoming"]:
            return 200, result
        benchmarks = {
            "SPY",
            *(
                symbol
                for symbol, sector in SECTORS.items()
                if sector == (profile.get("sector") or config.get("sector"))
            ),
        }
        bindings = {
            entry.symbol: entry.id
            for entry in catalog.values()
            if entry.symbol in benchmarks and entry.kind == "etf"
        }
        result["benchmarks"] = list(bindings)
        prices = price_series(con, [key, *bindings.values()]) if anchors else {}
        implied = history(con, catalog, [key]).get(key, [])
        _, iv = analytics(implied, [])
        points = {
            row["date"]: {
                field: row[field]
                for field in ("date", "iv", "iv_percentile", "iv_rank", "rank_count")
            }
            for row in iv
        }

        def move_at(index):
            return (
                observed_move(con, item, sessions, index, now)
                if item.venue in US_LISTINGS
                else None
            )

        for row in dated:
            row["analysis"] = None
            if (index := anchors.get(row["period_end"])) is None:
                continue
            before, first = sessions[index - 1], sessions[index]
            row["analysis"] = dict(
                before=str(before),
                first=str(first),
                expected=move_at(index),
                volatility=volatility_for(points, before, first),
            )
        if (event := result["upcoming"]) and event["status"] == "confirmed":
            index = event_sessions(
                date.fromisoformat(event["date"]), event.get("session"), sessions
            )
            if index is not None:
                result["expected"] = move_at(index)

    complete = latest_daily_session(now, completed=True)
    if refresh is not None:
        if refresh not in anchors:
            return 400, {
                "error": "Choose an earnings release with verified session timing"
            }
        index = anchors[refresh]
        begin = sessions[index - 2]
        stop = min(
            sessions[min(len(sessions) - 1, index + max(HORIZONS) - 1)], complete
        )
        if begin <= stop:
            result["price_status"] = fill_prices(
                root,
                store,
                item,
                bindings,
                catalog,
                prices,
                Window(begin, stop + DAY),
                now,
            )
            if result["price_status"] == "updated":
                with store.db.read() as con:
                    prices = price_series(con, [key, *bindings.values()])

    for row in dated:
        if row["analysis"] is None:
            continue
        index = anchors[row["period_end"]]
        row["analysis"]["stock"] = results_for(
            prices.get(key, {}), sessions, index, complete
        )
        row["analysis"]["benchmarks"] = {
            symbol: results_for(prices.get(identifier, {}), sessions, index, complete)
            for symbol, identifier in bindings.items()
        }
    moves = [
        stock["1"]
        for row in dated
        if (study := row["analysis"])
        and (stock := study["stock"])
        and stock["1"] is not None
    ]
    result["summary"] = dict(
        summarize(moves, {"min_sample": 2, "warn_sample": 10}),
        average_absolute=fmean(map(abs, moves)) if moves else None,
    )
    return 200, result


def fill_prices(root, store, item, bindings, catalog, prices, window, now):
    from .on_demand import refresh

    # Request one bounded event window per listing through the existing pacing,
    # broker contention and provider cooldown logic. No collection policies change.
    statuses = []
    for listing in (item, *(catalog[key] for key in bindings.values())):
        groups = prices.get(listing.id, {})
        best = max(
            groups.values(),
            key=lambda days: sum(window.start <= d < window.end for d in days),
            default={},
        )
        status = refresh(
            root,
            store,
            listing,
            "1d",
            window,
            [{"date": str(d)} for d in best],
            None,
            now,
        )
        statuses.append(status)
        if status in ("deferred", "unavailable"):
            break
    return next(
        (
            status
            for status in ("updated", "deferred", "unavailable", "recently checked")
            if status in statuses
        ),
        "current",
    )


def earnings_response(root, catalog, store, params, *, period_end=None):
    from .earnings import DAY, NY, calendar_data

    now = datetime.now(UTC)
    today = now.astimezone(NY).date()
    if key := params.get("id"):
        if key not in catalog or catalog[key].kind != "stock":
            return 404, {"error": "Company not found"}
        return company_data(root, catalog, store, key, now, period_end)
    try:
        start = date.fromisoformat(params.get("from", str(today - 45 * DAY)))
        end = date.fromisoformat(params.get("to", str(today + 75 * DAY)))
        if (
            not date(1994, 1, 1) <= start <= end <= today + 365 * DAY
            or end - start > 366 * DAY
        ):
            raise ValueError("unsupported span")
    except ValueError:
        return 400, {"error": "Choose a calendar date range of up to one year"}
    return 200, calendar_data(root, catalog, store, start, end, now)
