"""Verified feature histories for weekly oil and natural gas comparisons."""

from collections import defaultdict
from datetime import date, timedelta
from statistics import stdev

from backend.analytics.asof import wngsr_archive

import backend.storage as storage
from backend.markets.energy.db import Connection
from backend.markets.pricing import (
    bar_editions,
    cme_calendar,
    contract_editions,
    futures_history,
)

from . import data
from backend.common.common import finite_float

LOOKBACK = timedelta(days=1095)
FEATURES = {
    "CL": {
        "inventory": ("Weekly crude inventory change", "million barrels"),
        "seasonal": ("Crude stocks vs 5-year seasonal average", "million barrels"),
        "curve": ("Front minus second futures close", "USD/barrel"),
        "positioning": ("Managed-money net futures position", "contracts"),
        "volatility": ("20-session realized futures volatility", "%"),
    },
    "NG": {
        "inventory": ("Weekly working gas storage change", "Bcf"),
        "seasonal": ("Working gas storage vs 5-year seasonal average", "Bcf"),
        "curve": ("Front minus second futures close", "USD/MMBtu"),
        "volatility": ("20-session realized futures volatility", "%"),
    },
}


def point(period, available, value, basis):
    return dict(period=period, available=available, value=value, basis=basis)


def inventory_features(releases, market, features, first, end):
    by_period = {row["period"]: row for row in releases}
    result = {key: {} for key in ("inventory", "seasonal") if key in features}
    levels = releases
    if "seasonal" in result and market == "NG":
        levels = []
        for row in releases:
            edition = row["edition"]
            level = edition.get("fields", {}).get("level")
            if (
                (level is None or level["publication_date"] > row["date"])
                and row["verified"]
                and edition.get("actual_quality") == "first_release"
                and (captured := finite_float(edition.get("actual_level"))) is not None
            ):
                # The event store attaches both values in the same capture.
                levels.append(dict(row, actual=captured))
            elif level is not None:
                # A later level can be a comparator for future release dates.
                levels.append(
                    dict(row, actual=level["value"], date=level["publication_date"])
                )
    level_by_period = {row["period"]: row for row in levels}
    for row in releases:
        period, day = row["period"], row["date"]
        if not first <= day <= end:
            continue
        if "inventory" in result:
            previous = by_period.get(
                str(date.fromisoformat(period) - timedelta(days=7))
            )
            if market == "NG":
                value = row["actual"]
            elif (
                previous
                and previous["date"] < day
                and data.comparable(previous["period"], period)
            ):
                value = row["actual"] - previous["actual"]
            else:
                value = None
            if value is not None:
                result["inventory"][period] = point(period, day, value, row["basis"])
        if "seasonal" not in result:
            continue
        published = (
            wngsr_archive.seasonal_observation(row["edition"].get("fields", {}), by=day)
            if market == "NG"
            else None
        )
        if published is not None:
            result["seasonal"][period] = point(
                period,
                published["publication_date"],
                published["value"],
                row["basis"] + " · Published comparison",
            )
        elif (level := level_by_period.get(period)) is not None and level[
            "date"
        ] <= day:
            seasonal = data.seasonal_level(level, levels)
            if seasonal["available"]:
                result["seasonal"][period] = point(
                    period, level["date"], seasonal["deviation"], row["basis"]
                )
    return result


def curve_points(root, market, first, end):
    from backend.markets.pricing.contracts import source_config

    config = source_config(root)
    spec = next(
        (
            source["products"].get(market)
            for source in config["sources"]
            if source["id"] == "ibkr"
        ),
        None,
    )
    db = storage.for_root(root).database("ibkr")
    if not spec or not db.path.exists():
        return []
    with db.read() as con:
        history = contract_editions.ContractHistory(
            contract_editions.read(
                Connection(con), market, spec, require_last_trade=True
            )
        )
        editions = bar_editions.read(con, market, first=first, last=end)
    bars = defaultdict(dict)
    for (cid, day), versions in editions.items():
        bars[day][cid] = versions
    identity_days = {availability_day(at) for at in history.changes}
    points = []
    for day, contracts_on_day in sorted(bars.items()):
        if not cme_calendar.is_session(date.fromisoformat(day)):
            continue
        previous = None
        for at in sorted(edition_dates(contracts_on_day.values()) | identity_days):
            if at < day:
                continue
            if at > end:
                break
            cutoff = bar_editions.day_cutoff(at)
            contracts = history.at(cutoff)
            by_month = {contract["delivery_month"]: contract for contract in contracts}
            ranked, reason = futures_history.ranked_legs(contracts, by_month, day, 2)
            closes = None
            if not reason:
                legs = [
                    bar_editions.known(
                        contracts_on_day.get(contract["con_id"], ()),
                        cutoff,
                        inclusive=False,
                    )
                    for contract in ranked
                ]
                if all(row and row[-1] is not None for row in legs):
                    closes = legs
            if closes != previous:
                value = closes[0][-1] - closes[1][-1] if closes else None
                points.append(point(day, at, value, "Dated IBKR futures bars"))
                previous = closes
    return points


