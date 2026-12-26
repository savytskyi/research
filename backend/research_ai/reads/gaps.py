"""Missing observations already recorded by the collectors."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone

from backend.common.redaction import redact_sensitive_text
from backend.research_ai.reads.base import Unavailable, storage


def weekend_only(first, until):
    """Whether every missing day from ``first`` up to ``until`` is a Saturday or Sunday."""
    day, end = date.fromisoformat(first[:10]), date.fromisoformat(until[:10])
    days = (end - day).days
    return 0 < days <= 2 and all(
        (day + timedelta(days=i)).weekday() >= 5 for i in range(days)
    )


def recent_gaps(since):
    """Missing observations already recorded by the collectors since ``since``."""
    st = storage()
    result = {}

    def part(name, database, read):
        try:
            if not st.database(database).path.is_file():
                raise Unavailable("not collected on this installation")
            with st.read(database) as con:
                result[name] = read(con)
        except Exception as error:
            result[name] = dict(error=redact_sensitive_text(error)[:300])

    def series(con):
        rows = con.execute(
            """
            WITH live AS (SELECT series_id, title, source, frequency, latest_date, warnings_json FROM energy_series_derived
                          WHERE superseded_at IS NULL AND NOT retired AND has_data AND contains(warnings_json, 'missing_periods')),
            items AS (SELECT * EXCLUDE warnings_json, unnest(from_json(warnings_json, '[{"code":"VARCHAR","detail":"VARCHAR","period":"VARCHAR"}]')) AS w FROM live)
            SELECT source, series_id, title, frequency, w.period, w.detail,
                   regexp_extract(w.detail, 'until (\\d{4}-\\d\\d-\\d\\d)', 1) FROM items
            WHERE w.code = 'missing_periods' AND regexp_extract(w.detail, 'until (\\d{4}-\\d\\d-\\d\\d)', 1) >= ?
            ORDER BY source, title""",
            [since],
        ).fetchall()
        # Business-day series have no weekend values. They are counted, not listed as missing.
        closed = [
            r for r in rows if r[3] == "daily" and r[4] and weekend_only(r[4], r[6])
        ]
        rows = [r for r in rows if r not in closed]
        return dict(
            count=len(rows),
            weekend_only_not_listed=dict(Counter(r[0] for r in closed)),
            rows=[
                dict(
                    source=r[0],
                    id=f"energy:{r[1]}",
                    title=r[2],
                    frequency=r[3],
                    first_missing=r[4],
                    detail=r[5],
                )
                for r in rows[:100]
            ],
        )

    def equities(con):
        rows = con.execute(
            """SELECT g.instrument_id, i.symbol, g.provider, g.interval, g.session_date, g.missing
               FROM equity_gaps g LEFT JOIN equity_instruments i ON i.id = g.instrument_id
               WHERE g.session_date >= ? ORDER BY g.session_date""",
            [since],
        ).fetchall()
        return dict(
            count=len(rows),
            rows=[
                dict(
                    instrument=r[0],
                    symbol=r[1],
                    provider=r[2],
                    interval=r[3],
                    date=str(r[4]),
                    missing=r[5],
                )
                for r in rows[:100]
            ],
        )

    def futures(con):
        from backend.markets.pricing import cme_calendar

        rows = con.execute(
            """SELECT product, list(DISTINCT session_date) FROM futures_daily_bars
               WHERE what_to_show = 'TRADES' AND use_rth = 0 AND session_date >= ? GROUP BY 1 ORDER BY 1""",
            [since],
        ).fetchall()
        first, today = date.fromisoformat(since), datetime.now(timezone.utc).date()
        # Today's session has not completed.
        expected = [
            str(first + timedelta(days=i))
            for i in range((today - first).days)
            if cme_calendar.is_session(first + timedelta(days=i))
        ]
        products = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT product FROM futures_daily_bars ORDER BY 1"
            ).fetchall()
        ]
        have = {r[0]: {str(d)[:10] for d in r[1]} for r in rows}
        gaps = [
            dict(
                product=p,
                missing_sessions=[d for d in expected if d not in have.get(p, set())],
            )
            for p in products
        ]
        gaps = [g for g in gaps if g["missing_sessions"]]
        return dict(count=len(gaps), expected_sessions=expected, rows=gaps)

    part("published_series", "fundamentals", series)
    part("equity_bars", "equities", equities)
    part("futures_daily_bars", "ibkr", futures)
    return result
