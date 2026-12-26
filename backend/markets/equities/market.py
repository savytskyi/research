"""Cross-sectional analytics from the canonical archived daily series."""

from bisect import bisect_right
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import json

from .fundamentals import add_metrics, period_at, read_actions
from .store import daily_bars as daily_bars
from .sessions import US_LISTINGS, calendar, latest_daily_session

INDICES = {
    "SPX": "S&P 500",
    "NDX": "Nasdaq 100",
    "INDU": "Dow Jones",
    "RUT": "Russell 2000",
    "VIX": "VIX",
}
SECTORS = {
    "XLC": "Communication Services",
    "XLY": "Consumer Discretionary",
    "XLP": "Consumer Staples",
    "XLE": "Energy",
    "XLF": "Financials",
    "XLV": "Health Care",
    "XLI": "Industrials",
    "XLB": "Materials",
    "XLRE": "Real Estate",
    "XLK": "Technology",
    "XLU": "Utilities",
}
PERIODS = ("1D", "1W", "1M", "3M", "YTD", "1Y")


def change(latest, base):
    return 100 * (latest / base - 1) if base and latest is not None else None


def months_before(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


@lru_cache(maxsize=64)
def expected_sessions(start, end):
    if start >= end:
        return 0
    return len(calendar(start.year).sessions_in_range(start, end - timedelta(days=1)))


def price_metrics(item, bars):
    if not bars:
        return {}
    dates = [date.fromisoformat(bar["date"]) for bar in bars]
    latest = bars[-1]
    day = dates[-1]
    targets = (
        day - timedelta(days=1),
        day - timedelta(days=7),
        months_before(day, 1),
        months_before(day, 3),
        date(day.year - 1, 12, 31),
        months_before(day, 12),
    )
    returns = {}
    for period, target in zip(PERIODS, targets):
        i = bisect_right(dates, target) - 1
        if i >= 0 and target - dates[i] <= timedelta(days=7):
            if (
                period == "1D"
                and item.venue in US_LISTINGS
                and item.kind != "index"
                and expected_sessions(dates[i] + timedelta(days=1), day)
            ):
                continue
            returns[period] = change(latest["close"], bars[i]["close"])
    metrics = dict(
        price=latest["close"],
        volume=latest["volume"],
        date=latest["date"],
        returns=returns,
        provider=latest["provider"],
    )
    cutoff = day - timedelta(weeks=52)
    year = bars[bisect_right(dates, cutoff) :]
    # Require a full span and at least 95% of exchange sessions before publishing range statistics.
    if (
        item.kind != "index"
        and item.venue in US_LISTINGS
        and dates[0] <= cutoff
        and len(year) > 1
        and all(key in latest for key in ("high", "low"))
        and len(year)
        >= 0.95 * expected_sessions(cutoff + timedelta(days=1), day + timedelta(days=1))
    ):
        prior_high = max(bar["high"] for bar in year[:-1])
        prior_low = min(bar["low"] for bar in year[:-1])
        metrics.update(
            high_distance=change(latest["close"], max(prior_high, latest["high"])),
            low_distance=change(latest["close"], min(prior_low, latest["low"])),
            new_high=latest["high"] > prior_high,
            new_low=latest["low"] < prior_low,
        )
    return metrics


def stored_market(store, catalog, now=None):
    from .volatility import history

    profiles, periods, actions = {}, defaultdict(list), defaultdict(list)
    if not store.db.path.exists():
        return {}, profiles, periods, actions, {}
    with store.db.read() as con:
        bars = daily_bars(con, as_of=now)
        implied = history(con, catalog)
        if con.execute("""
            SELECT count(*) FROM information_schema.tables WHERE table_name = 'equity_company_profiles'
        """).fetchone()[0]:
            profiles = {
                key: json.loads(value)
                for key, value in con.execute("""
                SELECT instrument_id, profile FROM equity_company_profiles
            """).fetchall()
            }
            for key, value in con.execute("""
                SELECT instrument_id, details FROM equity_company_periods
                QUALIFY row_number() OVER (PARTITION BY instrument_id, frequency ORDER BY period_end DESC) <= 12
                ORDER BY period_end, frequency
            """).fetchall():
                if (period := period_at(value)) is not None:
                    periods[key].append(period)
            actions = read_actions(con)
    return bars, profiles, periods, actions, implied


def market_response(store, catalog, universe, *, root=None, now=None):
    from .volatility import analytics
    from .earnings import NY, upcoming_rows

    bars, profiles, periods, actions, implied = stored_market(store, catalog, now)
    stocks, instruments, history = [], [], {}
    from .benchmarks import shared_closes, shared_daily
    from .collection import default_policies
    from .quotes import MAX_AGE, latest_quotes

    shared = shared_daily(root) if root else {}
    now = now or datetime.now(UTC)
    quotes = latest_quotes(root, now) if root else {}
    earnings = (
        upcoming_rows(root, catalog, profiles, periods, now.astimezone(NY).date())
        if root
        else {}
    )
    benchmark_ids = (set(default_policies(root)) | shared.keys()) if root else set()
    symbols = {*INDICES, *SECTORS, "SPY"}
    for item in sorted(catalog.values(), key=lambda item: item.symbol):
        external = shared_closes(root, shared[item.id]) if item.id in shared else []
        archive = bars.get(item.id, [])
        daily = external or archive
        market = price_metrics(item, daily)
        profile = profiles.get(item.id, {})
        member = universe.get(item.id, {})
        quote = quotes.get(item.id)
        if (
            not quote
            and archive
            and now.date() - date.fromisoformat(archive[-1]["date"]) <= MAX_AGE
        ):
            quote = archive[-1]
        if profile.get("share_class_count", 1) != 1:
            quote = None
        fundamentals = (
            add_metrics(
                periods[item.id],
                actions.get(item.id),
                quote=quote,
            )
            if item.id in periods
            else {}
        )
        row = dict(
            id=item.id,
            symbol=item.symbol,
            venue=item.venue,
            name=item.name,
            kind=item.kind,
            currency=item.currency,
            sector=member.get("sector") or profile.get("sector"),
            industry=profile.get("industry"),
            research=bool(profile),
            sp500=bool(member),
            fundamentals=fundamentals,
            upcoming_earnings=earnings.get(item.id),
            **market,
        )
        if item.id in implied:
            row["volatility"], _ = analytics(
                implied[item.id], bars.get(item.id, []), full=False
            )
        instruments.append(row)
        if item.kind == "stock":
            stocks.append(row)
        if item.symbol in symbols or item.id in benchmark_ids:
            history[item.symbol] = [[bar["date"], bar["close"]] for bar in daily]

    # Keep one common session even if the latest completed session has no stock closes.
    expected = latest_daily_session(now).isoformat()
    session = max(
        (row["date"] for row in stocks if "date" in row and row["date"] <= expected),
        default=None,
    )
    same_day = [row for row in stocks if session and row.get("date") == session]
    matched = [row for row in same_day if "1D" in row["returns"]]
    ranged = [row for row in same_day if "new_high" in row]
    up = sorted(
        (row for row in matched if row["returns"]["1D"] > 0),
        key=lambda row: row["returns"]["1D"],
        reverse=True,
    )
    down = sorted(
        (row for row in matched if row["returns"]["1D"] < 0),
        key=lambda row: row["returns"]["1D"],
    )
    with_volume = [row for row in same_day if row["volume"] is not None]
    sources = Counter(row["provider"] for row in with_volume)
    volume_provider = sources.most_common(1)[0][0] if sources else None
    active = sorted(
        (row for row in with_volume if row["provider"] == volume_provider),
        key=lambda row: row["volume"],
        reverse=True,
    )
    return dict(
        instruments=instruments,
        history=history,
        indices=INDICES,
        sectors=SECTORS,
        benchmarks=sorted(
            row["symbol"] for row in instruments if row["id"] in benchmark_ids
        ),
        breadth=dict(
            date=session,
            expected=expected,
            stocks=len(stocks),
            priced=len(same_day),
            comparable=len(matched),
            advancing=len(up) if matched else None,
            declining=len(down) if matched else None,
            unchanged=len(matched) - len(up) - len(down) if matched else None,
            range_coverage=len(ranged),
            volume_coverage=len(active),
            volume_provider=volume_provider,
            new_highs=sum(row["new_high"] for row in ranged) if ranged else None,
            new_lows=sum(row["new_low"] for row in ranged) if ranged else None,
        ),
        generated_at=now.isoformat(),
        movers=dict(
            gainers=[row["id"] for row in up[:5]],
            losers=[row["id"] for row in down[:5]],
            active=[row["id"] for row in active[:5]],
        ),
    )
