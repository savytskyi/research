"""Equity catalog and append-only market observations in routed DuckDB storage."""

from collections import defaultdict
from dataclasses import asdict
from datetime import timezone
import json
from zoneinfo import ZoneInfo

from backend.storage.engine import one

from .catalog import PROVIDERS


SERIES_COLUMNS = (
    "instrument_id",
    "provider",
    "reference",
    "interval",
    "basis",
    "session",
)
SERIES_FILTER = " AND ".join(f"{name} = ?" for name in SERIES_COLUMNS)


def series_identity(item, ref, series):
    return (
        item.id,
        series.provider,
        ref.value,
        series.interval,
        series.basis,
        series.session,
    )


class EquityStore:
    def __init__(self, storage):
        self.db = storage.database_for("equities")

    def register(self, instruments):
        from backend.storage import ingest

        listings, refs = [], []
        for item in instruments:
            # Collection opt-in belongs to the local catalog, separate from listing identity.
            listings.append(
                dict(
                    id=item.id,
                    kind=item.kind,
                    venue=item.venue,
                    currency=item.currency,
                    timezone=item.timezone,
                    symbol=item.symbol,
                    name=item.name,
                )
            )
            for provider, ref in item.references.items():
                refs.append(
                    dict(
                        provider=provider,
                        reference=ref.value,
                        instrument_id=item.id,
                        exchange=ref.exchange,
                        valid_from=ref.valid_from,
                    )
                )
        with self.db.write() as con:
            existing = {
                row[0]: row[1:]
                for row in con.execute(
                    "SELECT id, kind, venue, currency, timezone, symbol, name FROM equity_instruments"
                ).fetchall()
            }
            changed_listings = []
            for row in listings:
                prior = existing.get(row["id"])
                values = tuple(
                    row[k]
                    for k in ("kind", "venue", "currency", "timezone", "symbol", "name")
                )
                if prior and prior[:4] != values[:4]:
                    raise ValueError(
                        f"{row['id']}: catalog identity conflicts with the stored listing"
                    )
                if prior != values:
                    changed_listings.append(row)
            bindings = {
                (provider, ref): (item, exchange, valid_from)
                for provider, ref, item, exchange, valid_from in con.execute(
                    "SELECT provider, reference, instrument_id, exchange, valid_from FROM equity_provider_refs"
                ).fetchall()
            }
            changed_refs = []
            for row in refs:
                prior = bindings.get((row["provider"], row["reference"]))
                values = (row["instrument_id"], row["exchange"], row["valid_from"])
                if prior and prior[:2] != values[:2]:
                    raise ValueError(
                        f"{row['provider']}:{row['reference']} already has a different binding"
                    )
                if prior != values:
                    changed_refs.append(row)
            if changed_listings:
                ingest.upsert(con, "equity_instruments", changed_listings, keys=["id"])
            if changed_refs:
                ingest.upsert(
                    con,
                    "equity_provider_refs",
                    changed_refs,
                    keys=["provider", "reference"],
                )

    def append(self, item, ref, series, bars, observed_at, *, origin="historical"):
        import pyarrow as pa

        if not bars:
            return 0
        zone = ZoneInfo(item.timezone)
        rows = [
            dict(
                asdict(b),
                raw=json.dumps(b.raw, sort_keys=True, allow_nan=False)
                if b.raw is not None
                else None,
                session_date=b.start_at.date()
                if series.interval == "1d"
                else b.start_at.astimezone(zone).date(),
            )
            for b in bars
        ]
        batch = pa.Table.from_pylist(rows)
        key = series_identity(item, ref, series)
        with self.db.write(priority="bulk") as con:
            con.register("_equity_batch", batch)
            try:
                # The writer lock covers comparison and insert. Omitted bars leave all prior values intact.
                inserted = one(
                    con,
                    """
                    INSERT INTO equity_bar_observations (
                        instrument_id, provider, reference, interval, basis, session,
                        start_at, session_date, open, high, low, close, volume, adjusted_close, observed_at, raw, origin
                    )
                    SELECT ?, ?, ?, ?, ?, ?, b.start_at, b.session_date, b.open, b.high, b.low, b.close,
                           b.volume, b.adjusted_close, ?, b.raw::JSON, ?
                    FROM _equity_batch b
                    LEFT JOIN (
                        SELECT * FROM equity_latest_observed_bars
                        WHERE instrument_id = ? AND provider = ? AND reference = ? AND interval = ?
                          AND basis = ? AND session = ? AND start_at BETWEEN ? AND ?
                    ) last ON last.start_at = b.start_at
                    WHERE last.start_at IS NULL OR (
                        (? = last.origin AND ? >= last.observed_at OR
                         ? = 'historical' AND last.origin = 'stream') AND
                        ((last.open, last.high, last.low, last.close, last.volume, last.adjusted_close)
                          IS DISTINCT FROM (b.open, b.high, b.low, b.close, b.volume, b.adjusted_close)
                         OR (b.raw IS NOT NULL AND last.raw::VARCHAR IS DISTINCT FROM b.raw)
                         OR ? <> last.origin)
                    )
                """,
                    [
                        *key,
                        observed_at,
                        origin,
                        *key,
                        bars[0].start_at,
                        bars[-1].start_at,
                        origin,
                        observed_at,
                        origin,
                        origin,
                    ],
                )[0]
                if origin == "historical":
                    con.execute(
                        """
                        INSERT INTO equity_series_success VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (instrument_id, provider, reference, interval, basis, session)
                        DO UPDATE SET collected_at = greatest(equity_series_success.collected_at, excluded.collected_at)
                    """,
                        [*key, observed_at],
                    )
                return inserted
            finally:
                con.unregister("_equity_batch")

    def last_session(self, item, interval, candidates):
        with self.db.read() as con:
            rows = con.execute(
                """
                SELECT provider, reference, basis, session, max(session_date)
                FROM equity_bar_observations WHERE instrument_id = ? AND interval = ?
                  AND origin = 'historical' GROUP BY ALL
            """,
                [item.id, interval],
            ).fetchall()
        allowed = {
            (s.provider, ref.value, s.basis, s.session) for _, ref, s in candidates
        }
        return max((day for *key, day in rows if tuple(key) in allowed), default=None)

    def checkpoint(self, key, window):
        rows = self.read_rows(
            """
            SELECT outcome FROM equity_collection_windows
            WHERE collection_key = ? AND start_date = ? AND end_date = ?
        """,
            [key, window.start, window.end],
        )
        return json.loads(rows[0][0]) if rows else None

    def save_checkpoint(self, key, window, result, now):
        with self.db.write() as con:
            con.execute(
                """
                INSERT INTO equity_collection_windows VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (collection_key, start_date, end_date) DO UPDATE SET
                    outcome = excluded.outcome, checked_at = excluded.checked_at
            """,
                [key, window.start, window.end, json.dumps(result), now],
            )

    def coverage(self):
        return self.read_rows(
            """
            SELECT count(DISTINCT (instrument_id, provider, reference, interval, basis, session, start_at)),
                   min(session_date), max(start_at), max(session_date)
            FROM equity_bar_observations
        """,
            [],
        )[0]

    def read_rows(self, sql, params, *, con=None):
        if con is not None:
            return con.execute(sql, params).fetchall()
        with self.db.read() as con:
            return con.execute(sql, params).fetchall()

    def series(self, instrument_id, *, con=None):
        rows = self.read_rows(
            """
            WITH coverage AS (
                SELECT instrument_id, provider, reference, interval, basis, session,
                       min(session_date) AS first_date, max(session_date) AS last_date, count(DISTINCT start_at) AS bars,
                       max(observed_at) FILTER (WHERE origin = 'historical') AS last_observed
                FROM equity_bar_observations WHERE instrument_id = ? GROUP BY ALL
            )
            SELECT provider, reference, interval, basis, session, first_date, last_date, bars,
                   coalesce(collected_at, last_observed), coalesce(pending, false)
            FROM coverage LEFT JOIN equity_series_success
            USING (instrument_id, provider, reference, interval, basis, session)
            LEFT JOIN equity_adjustment_refresh
            USING (instrument_id, provider, reference, interval, basis, session)
        """,
            [instrument_id],
            con=con,
        )
        rows.sort(
            key=lambda row: (
                row[2],
                row[3] == "unadjusted",
                row[9],
                -row[6].toordinal(),
                PROVIDERS.index(row[0]),
                row[3:5],
                row[1],
            )
        )
        return [
            dict(
                zip(
                    (
                        "provider",
                        "reference",
                        "interval",
                        "basis",
                        "session",
                        "first_date",
                        "last_date",
                        "bar_count",
                        "last_collected_at",
                        "adjustment_pending",
                    ),
                    row,
                )
            )
            for row in rows
        ]

    def bars(self, instrument_id, series, limit, start=None, end=None, *, con=None):
        dates = []
        params = [
            instrument_id,
            *(
                series[key]
                for key in ("provider", "reference", "interval", "basis", "session")
            ),
        ]
        if start is not None:
            dates.append("AND session_date >= ?")
            params.append(start)
        if end is not None:
            dates.append("AND session_date < ?")
            params.append(end)
        rows = self.read_rows(
            f"""
            SELECT start_at, session_date, open, high, low, close, volume, adjusted_close, observed_at, origin
            FROM equity_latest_bars WHERE instrument_id = ? AND provider = ? AND reference = ? AND interval = ?
              AND basis = ? AND session = ? {" ".join(dates)} ORDER BY start_at DESC LIMIT ?
        """,
            [*params, limit],
            con=con,
        )
        return [
            dict(
                time=int(at.timestamp() * 1000),
                date=str(day),
                open=o,
                high=h,
                low=low,
                close=c,
                volume=v,
                adjusted_close=adjusted,
                observed_at=seen.astimezone(timezone.utc).isoformat(),
                origin=origin,
            )
            for at, day, o, h, low, c, v, adjusted, seen, origin in reversed(rows)
        ]


