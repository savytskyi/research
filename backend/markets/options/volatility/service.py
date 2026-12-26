"""Shared historical volatility queries for Research consumers."""

from calendar import monthrange
from datetime import date, datetime, timedelta

from backend.markets.equities.volatility_history import (
    EquityVolatilityHistory,
    equity_iv_series,
)

from . import metrics
from .history import VolatilityHistory

LOOKBACKS = {"1M": 1, "3M": 3, "6M": 6, "1Y": 12, "3Y": 36, "5Y": 60, "10Y": 120}


def window_start(end, months):
    year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
    return date(year, month + 1, min(end.day, monthrange(year, month + 1)[1]))


def realized_for_sessions(sessions, expected, closes, returns):
    """Measure consecutive closes against the instrument's own calendar."""
    grid = sessions.dates(expected - timedelta(days=returns * 3 + 30), expected)
    grid = grid[-returns - 1 :]
    result = metrics.realized_volatility(
        [(day, closes.get(day)) for day in grid],
        returns,
        trading_days=sessions.annual_sessions,
        previous=dict(zip(grid[1:], grid)).__getitem__,
    )
    if result["value"] is not None:
        result["value"] /= 100
    return result


def summarize(
    series, observations, sessions, as_of, lookback, *, closes=None, rv_returns=30
):
    """Use one series and compute coverage against the expected session grid."""
    if rv_returns < 2:
        raise ValueError("RV requires at least two returns")
    expected = sessions.latest(as_of)
    start = window_start(expected, LOOKBACKS[lookback])
    days = sessions.dates(start, expected)
    by_day = {}
    for row in observations:
        if row.series != series:
            raise ValueError("Incompatible volatility series")
        if row.available_at <= as_of and start <= row.session_date <= expected:
            prior = by_day.get(row.session_date)
            if prior is None or row.available_at > prior.available_at:
                by_day[row.session_date] = row
    values = [(day, by_day[day].close) for day in days if day in by_day]
    last, iv = values[-1] if values else (None, None)
    missing = [day for day in days if day not in by_day]
    complete = bool(days) and not missing
    rankings = metrics.rank_and_percentile(values, as_of=expected, min_observations=2)
    status = (
        "missing"
        if last is None
        else "stale"
        if last != expected
        else "partial_history"
        if not complete
        else rankings["status"]
    )
    rv = (
        realized_for_sessions(sessions, expected, closes, rv_returns)
        if closes is not None
        else None
    )
    spread, ratio = metrics.iv_minus_rv(
        iv if last == expected and series.kind == "implied" else None,
        rv["value"] if rv else None,
    )
    fallback = None
    if not complete and last is not None:
        # The shorter sample ends at the latest actual print, including for stale
        # archives. Stops at the first missing session and carries its own dates.
        tail = []
        for day in reversed(days[: days.index(last) + 1]):
            if day not in by_day:
                break
            tail.append((day, by_day[day].close))
        if len(tail) >= 2:
            first = tail[-1][0]
            period = next(
                (
                    name
                    for name, months in reversed(LOOKBACKS.items())
                    if months < LOOKBACKS[lookback]
                    and window_start(last, months) >= start
                    and sessions.dates(window_start(last, months), last)[0] >= first
                ),
                None,
            )
            if period:
                short_start = window_start(last, LOOKBACKS[period])
                tail = [pair for pair in tail if pair[0] >= short_start]
            short = metrics.rank_and_percentile(tail, as_of=last, min_observations=2)
            fallback = dict(
                lookback=period,
                first=tail[-1][0],
                last=last,
                observations=len(tail),
                rank=short["rank"],
                percentile=short["percentile"],
            )
    sample = [value for _, value in values]
    return dict(
        series=series,
        lookback=lookback,
        requested_from=start,
        expected=expected,
        first=values[0][0] if values else None,
        last=last,
        iv=iv,
        observations=len(values),
        expected_observations=len(days),
        missing=missing,
        full_coverage=complete,
        status=status,
        low=min(sample, default=None),
        high=max(sample, default=None),
        rank=rankings["rank"] if complete else None,
        percentile=rankings["percentile"] if complete else None,
        shorter_ranking=fallback,
        realized=rv,
        iv_minus_rv=spread,
        iv_rv_ratio=ratio,
    )


