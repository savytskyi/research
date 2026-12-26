"""Load Crypto trades from public REST or a publisher archive, in bounded batches."""

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import file_digest
import json
from pathlib import Path

import requests

from backend.common.common import ROOT, atomic_write_json
from . import trade_gaps
from .archive import archive_text
from .catalog import instruments, now_ms
from .flow_decode import binance_api, binance_trade, hyperliquid_trade, trade
from .flow_storage import FlowStorage
from .http import PublicApi
from .hyperliquid import INFO
from .kraken import SPOT as KRAKEN
from .model import HOUR


def rest_pages(api, item, start, end):
    if item.exchange == "binance" and item.market == "spot":
        rows = api.query(
            binance_api(item) + "/trades", params={"symbol": item.symbol, "limit": 1000}
        )
        if rows and rows[0]["time"] > start and len(rows) == 1000:
            raise ValueError(
                "Start is outside the raw Binance spot REST window. Use a Vision trades archive."
            )
        yield [
            trade(
                row["id"],
                row["time"],
                "sell" if row["isBuyerMaker"] else "buy",
                row["price"],
                row["qty"],
            )
            for row in rows
            if start <= row["time"] < end
        ]
    elif item.exchange == "binance":
        cursor = None
        while start < end:
            stop = min(start + HOUR, end)
            params = {"symbol": item.symbol, "limit": 1000}
            if cursor is None:
                params.update(startTime=start, endTime=stop - 1)
            else:
                params["fromId"] = cursor
            rows = api.query(binance_api(item) + "/aggTrades", params=params)
            batch = [binance_trade(row) for row in rows if start <= row["T"] < end]
            yield batch
            # ID paging preserves all events that share the same millisecond.
            if rows and (len(rows) == 1000 or cursor is not None):
                following = rows[-1]["a"] + 1
                if rows[-1]["T"] >= end or len(rows) < 1000:
                    return
                if cursor is not None and following <= cursor:
                    raise ValueError("Binance aggregate-trade cursor did not advance")
                cursor = following
            elif cursor is not None:
                return
            else:
                start = stop
    elif item.exchange == "kraken" and item.market == "spot":
        cursor = start * 1_000_000
        while True:
            response = api.query(
                KRAKEN + "/Trades",
                params={"pair": item.symbol, "since": cursor, "count": 1000},
            )
            if response["error"]:
                raise ValueError(response["error"])
            data = response["result"]
            following = int(data.pop("last"))
            (rows,) = data.values()
            yield [
                trade(
                    row[6],
                    int(Decimal(str(row[2])) * 1_000_000),
                    row[3],
                    row[0],
                    row[1],
                )
                for row in rows
                if start <= Decimal(str(row[2])) * 1000 < end
            ]
            if not rows or following <= cursor or following >= end * 1_000_000:
                return
            cursor = following
    else:
        body = {"type": "recentTrades", "coin": item.stream_symbol}
        rows = [hyperliquid_trade(row) for row in api.query(INFO, body=body)]
        if rows and min(row["time_us"] for row in rows) > start * 1000:
            raise ValueError("Start is outside the Hyperliquid recent-trade window")
        yield [row for row in rows if start * 1000 <= row["time_us"] < end * 1000]


