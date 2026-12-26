"""Establish where splits did and did not occur, from two independent price records.

Form 13F managers report quarter-end values and share counts, which give the price that
traded. The broker archive restates past closes for later splits. Their ratio is the
cumulative split factor since that quarter end, so equal prices prove its absence.
"""

from datetime import date, timedelta
from fractions import Fraction

from .ownership import crosswalk
from .quotes import archive_basis

# A gap this large could be a split the archive never adjusted.
UNEXPLAINED_GAP = 0.7
SESSION_GAP = timedelta(days=5)


def save_filing_prices(root, catalog, store):
    """Keep the quarter-end price on which most 13F reports of a security agree."""
    _, _, cusips, _ = crosswalk(root, catalog)
    with store.db.read() as con:
        rows = con.execute(
            """
            WITH listing AS (
                SELECT unnest(?::VARCHAR[]) AS instrument_id, unnest(?::VARCHAR[]) AS cusip
            ), implied AS (
                SELECT instrument_id, period, value_usd / shares AS price,
                       median(value_usd / shares) OVER (PARTITION BY instrument_id, period) AS middle
                FROM ownership_13f_positions JOIN listing USING (cusip)
                JOIN ownership_13f_effective_reports USING (accession)
                WHERE instrument_type = 'SH' AND shares > 0 AND value_usd >= 1e6
            )
            SELECT instrument_id, period, any_value(middle),
                   count(*) FILTER (WHERE abs(price / middle - 1) <= 0.0005) AS reports
            FROM implied GROUP BY ALL HAVING reports >= 3 AND reports * 2 > count(*)
            """,
            [list(cusips), list(cusips.values())],
        ).fetchall()
    if rows:
        with store.db.write() as con:
            con.executemany(
                """
                INSERT INTO equity_filing_prices VALUES (?, ?, ?, ?)
                ON CONFLICT (instrument_id, period)
                DO UPDATE SET price = excluded.price, reports = excluded.reports
                """,
                rows,
            )
    return len(rows)


def split_factor(traded, archived):
    """The split ratio that explains two prices quoted to the cent, if one does."""
    ratio = traded / archived
    factor = (
        Fraction(ratio).limit_denominator(4)
        if ratio >= 1
        else 1 / Fraction(1 / ratio).limit_denominator(4)
    )
    rounding = 0.005 * (1 + float(factor)) + 0.002
    return factor if abs(traded - float(factor) * archived) <= rounding else None


def split_intervals(quarters, gaps, observed_on):
    """Describe splits as (after, by] intervals. Time outside the evidence stays unknown.

    Quarters are (period, session, traded price, archived close) in date order.
    """

    def interval(after, by, ratio=None):
        terms = f"{ratio.numerator}:{ratio.denominator}" if ratio else None
        return dict(kind="split", after=str(after), by=str(by), ratio=terms)

    known = [interval(observed_on, date.max)]
    end, later = observed_on, Fraction(1)
    start = None
    for period, session, traded, archived in reversed(quarters):
        factor = split_factor(traded, archived)
        if factor is None:
            break  # A spin-off adjustment, for example, hides the traded price.
        if factor != later:
            known.append(interval(period, end, factor / later))
        start, end, later = period, session, factor
    if start is None:
        return None
    return [
        interval(date.min, start),
        *(interval(before, day) for before, day in gaps),
        *known,
    ]


def read_split_evidence(con, instrument_id=None):
    chosen = "" if instrument_id is None else "AND instrument_id = ?"
    args = [] if instrument_id is None else [instrument_id]
    archive = f"""
        SELECT instrument_id, session_date, open, close, observed_at FROM equity_latest_bars
        WHERE provider = 'ibkr' AND interval = '1d' AND basis = 'split_adjusted'
          AND origin = 'historical' {chosen}
    """
    quarters, gaps = {}, {}
    for key, period, session, traded, archived in con.execute(
        f"""
        SELECT quarter.instrument_id, period, session_date, price, close
        FROM equity_filing_prices quarter ASOF JOIN ({archive}) bar
          ON quarter.instrument_id = bar.instrument_id AND bar.session_date <= period
        ORDER BY period
        """,
        args,
    ).fetchall():
        if period - session <= SESSION_GAP:
            quarters.setdefault(key, []).append((period, session, traded, archived))
    for key, before, day in con.execute(
        f"""
        SELECT instrument_id, before, session_date FROM (
            SELECT instrument_id, session_date, open,
                   lag(session_date) OVER sessions AS before, lag(close) OVER sessions AS prior
            FROM ({archive}) WINDOW sessions AS (PARTITION BY instrument_id ORDER BY session_date)
        ) WHERE open / prior NOT BETWEEN {UNEXPLAINED_GAP} AND {1 / UNEXPLAINED_GAP}
        """,
        args,
    ).fetchall():
        gaps.setdefault(key, []).append((before, day))
    observed = con.execute(
        f"SELECT instrument_id, max(observed_at) FROM ({archive}) GROUP BY ALL", args
    ).fetchall()
    result = {}
    for key, seen in observed:
        observed_on = archive_basis("split_adjusted", seen)["basis_date"]
        intervals = split_intervals(
            quarters.get(key, []), gaps.get(key, []), observed_on
        )
        if intervals:
            result[key] = intervals
    return result
