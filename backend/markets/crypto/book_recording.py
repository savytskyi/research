"""Measure compact storage for accepted books from the shared core workers."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
from time import monotonic, process_time, sleep

import pyarrow as pa
import pyarrow.parquet as pq

from backend.common.testguard import check_write_path
from .book_stream import MAX_VIEW, VERSION
from .catalog import now_ms

PILOT_BOOKS = (
    "binance:spot:BTCUSDT",
    "binance:spot:ETHUSDT",
    "kraken:spot:XXBTZUSD",
    "kraken:spot:XETHZUSD",
)
SCHEMA = pa.schema(
    [
        ("instrument", pa.string()),
        ("time_ms", pa.int64()),
        ("kind", pa.string()),
        ("revision", pa.int64()),
        ("base", pa.int64()),
        ("sequence", pa.int64()),
        ("event_ms", pa.int64()),
        ("generation", pa.int64()),
        ("session", pa.string()),
        ("changes", pa.binary()),
    ]
)


def diff(previous, current):
    changes = []
    for before, after in zip(previous, current, strict=True):
        prior = dict(before)
        updated = [pair for pair in after if prior.get(pair[0]) != pair[1]]
        removed = [[price, None] for price in prior.keys() - dict(after).keys()]
        changes.append(updated + removed)
    return changes


def record_row(event, previous, checkpoint_ms=60_000):
    _, stamp, instrument, data = event
    row = {"instrument": instrument, "time_ms": stamp, "kind": "gap"}
    if data is None:
        return row, None
    bids, asks, received, event_ms, revision, sequence, generation, _, _, session = data
    sides = [bids, asks]
    row.update(
        revision=revision,
        sequence=sequence,
        event_ms=event_ms,
        generation=generation,
        session=session,
        time_ms=received,
    )
    boundary = previous is None
    if not boundary:
        last, base, epoch, old_session, before = previous
        boundary = (epoch, old_session) != (
            generation,
            session,
        ) or received - last >= checkpoint_ms
    if boundary:
        last = received
        row.update(
            kind="snapshot", changes=json.dumps(sides, separators=(",", ":")).encode()
        )
    else:
        row.update(
            kind="update",
            base=base,
            changes=json.dumps(diff(before, sides), separators=(",", ":")).encode(),
        )
    return row, (last, revision, generation, session, sides)


def replay(directory):
    states = {}
    counts = {"snapshot": 0, "update": 0, "gap": 0}
    started = monotonic()
    for path in sorted(
        directory.glob("*/*/*.parquet"),
        key=lambda p: (p.parent.name, p.name, p.parent.parent.name),
    ):
        with pq.ParquetFile(path) as source:
            for batch in source.iter_batches(batch_size=2048, use_threads=False):
                for row in batch.to_pylist():
                    key, kind = row["instrument"], row["kind"]
                    counts[kind] += 1
                    if kind == "gap":
                        states.pop(key, None)
                        continue
                    payload = json.loads(row["changes"])
                    identity = (row["session"], row["generation"], row["revision"])
                    if kind == "snapshot":
                        sides = [dict(side) for side in payload]
                    else:
                        prior, sides = states[key]
                        if (
                            prior != (*identity[:2], row["base"])
                            or row["revision"] <= row["base"]
                        ):
                            raise ValueError(f"Broken revision chain for {key}")
                        for side, changes in zip(sides, payload, strict=True):
                            for price, quantity in changes:
                                if quantity is None:
                                    del side[price]
                                else:
                                    side[price] = quantity
                    states[key] = (identity, sides)
    return {"rows": counts, "seconds": round(monotonic() - started, 3)}


def partitions(rows):
    groups = {}
    for row in rows:
        day = (
            datetime.fromtimestamp(row["time_ms"] / 1000, timezone.utc)
            .date()
            .isoformat()
        )
        venue = row["instrument"].split(":", 1)[0]
        groups.setdefault((venue, day), []).append(row)
    return groups


def publish(directory, rows, number, remaining):
    files = []
    size = 0
    for (venue, day), batch in partitions(rows).items():
        buffer = pa.BufferOutputStream()
        pq.write_table(
            pa.Table.from_pylist(batch, schema=SCHEMA),
            buffer,
            compression="zstd",
            row_group_size=4096,
        )
        payload = buffer.getvalue()
        size += len(payload)
        if size > remaining:
            return 0
        files.append((venue, day, payload))
    for venue, day, payload in files:
        folder = directory / venue / day
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / f"{number:06d}.parquet"
        temporary = final.with_suffix(".tmp")
        with temporary.open("xb") as handle:
            handle.write(memoryview(payload))
        temporary.replace(final)
    return size


def run(path, directory, seconds, max_bytes):
    check_write_path(directory, "Crypto book recording")
    directory.mkdir(mode=0o700)
    started, cpu = monotonic(), process_time()
    rows, prior = [], {}
    counts = dict.fromkeys(PILOT_BOOKS, 0)
    bytes_written = batch_number = 0
    wire_bytes = 0
    max_batch_rows = 4096
    next_flush = started + 30
    status = "duration"
    last_stamp = now_ms()
    gap_events = 0
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(8)
        client.connect(str(path))
        with client.makefile("rb") as stream:

            def receive():
                nonlocal wire_bytes
                line = stream.readline(MAX_VIEW + 1)
                if len(line) > MAX_VIEW or not line.endswith(b"\n"):
                    raise ConnectionError(
                        "Market socket closed or frame exceeded the limit"
                    )
                wire_bytes += len(line)
                return json.loads(line)

            def send(operation, **params):
                client.sendall(
                    json.dumps(dict(version=VERSION, op=operation, **params)).encode()
                    + b"\n"
                )

            send("catalog")
            if not set(PILOT_BOOKS) <= set(receive()["regular_books"]):
                raise ValueError(
                    "Pilot instruments must already be in the core collection plan"
                )
            send("subscribe", books=list(PILOT_BOOKS), record=True)
            receive()
            while monotonic() - started < seconds:
                try:
                    send("view", pricePatches=True)
                    overflow = False
                    while True:
                        frame = receive()
                        if "stamp" in frame:
                            overflow = frame["overflow"]
                            last_stamp = frame["stamp"]
                            break
                        for event in frame["events"]:
                            key = event[2]
                            row, state = record_row(event, prior.get(key))
                            prior[key] = state
                            counts[key] += int(state is not None)
                            gap_events += int(state is None)
                            rows.append(row)
                except (OSError, KeyError, ValueError):
                    status = "transport_interrupted"
                    break
                if overflow:
                    status = "source_overflow"
                    break
                if rows and (len(rows) >= max_batch_rows or monotonic() >= next_flush):
                    size = publish(
                        directory, rows, batch_number, max_bytes - bytes_written
                    )
                    if not size:
                        status = "byte_limit"
                        rows.clear()
                        break
                    bytes_written += size
                    batch_number += 1
                    rows.clear()
                    next_flush = monotonic() + 30
                sleep(0.75)
    if status in ("transport_interrupted", "source_overflow"):
        rows.extend(
            {"instrument": key, "time_ms": max(last_stamp, now_ms()), "kind": "gap"}
            for key in PILOT_BOOKS
        )
    if rows:
        size = publish(directory, rows, batch_number, max_bytes - bytes_written)
        bytes_written += size
        if not size:
            status = "byte_limit"
    return {
        "status": status,
        "accepted_updates": counts,
        "disconnect_events": gap_events,
        "seconds": round(monotonic() - started, 3),
        "cpu_seconds": round(process_time() - cpu, 3),
        "wire_bytes": wire_bytes,
        "parquet_bytes": bytes_written,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket", type=Path)
    parser.add_argument(
        "output", type=Path, help="New directory for the bounded recording"
    )
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--max-bytes", type=int, required=True)
    args = parser.parse_args()
    if args.seconds <= 0 or args.max_bytes <= 0:
        parser.error("Choose positive duration and byte limits")
    stats = run(args.socket, args.output, args.seconds, args.max_bytes)
    stats["replay"] = replay(args.output)
    (args.output / "measurement.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
