"""Append changed batches through the existing DuckDB writer and read the newest revision."""

from contextlib import contextmanager
from time import time_ns

import pyarrow as pa

from backend.storage import metrics
from backend.storage.ingest import checkpoints, get_checkpoint, set_checkpoint
from .model import MINUTE, VOLUME_SCALE

FIELDS = {
    "bars": ("open", "high", "low", "close", "volume"),
    "funding": ("funding", "mark", "premium", "funding_interval_hours"),
    "oi": ("open_interest",),
    "context": ("mark", "index_price", "funding", "open_interest"),
    "derivative_context": ("premium", "indicated_funding", "funding_interval_hours"),
    "interest_value": ("open_interest_quote",),
    "account_ratio": ("account_ratio",),
    "top_accounts": ("top_account_ratio", "top_open_interest"),
    "top_positions": ("top_position_ratio",),
    "taker": ("taker_buy", "taker_sell", "taker_ratio"),
    "archive_taker": ("taker_buy", "taker_sell", "taker_ratio"),
    "live_taker": ("taker_buy", "taker_sell", "taker_ratio"),
    "liquidation_total": ("liquidation_total",),
    "mark": ("mark",),
    "live_mark": ("mark", "indicated_funding"),
    "delivery": ("mark",),
    "index": ("index_price",),
    "premium": ("premium",),
    "metrics": (
        "open_interest",
        "open_interest_quote",
        "account_ratio",
        "top_account_ratio",
        "top_position_ratio",
        "taker_ratio",
    ),
}
VALUES = tuple(dict.fromkeys(column for fields in FIELDS.values() for column in fields))
KEY = ("instrument", "feed", "time_ms")
CHECKPOINT = "crypto.rest"
SCHEMA = pa.schema(
    [
        ("instrument", pa.string()),
        ("feed", pa.string()),
        ("time_ms", pa.int64()),
        ("received_ns", pa.int64()),
        ("source", pa.string()),
        ("source_time_ms", pa.int64()),
        *(
            (name, pa.decimal128(38, VOLUME_SCALE if name == "volume" else 18))
            for name in VALUES
        ),
    ]
)


@contextmanager
def existing(db, *, heavy=False):
    db.check_available()
    if not db.path.is_file():
        yield None
        return
    connection = db.read(heavy=True) if heavy else db.read()
    with connection as con:
        yield con


def watermarks(db):
    with existing(db) as con:
        if con is None:
            return {}
        return {
            tuple(entry.scope.rsplit("/", 1)): entry.cursor
            for entry in checkpoints(con, CHECKPOINT)
        }


