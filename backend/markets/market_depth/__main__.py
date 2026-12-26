"""Market depth command line (docs/market-depth.md).

    python -m backend.markets.market_depth sync [--rehash]             # register the Depth Archive catalog (the scheduler job)
    python -m backend.markets.market_depth reconcile [--deep]          # read-only: catalog vs raw Parquet vs registered rows
    python -m backend.markets.market_depth recordings                  # JSON lines
    python -m backend.markets.market_depth instruments [--alias A] [--symbol S]
    python -m backend.markets.market_depth events --alias A --start-ns N --end-ns N [--types TRADE ...] [--raw] [--all-events]
                                  [--format jsonl|arrow] [--output FILE]
    python -m backend.markets.market_depth bars --alias A --start-ns N --end-ns N [--interval 60]   # OHLCV JSON
    python -m backend.markets.market_depth liquidity TABLE [--where column=value ...]
    python -m backend.markets.market_depth book --alias A --at-ns N [--levels 20]

Exit codes: 0 ok, 1 failure, 2 usage, 3 not configured (SR_DEPTH_ARCHIVE_ROOT unset).
"""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.ipc as ipc

from backend.common.common import ROOT
from backend.markets.market_depth import api, depth_import


SAFE_INTEGER = 2**53 - 1


def _safe(value):
    """Integers beyond JavaScript's exact range (epoch nanoseconds) as decimal strings, for web clients."""
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and abs(value) > SAFE_INTEGER
    ):
        return str(value)
    return value


def _emit_rows(rows, out, safe=False):
    for row in rows:
        out.write(
            json.dumps(_safe(row) if safe else row, default=str, sort_keys=True) + "\n"
        )


def _emit_table(table, fmt, output, safe=False):
    if fmt == "arrow":
        sink = open(output, "wb") if output else sys.stdout.buffer
        try:
            with ipc.new_stream(sink, table.schema) as writer:
                writer.write_table(table)
        finally:
            if output:
                sink.close()
        return
    out = open(output, "w") if output else sys.stdout
    try:
        _emit_rows(table.to_pylist(), out, safe)
    finally:
        if output:
            out.close()


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m backend.markets.market_depth",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--json-safe",
        action="store_true",
        help="JSON output: integers beyond 2^53 (epoch nanoseconds) as decimal strings, for web clients",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("crypto-viewport")
    p.add_argument("--instrument", required=True)
    p.add_argument("--against")
    p.add_argument("--start-ms", type=int, required=True)
    p.add_argument("--end-ms", type=int, required=True)
    p.add_argument("--low-price", type=float)
    p.add_argument("--high-price", type=float)
    p.add_argument(
        "--method", choices=("average", "latest", "maximum"), default="latest"
    )
    p.add_argument("--recorded", action="store_true")
    p.add_argument("--trade-seconds", type=int, default=0)
    p = sub.add_parser("crypto-calendar")
    p.add_argument("--instrument", required=True)
    p.add_argument("--month", type=date.fromisoformat, required=True)
    p.add_argument("--prepared-only", action="store_true")
    p = sub.add_parser("crypto-selection")
    p.add_argument("--instrument", required=True)
    p.add_argument("--from-date", type=date.fromisoformat)
    p.add_argument("--through", type=date.fromisoformat)
    p = sub.add_parser("crypto-prepare")
    p.add_argument("--instrument", required=True, action="append")
    p.add_argument("--start-ms", type=int, required=True)
    p.add_argument("--end-ms", type=int, required=True)
    p.add_argument("--trades", action="store_true")
    p = sub.add_parser("sync")
    p.add_argument("--rehash", action="store_true", help="re-verify every file digest")
    p = sub.add_parser("reconcile")
    p.add_argument(
        "--deep",
        action="store_true",
        help="also recompute the SHA-256 of all raw record bytes",
    )
    sub.add_parser("recordings")
    p = sub.add_parser("instruments")
    p.add_argument("--alias")
    p.add_argument("--symbol")
    p = sub.add_parser("events")
    p.add_argument("--alias")
    p.add_argument("--start-ns", type=int)
    p.add_argument("--end-ns", type=int)
    p.add_argument("--types", nargs="+")
    p.add_argument("--columns", nargs="+")
    p.add_argument("--raw", action="store_true", help="include raw_record bytes")
    p.add_argument(
        "--all-events",
        action="store_true",
        help="every verified raw event, not the canonical selection",
    )
    p.add_argument(
        "--flag-withheld",
        action="store_true",
        help="keep withheld rows with a withheld column",
    )
    p.add_argument("--limit", type=int)
    p.add_argument("--format", choices=("jsonl", "arrow"), default="jsonl")
    p.add_argument("--output", type=Path)
    p = sub.add_parser("bars")
    p.add_argument("--alias", required=True)
    p.add_argument("--start-ns", type=int, required=True)
    p.add_argument("--end-ns", type=int, required=True)
    p.add_argument("--interval", type=int, default=60, help="seconds")
    p = sub.add_parser("liquidity")
    p.add_argument("table", choices=api.LIQUIDITY_TABLES)
    p.add_argument("--where", nargs="*", default=[], metavar="COLUMN=VALUE")
    p.add_argument("--format", choices=("jsonl", "arrow"), default="jsonl")
    p.add_argument("--output", type=Path)
    p = sub.add_parser("book")
    p.add_argument("--alias", required=True)
    p.add_argument("--at-ns", type=int, required=True)
    p.add_argument("--levels", type=int, default=20)
    p = sub.add_parser(
        "history", help="inspect the published historical session archive"
    )
    p.add_argument(
        "action",
        choices=(
            "catalog",
            "calendar",
            "session",
            "best-quotes",
            "heatmap",
            "prepare",
            "prepare-scheduled",
            "progress",
            "prioritize",
        ),
    )
    p.add_argument("--source", default="depth_archive")
    p.add_argument("--selection", action="store_true")
    p.add_argument("--archive-generation")
    p.add_argument("--contract")
    p.add_argument(
        "--instrument",
        help="prioritize an instrument root, exchange:contract, or default",
    )
    p.add_argument("--date", type=date.fromisoformat)
    p.add_argument("--through", type=date.fromisoformat)
    p.add_argument("--numeric", action="store_true")
    p.add_argument("--low-price", type=float)
    p.add_argument("--high-price", type=float)
    p.add_argument("--start-ns", type=int)
    p.add_argument("--end-ns", type=int)
    return parser


