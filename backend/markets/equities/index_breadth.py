"""Read-only breadth of dated constituent proxies and published ETF cohorts."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from statistics import mean
from zoneinfo import ZoneInfo
import json

from .etfs import snapshot
from .market import INDICES, SECTORS, change
from .ownership import crosswalk, key
from .sessions import calendar, latest_daily_session
from .store import daily_bars

FUNDS = {"SPX": "SPY", "NDX": "QQQ", "INDU": "DIA", "RUT": "IWM"}
UNIVERSES = {symbol: INDICES[symbol] for symbol in FUNDS} | SECTORS
WINDOWS = (20, 50, 200)
HIGH_LOW = 252
OSCILLATOR_WARMUP = 39
NPORT = "SEC N-PORT"


def positive(value):
    return value is not None and isfinite(value) and value > 0


def fund_members(positions, listings, cusips):
    by_cusip, by_symbol = defaultdict(set), defaultdict(set)
    for item_id, item in listings.items():
        by_symbol[key(item.symbol)].add(item_id)
        if item_id in cusips:
            by_cusip[cusips[item_id]].add(item_id)

    members = {}
    for index, row in enumerate(positions):
        if row["asset"] != "EC" or (
            row["quantity"] is not None and row["quantity"] <= 0
        ):
            continue
        ticker, isin = row["ticker"], row["isin"]
        cusip = row["cusip"] or (
            isin[2:-1] if isin and isin.startswith("US") and len(isin) == 12 else None
        )
        candidates = by_cusip.get(cusip)
        if not candidates and ticker:
            candidates = {
                item_id
                for item_id in by_symbol.get(key(ticker), ())
                if not cusip or cusips.get(item_id) in (None, cusip)
            }
        item_id = (
            next(iter(candidates)) if candidates and len(candidates) == 1 else None
        )
        identity = item_id or cusip or isin or (key(ticker) if ticker else index)
        weight = row["weight"]
        member = members.setdefault(
            identity,
            dict(
                id=item_id,
                symbol=listings[item_id].symbol if item_id else ticker,
                name=row["name"],
                weight=None,
            ),
        )
        if positive(weight):
            member["weight"] = (member["weight"] or 0) + weight
    return list(members.values())


def as_prices(bars):
    return {row["date"]: row["close"] for row in bars if positive(row["close"])}


def session_returns(prices, day, prior):
    returns = {}
    for item_id, series in prices.items():
        close, previous = series.get(day), series.get(prior)
        if positive(close) and positive(previous):
            value = change(close, previous)
            if isfinite(value):
                returns[item_id] = value
    return returns


def breadth_point(prices, sessions, returns):
    day = sessions[-1]
    result = dict(
        priced=sum(day in series for series in prices.values()),
        comparable=len(returns),
        advancing=sum(value > 0 for value in returns.values()) if returns else None,
        declining=sum(value < 0 for value in returns.values()) if returns else None,
        unchanged=sum(value == 0 for value in returns.values()) if returns else None,
        equal_return=mean(returns.values()) if returns else None,
    )
    result["net_advances"] = (
        result["advancing"] - result["declining"] if returns else None
    )

    for window in (*WINDOWS, HIGH_LOW):
        days = sessions[-(window + (window == HIGH_LOW)) :]
        values = [
            [series[session] for session in days]
            for series in prices.values()
            if len(days) >= window + (window == HIGH_LOW)
            and all(session in series for session in days)
        ]
        if window == HIGH_LOW:
            result.update(
                range_coverage=len(values),
                new_highs=sum(closes[-1] > max(closes[:-1]) for closes in values)
                if values
                else None,
                new_lows=sum(closes[-1] < min(closes[:-1]) for closes in values)
                if values
                else None,
            )
        else:
            above = sum(closes[-1] > mean(closes) for closes in values)
            result[f"ma{window}"] = dict(
                eligible=len(values),
                above=above,
                percent=100 * above / len(values) if values else None,
            )
    return result


def cohort_history(prices, count, sessions, filed):
    """Track the frozen report after filing. Every cumulative segment requires full coverage."""
    if not count:
        return []
    history = []
    run = cumulative = summation = 0
    fast = slow = None
    for prior, day in zip(sessions, sessions[1:]):
        if day <= filed:
            continue
        returns = session_returns(prices, day, prior)
        point = dict(
            date=day,
            comparable=len(returns),
            covered_sessions=0,
            ad_line=None,
            oscillator=None,
            summation=None,
        )
        if len(returns) != count:
            run = cumulative = summation = 0
            fast = slow = None
        else:
            net = sum((value > 0) - (value < 0) for value in returns.values())
            run += 1
            cumulative += net
            fast = net if fast is None else fast + 0.10 * (net - fast)
            slow = net if slow is None else slow + 0.05 * (net - slow)
            point.update(ad_line=cumulative, covered_sessions=run)
            if run >= OSCILLATOR_WARMUP:
                oscillator = fast - slow
                summation += oscillator
                point.update(oscillator=oscillator, summation=summation)
        history.append(point)
    return history


def concentration(members, returns):
    weighted = sorted(
        (row for row in members if row["weight"] is not None),
        key=lambda row: -row["weight"],
    )
    weight = sum(row["weight"] for row in weighted)
    contributions = [
        dict(
            row,
            price_return=returns[row["id"]],
            contribution=row["weight"] * returns[row["id"]] / 100,
        )
        for row in weighted
        if row["id"] in returns
    ]
    contributions.sort(key=lambda row: -row["contribution"])
    covered_weight = sum(row["weight"] for row in contributions)
    total = sum(row["contribution"] for row in contributions) if contributions else None
    return dict(
        weighted=len(weighted),
        weight=weight,
        top5=sum(row["weight"] for row in weighted[:5]) if weighted else None,
        top10=sum(row["weight"] for row in weighted[:10]) if weighted else None,
        effective_count=weight**2 / sum(row["weight"] ** 2 for row in weighted)
        if weighted
        else None,
        covered=len(contributions),
        covered_weight=covered_weight,
        total=total,
        equal_return=mean(row["price_return"] for row in contributions)
        if contributions
        else None,
        weighted_return=100 * total / covered_weight if covered_weight else None,
        leaders=[row for row in contributions if row["contribution"] > 0][:5],
        laggards=[row for row in reversed(contributions) if row["contribution"] < 0][
            :5
        ],
    )


def current_catalog(root, listings, as_of):
    path = root / "config/equity_universe.json"
    if not path.exists():
        return None, []
    info = json.loads(path.read_text())
    day = info.get("as_of")
    members = [
        dict(id=item_id if item_id in listings else None) for item_id in info["stocks"]
    ]
    if not day or day > as_of or not members:
        return None, []
    return dict(
        date=day,
        source="IVV issuer holdings catalog",
        filed=None,
        kind="catalog",
        accession=None,
    ), members


def build(root, catalog, con, symbol, now):
    fund = FUNDS.get(symbol, symbol)
    through = latest_daily_session(now)
    as_of = now.astimezone(ZoneInfo("America/New_York")).date()
    _, listings, cusips, _ = crosswalk(root, catalog)
    header, positions = (
        snapshot(con, fund, source=NPORT, through=as_of)
        if con is not None
        else (None, [])
    )
    holdings = fund_members(positions, listings, cusips)
    report = dict(header, kind="etf") if holdings else None
    observed, members = report, holdings
    if symbol == "SPX":
        current, current_members = current_catalog(root, listings, as_of.isoformat())
        if current and (not report or current["date"] >= report["date"].isoformat()):
            observed, members = current, current_members

    instruments = {
        item.symbol: item.id for item in catalog.values() if item.kind == "etf"
    }
    equal = "RSP" if symbol == "SPX" else None
    ids = {row["id"] for row in (*members, *holdings) if row["id"] is not None}
    ids.update(instruments[ticker] for ticker in (fund, equal) if ticker in instruments)
    bars = daily_bars(con, ids=sorted(ids)) if con is not None and ids else {}
    prices = {item_id: as_prices(bars.get(item_id, ())) for item_id in ids}
    start = through - timedelta(days=390)
    sessions = [
        day.date().isoformat()
        for year in range(start.year, through.year + 1)
        for day in calendar(year).sessions_in_range(
            max(start, date(year, 1, 1)), min(through, date(year, 12, 31))
        )
    ]
    benchmark = prices.get(instruments.get(fund), {})
    benchmark_day = next((day for day in reversed(sessions) if day in benchmark), None)
    member_prices = {
        row["id"]: prices[row["id"]] for row in members if row["id"] is not None
    }
    holding_prices = {
        row["id"]: prices[row["id"]] for row in holdings if row["id"] is not None
    }
    point = None
    day = prior = None
    latest_close_count = None
    if observed and benchmark_day:
        first_day = str(observed["date"])
        if observed["filed"]:
            filed = date.fromisoformat(str(observed["filed"]))
            first_day = max(first_day, (filed + timedelta(days=1)).isoformat())
        if benchmark_day >= first_day:
            latest_close_count = sum(
                benchmark_day in series for series in member_prices.values()
            )
        for i in range(sessions.index(benchmark_day), 0, -1):
            current, previous = sessions[i], sessions[i - 1]
            if current < first_day:
                break
            benchmark_return = change(benchmark.get(current), benchmark.get(previous))
            if benchmark_return is None or not isfinite(benchmark_return):
                continue
            returns = session_returns(member_prices, current, previous)
            if returns:
                day, prior = current, previous
                point = breadth_point(member_prices, sessions[: i + 1], returns) | {
                    "benchmark_return": benchmark_return
                }
                break

    attribution = {}
    attribution_available = report and day and day > str(report["filed"])
    if attribution_available:
        attribution = session_returns(holding_prices, day, prior)
    history = (
        cohort_history(holding_prices, len(holdings), sessions, str(report["filed"]))
        if report and str(report["filed"]) >= sessions[0]
        else []
    )

    pair = {}
    if equal:
        equal_prices = prices.get(instruments.get(equal), {})
        common = [
            session
            for session in sessions
            if session in equal_prices and session in benchmark
        ]
        pair = {
            equal: [[session, equal_prices[session]] for session in common],
            fund: [[session, benchmark[session]] for session in common],
        }

    return dict(
        symbol=symbol,
        fund=fund,
        date=day,
        prior=prior,
        benchmark_session=benchmark_day,
        expected=through.isoformat(),
        latest_close_count=latest_close_count,
        snapshot=observed,
        constituents=len(members),
        mapped=len(member_prices),
        breadth=point,
        holdings_snapshot=report,
        holdings_count=len(holdings),
        history=history,
        concentration=concentration(holdings, attribution)
        | {
            "date": day if attribution_available else None,
        }
        if report
        else None,
        oscillator_warmup=OSCILLATOR_WARMUP,
        equal_proxy=equal,
        performance=pair,
        historical_membership_verified=False,
    )


def get(root, catalog, store, symbol, now=None):
    if symbol not in UNIVERSES:
        return 400, {"error": "Choose a supported index or sector"}
    now = now or datetime.now(UTC)
    if not store.db.path.exists():
        return 200, build(root, catalog, None, symbol, now)
    with store.db.read() as con:
        return 200, build(root, catalog, con, symbol, now)