def availability_day(at):
    return str(at.astimezone(data.NY).date())


def edition_dates(series):
    return {availability_day(at) for versions in series for at, *_ in versions}


def volatility_points(prices):
    window = 20
    points = []
    bars = defaultdict(list)
    for (_, day), versions in prices.versions.items():
        bars[day].append(versions)
    identity_days = (
        {availability_day(at) for at in prices.identities.changes}
        if prices.identities
        else set()
    )
    for i, day in enumerate(prices.sessions[window:], start=window):
        entry = i - window
        legs = [
            versions
            for session in prices.sessions[entry : i + 1]
            for versions in bars[session]
        ]
        previous = None
        for at in sorted(edition_dates(legs) | identity_days):
            if at < day:
                continue
            returns = prices.returns(entry, i, bar_editions.day_cutoff(at))
            value = (
                stdev(returns) * 252**0.5 * 100
                if all(ret is not None for ret in returns)
                else None
            )
            if value != previous:
                points.append(point(day, at, value, "Dated IBKR futures bars"))
                previous = value
    return points


def positioning_points(root, first, end):
    from backend.analytics.trading_signals.store import Store

    try:
        store = Store(root, readonly=True)
    except FileNotFoundError:
        return []
    # Include the following UTC date for late New York captures.
    after_end = str(date.fromisoformat(end) + timedelta(days=2))
    points = {}
    for row in store.captured_snapshots(first, after_end):
        captured = data.ny_day(row["captured_at"])
        metric = store.snapshot(row)["metrics"].get("pos.mm_net", {})
        vintage = metric.get("vintage") or {}
        stamps = [
            metric.get("available_at"),
            vintage.get("revision_first_seen_at"),
            vintage.get("downloaded_at"),
        ]
        try:
            if any(
                data.timestamp(s) > data.timestamp(row["captured_at"])
                for s in stamps
                if s
            ):
                continue
        except ValueError:
            continue
        value = finite_float(metric.get("value"))
        period = metric.get("period")
        if (
            value is not None
            and isinstance(period, str)
            and period <= captured <= end
            and metric.get("source_status") == "current"
        ):
            # Release cutoffs exclude the whole New York day. Keep the final
            # capture for each report on each day, including later corrections.
            at = data.timestamp(row["captured_at"])
            key = period, captured
            if key not in points or at > points[key][0]:
                points[key] = (at, {value})
            elif at == points[key][0]:
                points[key][1].add(value)
    return [
        point(
            period,
            day,
            next(iter(values)) if len(values) == 1 else None,
            "Captured CFTC positioning",
        )
        for (period, day), (_, values) in sorted(points.items())
    ]


def load(root, market, features, start, end, prices):
    first = str(date.fromisoformat(start) - LOOKBACK)
    market_first = str(date.fromisoformat(first) - timedelta(days=10))
    indicator = "crude" if market == "CL" else "gas"
    releases = data.eia_releases(root, indicator, False, end=end)
    market_points = {}
    if "curve" in features:
        market_points["curve"] = curve_points(root, market, market_first, end)
    if "volatility" in features:
        market_points["volatility"] = volatility_points(prices)
    if "positioning" in features:
        market_points["positioning"] = positioning_points(root, market_first, end)
    return dict(
        releases=releases,
        inventory=inventory_features(releases, market, features, first, end),
        market=market_points,
    )
