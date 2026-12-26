"""Import one publisher CSV or ZIP member, through the same append-only writer."""

import argparse
from contextlib import contextmanager
import csv
import json
from hashlib import file_digest
from io import TextIOWrapper
from pathlib import Path
import shutil
import tempfile
from zipfile import ZipFile

import backend.storage as storage
from backend.common.common import ROOT
from backend.storage.system import append_run_log
from .catalog import instruments
from .model import (
    MINUTE,
    bar,
    context,
    dec,
    derivative,
    funding,
    interest,
    iso_ms,
    liquidation,
)
from .health import publish
from .store import append, append_liquidations, existing
from .sync import BATCH_SIZE


@contextmanager
def archive_text(path, member, *, stage=True):
    if path.suffix.lower() != ".zip":
        if member:
            raise ValueError("--member applies to ZIP files")
        with path.open(encoding="utf-8-sig", newline="") as handle:
            yield handle, ""
        return
    with ZipFile(path) as archive:
        members = [
            entry for entry in archive.namelist() if entry.lower().endswith(".csv")
        ]
        if member:
            members = [entry for entry in members if entry == member]
        if len(members) != 1:
            raise ValueError("Specify exactly one CSV member with --member")
        # Complete ZIP CRC verification before publishing any rows from this member.
        if stage:
            with (
                tempfile.TemporaryFile() as staging,
                archive.open(members[0]) as source,
            ):
                shutil.copyfileobj(source, staging, length=1024 * 1024)
                staging.seek(0)
                with TextIOWrapper(staging, encoding="utf-8-sig", newline="") as handle:
                    yield handle, members[0]
        else:
            # Very large trade members are streamed twice to avoid a decompressed disk copy.
            with archive.open(members[0]) as source:
                while source.read(1024 * 1024):
                    pass
            with TextIOWrapper(
                archive.open(members[0]), encoding="utf-8-sig", newline=""
            ) as handle:
                yield handle, members[0]


def archive_rows(handle, exchange, feed, symbol):
    if feed == "bars":
        for row in csv.reader(handle):
            if not row or row[0] in ("open_time", "timestamp"):
                continue
            t = int(row[0])
            if exchange == "kraken":
                if len(row) != 7:
                    raise ValueError("Expected Kraken one-minute OHLCVT archive rows")
                t *= 1000
                if int(row[6]) == 0:
                    continue
            elif (
                t >= 10**15
            ):  # Binance Vision spot rows switched to microseconds in 2025.
                t //= 1000
            yield bar(t, *row[1:6])
        return
    for row in csv.DictReader(handle):
        if feed == "funding":
            yield funding(
                int(row["calc_time"]),
                row["last_funding_rate"],
                interval=row["funding_interval_hours"],
            )
        elif row["symbol"] != symbol:
            raise ValueError(f"Unexpected Binance metrics symbol {row['symbol']}")
        elif feed == "metrics":
            columns = (
                "sum_open_interest",
                "sum_open_interest_value",
                "count_long_short_ratio",
                "count_toptrader_long_short_ratio",
                "sum_toptrader_long_short_ratio",
                "sum_taker_long_short_vol_ratio",
            )
            values = [
                None if row.get(key) in ("", "NaN", None) else row[key]
                for key in columns
            ]
            if any(value is not None for value in values):
                yield derivative(iso_ms(row["create_time"] + "Z"), *values)
        elif row.get("sum_open_interest") not in ("", "NaN", None):
            yield interest(iso_ms(row["create_time"] + "Z"), row["sum_open_interest"])


def hyperliquid_context(handle, symbol):
    reader = csv.DictReader(handle)
    required = {
        "time",
        "coin",
        "funding",
        "open_interest",
        "premium",
        "oracle_px",
        "mark_px",
        "impact_bid_px",
        "impact_ask_px",
    }
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("Expected the Hyperliquid asset_ctxs CSV header")

    def positive(value):
        amount = dec(value)
        return amount if amount is not None and amount > 0 else None

    hourly = iso_ms("2023-06-08T01:00:00Z")
    for row in reader:
        if row["coin"] != symbol:
            continue
        t = iso_ms(row["time"])
        mark, oracle, oi = (
            positive(row[key]) for key in ("mark_px", "oracle_px", "open_interest")
        )
        if any(value is not None for value in (mark, oracle, oi)):
            yield "context", context(t, mark, oracle, None, oi)
        premium = (
            row["premium"]
            if positive(row["impact_bid_px"]) and positive(row["impact_ask_px"])
            else None
        )
        # The archive has an undocumented change in the estimate scale in its first weeks.
        indicated = row["funding"] if t >= hourly else None
        if premium is not None or indicated is not None:
            yield (
                "derivative_context",
                derivative(t, premium, indicated, 1 if indicated is not None else None),
            )