def archive_rows(path, item, member):
    if item.exchange == "hyperliquid":
        if member or path.suffix not in (".json", ".jsonl"):
            raise ValueError(
                "Choose a decompressed Hyperliquid node_fills_by_block JSONL archive"
            )
        with path.open() as handle:
            for line in handle:
                if line.strip():
                    for _, fill in json.loads(line)["events"]:
                        if (
                            fill["coin"] == item.stream_symbol
                            and fill.get("crossed") is True
                        ):
                            yield hyperliquid_trade(fill)
        return
    if item.exchange == "kraken" and item.market != "spot":
        raise ValueError("Kraken trade archive import supports spot listings")
    with archive_text(path, member, stage=False) as (handle, name):
        label = Path(name or path.name).name
        if item.exchange == "kraken":
            known = {
                value.upper().replace("/", "")
                for value in (item.symbol, item.alt_symbol, item.stream_symbol)
                if value
            }
            stem = Path(label).stem.upper()
            if not any(
                stem == key or stem.startswith(key + "_") or stem.startswith(key + "-")
                for key in known
            ):
                raise ValueError("Choose the archive CSV for this Kraken pair")
            reader = csv.reader(handle)
            if next(reader, None) != [
                "timestamp",
                "price",
                "volume",
                "type",
                "order_type",
                "misc",
                "trade_id",
            ]:
                raise ValueError(
                    "Use the Kraken seven-column CSV containing trade IDs and aggressor sides"
                )
            for row in reader:
                if not row:
                    continue
                stamp, price, quantity, side, _, _, identity = row
                yield trade(
                    identity, int(Decimal(stamp) * 1_000_000), side, price, quantity
                )
            return
        archive_type = "trades" if item.market == "spot" else "aggTrades"
        if not label.startswith(f"{item.symbol}-{archive_type}-"):
            raise ValueError(
                f"Expected a Binance Vision {item.symbol}-{archive_type} archive"
            )
        for row in csv.reader(handle):
            if not row or row[0] in (
                "id",
                "trade_id",
                "agg_trade_id",
                "aggregate_trade_id",
            ):
                continue
            if item.market == "spot":
                identity, px, qty, _, stamp, maker, *_ = row
                fills = 1
            else:
                identity, px, qty, first, last, stamp, maker, *_ = row
                fills = int(last) - int(first) + 1
            if maker.lower() not in ("true", "false"):
                raise ValueError("Invalid Binance maker flag")
            yield trade(
                identity,
                stamp,
                "sell" if maker.lower() == "true" else "buy",
                px,
                qty,
                fills,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instrument")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path)
    source.add_argument("--rest", action="store_true")
    parser.add_argument("--member")
    parser.add_argument("--sha256")
    parser.add_argument(
        "--since",
        type=lambda stamp: datetime.fromisoformat(stamp).astimezone(timezone.utc),
    )
    parser.add_argument(
        "--until",
        type=lambda stamp: datetime.fromisoformat(stamp).astimezone(timezone.utc),
    )
    args = parser.parse_args()
    item = instruments(ROOT).get(args.instrument)
    if item is None:
        parser.error("Unknown instrument")
    st = FlowStorage(ROOT)
    count = 0

    def append(rows):
        nonlocal count
        if rows:
            st.append(item, "trades", rows)
            count += len(rows)

    if args.archive:
        with args.archive.open("rb") as raw:
            digest = file_digest(raw, "sha256").hexdigest()
        if args.sha256 and args.sha256.lower() != digest:
            parser.error("Publisher checksum mismatch")
        marker = (
            ROOT
            / "state"
            / "crypto_flow_imports"
            / f"{item.id.encode().hex()}-{digest}-{(args.member or '').encode().hex()}.json"
        )
        if marker.is_file():
            print("Archive already imported")
            return
        batch = []
        for row in archive_rows(args.archive, item, args.member):
            batch.append(row)
            if len(batch) == 50_000:
                append(batch)
                batch.clear()
        append(batch)
        atomic_write_json(dict(rows=count), marker)
    else:
        if trade_gaps.supported(item):
            parser.error("Use backend.markets.crypto.trade_gaps for Kraken perpetuals")
        if not args.since or args.member or args.sha256:
            parser.error("REST requires --since and accepts --until")
        start = int(args.since.timestamp() * 1000)
        end = int(args.until.timestamp() * 1000) if args.until else now_ms()
        if end <= start:
            parser.error("--until must be after --since")
        with requests.Session() as session:
            api = PublicApi(session, {"public": 1.2})
            batch = []
            try:
                for page in rest_pages(api, item, start, end):
                    batch.extend(page)
                    if len(batch) >= 20_000:
                        append(batch)
                        batch.clear()
            finally:
                append(batch)
    print(f"{item.id}: wrote {count:,} trade rows")


if __name__ == "__main__":
    main()
