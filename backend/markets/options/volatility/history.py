"""Point-in-time daily volatility storage in the existing options database."""

from collections.abc import Iterable
from datetime import date, datetime

import pyarrow as pa

from backend.storage import Storage
from backend.storage.ingest import upsert

from ..domain import Underlying, require_aware
from .observations import VolatilityObservation, VolatilitySeries

TABLE = "option_daily_volatility"
SERIES_KEY = (
    "underlying_kind",
    "underlying_id",
    "provider",
    "kind",
    "method",
    "reference",
    "tenor_days",
)
EDITION_KEY = (*SERIES_KEY, "session_date", "available_at")
VALUES = ("close", "open", "high", "low", "observed_at", "collected_at", "provenance")


def _series_values(series: VolatilitySeries):
    return (
        series.underlying.kind,
        series.underlying.id,
        series.provider,
        series.kind,
        series.method,
        series.reference,
        series.tenor_days or 0,
    )


class VolatilityHistory:
    def __init__(self, storage: Storage):
        self.db = storage.database_for("options.volatility_history")

    def append(
        self, observations: Iterable[VolatilityObservation], *, skip_unchanged=False
    ) -> int:
        """Append new editions. Daily refreshes may suppress identical latest OHLC values."""
        rows = [
            dict(
                zip(SERIES_KEY, _series_values(obs.series), strict=True),
                session_date=obs.session_date,
                available_at=obs.available_at,
                **{field: getattr(obs, field) for field in VALUES},
            )
            for obs in observations
        ]
        if not rows:
            return 0
        with self.db.write(priority="bulk") as con:
            if skip_unchanged:
                con.register("incoming_volatility", pa.Table.from_pylist(rows))
                match = " AND ".join(
                    f"p.{key} = n.{key}" for key in (*SERIES_KEY, "session_date")
                )
                equal = " AND ".join(
                    f'n."{field}" IS NOT DISTINCT FROM prev."{field}"'
                    for field in ("close", "open", "high", "low", "provenance")
                )
                try:
                    rows = (
                        con.sql(
                            f"""
                        SELECT n.* FROM incoming_volatility n
                        LEFT JOIN LATERAL (
                            SELECT * FROM {TABLE} p
                            WHERE {match}
                              AND p.available_at <= n.available_at
                            ORDER BY available_at DESC LIMIT 1
                        ) prev ON true
                        WHERE prev.available_at IS NULL OR NOT ({equal})
                        """
                        )
                        .to_arrow_table()
                        .to_pylist()
                    )
                finally:
                    con.unregister("incoming_volatility")
            if not rows:
                return 0
            return upsert(
                con, TABLE, rows, EDITION_KEY, insert_only=True, strict=True
            ).inserted

    def archived_instruments(self):
        if not self.db.path.exists():
            return {}
        with self.db.read() as con:
            columns = self._columns(con)
            if not columns:
                return {}
            symbol = (
                "max(json_extract_string(try_cast(provenance AS JSON), '$.symbol'))"
                if "provenance" in columns
                else "NULL"
            )
            return {
                Underlying(kind, identifier): label
                for kind, identifier, label in con.execute(
                    f"""SELECT underlying_kind, underlying_id, {symbol} FROM {TABLE}
                        WHERE starts_with(method, 'legacy_') GROUP BY 1, 2"""
                ).fetchall()
            }

    def scheduled_coverage(self, underlying, start, end, as_of, *, tenor_days=30):
        """Dates already recorded by the operational daily providers."""
        if not self.db.path.exists():
            return {}
        with self.db.read() as con:
            if not self._columns(con):
                return {}
            rows = con.execute(
                f"""
                SELECT session_date, provider, method FROM {TABLE}
                WHERE underlying_kind = ? AND underlying_id = ?
                  AND session_date BETWEEN ? AND ? AND available_at <= ?
                  AND tenor_days = ? AND kind IN ('implied', 'volatility_index')
                  AND NOT starts_with(method, 'legacy_')
                QUALIFY row_number() OVER (
                    PARTITION BY session_date ORDER BY available_at DESC, provider, method
                ) = 1
                """,
                [underlying.kind, underlying.id, start, end, as_of, tenor_days],
            ).fetchall()
        return {
            day: "options_archive"
            if method.startswith(("black76_atm_total_variance:", "ibkr_fop_archive_"))
            else "ibkr_future"
            if underlying.kind == "future"
            else "deribit_index"
            if provider == "deribit"
            else f"{provider}_index"
            for day, provider, method in rows
        }

    def series(self, underlying: Underlying) -> list[VolatilitySeries]:
        if not self.db.path.exists():
            return []
        with self.db.read() as con:
            if not self._columns(con):
                return []
            rows = con.execute(
                f"""
                SELECT DISTINCT provider, kind, method, reference, tenor_days FROM {TABLE}
                WHERE underlying_kind = ? AND underlying_id = ?
                ORDER BY provider, kind, method, reference, tenor_days
                """,
                [underlying.kind, underlying.id],
            ).fetchall()
        return [VolatilitySeries(underlying, *row[:4], row[4] or None) for row in rows]

    @staticmethod
    def _columns(con):
        return {
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                [TABLE],
            ).fetchall()
        }

    def monitor_histories(self, windows, *, as_of):
        """Latest editions of every 30-day measure and volatility index in one read.

        ``windows`` maps each underlying to its first and last session. The result maps it to
        ``{series: observations}`` and includes stored series without a row in the window.
        """
        require_aware(as_of)
        result = {underlying: {} for underlying in windows}
        if not windows or not self.db.path.exists():
            return result
        requested = """
            WITH requested AS (
                SELECT unnest(?::VARCHAR[]) AS underlying_kind,
                       unnest(?::VARCHAR[]) AS underlying_id,
                       unnest(?::DATE[]) AS first, unnest(?::DATE[]) AS last
            )
        """
        params = [
            [underlying.kind for underlying in windows],
            [underlying.id for underlying in windows],
            [first for first, _ in windows.values()],
            [last for _, last in windows.values()],
        ]
        measure = "(tenor_days = 30 OR kind = 'volatility_index')"
        key = ", ".join(SERIES_KEY)
        with self.db.read() as con:
            columns = self._columns(con)
            if not columns:
                return result
            stored = con.execute(
                f"""{requested}
                SELECT DISTINCT {key} FROM {TABLE}
                JOIN requested USING (underlying_kind, underlying_id)
                WHERE {measure} ORDER BY {key}""",
                params,
            ).fetchall()
            values = ", ".join(
                f'"{field}"' if field in columns else "NULL" for field in VALUES
            )
            rows = con.execute(
                f"""{requested}
                SELECT {key}, session_date, available_at, {values} FROM {TABLE}
                JOIN requested USING (underlying_kind, underlying_id)
                WHERE {measure} AND session_date BETWEEN first AND last
                  AND available_at <= ?
                QUALIFY row_number() OVER (
                    PARTITION BY {key}, session_date ORDER BY available_at DESC
                ) = 1
                ORDER BY {key}, session_date""",
                [*params, as_of],
            ).fetchall()
        series = {}
        for identity in stored:
            kind, identifier, *method, tenor = identity
            item = VolatilitySeries(
                Underlying(kind, identifier), *method, tenor or None
            )
            series[identity] = item
            result[item.underlying][item] = []
        width = len(SERIES_KEY)
        for row in rows:
            item = series[row[:width]]
            result[item.underlying][item].append(
                VolatilityObservation(item, *row[width:])
            )
        return result

    def volatility_history(
        self,
        series: VolatilitySeries,
        *,
        start: date,
        end: date,
        as_of: datetime,
        editions=False,
    ) -> list[VolatilityObservation]:
        """Read available editions, defaulting to the latest edition per session."""
        require_aware(as_of)
        if start > end:
            raise ValueError("Volatility history start must be on or before end")
        if not self.db.path.exists():
            return []
        filters = " AND ".join(f"{key} = ?" for key in SERIES_KEY)
        latest = (
            ""
            if editions
            else """
            QUALIFY row_number() OVER (
                PARTITION BY session_date ORDER BY available_at DESC
            ) = 1
        """
        )
        with self.db.read() as con:
            columns = self._columns(con)
            if not columns:
                return []
            values = ", ".join(
                f'"{field}"' if field in columns else "NULL" for field in VALUES
            )
            rows = con.execute(
                f"""
                SELECT session_date, available_at, {values}
                FROM {TABLE}
                WHERE {filters} AND session_date BETWEEN ? AND ? AND available_at <= ?
                {latest}
                ORDER BY session_date, available_at
                """,
                [*_series_values(series), start, end, as_of],
            ).fetchall()
        return [VolatilityObservation(series, *row) for row in rows]