def daily_bars(con, *, ids=None, archive=False, as_of=None):
    listing_filter = (
        "AND instrument_id IN (SELECT unnest(?))" if ids is not None else ""
    )
    date_filter = "" if archive else "WHERE session_date >= latest - INTERVAL 380 DAY"
    rows = con.execute(
        f"""
        WITH daily AS (
            SELECT instrument_id, provider, reference, basis, session, session_date, close, high, low, volume, observed_at,
                   max(session_date) OVER (PARTITION BY instrument_id) AS latest
            FROM equity_latest_bars
            WHERE interval = '1d' AND origin = 'historical' AND basis IN ('split_adjusted', 'index_level')
            {listing_filter}
            {"AND observed_at <= ? AND session_date <= ?" if as_of else ""}
        ), series AS (
            SELECT *, max(session_date) OVER (
                PARTITION BY instrument_id, provider, reference, basis, session
            ) AS series_latest
            FROM daily {date_filter}
        ), recent AS (
            SELECT * FROM series
            QUALIFY dense_rank() OVER (
                PARTITION BY instrument_id
                ORDER BY series_latest DESC,
                    CASE provider WHEN 'ibkr' THEN 0 WHEN 'fmp' THEN 1 ELSE 2 END,
                    basis, session, reference
            ) = 1
        )
        SELECT instrument_id, provider, session_date, close, high, low, volume, basis, observed_at FROM recent
        ORDER BY instrument_id, session_date
    """,
        ([ids] if ids is not None else []) + ([as_of, as_of.date()] if as_of else []),
    ).fetchall()
    result = defaultdict(list)
    from .quotes import archive_basis

    for instrument, provider, day, close, high, low, volume, basis, seen in rows:
        result[instrument].append(
            dict(
                date=day.isoformat(),
                provider=provider,
                close=close,
                high=high,
                low=low,
                volume=volume,
                **archive_basis(basis, seen),
            )
        )
    return result
