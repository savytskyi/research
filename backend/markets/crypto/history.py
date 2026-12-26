"""One bounded slice per stream of public historical data, beside current collection."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import file_digest
from itertools import islice
from time import monotonic, time
from zipfile import BadZipFile

import requests

import backend.storage as storage
from backend.common.common import ROOT, atomic_write_json, load_json
from backend.storage.ingest import checkpoints, get_checkpoint, set_checkpoint
from backend.storage.locks import try_flock
from .archive import archive_rows, import_file
from .health import coverage, utc_ms
from .http import Throttled
from .catalog import instruments, selected
from .model import DAY, EXCHANGES, HOUR, MINUTE, iso_ms
from .publisher_archive import MissingArchiveMember, binance_metrics, kraken_member
from .store import append, existing
from .sync import BATCH_SIZE, CLIENTS, derivative_feeds, provider_feeds, retention

HISTORY = "crypto.history"
PUBLISHER_GAP = "crypto.publisher_gap"
ARCHIVE = "crypto.kraken.archive"
MAX_SLICES = 6
FRESH = 12 * MINUTE
POLL_PERIOD = 15 * MINUTE


def midnight(day):
    return iso_ms(f"{day}T00:00:00Z")


FLOORS = {
    ("binance", "bars", "spot", "BTCUSDT"): midnight("2017-08-17"),
    ("binance", "bars", "spot", "ETHUSDT"): midnight("2017-08-17"),
    ("binance", "bars", "perp", "BTCUSDT"): midnight("2019-09-08"),
    ("binance", "bars", "perp", "ETHUSDT"): midnight("2019-11-27"),
    ("binance", "funding", "perp", "BTCUSDT"): midnight("2019-09-10"),
    ("binance", "funding", "perp", "ETHUSDT"): midnight("2019-11-27"),
    ("binance", "oi", "perp", "BTCUSDT"): midnight("2020-09-01"),
    ("binance", "oi", "perp", "ETHUSDT"): midnight("2021-12-01"),
    ("kraken", "bars", "perp", "PF_XBTUSD"): midnight("2022-03-23"),
    ("kraken", "bars", "perp", "PF_ETHUSD"): midnight("2022-03-23"),
    ("kraken", "oi", "perp", "PF_XBTUSD"): midnight("2023-03-07"),
    ("kraken", "oi", "perp", "PF_ETHUSD"): midnight("2023-03-07"),
    ("hyperliquid", "funding", "perp", "BTC"): midnight("2023-05-12"),
    ("hyperliquid", "funding", "perp", "ETH"): midnight("2023-05-12"),
    ("hyperliquid", "funding", "perp", "HYPE"): midnight("2024-12-05"),
}
KRAKEN_FULL_THROUGH = midnight("2026-10-01")


@dataclass(frozen=True)
class Stream:
    instrument: object
    feed: str

    @property
    def scope(self):
        return f"{self.instrument.id}/{self.feed}"

    def bounds(self, closed):
        i = self.instrument
        known = FLOORS.get(
            (
                i.exchange,
                "oi" if self.feed == "metrics" else self.feed,
                i.market,
                i.symbol,
            )
        )
        if self.feed == "metrics":
            return (
                max(midnight("2020-09-01"), i.listed_at or 0, known or 0) // DAY * DAY,
                7 * DAY,
                False,
            )
        if known is not None:
            return known, 7 * DAY, False
        duration = retention(i, self.feed)
        if self.feed == "funding" and i.exchange == "kraken":
            duration = 367 * DAY
        if self.feed == "oi" and i.inverse:
            return max(0, closed - duration), 7 * DAY, True
        if duration and not (i.exchange == "binance" and self.feed == "oi"):
            return max(0, closed - duration), duration, True
        floors = {
            "binance": "2017-08-17",
            "kraken": "2022-03-23",
            "hyperliquid": "2023-05-12",
        }
        floor = max(midnight(floors[i.exchange]), i.listed_at or 0)
        return floor // MINUTE * MINUTE, 7 * DAY, False


def read_json(path):
    try:
        value = load_json(path)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def cursor(db, dataset, scope):
    with existing(db) as con:
        return get_checkpoint(con, dataset, scope) if con is not None else None


def fresh(root, exchange, now):
    summary = read_json(root / "state" / f"crypto_{exchange}_health.json")
    latest = (
        summary.get("last_attempt_at")
        if summary.get("status") in ("ok", "partial")
        else summary.get("last_success_at")
    )
    last_bar = summary.get("last_bar_at")
    if not last_bar or not 0 <= now - iso_ms(last_bar) <= FRESH:
        return False
    if any("throttl" in error["error"].lower() for error in summary.get("errors", ())):
        return False
    # Leave the minute before a scheduled current poll clear.
    return (
        latest
        and 0 <= now - iso_ms(latest) <= FRESH
        and now % POLL_PERIOD < POLL_PERIOD - MINUTE
    )


def editions(now):
    today = datetime.fromtimestamp(now / 1000, timezone.utc).date()
    start = date(2026, 10, 1)
    yield "Full", KRAKEN_FULL_THROUGH
    while start < today:
        index = (start.month - 1) // 3
        end = date(start.year + (index == 3), (start.month + 2) % 12 + 1, 1)
        if end > today:
            break
        yield f"{start.year}Q{index + 1}", midnight(end)
        start = end


def kraken_archive_batch(db, i, edition, session, cache):
    scope = f"{i.id}/{edition}"
    prior = cursor(db, ARCHIVE, scope)
    if prior and prior.complete:
        return True
    path = kraken_member(session, edition, i.alt_symbol or i.symbol, cache)
    if path is None:
        return False
    stat = path.stat()
    signature = [stat.st_size, stat.st_mtime_ns]
    if prior and prior.cursor["signature"] == signature:
        digest = prior.cursor["digest"]
    else:
        # Metadata can change after a remount. A stored byte offset is safe
        # to reuse only if the archive member still has the same content.
        with path.open("rb") as raw:
            digest = file_digest(raw, "sha256").hexdigest()
        if prior and digest != prior.cursor["digest"]:
            raise ValueError(f"{path.name} changed after its partial import")
    offset = prior.cursor["offset"] if prior else 0
    with path.open(encoding="utf-8-sig", newline="") as handle:
        handle.seek(offset)
        rows = list(
            islice(
                archive_rows(iter(handle.readline, ""), "kraken", "bars", i.symbol),
                BATCH_SIZE,
            )
        )
        new_offset = handle.tell()
    if rows:
        append(
            db,
            [(i, "bars", row) for row in rows],
            source=f"archive:sha256:{digest}",
            priority="bulk",
            progress=dict(
                dataset=ARCHIVE,
                scope=scope,
                cursor=dict(offset=new_offset, digest=digest, signature=signature),
                mode="backfill",
                rows=len(rows),
            ),
        )
        return False
    if not prior:
        raise ValueError(f"No observations in {path.name}")
    with db.write(priority="bulk", mark="archive") as con:
        con.execute(
            """
            INSERT INTO crypto_archive_imports (instrument, feed, sha256, csv_member, publisher_file, source_rows)
            VALUES (?, 'bars', ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """,
            [
                i.id,
                digest,
                path.name.split("-", 1)[-1],
                path.name,
                prior.rows_committed,
            ],
        )
        set_checkpoint(
            con, ARCHIVE, prior.cursor, scope, mode="backfill", complete=True
        )
    return True


def rest_slice(db, client, stream, start, end):
    total = 0
    batch = []
    i = stream.instrument
    for page in client.pages(i, stream.feed, start, end):
        total += len(page)
        batch.extend((stream.instrument, stream.feed, row) for row in page)
        if len(batch) >= BATCH_SIZE:
            append(db, batch[:BATCH_SIZE], priority="bulk")
            del batch[:BATCH_SIZE]
    append(db, batch, priority="bulk")
    if not total and (i.exchange, stream.feed, i.market, i.symbol) in FLOORS and stream.feed == "bars":  # fmt: skip
        # The publisher has bars since its known start. An empty answer is an outage, and the walk must not pass it.
        raise ValueError(f"No bars for {i.id} between {start} and {end}")
    return total


def backfill_slice(db, stream, session, cache, now, repair=None):
    i, feed = stream.instrument, stream.feed
    closed = now // MINUTE * MINUTE
    # Funding and limited-retention candles are rescanned daily, while older recoverable history uses a durable walk.
    floor, width, rolling = stream.bounds(closed)
    scope = stream.scope
    if rolling:
        scope += (
            "/" + datetime.fromtimestamp(now / 1000, timezone.utc).date().isoformat()
        )
    prior = cursor(db, HISTORY, scope)
    if (
        repair is None
        and prior
        and prior.complete
        and i.exchange == "binance"
        and feed in ("oi", "metrics")
    ):
        with existing(db) as con:
            gaps = checkpoints(con, PUBLISHER_GAP) if con is not None else []
        due = [
            gap
            for gap in gaps
            if gap.scope.startswith(scope + "/")
            and "day" in gap.cursor
            and gap.cursor.get("retry_at", 0) <= now
        ]
        if due:
            repair = midnight(
                min(
                    due, key=lambda gap: (gap.cursor.get("retry_at", 0), gap.scope)
                ).cursor["day"]
            )
    if repair is None and prior and prior.complete:
        # A newly published Kraken quarter is still checked below.
        if not (i.exchange == "kraken" and i.market == "spot"):
            return False
        if all(
            (entry := cursor(db, ARCHIVE, f"{i.id}/{edition}")) and entry.complete
            for edition, _ in editions(now)
        ):
            return False

    if i.exchange == "kraken" and i.market == "spot":
        if repair is None and not prior:
            rows = rest_slice(db, CLIENTS[i.exchange](session), stream, floor, closed)
            with db.write(priority="bulk", mark=None) as con:
                set_checkpoint(
                    con,
                    HISTORY,
                    floor,
                    scope,
                    rows=rows,
                    mode="backfill",
                    complete=True,
                )
            return True
        for edition, end in editions(now):
            if repair is not None and (
                repair >= end or (edition != "Full" and repair < KRAKEN_FULL_THROUGH)
            ):
                continue
            if (entry := cursor(db, ARCHIVE, f"{i.id}/{edition}")) and entry.complete:
                continue
            gap_scope = f"{i.id}/{edition}"
            absent = cursor(db, "crypto.publisher_gap", gap_scope)
            if absent and not repair and now < absent.cursor.get("retry_at", 0):
                return False
            try:
                kraken_archive_batch(db, i, edition, session, cache)
            except MissingArchiveMember:
                with db.write(priority="bulk", mark=None) as con:
                    set_checkpoint(
                        con, ARCHIVE, {}, gap_scope, mode="backfill", complete=True
                    )
                return True
            except requests.HTTPError as error:
                if (
                    edition == "Full"
                    or error.response is None
                    or error.response.status_code != 404
                ):
                    raise
                with db.write(priority="bulk", mark=None) as con:
                    set_checkpoint(
                        con,
                        "crypto.publisher_gap",
                        {"retry_at": now + 6 * HOUR},
                        gap_scope,
                        mode="backfill",
                    )
                return True
            if absent:
                with db.write(priority="bulk", mark=None) as con:
                    con.execute(
                        "DELETE FROM _ingest_checkpoints WHERE dataset = 'crypto.publisher_gap' AND scope = ?",
                        [gap_scope],
                    )
            return True
        if repair and repair >= floor:
            rest_slice(
                db,
                CLIENTS[i.exchange](session),
                stream,
                repair,
                min(repair + DAY, closed),
            )
            return True
        return False

    end = int(prior.cursor) if prior else closed
    if repair is not None:
        end = min(repair + DAY, closed)
    if end <= floor:
        return False
    start = max(floor, (repair if repair is not None else end - width))
    rows = 0
    resolved, missing = [], ()
    if i.exchange == "binance" and feed in ("oi", "metrics") and not i.inverse:
        limit = (
            closed - retention(i, "oi")
            if feed == "oi"
            else closed // DAY * DAY - 2 * DAY
        )
        if feed == "metrics" and repair is None:
            end = min(end, limit)
            start = max(floor, end - width)
            if start >= end:
                return False
        if start < limit and end > limit and repair is None:
            start = limit
        if feed == "metrics" or end <= limit or (repair is not None and start < limit):
            last_day = (end - 1) // DAY * DAY
            start = max(floor, last_day - 6 * DAY) if repair is None else repair
            missed = []
            for day in range(start, last_day + DAY, DAY):
                label = (
                    datetime.fromtimestamp(day / 1000, timezone.utc).date().isoformat()
                )
                with binance_metrics(session, i.symbol, label, cache) as artifact:
                    if artifact is None:
                        missed.append(label)
                    else:
                        path, digest = artifact
                        rows += import_file(db, i, feed, path, expected_sha256=digest)
                        resolved.append(f"{stream.scope}/{label}")
            missing = tuple(missed)
        else:
            rows = rest_slice(db, CLIENTS[i.exchange](session), stream, start, end)
    else:
        rows = rest_slice(db, CLIENTS[i.exchange](session), stream, start, end)
    with db.write(priority="bulk", mark=None) as con:
        if resolved:
            con.execute(
                "DELETE FROM _ingest_checkpoints WHERE dataset = 'crypto.publisher_gap' AND scope IN (SELECT unnest(?))",
                [resolved],
            )
        if missing:
            for day in missing:
                set_checkpoint(
                    con,
                    PUBLISHER_GAP,
                    {"day": day, "retry_at": now + DAY},
                    f"{stream.scope}/{day}",
                    mode="backfill",
                )
        if not repair:
            set_checkpoint(
                con,
                HISTORY,
                start,
                scope,
                rows=rows,
                mode="backfill",
                complete=start <= floor,
            )
    return True


def summary(root, st, failures, tried, cooldown, exchanges=None):
    counts = {}
    ranges = []
    for exchange in EXCHANGES:
        db = st.database_for(exchange)
        rows = coverage(db)
        with existing(db) as con:
            gaps = checkpoints(con, "crypto.publisher_gap") if con is not None else []
            positions = (
                {
                    entry.scope: entry.cursor
                    for entry in checkpoints(con, HISTORY)
                    if not entry.complete
                }
                if con is not None
                else {}
            )
        counts[f"{exchange}_missing_archive_days"] = len(gaps)
        for row in rows:
            cadences = {
                "bars": MINUTE,
                "oi": 5 * MINUTE if exchange == "binance" else MINUTE,
            }
            if exchange != "binance":
                cadences["funding"] = HOUR
            step = cadences.get(row["feed"])
            span = iso_ms(row["last"]) - iso_ms(row["first"])
            missing = (
                max(0, (span + step // 2) // step + 1 - row["records"])
                if step
                else None
            )
            position = positions.get(f"{row['instrument']}/{row['feed']}")
            ranges.append(
                {**row, "unobserved": missing, "next_before": utc_ms(position)}
            )
    now = int(time() * 1000)
    deferred = [
        exchange
        for exchange in (EXCHANGES if exchanges is None else sorted(exchanges))
        if now < cooldown.get(exchange, 0) or not fresh(root, exchange, now)
    ]
    atomic_write_json(
        dict(
            status="partial" if failures or deferred else "ok",
            generated_at=utc_ms(now),
            counts=counts,
            history=ranges,
            errors=failures,
            deferred=deferred,
            tried=tried,
            cooldown=cooldown,
        ),
        root / "state" / "crypto_history.json",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instrument")
    parser.add_argument(
        "--feed",
        choices=(
            "bars",
            "funding",
            "oi",
            "metrics",
            "account_ratio",
            "top_accounts",
            "top_positions",
            "taker",
            "interest_value",
            "liquidation_total",
            "mark",
            "index",
            "premium",
        ),
    )
    parser.add_argument(
        "--repair",
        type=date.fromisoformat,
        help="Recheck the UTC day or its publisher archive",
    )
    args = parser.parse_args(argv)
    if args.repair and not (args.instrument and args.feed):
        parser.error("--repair requires --instrument and --feed")
    if args.instrument:
        item = instruments(ROOT).get(args.instrument)
        if item is None:
            parser.error("Unknown instrument")
        if item.exchange not in EXCHANGES:
            parser.error("Historical collection is unavailable for this exchange")
        listings = (item,)
    else:
        listings = selected(ROOT, backfill=True)
    streams = [
        Stream(item, feed)
        for item in listings
        for feed in (
            *provider_feeds(item),
            *derivative_feeds(item),
            *(
                ("metrics",)
                if item.exchange == "binance"
                and item.market == "perp"
                and not item.inverse
                else ()
            ),
        )
        if args.feed in (None, feed)
    ]
    if not streams:
        if not args.instrument and not args.feed:
            return 0
        parser.error("No stream matches")
    st = storage.for_root(ROOT)
    lock = try_flock(st.settings.lock_dir / "crypto-history.lock", True)
    if lock is None:
        return 0
    try:
        previous = read_json(ROOT / "state" / "crypto_history.json")
        tried = previous.get("tried", {})
        cooldown = previous.get("cooldown", {})
        deadline = monotonic() + 55
        failures, blocked = [], set()
        now = int(time() * 1000)
        repair = midnight(args.repair) if args.repair else None
        if repair is not None and repair >= now:
            parser.error("--repair must start in the past")
        slices = 0
        for stream in sorted(streams, key=lambda value: tried.get(value.scope, 0)):
            i = stream.instrument
            if monotonic() >= deadline:
                break
            if (
                i.exchange in blocked
                or now < cooldown.get(i.exchange, 0)
                or not fresh(ROOT, i.exchange, int(time() * 1000))
            ):
                continue
            db = st.database_for(i.exchange)
            db._prepare_dir()
            cache = (
                st.settings.archive_dir or db.path.parent.parent
            ) / "crypto-backfill"
            cache.mkdir(exist_ok=True)
            tried[stream.scope] = now
            try:
                with requests.Session() as session:
                    slices += backfill_slice(db, stream, session, cache, now, repair)
            except Throttled as error:
                cooldown[i.exchange] = int(time() * 1000) + error.delay * 1000
                failures.append({"item": stream.scope, "error": str(error)})
                blocked.add(i.exchange)
            except (
                OSError,
                ValueError,
                BadZipFile,
                requests.RequestException,
            ) as error:
                failures.append({"item": stream.scope, "error": str(error)})
            if slices >= MAX_SLICES:
                break
        summary(
            ROOT,
            st,
            failures,
            tried,
            cooldown,
            {stream.instrument.exchange for stream in streams},
        )
        return int(bool(failures))
    finally:
        lock.release()
