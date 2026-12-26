"""Batched, restartable writes for the public research feeds."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from math import isfinite

import pyarrow as pa

import backend.storage as storage

DB = "crypto_research"
DYDX_MARKETS = ("BTC-USD", "ETH-USD", "SOL-USD")
ENTITY = pa.schema(
    [
        ("section", pa.string()),
        ("entity", pa.string()),
        ("label", pa.string()),
        ("kind", pa.string()),
        ("description", pa.string()),
    ]
)
POINT = pa.schema(
    [
        ("section", pa.string()),
        ("entity", pa.string()),
        ("metric", pa.string()),
        ("day", pa.date32()),
        ("value", pa.float64()),
    ]
)


# Comparison dates are exact UTC calendar days in the same supply series.
# Stablecoin ranking snapshots use their own provider evidence.
def _supply_change_discrepancies(*, from_batch=False):
    if from_batch:
        targets = """
            SELECT DISTINCT section, entity, offsets.supply_metric, offsets.metric, days.day, lag_days
            FROM incoming JOIN offsets USING (section)
            CROSS JOIN LATERAL (VALUES (incoming.day), (incoming.day + lag_days)) days(day)
            WHERE incoming.metric = offsets.supply_metric
        """
    else:
        targets = """
            SELECT DISTINCT section, entity, offsets.supply_metric, offsets.metric, daily.day, lag_days
            FROM crypto_research_daily daily JOIN offsets USING (section)
            WHERE daily.metric IN (offsets.supply_metric, offsets.metric)
        """
    return f"""
        WITH offsets(section, supply_metric, metric, lag_days) AS (
            VALUES ('stablecoins', 'supply', 'net', 1),
                   ('stablecoins', 'supply', 'week', 7),
                   ('network', 'supply', 'supply_change', 1),
                   ('network', 'supply', 'inflation', 365),
                   ('assets', 'circulating', 'supply_change', 1),
                   ('assets', 'circulating', 'inflation', 365)
        ),
        targets AS ({targets}),
        comparisons AS (
            SELECT t.section, t.entity, t.metric, t.day, stored.value AS stored_value,
                   CASE WHEN t.metric <> 'inflation'
                        THEN current_supply.value - previous_supply.value
                        WHEN previous_supply.value > 0
                        THEN 100 * (current_supply.value / previous_supply.value - 1)
                   END AS change
            FROM targets t
            LEFT JOIN crypto_research_daily current_supply
                ON current_supply.section = t.section AND current_supply.entity = t.entity
                AND current_supply.metric = t.supply_metric AND current_supply.day = t.day
            LEFT JOIN crypto_research_daily previous_supply
                ON previous_supply.section = t.section AND previous_supply.entity = t.entity
                AND previous_supply.metric = t.supply_metric AND previous_supply.day = t.day - t.lag_days
            LEFT JOIN crypto_research_daily stored
                ON stored.section = t.section AND stored.entity = t.entity
                AND stored.metric = t.metric AND stored.day = t.day
        ),
        expected AS (
            SELECT section, entity, metric, day, stored_value,
                   CASE WHEN isfinite(change) THEN change END AS expected_value
            FROM comparisons
        )
        SELECT section, entity, metric, day, stored_value, expected_value FROM expected
        WHERE stored_value IS DISTINCT FROM expected_value
    """


def supply_change_discrepancies(con):
    """Report historical supply changes inconsistent with retained observations."""
    return con.execute(
        _supply_change_discrepancies() + " ORDER BY section, entity, metric, day"
    ).fetchall()


def reconcile_supply_changes(con, *, from_batch=False):
    """Correct or withdraw historical changes inside the caller's write transaction."""
    con.execute(f"""
        MERGE INTO crypto_research_daily AS stored
        USING ({_supply_change_discrepancies(from_batch=from_batch)}) AS changes
        ON stored.section = changes.section AND stored.entity = changes.entity
            AND stored.metric = changes.metric AND stored.day = changes.day
        WHEN MATCHED AND changes.expected_value IS NULL THEN DELETE
        WHEN MATCHED THEN UPDATE SET value = changes.expected_value
        WHEN NOT MATCHED THEN INSERT (section, entity, metric, day, value)
            VALUES (changes.section, changes.entity, changes.metric, changes.day, changes.expected_value)
    """)