def import_hyperliquid_fills(db, instrument, path, digest):
    """Stream decompressed node_fills_by_block and store only this market's observations."""
    batch = []
    takers = {}
    count = 0
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            block = json.loads(line)
            for address, fill in block["events"]:
                if fill["coin"] != instrument.symbol:
                    continue
                t, side = fill["time"], {"B": "buy", "A": "sell"}[fill["side"]]
                if fill.get("crossed") is True:
                    slot = takers.setdefault(t // MINUTE * MINUTE, [0, 0])
                    slot[0 if side == "buy" else 1] += dec(fill["sz"])
                details = fill.get("liquidation")
                if details and address.lower() == details["liquidatedUser"].lower():
                    identity = f"node:{t}:{fill['tid']}:{side}"
                    batch.append(
                        (
                            instrument,
                            liquidation(identity, t, side, fill["px"], fill["sz"]),
                        )
                    )
            if len(batch) >= BATCH_SIZE:
                count += append_liquidations(db, batch, priority="bulk")
                batch.clear()
            if len(takers) > 24 * 60:
                raise ValueError(
                    "Import one bounded Hyperliquid node archive file at a time"
                )
    count += append_liquidations(db, batch, priority="bulk")
    count += append(
        db,
        [
            (instrument, "archive_taker", derivative(t, *volumes, None))
            for t, volumes in sorted(takers.items())
        ],
        source=f"archive:sha256:{digest}",
        priority="bulk",
    )
    return count


def import_file(db, instrument, feed, path, member=None, *, expected_sha256=None):
    with path.open("rb") as raw:
        digest = file_digest(raw, "sha256").hexdigest()
    if expected_sha256 and digest != expected_sha256.lower():
        raise ValueError(f"Publisher SHA-256 mismatch for {path.name}")

    if feed == "node_fills":
        identity = [instrument.id, feed, digest, ""]
        with existing(db) as con:
            if (
                con is not None
                and con.execute(
                    """
                SELECT 1 FROM crypto_archive_imports
                WHERE instrument = ? AND feed = ? AND sha256 = ? AND csv_member = ?
            """,
                    identity,
                ).fetchone()
            ):
                return 0
        count = import_hyperliquid_fills(db, instrument, path, digest)
        with db.write(priority="bulk", mark="archive") as con:
            con.execute(
                """INSERT INTO crypto_archive_imports
                (instrument, feed, sha256, csv_member, publisher_file, source_rows)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                [*identity, path.name, count],
            )
        return count
    batch = []
    count = source_rows = 0
    source = f"archive:sha256:{digest}"
    with archive_text(path, member) as (handle, selected):
        identity = [instrument.id, feed, digest, selected]
        with existing(db) as con:
            if (
                con is not None
                and con.execute(
                    """
                SELECT 1 FROM crypto_archive_imports
                WHERE instrument = ? AND feed = ? AND sha256 = ? AND csv_member = ?
            """,
                    identity,
                ).fetchone()
            ):
                return 0
        observations = (
            hyperliquid_context(handle, instrument.symbol)
            if feed == "asset_context"
            else (
                (feed, row)
                for row in archive_rows(
                    handle, instrument.exchange, feed, instrument.symbol
                )
            )
        )
        for observation_feed, observation in observations:
            source_rows += 1
            batch.append((instrument, observation_feed, observation))
            if len(batch) == BATCH_SIZE:
                count += append(db, batch, source=source, priority="bulk")
                batch.clear()
    if not source_rows:
        raise ValueError(f"No valid observations in {path.name}")
    count += append(db, batch, source=source, priority="bulk")
    with db.write(priority="bulk", mark="archive") as con:
        con.execute(
            """
            INSERT INTO crypto_archive_imports (instrument, feed, sha256, csv_member, publisher_file, source_rows)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """,
            [*identity, path.name, source_rows],
        )
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instrument")
    parser.add_argument(
        "feed",
        choices=["bars", "funding", "oi", "metrics", "asset_context", "node_fills"],
    )
    parser.add_argument("path", type=Path)
    parser.add_argument("--member")
    parser.add_argument(
        "--sha256",
        help="Validate the publisher or exported file checksum before importing",
    )
    args = parser.parse_args(argv)
    instrument = instruments(ROOT).get(args.instrument)
    if instrument is None:
        parser.error("Unknown instrument")
    allowed = (
        instrument.exchange == "binance"
        and (args.feed == "bars" or instrument.market == "perp")
        or instrument.exchange == "kraken"
        and instrument.market == "spot"
        and args.feed == "bars"
    )
    if args.feed == "metrics":
        allowed = (
            instrument.exchange == "binance"
            and instrument.market == "perp"
            and not instrument.inverse
        )
    if args.feed in ("asset_context", "node_fills"):
        allowed = instrument.exchange == "hyperliquid" and instrument.market == "perp"
    if args.feed == "node_fills" and (
        args.member or args.path.suffix.lower() not in ("", ".jsonl")
    ):
        parser.error("node_fills requires a decompressed JSONL file")
    if not allowed:
        parser.error(
            "This archive format is unavailable for the selected listing and feed"
        )
    st = storage.for_root(ROOT)
    try:
        count = import_file(
            st.database_for(instrument.exchange),
            instrument,
            args.feed,
            args.path,
            args.member,
            expected_sha256=args.sha256,
        )
    except Exception as error:
        append_run_log(
            instrument.exchange, "crypto_observations", "failed", note=str(error)
        )
        raise
    append_run_log(
        instrument.exchange,
        "crypto_observations",
        "ok",
        new_rows=count,
        note="Publisher archive import",
    )
    publish(ROOT, st, instrument.exchange)
    print(f"{instrument.id}: {count} new or revised observations")


if __name__ == "__main__":
    main()