def _prepare_scheduled(reader, root, state):
    from backend.common import obs
    from backend.markets.market_depth import (
        crypto_coverage,
        crypto_preparation,
        preparation,
        preparation_status as status,
    )

    with obs.context(
        archive_revision=reader.revision if reader is not None else "offline"
    ):
        status.record("attempt")
        if blocker := preparation.backfill_blocker(state):
            return {"paused": blocker}
        status.record("admitted")
        with status.stage("scheduled"):
            result = (
                preparation.prepare_scheduled(reader, state)
                if reader is not None
                else {"archive_offline": True}
            )
            # The futures stage often ends on a short load peak of its own making.
            if blocker := preparation.wait_for_quiet(state):
                return result | {"crypto_paused": blocker}
            with status.stage("crypto archive"):
                calendar = crypto_coverage.prepare_requested(
                    root, state, crypto_preparation.listings(root)
                )
                if calendar is not None:
                    result["crypto_calendar"] = calendar
                crypto = crypto_preparation.scheduled(root, state)
                if crypto is not None:
                    result["crypto"] = crypto
            return result


def _history_prepare(reader, args, root):
    from backend.markets.market_depth import archive_heatmap, preparation

    state = root / "state"
    if args.date and args.through and args.date > args.through:
        raise ValueError("The last trading date must be on or after the first")
    if args.action == "progress":
        return preparation.progress(reader, state)
    if args.action == "prioritize":
        return preparation.set_priority(
            reader, state, args.instrument, args.date, args.through
        )
    with preparation.worker(state) as held:
        if not held:
            return dict(running=True)
        preparation.limit_parallelism()
        if args.action == "prepare":
            return archive_heatmap.prepare(
                reader,
                state / archive_heatmap.CACHE,
                args.contract,
                args.date,
                args.through,
            )
        return _prepare_scheduled(reader, root, state)