def day_of(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) or value.isdigit():
        return datetime.fromtimestamp(int(value), timezone.utc).date()
    return date.fromisoformat(value[:10])


def dydx_coverage(con):
    """Return stored days and explicit coverage separately, including on legacy databases."""
    days = {market: [] for market in DYDX_MARKETS}
    for entity, day in con.execute("""
        SELECT entity, day FROM crypto_research_daily
        WHERE section = 'defi' AND metric = 'perps'
          AND entity IN ('dydx:BTC-USD', 'dydx:ETH-USD', 'dydx:SOL-USD')
        ORDER BY day
    """).fetchall():
        days[entity.removeprefix("dydx:")].append(day)
    has_coverage = con.execute("""
        SELECT count(*) FROM information_schema.tables
        WHERE table_schema = 'main' AND table_name = 'crypto_research_dydx_coverage'
    """).fetchone()[0]
    verified = (
        dict(
            con.execute(
                "SELECT market, verified_through FROM crypto_research_dydx_coverage"
            ).fetchall()
        )
        if has_coverage
        else {}
    )
    return days, verified


@dataclass
class Batch:
    entities: dict = field(default_factory=dict)
    points: dict = field(default_factory=dict)
    dydx_verified: dict = field(default_factory=dict)

    def entity(self, section, key, label, kind, description=""):
        if not all(isinstance(value, str) for value in (label, kind, description)):
            raise ValueError(f"Invalid metadata for {section} entity {key}")
        self.entities[section, key] = (label, kind, description)

    def point(self, section, key, metric, day, value):
        if value is None or value == "":
            return
        value = float(value)
        if isfinite(value):
            self.points[section, key, metric, day] = value

    def series(self, section, key, metric, rows):
        for timestamp, value in rows:
            self.point(section, key, metric, day_of(timestamp), value)

    def commit(self, root):
        if not (self.points or self.dydx_verified):
            raise ValueError("Provider returned no usable observations")
        datasets = [
            ("crypto_research_entities", ENTITY, self.entities, 2),
            ("crypto_research_daily", POINT, self.points, 4),
        ]
        has_supply = any(
            (section, metric)
            in {
                ("stablecoins", "supply"),
                ("network", "supply"),
                ("assets", "circulating"),
            }
            for section, _, metric, _ in self.points
        )
        with storage.for_root(root).write(DB) as con:
            for name, schema, values, nkeys in datasets:
                if not values:
                    continue
                rows = (
                    (*key, *value) if isinstance(value, tuple) else (*key, value)
                    for key, value in values.items()
                )
                columns = schema.names
                table = pa.Table.from_arrays(list(zip(*rows)), schema=schema)
                con.register("incoming", table)
                try:
                    fields = ", ".join(columns[nkeys:])
                    keys = ", ".join(columns[:nkeys])
                    updates = ", ".join(
                        f"{column} = excluded.{column}" for column in columns[nkeys:]
                    )
                    changes = " OR ".join(
                        f"{name}.{column} IS DISTINCT FROM excluded.{column}"
                        for column in columns[nkeys:]
                    )
                    con.execute(f"""
                        INSERT INTO {name} ({keys}, {fields}) SELECT {keys}, {fields} FROM incoming
                        ON CONFLICT ({keys}) DO UPDATE SET {updates} WHERE {changes}
                    """)
                    if name == "crypto_research_daily" and has_supply:
                        reconcile_supply_changes(con, from_batch=True)
                finally:
                    con.unregister("incoming")

            if self.dydx_verified:
                con.executemany(
                    """
                    INSERT INTO crypto_research_dydx_coverage (market, verified_through)
                    VALUES (?, ?)
                    ON CONFLICT (market) DO UPDATE SET verified_through =
                        greatest(crypto_research_dydx_coverage.verified_through, excluded.verified_through)
                """,
                    list(self.dydx_verified.items()),
                )