def append(
    db, batch, source="rest", advance=False, *, priority="normal", progress=None
):
    """Rows are chronological provider observations. Retain prior values and skip identical overlap."""
    if not batch:
        return 0
    received = time_ns()
    rows = {}
    marks = {}
    for instrument, feed, row in batch:
        market_time = row.time_ms
        if instrument.exchange == "binance" and feed == "funding":
            # REST sometimes reports a settlement a few milliseconds after the archive's whole second.
            market_time = (market_time + 500) // 1000 * 1000
        if feed == "live_mark":
            market_time = market_time // MINUTE * MINUTE
        key = (instrument.id, feed, market_time)
        values = dict(zip(FIELDS[feed], row.values, strict=True))
        record = dict(
            zip(KEY, key, strict=True),
            received_ns=received,
            source=source,
            source_time_ms=row.time_ms,
            **values,
        )
        if key in rows and any(
            rows[key].get(column) != record.get(column) for column in VALUES
        ):
            raise ValueError(f"Conflicting values for {key} in provider batch")
        rows[key] = record
        if advance and feed not in ("context", "derivative_context"):
            scope = f"{instrument.id}/{feed}"
            marks[scope] = max(marks.get(scope, row.time_ms), row.time_ms)
    frame = pa.Table.from_pylist(list(rows.values()), schema=SCHEMA)
    with db.write(priority=priority, heavy=len(rows) > 4000) as con:
        con.register("_crypto_batch", frame)
        columns = ", ".join(SCHEMA.names)
        enriched = {"mark", "premium", "funding_interval_hours"}
        projected = ", ".join(
            f"CASE WHEN n.feed = 'funding' THEN coalesce(n.{column}, o.{column}) ELSE n.{column} END AS {column}"
            if column in enriched
            else f"n.{column}"
            for column in SCHEMA.names
        )
        compared = [
            f"{column} IS DISTINCT FROM old_{column}"
            for column in VALUES
            if column not in ("volume", "open_interest")
        ]
        # Kraken's derivative charts can return floating-point noise when re-summing
        # trades and positions. Keep the first exact value when the change is far below the smallest native lot.
        for column, feed in (("volume", "bars"), ("open_interest", "oi")):
            compared.append(f"""
                CASE WHEN starts_with(instrument, 'kraken:perp:') AND feed = '{feed}'
                          AND {column} IS NOT NULL AND old_{column} IS NOT NULL
                     THEN abs({column} - old_{column}) > 0.000000001
                     ELSE {column} IS DISTINCT FROM old_{column} END
            """)
        lo, hi = min(key[2] for key in rows), max(key[2] for key in rows)
        # REST and archive data take precedence if a closing WebSocket event arrives late.
        changes = (
            "NOT existing"
            if source == "websocket"
            else f"NOT existing OR {' OR '.join(compared)}"
        )
        try:
            con.execute(
                f"""
                CREATE TEMP TABLE _crypto_changes AS
                SELECT {columns}, existing
                FROM (
                    SELECT {projected}, o.time_ms IS NOT NULL AS existing,
                           {", ".join(f"o.{column} AS old_{column}" for column in VALUES)}
                    FROM _crypto_batch n
                    LEFT JOIN (
                        SELECT o.*
                        FROM (
                            SELECT * REPLACE (CASE WHEN starts_with(instrument, 'binance:') AND feed = 'funding'
                                     THEN ((time_ms + 500) // 1000) * 1000 ELSE time_ms END AS time_ms)
                            FROM crypto_observations WHERE time_ms BETWEEN ? AND ?
                        ) o JOIN _crypto_batch b USING (instrument, feed, time_ms)
                        QUALIFY row_number() OVER (
                            PARTITION BY o.instrument, o.feed, o.time_ms ORDER BY o.received_ns DESC
                        ) = 1
                    ) o USING (instrument, feed, time_ms)
                )
                WHERE {changes}
            """,
                [lo - 500, hi + 500],
            )
            inserted = con.execute(f"""
                INSERT INTO crypto_observations ({columns})
                SELECT {columns} FROM _crypto_changes
            """).fetchone()[0]
            con.execute("""
                INSERT INTO crypto_stream_counts
                SELECT instrument, feed, min(time_ms), max(time_ms),
                       count(*) FILTER (WHERE NOT existing), count(*) FILTER (WHERE existing)
                FROM _crypto_changes GROUP BY instrument, feed
                ON CONFLICT (instrument, feed) DO UPDATE SET
                    first_ms = least(crypto_stream_counts.first_ms, excluded.first_ms),
                    last_ms = greatest(crypto_stream_counts.last_ms, excluded.last_ms),
                    records = crypto_stream_counts.records + excluded.records,
                    revisions = crypto_stream_counts.revisions + excluded.revisions
            """)
            con.execute("DROP TABLE _crypto_changes")
        finally:
            con.unregister("_crypto_batch")
        if progress is not None:
            set_checkpoint(con, **progress)
        for scope, latest in marks.items():
            prior = get_checkpoint(con, CHECKPOINT, scope)
            if prior is None or latest > prior.cursor:
                set_checkpoint(con, CHECKPOINT, latest, scope)
    metrics.rows(
        db.name,
        inserted=inserted,
        unchanged=len(rows) - inserted,
        duplicates=len(batch) - len(rows),
        batch_rows=len(rows),
    )
    return inserted


LIQUIDATION_SCHEMA = pa.schema(
    [
        ("instrument", pa.string()),
        ("event_id", pa.string()),
        ("time_ms", pa.int64()),
        ("side", pa.string()),
        ("price", pa.decimal128(38, 18)),
        ("quantity", pa.decimal128(38, 18)),
    ]
)


def append_liquidations(db, events, *, priority="urgent"):
    if not events:
        return 0
    frame = pa.Table.from_pylist(
        [
            dict(zip(LIQUIDATION_SCHEMA.names, (item.id, *event), strict=True))
            for item, event in events
        ],
        schema=LIQUIDATION_SCHEMA,
    )
    with db.write(priority=priority) as con:
        con.register("_liquidations", frame)
        try:
            con.execute("""
                CREATE TEMP TABLE _new_liquidations AS
                SELECT n.* FROM _liquidations n ANTI JOIN crypto_liquidations o USING (instrument, event_id)
                QUALIFY row_number() OVER (PARTITION BY instrument, event_id ORDER BY time_ms) = 1
            """)
            count = con.execute(
                "INSERT INTO crypto_liquidations SELECT * FROM _new_liquidations"
            ).fetchone()[0]
            con.execute("""
                INSERT INTO crypto_stream_counts
                SELECT instrument, 'liquidation_events', min(time_ms), max(time_ms), count(*), 0
                FROM _new_liquidations GROUP BY instrument
                ON CONFLICT (instrument, feed) DO UPDATE SET
                    first_ms = least(crypto_stream_counts.first_ms, excluded.first_ms),
                    last_ms = greatest(crypto_stream_counts.last_ms, excluded.last_ms),
                    records = crypto_stream_counts.records + excluded.records
            """)
            con.execute("DROP TABLE _new_liquidations")
        finally:
            con.unregister("_liquidations")
    return count