def _run_history(args, root):
    from backend.markets.market_depth import history
    from backend.markets.market_depth.depth_archive import DepthArchive

    if args.source != "depth_archive":
        raise LookupError("Source not found")
    action = args.action
    if args.archive_generation is not None and action != "heatmap":
        raise ValueError("Archive generation applies to heatmap requests")
    if action == "prepare-scheduled":
        from backend.markets.market_depth import preparation

        preparation.wait_for_turn(root / "state")
    try:
        reader = DepthArchive(generation=args.archive_generation, state=root / "state")
    except depth_import.NotConfigured:
        if action != "prepare-scheduled":
            raise
        reader = None
    if action == "catalog":
        return reader.inventory(selection=args.selection)
    if action in ("prepare", "prepare-scheduled", "progress", "prioritize"):
        return _history_prepare(reader, args, root)
    if action == "heatmap":
        if not args.contract or ((args.start_ns is None) != (args.end_ns is None)):
            raise ValueError("Heatmap requires a contract and paired zoom bounds")
        return reader.heatmap(
            args.contract,
            args.date,
            args.through,
            args.start_ns,
            args.end_ns,
            numeric=args.numeric,
            prices=(args.low_price, args.high_price)
            if args.low_price is not None
            else None,
        )
    if not args.contract or not args.date:
        raise ValueError("History requires a contract and date")
    if action == "calendar":
        from backend.markets.market_depth import archive_heatmap

        first = args.date if args.through else args.date.replace(day=1)
        result = reader.calendar(args.contract, first, args.through)
        if result["days"]:
            by_day = {row["session_date"]: row for row in result["days"]}
            for row in by_day.values():
                row["tiles"] = dict(ready=0, preparing=0, unavailable=0)
            cache = root / "state" / archive_heatmap.CACHE
            _, entries = archive_heatmap.plan(
                reader, args.contract, first, max(by_day), cache=cache
            )
            for tile, *_ in entries:
                path = tile.path(cache)
                status = (
                    "unavailable"
                    if tile.reason or path.with_suffix(".error").is_file()
                    else "ready"
                    if (path / "metadata.json").is_file()
                    else "preparing"
                )
                if tile.day in by_day:
                    by_day[tile.day]["tiles"][status] += 1
        return result
    if action == "best-quotes":
        from . import archive_quotes

        return archive_quotes.read(reader, root / "state", args.contract, args.date)
    if action == "session":
        return reader.session(history.SessionKey(args.contract, args.date))
    raise ValueError("Unknown history action")


def _run_bars(args, root):
    table, pips = api.bars(
        root,
        alias=args.alias,
        start_ns=args.start_ns,
        end_ns=args.end_ns,
        interval_seconds=args.interval,
    )
    bars = []
    for row in table.to_pylist():
        bar = dict(
            time=row["bucket_ns"] // 1_000_000_000,
            bucket_ns=str(row["bucket_ns"]),
            volume=row["volume"],
            prints=row["prints"],
        )
        for name in ("open", "high", "low", "close"):
            bar[f"{name}_ticks"] = row[f"{name}_ticks"]
            bar[name] = row[f"{name}_ticks"] * pips if pips else None
        bars.append(bar)
    print(
        json.dumps(
            dict(
                alias=args.alias,
                interval_seconds=args.interval,
                pips=pips,
                bars=bars,
            )
        )
    )


