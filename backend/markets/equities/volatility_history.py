"""Expose stored IBKR equity IV through the shared options history capability."""

from datetime import date, datetime

from backend.markets.options.domain import require_aware
from backend.markets.options.volatility.observations import (
    VolatilityObservation,
    VolatilitySeries,
)

from .volatility import IV_DATA, eligible


def equity_iv_series(item) -> VolatilitySeries | None:
    if not eligible(item):
        return None
    return VolatilitySeries(
        item.option_underlying,
        "ibkr",
        "implied",
        IV_DATA,
        item.references["ibkr"].value,
    )


class EquityVolatilityHistory:
    def __init__(self, store, catalog):
        self.store = store
        self.catalog = catalog

    def volatility_history(
        self, series: VolatilitySeries, *, start: date, end: date, as_of: datetime
    ) -> list[VolatilityObservation]:
        """Return legacy rows whose stored edition was collected by the cutoff."""
        if start > end:
            raise ValueError("Volatility history start must be on or before end")
        return self.volatility_histories({series: (start, end)}, as_of=as_of)[series]

    def volatility_histories(self, windows, *, as_of):
        """Rows of several series in one read. ``windows`` maps a series to its first and last session."""
        require_aware(as_of)
        result = {series: [] for series in windows}
        db = self.store.db
        stored = {}
        for series, window in windows.items():
            item = self.catalog.get(series.underlying.id)
            if item is not None and equity_iv_series(item) == series:
                stored[item.id, series.reference] = series, *window
        if not stored or not db.path.exists():
            return result
        with db.read() as con:
            rows = con.execute(
                """
                WITH requested AS (
                    SELECT unnest(?::VARCHAR[]) AS instrument_id,
                           unnest(?::VARCHAR[]) AS reference,
                           unnest(?::DATE[]) AS first, unnest(?::DATE[]) AS last
                )
                SELECT instrument_id, reference, session_date, collected_at,
                       "close", "open", high, low
                FROM equity_implied_volatility
                JOIN requested USING (instrument_id, reference)
                WHERE session_date BETWEEN first AND last AND collected_at <= ?
                ORDER BY instrument_id, reference, session_date
                """,
                [
                    [instrument for instrument, _ in stored],
                    [reference for _, reference in stored],
                    [first for _, first, _ in stored.values()],
                    [last for _, _, last in stored.values()],
                    as_of,
                ],
            ).fetchall()
        for instrument, reference, *row in rows:
            series = stored[instrument, reference][0]
            result[series].append(VolatilityObservation(series, *row))
        return result
