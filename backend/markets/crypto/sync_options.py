"""Capture perishable options chains and resume public Deribit trade collection."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import sys
from time import time


import pyarrow as pa
import requests

import backend.storage as storage
from backend.common.data_providers import enabled
from backend.markets.crypto.deribit import (
    ASSETS,
    CURRENCIES,
    Deribit,
    instrument,
    number,
    quote_row,
    trade_row,
)
from backend.markets.crypto.kraken import Kraken, SPOT
from backend.markets.crypto.option_metrics import DAY, atm30, curve
from backend.markets.crypto.store import existing
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.locks import try_flock

DB = "deribit"
PREFIX = "deribit_option_"
MINUTE = 60_000
LIVE_LAG = 30_000
ARCHIVE_LAG = 2 * DAY
ERRORS = (ValueError, KeyError, TypeError, requests.RequestException)


def ms():
    return int(time() * 1000)


def iso(value):
    return (
        datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
        if value is not None
        else None
    )


def write_rows(con, table, rows, distinct=False):
    if not rows:
        return
    con.register("option_batch", pa.Table.from_pylist(rows))
    try:
        # All keyed tables are immutable on retry. Chain rows share the atomic run transaction.
        conflict = " ON CONFLICT DO NOTHING" if distinct else ""
        con.execute(
            f"INSERT INTO {PREFIX}{table} BY NAME SELECT * FROM option_batch{conflict}"
        )
    finally:
        con.unregister("option_batch")


# The book summary lists every open instrument, also without quotes.
MIN_QUOTED_SHARE = 0.5


def capture(db, client, currency, assets, samples, report):
    raw = client.get(
        "get_instruments", currency=currency, kind="option", expired="false"
    )
    quotes = client.get(
        "get_book_summary_by_currency", currency=currency, kind="option"
    )
    captured = ms()
    catalog = {
        row["instrument_name"]: {
            **instrument(row),
            "specification": json.dumps(row, default=str),
        }
        for row in raw
        if row["base_currency"] in assets
        and row["is_active"]
        and row.get("state", "open") == "open"
        and row["expiration_timestamp"] > captured
    }
    entries = [
        quote_row(row, captured) for row in quotes if row["instrument_name"] in catalog
    ]
    quote_usd = (
        report("USDC/USD", client.index, "usdc_usd") if currency == "USDC" else 1.0
    )
    runs, atms, missing = [], [], []
    for asset in assets:
        active = [r for r in catalog.values() if r["asset"] == asset]
        chain = [r for r in entries if catalog[r["symbol"]]["asset"] == asset]
        if not chain or len(chain) < len(active) * MIN_QUOTED_SHARE:
            # Open interest, gamma and max pain of a fragment would look like a market move.
            missing.append(f"{asset}/{currency} ({len(chain)} of {len(active)} quoted)")
            continue
        index = report(f"{asset}/USD index", client.index, f"{asset.lower()}_usd")
        eligible = [r for r in chain if r["forward"] and (r["oi"] or r["volume"])]
        eligible.sort(
            key=lambda r: (
                catalog[r["symbol"]]["expiry"],
                abs(catalog[r["symbol"]]["strike"] / r["forward"] - 1),
            )
        )
        for row in eligible[:samples]:
            ticker = report(
                row["symbol"], client.get, "ticker", instrument_name=row["symbol"]
            )
            if ticker and ticker.get("greeks"):
                row.update(
                    greek_time=ticker["timestamp"],
                    **{
                        key: number(ticker["greeks"].get(key))
                        for key in ("delta", "gamma", "vega", "theta", "rho")
                    },
                )
        term = curve([{**catalog[r["symbol"]], **r} for r in chain], captured)
        runs.append(
            dict(
                asset=asset,
                settlement=currency,
                captured=captured,
                listed=len(active),
                observed=len(chain),
                spot_usd=index,
                quote_usd=quote_usd,
            )
        )
        atms.append(
            dict(asset=asset, settlement=currency, captured=captured, iv30=atm30(term))
        )
    if runs:
        with db.write(priority="urgent") as con:
            write_rows(con, "instruments", list(catalog.values()), distinct=True)
            write_rows(con, "runs", runs, distinct=True)
            write_rows(con, "chain", entries)
            write_rows(con, "atm", atms, distinct=True)
    if missing:
        raise ValueError(f"No complete option chain for {', '.join(missing)}")


def spot_history(db, client, asset):
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    with existing(db) as con:
        if (
            con is not None
            and con.execute(
                f"SELECT max(day) FROM {PREFIX}spot_daily WHERE asset = ?", [asset]
            ).fetchone()[0]
            == yesterday
        ):
            return
    symbol = {"BTC": "XXBTZUSD", "ETH": "XETHZUSD"}[asset]
    result = client.get(SPOT + "/OHLC", pair=symbol, interval=1440)["result"]
    rows = [
        dict(
            asset=asset,
            day=datetime.fromtimestamp(r[0], timezone.utc).date(),
            close=number(r[4], positive=True),
        )
        for r in result[symbol][:-1]
    ]
    with db.write() as con:
        write_rows(
            con,
            "spot_daily",
            [row for row in rows if row["close"] is not None],
            distinct=True,
        )


def trade_cursor(db, feed, currency, start, end):
    with existing(db) as con:
        if con is None:
            return start
        # Coalesce known coverage logically. A manual backfill can overlap other runs.
        rows = con.execute(
            f"""SELECT started, ended FROM {PREFIX}trade_coverage
            WHERE feed = ? AND currency = ? AND ended > ? AND started < ? ORDER BY started""",
            [feed, currency, start, end],
        ).fetchall()
    for lo, hi in rows:
        if lo > start:
            break
        start = max(start, hi)
    return min(start, end)


def collect_trades(db, client, currency, assets, feed, start, end, pages):
    if end <= start:
        return
    cursor = trade_cursor(db, feed, currency, start, end)
    rows, coverage = {}, []
    for _ in range(pages):
        if cursor >= end:
            break
        raw, boundary = client.history_page(
            currency, cursor, end, host="www" if feed == "recent" else "history"
        )
        received = ms()
        selected = [
            row
            for item in raw
            if (row := trade_row(item, currency, received, assets)) is not None
        ]
        rows.update((row["id"], row) for row in selected)
        coverage.append(
            dict(
                feed=feed,
                currency=currency,
                started=cursor,
                ended=boundary,
                records=len(selected),
            )
        )
        cursor = boundary
    if coverage:
        with db.write(priority="urgent" if feed == "recent" else "bulk") as con:
            write_rows(con, "trades", list(rows.values()), distinct=True)
            write_rows(con, "trade_coverage", coverage, distinct=True)
    return cursor


def recent_start(db, currency, now, initial_minutes):
    with existing(db) as con:
        latest = (
            con.execute(
                f"""SELECT max(ended) FROM {PREFIX}trade_coverage
            WHERE feed = 'recent' AND currency = ?""",
                [currency],
            ).fetchone()[0]
            if con is not None
            else None
        )
    return latest if latest is not None else now - initial_minutes * MINUTE


def summarize(db, errors, root, enabled=True):
    counts, history = {}, []
    with existing(db) as con:
        if con is not None:
            for label, relation, group, column in (
                ("chain snapshots", "runs", "asset || '/' || settlement", "captured"),
                ("option trades", "trades", "asset || '/' || currency", "event"),
                ("spot closes", "spot_daily", "asset", "epoch_ms(day::TIMESTAMP)"),
            ):
                rows = con.execute(f"""SELECT {group}, min({column}), max({column}), count(*)
                    FROM {PREFIX}{relation} GROUP BY 1 ORDER BY 1""").fetchall()
                counts[label] = sum(row[3] for row in rows)
                history.extend(
                    dict(
                        instrument=name,
                        feed=label,
                        first=iso(first),
                        last=iso(last),
                        records=count,
                    )
                    for name, first, last, count in rows
                )
            # Interval counts describe checked windows, including windows with zero trades.
            for (
                feed,
                currency,
                first,
                last,
                windows,
            ) in con.execute(f"""SELECT feed, currency, min(started),
                max(ended), count(*) FROM {PREFIX}trade_coverage GROUP BY 1, 2 ORDER BY 1, 2""").fetchall():
                history.append(
                    dict(
                        instrument=currency,
                        feed=f"{feed} queried windows",
                        first=iso(first),
                        last=iso(last),
                        records=windows,
                    )
                )
    live_path = root / "state" / "crypto_options_live.json"
    try:
        live = json.loads(live_path.read_text())
        if ms() - live.pop("checked") > 180_000:
            live.update(state="stale")
    except (OSError, ValueError, KeyError):
        live = None
    atomic_write_json(
        dict(
            live=live,
            status="disabled" if not enabled else "partial" if errors else "ok",
            generated_at=utc_now(),
            counts=counts,
            history=history,
            errors=errors,
        ),
        root / "state" / "crypto_options_health.json",
    )


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill-from", type=date.fromisoformat)
    parser.add_argument(
        "--backfill-to", type=date.fromisoformat, help="Exclusive UTC date"
    )
    parser.add_argument("--currency", choices=CURRENCIES)
    parser.add_argument("--pages", type=int, default=30)
    args = parser.parse_args(argv)
    if (
        bool(args.backfill_from) != bool(args.backfill_to)
        or (args.backfill_from and args.backfill_from >= args.backfill_to)
        or not 1 <= args.pages <= 100
    ):
        parser.error("Supply an increasing UTC date range and 1–100 pages")
    if args.currency and not args.backfill_from:
        parser.error("--currency requires a backfill range")
    config = json.loads((root / "config" / "crypto_options.json").read_text())
    assets = tuple(asset for asset in ASSETS if asset in config["assets"])
    currencies = (*assets, "USDC") if config["linear_usdc"] and assets else assets
    if not currencies:
        parser.error("Select BTC and/or ETH in config/crypto_options.json")
    st = storage.for_root(root)
    db = st.database(DB)
    if not config["enabled"] or not enabled("deribit", root):
        summarize(db, [], root, enabled=False)
        return 0
    lock = try_flock(st.settings.lock_dir / "deribit-options.lock", True)
    if lock is None:
        print("Deribit options collector already running")
        return 0
    errors = []

    def report(item, func, *params, **kwargs):
        try:
            return func(*params, **kwargs)
        except ERRORS as error:
            print(f"{item}: {error}", file=sys.stderr)
            errors.append(dict(item=item, error=str(error)[:350]))
            return None

    try:
        with requests.Session() as session:
            client = Deribit(session)
            now = ms()
            if args.backfill_from:
                start, end = (
                    (d - date(1970, 1, 1)).days * DAY
                    for d in (args.backfill_from, args.backfill_to)
                )
                if end > now - ARCHIVE_LAG:
                    parser.error("The archive end must be at least two days old")
                for currency in (args.currency,) if args.currency else currencies:
                    cursor = report(
                        f"{currency} archive",
                        collect_trades,
                        db,
                        client,
                        currency,
                        assets,
                        "archive",
                        start,
                        end,
                        args.pages,
                    )
                    print(
                        f"{currency} archive covered through {iso(cursor)} (requested {iso(end)})"
                    )
            else:
                for currency in currencies:
                    report(
                        f"{currency} chain",
                        capture,
                        db,
                        client,
                        currency,
                        assets if currency == "USDC" else (currency,),
                        max(0, min(10, config["ticker_samples_per_chain"])),
                        report,
                    )
                for currency in currencies:
                    start = recent_start(
                        db, currency, now, config["initial_trade_minutes"]
                    )
                    # Use the archive for outages older than the recent service's retention.
                    if start < now - ARCHIVE_LAG:
                        cursor = report(
                            f"{currency} gap",
                            collect_trades,
                            db,
                            client,
                            currency,
                            assets,
                            "archive",
                            start,
                            now - ARCHIVE_LAG,
                            5,
                        )
                        if cursor != now - ARCHIVE_LAG:
                            continue
                        start = cursor
                    report(
                        f"{currency} recent trades",
                        collect_trades,
                        db,
                        client,
                        currency,
                        assets,
                        "recent",
                        start,
                        now - LIVE_LAG,
                        8,
                    )
                for asset in assets:
                    report(
                        f"{asset} Kraken close",
                        spot_history,
                        db,
                        Kraken(session),
                        asset,
                    )
                days = config["automatic_archive_days"]
                if days > 2:
                    # Align the seed to UTC dates so repeated runs advance the same checkpoint.
                    with existing(db) as con:
                        first = (
                            con.execute(
                                f"SELECT min(captured) FROM {PREFIX}runs"
                            ).fetchone()[0]
                            if con
                            else None
                        )
                    start = ((first or now) // DAY - days) * DAY
                    for currency in currencies:
                        report(
                            f"{currency} archive",
                            collect_trades,
                            db,
                            client,
                            currency,
                            assets,
                            "archive",
                            start,
                            now - ARCHIVE_LAG,
                            max(0, config["archive_pages_per_run"]),
                        )
        summarize(db, errors, root)
    finally:
        lock.release()
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