def main(argv=None, root=ROOT):
    args = _build_parser().parse_args(argv)
    try:
        if args.command in ("crypto-calendar", "crypto-selection"):
            from backend.markets.market_depth import (
                crypto_coverage,
                crypto_preparation,
            )

            item = crypto_preparation.listings(root).get(args.instrument)
            if item is None:
                raise LookupError("Unknown listing")
            if args.command == "crypto-selection":
                result = crypto_coverage.selection_window(
                    root, item, args.from_date, args.through
                )
            else:
                if args.month.day != 1:
                    raise ValueError("Choose the first UTC date of a month")
                result = crypto_coverage.calendar(
                    root, item, args.month, prepared_only=args.prepared_only
                )
            print(json.dumps(_safe(result), separators=(",", ":"), default=str))
            return 0
        if args.command == "crypto-prepare":
            from backend.markets.market_depth import crypto_preparation, preparation

            directory = crypto_preparation.listings(root)
            if any(key not in directory for key in args.instrument):
                raise ValueError("Unknown listing")
            state = root / "state"
            with preparation.worker(state) as held:
                result = (
                    crypto_preparation.prepare(
                        root,
                        state,
                        [directory[key] for key in args.instrument],
                        args.start_ms,
                        args.end_ms,
                        trades=args.trades,
                    )
                    if held
                    else dict(running=True)
                )
            print(json.dumps(result))
            return 0
        if args.command == "crypto-viewport":
            from backend.markets.market_depth import crypto_preparation
            from backend.markets.market_depth.crypto_history import (
                Viewport,
                compatible_spot,
                viewport,
            )

            try:
                listings = crypto_preparation.listings(root)
                item, other = listings.get(args.instrument), listings.get(args.against)
                if item is None:
                    raise ValueError("Unknown listing")
                if args.against and (
                    other is None
                    or not compatible_spot(item, other)
                    or args.recorded
                    or args.end_ms - args.start_ms > 86_400_000
                ):
                    raise ValueError(
                        "Choose compatible spot venues and a sampled window of at most one day"
                    )
                view = Viewport(
                    args.start_ms,
                    args.end_ms,
                    args.low_price,
                    args.high_price,
                    method=args.method,
                    recorded=args.recorded,
                    trade_seconds=args.trade_seconds,
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 4
            if (view.tiled or view.profiled) and other is None:
                from contextlib import suppress

                with suppress(OSError):
                    crypto_preparation.request(
                        root / "state", item, view.start, view.end
                    )
            result = viewport(root, item, view, other=other)
            print(
                json.dumps(
                    _safe(result) if args.json_safe else result,
                    default=str,
                    allow_nan=False,
                    separators=(",", ":"),
                )
            )
            return 0
        if args.command == "history":
            try:
                result = _run_history(args, root)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 4
            except LookupError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 5
            print(
                json.dumps(
                    _safe(result) if args.json_safe else result,
                    default=str,
                    allow_nan=False,
                )
            )
            return 0
        if args.command == "sync":
            report = depth_import.sync(
                root, rehash=args.rehash, log=lambda line: print(line, file=sys.stderr)
            )
            print(json.dumps(report.as_dict(), sort_keys=True))
            return 1 if report.problems else 0
        if args.command == "reconcile":
            result = depth_import.reconcile(root, deep=args.deep)
            print(json.dumps(result, sort_keys=True, default=str))
            return 1 if result["differences"] else 0
        if args.command == "recordings":
            _emit_rows(
                api.recordings(root).to_dict("records"), sys.stdout, args.json_safe
            )
        elif args.command == "instruments":
            _emit_rows(
                api.instruments(root, alias=args.alias, symbol=args.symbol).to_dict(
                    "records"
                ),
                sys.stdout,
                args.json_safe,
            )
        elif args.command == "events":
            table = api.events(
                root,
                alias=args.alias,
                start_ns=args.start_ns,
                end_ns=args.end_ns,
                types=args.types,
                columns=args.columns,
                include_raw=args.raw,
                canonical=not args.all_events,
                withheld="flag" if args.flag_withheld else "drop",
                limit=args.limit,
            )
            if args.raw and args.format == "jsonl":
                table = table.set_column(
                    table.schema.get_field_index("raw_record"),
                    "raw_record",
                    pa.array(
                        [
                            None if v is None else v.hex()
                            for v in table.column("raw_record").to_pylist()
                        ]
                    ),
                )
            _emit_table(table, args.format, args.output, args.json_safe)
        elif args.command == "bars":
            _run_bars(args, root)
        elif args.command == "liquidity":
            equals = dict(item.split("=", 1) for item in args.where)
            _emit_table(
                api.liquidity(root, args.table, **equals),
                args.format,
                args.output,
                args.json_safe,
            )
        elif args.command == "book":
            book = api.book(
                root, alias=args.alias, at_ns=args.at_ns, levels=args.levels
            )
            print(json.dumps(_safe(book) if args.json_safe else book, sort_keys=True))
        return 0
    except api.BarRequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except depth_import.NotConfigured as exc:
        print(f"not configured: {exc}", file=sys.stderr)
        return 3
    except (
        depth_import.CatalogError,
        LookupError,
        ValueError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