def term_structure(observations, *, session: date, as_of: datetime):
    """Return curves with same-session, same-method and same-capture tenors."""
    groups = {}
    for obs in observations:
        s = obs.series
        if (
            obs.session_date == session
            and obs.available_at <= as_of
            and s.kind == "implied"
            and s.tenor_days
        ):
            key = (
                s.underlying,
                s.provider,
                s.method,
                s.reference,
                obs.observed_at or obs.available_at,
            )
            groups.setdefault(key, {})[s.tenor_days] = obs
    latest = {}
    for key, tenors in groups.items():
        identity, capture = key[:-1], key[-1]
        if identity not in latest or capture > latest[identity][0]:
            latest[identity] = capture, tenors
    return [
        [tenors[tenor] for tenor in sorted(tenors)] for _, tenors in latest.values()
    ]


class HistoricalVolatility:
    """One reader over the daily store and existing IBKR OHLC archive."""

    def __init__(self, storage, equity_store, catalog):
        self.daily = VolatilityHistory(storage)
        self.equity = EquityVolatilityHistory(equity_store, catalog)
        self.catalog = catalog

    def series(self, underlying):
        result = self.daily.series(underlying)
        item = self.catalog.get(underlying.id)
        native = (
            equity_iv_series(item)
            if item and item.option_underlying == underlying
            else None
        )
        return [native, *result] if native and native not in result else result

    def volatility_history(self, series, *, start, end, as_of):
        item = self.catalog.get(series.underlying.id)
        if item and equity_iv_series(item) == series:
            return self.equity.volatility_history(
                series, start=start, end=end, as_of=as_of
            )
        return self.daily.volatility_history(series, start=start, end=end, as_of=as_of)

    def analytics(
        self, series, sessions, *, as_of, lookback="1Y", closes=None, rv_returns=30
    ):
        expected = sessions.latest(as_of)
        start = window_start(expected, LOOKBACKS[lookback])
        rows = self.volatility_history(series, start=start, end=expected, as_of=as_of)
        return summarize(
            series,
            rows,
            sessions,
            as_of,
            lookback,
            closes=closes,
            rv_returns=rv_returns,
        )


def equity_closes(store, item, first, last, as_of):
    """Point-in-time closes for one mapped provider series, without splicing vendors."""
    return equity_closes_many(store, [(item, first, last)], as_of)[0]


def equity_closes_many(store, windows, as_of):
    """``equity_closes`` of several ``(item, first, last)`` windows in one read, in their order."""
    result = [dict(closes={}, price_source=None) for _ in windows]
    if not windows or not store.db.path.exists():
        return result
    items, firsts, lasts = zip(*windows, strict=True)
    ids = [item.id for item in items]
    with store.db.read() as con:
        rows = con.execute(
            """
            WITH requested AS (
                SELECT unnest(range(len(?::VARCHAR[]))) AS request,
                       unnest(?::VARCHAR[]) AS instrument_id,
                       unnest(?::DATE[]) AS first, unnest(?::DATE[]) AS last
            ), latest AS (
                SELECT request, provider, reference, basis, session, session_date, close
                FROM equity_bar_observations bars
                JOIN requested USING (instrument_id)
                ANTI JOIN (
                    SELECT * FROM equity_adjustment_refresh WHERE pending OR reconciled_at > ?
                ) refresh
                USING (instrument_id, provider, reference, interval, basis, session)
                WHERE interval = '1d' AND origin = 'historical'
                  AND basis IN ('split_adjusted', 'index_level') AND observed_at <= ?
                  AND session_date BETWEEN first AND last
                QUALIFY row_number() OVER (
                    PARTITION BY request, provider, reference, basis, session, session_date
                    ORDER BY observed_at DESC, revision_id DESC
                ) = 1
            ), ranked AS (
                SELECT *, max(session_date) OVER (
                    PARTITION BY request, provider, reference, basis, session
                ) AS latest_day
                FROM latest
            )
            SELECT request, session_date, close, provider, reference, basis FROM ranked
            QUALIFY dense_rank() OVER (
                PARTITION BY request
                ORDER BY latest_day DESC,
                         CASE provider WHEN 'ibkr' THEN 0 WHEN 'fmp' THEN 1 ELSE 2 END,
                         provider, reference, basis, session
            ) = 1
            """,
            [ids, ids, firsts, lasts, as_of, as_of],
        ).fetchall()
    for request, day, close, provider, reference, basis in rows:
        result[request]["closes"][day] = close
        result[request]["price_source"] = dict(
            provider=provider, reference=reference, basis=basis
        )
    return result
