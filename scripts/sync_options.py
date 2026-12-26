"""Options Flow jobs sourced from LIVE Interactive Brokers (TWS / IB Gateway).

Jobs (``--job``, see JOBS):
  snapshot    scheduled history sync: full chain -> validation -> snapshot -> gamma/GEX
              caches -> volatility from the same snapshot -> published outputs. --if-due collects only inside
              a configured schedule window that has no snapshot yet (sync_fast.py calls it that way)
  volatility  WTI Futures Implied Volatility: model-free IV per CL contract + forward IV (default)
  publish     republish the volatility JSON from stored results (no IBKR): picks up new settlements for RV
  settlements fill missing CL settlement sessions for realized volatility from IBKR daily bars, stored only
              when the bars match every overlapping canonical settlement; contacts IBKR only when a gap exists
  chain       raw futures-options chain snapshot: every listed expiry/strike (CL / NYMEX by default)
  catalog     contract identities only (futures + listed options), no market data: e.g. MCL for the portfolio
  futures     listed CL/MCL/HO/RB/BZ futures curves for /pricing (pricing/ibkr_futures.py), reusing fresh
              underlying quotes already stored by the options collector
  futures-publish  curves imported from the collector host -> pricing store + /pricing, no IBKR
  futures-history  incremental daily bars of the listed CL/MCL/HO/RB/BZ curve contracts (pricing/futures_history.py)
  equity-history   adjusted daily closes of the comparison ETFs (XOP) for WTI vs oil equities (pricing/equity_history.py)
  tws-check   read-only API handshake with TWS (server version, account mode, server time); no market data

Every job connects read-only with its own client id (options/readonly.py): snapshot/chain/
volatility 61, futures 63, settlements 65, catalog 66, futures-history 67, equity-history 68, tws-check 70 (portfolio 62, event
reactions 64).

    python -m scripts.sync_options --job snapshot                 # one full history snapshot now
    python -m scripts.sync_options --job snapshot --if-due        # only inside a schedule window without a snapshot
    python -m scripts.sync_options                                # volatility, next 6 CL contracts
    python -m scripts.sync_options --contracts 4 --verbose
    python -m scripts.sync_options --from-run 42                  # recalculate from a stored snapshot (no IBKR)
    python -m scripts.sync_options --job publish                  # republish volatility JSON only (no IBKR)
    python -m scripts.sync_options --job settlements              # verified settlement gap fill for RV
    python -m scripts.sync_options --job chain --symbol CL --months 2 --dry-run
    python -m scripts.sync_options --job chain --future-conid 123456 --expiry 20261116 --limit 40 --verbose
    python -m scripts.sync_options --job catalog --symbol MCL
    python -m scripts.sync_options --job futures                  # contract curves -> /pricing
    python -m scripts.sync_options --job futures --if-due         # only when the curve cadence is due (collector host)
    python -m scripts.sync_options --job futures --dry-run        # discovery only
    python -m scripts.sync_options --job futures-publish          # curves imported from the collector host -> /pricing (no IBKR)
    python -m scripts.sync_options --job futures-backfill         # settlement curves from retained options-collector closes (no IBKR)
    python -m scripts.sync_options --job futures-history          # incremental daily bars of the listed curve contracts
    python -m scripts.sync_options --job equity-history           # adjusted daily closes of XOP (one 2 Y request)
    python -m scripts.sync_options --job tws-check                # is TWS reachable and serving the API (read-only)?

Every run appends timestamped rows to options.duckdb (raw snapshots and analytics results; futures bars and
curves go to ibkr.duckdb, docs/storage.md); contract metadata is upserted by IBKR conId. ``--db`` names a legacy options
database path whose storage root is used (options/store.py), default this checkout. The volatility job also
runs in sync_fast.py / sync_all.py (skipped when the gateway is closed).
"""

import argparse
from contextlib import contextmanager, redirect_stdout
import copy
from datetime import datetime, timezone
import io
import logging
import os
from pathlib import Path
import sys


from backend.markets.options.collector import SnapshotCollector, discover_catalog
from backend.markets.options import market_data_lock
from backend.markets.options.pipeline import run_pipeline
from backend.markets.options.store import (
    OptionsStore,
    default_path,
    exists as store_exists,
)
from backend.markets.options import sync_history
from backend.markets.options.volatility.job import publish_volatility, run_volatility
from backend.common.file_lock import LOCK_BUSY, try_lock
from backend.common.paths import CHECKOUT, ROOT
from backend.markets.options.config import (
    TWS_CHECK_CLIENT_ID,
    equity_client_id_peers,
    load_config,
)

from backend.common.data_providers import enabled

CHAIN_ONLY = ("future_conid", "expiry", "trading_class", "limit")
SYMBOL_FREE_JOBS = (
    "futures",
    "futures-backfill",
    "futures-publish",
    "futures-history",
    "futures-intraday",
    "equity-history",
    "tws-check",
)  # products from config/contract_prices.json
LOCK_NAMES = {
    "futures-history": "FUTURES_HISTORY",
    "futures-intraday": "FUTURES_INTRADAY",
    "equity-history": "EQUITY_HISTORY",
    "tws-check": "TWS_CHECK",
}  # run beside the futures curve job
IF_DUE_JOBS = (
    "snapshot",
    "futures",
    "futures-history",
    "futures-intraday",
    "equity-history",
    "catalog",
)


def duration(seconds):
    seconds = int(round(seconds or 0))
    hours, rest = divmod(seconds, 3600)
    return (
        f"{hours}:{rest // 60:02d}:{rest % 60:02d}"
        if hours
        else f"{rest // 60:02d}:{rest % 60:02d}"
    )


def percent(value):
    return "n/a" if value is None else f"{value:.1f}%"


def print_summary(s):
    kind = "Contract catalog" if s.get("job") == "catalog" else "Options snapshot"
    if s["status"] == "not_due":
        print(f"{kind} not due: {s.get('reason')}")
        return
    title = (
        f"{kind} dry run (no market data requested, nothing written)"
        if s.get("dry_run")
        else f"{kind} {'completed' if s['status'] in ('ok', 'partial') else 'FAILED'} ({s['status']})"
    )
    print("\n" + title + "\n")
    print(f"Underlying: {s['symbol']}")
    if s.get("run_id") is not None:
        print(
            f"Run id: {s['run_id']}  trading date: {s.get('trading_date')}  account: {s.get('account_mode')}"
        )
    if s.get("futures"):
        print(f"Futures: {len(s['futures'])} ({', '.join(s['futures'])})")
    for key, label in (
        ("expiries", "Option expiries"),
        ("strike_universe", "Declared strike universe (x2 rights)"),
        ("contracts_discovered", "Contracts discovered"),
        ("contracts_qualified", "Contracts qualified"),
        ("contracts_requested", "Contracts requested"),
    ):
        if key in s:
            print(f"{label}: {s[key]:,}")
    if s.get("dry_run"):
        for item in s.get("expiry_detail", []):
            print(
                f"  {item['future']:>8} {item['trading_class']:>6} {item['expiry']}  {item['contracts']:>5} contracts"
            )
        if "estimated_seconds" in s:
            print(
                f"Batch size: {s['batch_size']}; estimated collection time <= {duration(s['estimated_seconds'])}"
            )
    if "complete_count" in s:
        print(
            f"\nComplete: {s['complete_count']:,}\nPartial: {s['partial_count']:,}\nFailed: {s['failed_count']:,}\n"
        )
        print(f"Bid/ask coverage: {percent(s['bid_ask_coverage'])}")
        print(f"IV coverage: {percent(s['iv_coverage'])}")
        print(f"Greeks coverage: {percent(s['greeks_coverage'])}")
        print(f"OI coverage: {percent(s['oi_coverage'])}")
        print(f"Volume coverage: {percent(s['volume_coverage'])}")
    if s.get("error"):
        print(f"\nError: {s['error']}")
    if "duration_seconds" in s:
        print(f"\nDuration: {duration(s['duration_seconds'])}")


def fmt(value, pattern, missing="—"):
    return missing if value is None else pattern.format(value)


def print_volatility_summary(s):
    if (
        "snapshot" in s
        and s["status"] in ("dry_run", "failed")
        and s["snapshot"].get("dry_run")
    ):
        print_summary(s["snapshot"])
        if s["status"] == "dry_run":
            print(
                f"\nVolatility dry run: {s['contracts']} contracts requested (no market data, nothing written)"
            )
        return
    print(f"\nWTI futures implied volatility ({s['status']})\n")
    print(
        f"Underlying: {s['symbol']}  analytics run: {s.get('analytics_run_id')}  "
        f"snapshot run: {s.get('snapshot_run_id') or s.get('snapshot', {}).get('run_id')}  as of: {s.get('as_of')}"
    )
    if s.get("curve"):
        print(
            f"\n{'Contract':<9}{'DTE':>7}{'Future':>10}{'Model-free IV':>14}{'ATM IV':>9}{'Forward IV':>12}  Quality"
        )
        for row in s["curve"]:
            print(
                f"{row['contract']:<9}{fmt(row['dte'], '{:.1f}'):>7}{fmt(row['future'], '{:.2f}'):>10}"
                f"{fmt(row['iv'], '{:.1f}%'):>14}{fmt(row['atm'], '{:.1f}%'):>9}{fmt(row['forward'], '{:.1f}%'):>12}"
                f"  {row['quality']}"
            )
    for item in s.get("excluded", []):
        print(f"Excluded {item['future']}: {item['reason']}")
    if s.get("error"):
        print(f"\nError: {s['error']}")
    if s.get("published"):
        print(f"\nPublished: {s['published']}")
    if s.get("publish_error"):
        print(f"\nPublishing failed (results are stored): {s['publish_error']}")


def run_chain(args, config, symbol, store, make_gateway, root):
    with market_data_lines(root, f"{symbol} chain", skip=args.dry_run):
        return SnapshotCollector(make_gateway(), store, config).run(
            symbol,
            months=args.months,
            dry_run=args.dry_run,
            future_con_id=args.future_conid,
            expiry=args.expiry,
            trading_class=args.trading_class,
            limit=args.limit,
        )


@contextmanager
def market_data_lines(root, job, skip=False):
    """Hand-run chain/volatility collections share the market-data lines with the scheduled jobs."""
    if skip:
        yield
        return
    with market_data_lock.hold(
        root, job, market_data_lock.DEFAULT_WAIT_SECONDS
    ) as lines:
        if not lines.acquired:
            raise SystemExit(
                f"IBKR market-data lines still held by {lines.describe()}; try again later."
            )
        yield


def run_snapshot(args, config, symbol, store, make_gateway, root):
    return run_pipeline(
        make_gateway,
        store,
        config,
        symbol,
        root=root,
        if_due=args.if_due,
        analytics=not args.no_analytics,
    )


def print_snapshot_summary(s):
    stages = s.get("stages", {})
    if s["status"] == "not_due":
        print(f"Options snapshot not due: {s.get('reason')}")
        return
    print(
        f"\nOptions history sync {s['symbol']} ({s['status']})"
        + (f"  window: {s['window']}" if s.get("window") else "")
    )
    print(
        f"Snapshot run: {s.get('run_id')}  trading date: {s.get('trading_date')}  as of: {s.get('as_of')}"
    )
    c = stages.get("collection") or {}
    if c:
        print(
            f"  collection  {c.get('status')}: {c.get('complete_count')} complete, {c.get('partial_count')} partial, "
            f"{c.get('failed_count')} failed of {c.get('contracts_requested')} requested"
            + (
                f"  (attempts: {len(c['attempts'])})"
                if len(c.get("attempts") or []) > 1
                else ""
            )
        )
        v = c.get("validation") or {}
        if v:
            print(
                f"  validation  {'passed' if v.get('passed') else 'FAILED'}: data share {percent(100 * v['data_share']) if v.get('data_share') is not None else 'n/a'}"
                + (f" - {v['reason']}" if v.get("reason") else "")
            )
    g = stages.get("gamma") or {}
    if g:
        line = f"  gamma       {g.get('status')}"
        if g.get("status") == "ok":
            line += (
                f": {g['expiries']} expiries, gross GEX {fmt(g.get('gross_gamma_exposure'), '{:,.0f}')}, signed proxy "
                f"{fmt(g.get('signed_gex_proxy'), '{:,.0f}')}; flip "
                + ", ".join(
                    f"{f['future']} {fmt(f['gamma_flip'], '{:.2f}')}"
                    for f in g.get("gamma_flip", [])
                )
            )
        print(
            line
            + (
                f" - {g.get('error') or g.get('reason')}"
                if g.get("error") or g.get("reason")
                else ""
            )
        )
    v = stages.get("volatility") or {}
    if v:
        print(
            f"  volatility  {v.get('status')}"
            + (
                f": {v.get('points')} points as of {v.get('as_of')}"
                if v.get("points")
                else ""
            )
            + (
                f" - {v.get('error') or v.get('reason')}"
                if v.get("error") or v.get("reason")
                else ""
            )
        )
        for row in v.get("curve") or []:
            print(
                f"    {row['contract']:<6} DTE {fmt(row['dte'], '{:.1f}'):>6}  IV {fmt(row['iv'], '{:.1f}%'):>6}  "
                f"ATM {fmt(row['atm'], '{:.1f}%'):>6}  fwd {fmt(row['forward'], '{:.1f}%'):>6}  {row['quality']}"
            )
    if s.get("error"):
        print(f"\nError: {s['error']}")


def run_volatility_job(args, config, symbol, store, make_gateway, root):
    # --from-run recalculates a stored snapshot without IBKR.
    with market_data_lines(
        root, f"{symbol} volatility", skip=args.dry_run or args.from_run is not None
    ):
        return run_volatility(
            make_gateway,
            store,
            config,
            symbol,
            root=root,
            contracts=args.months,
            dry_run=args.dry_run,
            from_run=args.from_run,
        )


def run_publish(args, config, symbol, store, make_gateway, root):
    return publish_volatility(store, config, symbol, root=root)


def print_publish_summary(s):
    if s.get("published"):
        print(f"Volatility JSON republished: {s['published']}")
    if s.get("publish_error"):
        print(f"Publishing volatility JSON failed: {s['publish_error']}")


def run_settlements(args, config, symbol, store, make_gateway, root):
    from backend.markets.options.volatility.settlements import run_settlement_backfill

    client_id = (config.get("volatility", {}).get("settlement_backfill") or {}).get(
        "client_id"
    )
    summary = run_settlement_backfill(
        lambda: make_gateway(**({"client_id": client_id} if client_id else {})),
        store,
        config,
        root,
    )
    if summary.get("written"):
        summary["publish"] = publish_volatility(store, config, symbol, root=root)
    return summary


def print_settlements_summary(s):
    print(f"\nSettlement gap fill for realized volatility ({s['status']})\n")
    if s.get("gaps"):
        print(
            "Missing sessions: " + ", ".join(f"{k} {v}" for k, v in s["gaps"].items())
        )
    for check in s.get("verification", []):
        print(
            f"  {check['basis']:<11} {check['status']:<21} overlap {check['overlap']}/{check['required']}  "
            f"max difference {fmt(check['maxDifference'], '{:.4f}')}"
        )
        for item in check.get("mismatches", []):
            print(
                f"    {item['contract']} {item['date']}: bar {item['bar']} vs settlement {item['settlement']}"
            )
    if s["status"] == "ok":
        print(f"Stored {s['written']} settlements ({s['basis']})")
    if s.get("error"):
        print(f"\nError: {s['error']}")
    if (s.get("publish") or {}).get("published"):
        print(f"Published: {s['publish']['published']}")


def run_catalog(args, config, symbol, store, make_gateway, root):
    catalog = config.get("catalog") or {}
    if args.if_due and not args.dry_run:
        with store.read() as db:
            row = db.execute(
                "SELECT MAX(last_seen_at) FROM option_contracts WHERE symbol=?",
                (symbol,),
            ).fetchone()
        max_age = float(catalog.get("max_age_days", 7))
        if row and row[0]:
            age = (
                datetime.now(timezone.utc)
                - datetime.fromisoformat(row[0].replace("Z", "+00:00"))
            ).total_seconds() / 86400
            if age < max_age:
                return dict(
                    job="catalog",
                    symbol=symbol,
                    status="not_due",
                    reason=f"{symbol} catalog refreshed {age:.1f} days ago; next after {max_age:g} days",
                )
    gateway = make_gateway(
        **({"client_id": catalog["client_id"]} if catalog.get("client_id") else {})
    )
    return discover_catalog(
        gateway, store, config, symbol, months=args.months, dry_run=args.dry_run
    )


def run_futures(args, config, symbol, store, make_gateway, root):
    """Listed futures curves into the pricing contract store, then republish /pricing."""
    from backend.markets.pricing.ibkr_futures import (
        collect as collect_futures,
        due,
        require_source,
    )

    source, _ = require_source(root)
    if args.if_due and not args.dry_run:
        ready, reason = due(root, source, datetime.now(timezone.utc))
        if not ready:
            return dict(job="futures", status="not_due", reason=reason, products={})
    if args.dry_run:
        return collect_futures(
            make_gateway(
                client_id=source.get("client_id", config["ibkr"]["client_id"])
            ),
            store,
            config,
            source,
            root,
            dry_run=True,
        )
    # Never wait: an options snapshot streaming up to 90 of the 100 market-data lines takes ~20 minutes, and the
    # next 15-minute run collects the curves (options/market_data_lock.py).
    with market_data_lock.hold(root, "futures curves") as lines:
        if not lines.acquired:
            return dict(
                job="futures",
                status="not_due",
                products={},
                reason=f"deferred: IBKR market-data lines in use by {lines.describe()}",
            )
        gateway = make_gateway(
            client_id=source.get("client_id", config["ibkr"]["client_id"])
        )
        summary = collect_futures(gateway, store, config, source, root, dry_run=False)
    if not args.dry_run and not args.no_prepare and summary["written"]:
        summary.update(_bounded_pricing_publish(root))
    return summary


# The curves are committed before this point; republishing /pricing reads fundamentals (EIA spot, FRED, cracks) and
# took minutes while fundamentals was busy (2026-12-07 13:29 and 13:44 UTC: ~45 reads of 2-6 s each), so the whole
# job hit its 5-minute timeout and the successful capture was reported as a timeout. The republish now runs in a
# child process with its own deadline; overrunning it defers publication (the next futures run or pricing/sync.py
# publishes the retained curves) without failing the capture.
PRICING_PUBLISH_SECONDS = 150


def _bounded_pricing_publish(root, seconds=None):
    import subprocess

    seconds = PRICING_PUBLISH_SECONDS if seconds is None else seconds
    if Path(root).resolve() != ROOT:
        # pricing/sync.py publishes into its own checkout: for any other root (tests) publish in-process as before.
        try:
            from backend.markets.pricing.sync import main as prepare_pricing

            with redirect_stdout(io.StringIO()):
                prepare_pricing(["--prepare-only"], root=root)
            return dict(published="data/derived/pricing/index.json (curves.contracts)")
        except (
            Exception
        ) as exc:  # the snapshots are retained; the next pricing sync publishes them
            return dict(publish_error=f"{type(exc).__name__}: {exc}")
    command = [sys.executable, "-m", "backend.markets.pricing.sync", "--prepare-only"]
    try:
        done = subprocess.run(
            command,
            cwd=CHECKOUT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=seconds,
            env={
                **os.environ,
                "SR_STEP": "sync_options.py --job futures (pricing publish)",
            },
        )
    except subprocess.TimeoutExpired:
        return dict(
            publish_deferred=f"pricing republish exceeded {seconds}s; curves retained, published by the next "
            "futures run or pricing/sync.py"
        )
    except OSError as exc:
        return dict(publish_error=f"{type(exc).__name__}: {exc}")
    if done.returncode:
        tail = (done.stderr or "").strip().splitlines()[-1:] or [
            f"exit {done.returncode}"
        ]
        return dict(
            publish_error=f"pricing republish exit {done.returncode}: {tail[0][:300]}"
        )
    return dict(published="data/derived/pricing/index.json (curves.contracts)")


def run_futures_backfill(args, config, symbol, store, make_gateway, root):
    """Prior-session settlement curves from closes already in option_underlying_quotes; no IBKR session."""
    from backend.markets.pricing.ibkr_futures import (
        backfill_option_closes,
        require_source,
    )

    source, _ = require_source(root)
    summary = backfill_option_closes(store, source, root, full=args.full)
    if not args.no_prepare and summary["written"]:
        try:
            from backend.markets.pricing.sync import main as prepare_pricing

            with redirect_stdout(io.StringIO()):
                prepare_pricing(["--prepare-only"], root=root)
            summary["published"] = "data/derived/pricing/index.json (curves.contracts)"
        except Exception as exc:
            summary["publish_error"] = f"{type(exc).__name__}: {exc}"
    return summary


def run_futures_history(args, config, symbol, store, make_gateway, root):
    """Incremental daily bars of the listed curve contracts into futures_daily_bars (pricing/futures_history.py)."""
    from backend.analytics.events.reactions.history import HistoryGateway
    from backend.markets.pricing.futures_history import (
        HistorySettings,
        collect as collect_history,
        options_lane_busy,
    )
    from backend.markets.pricing.ibkr_futures import require_source

    source, _ = require_source(root)
    settings = HistorySettings.from_source(source)
    gateway = make_gateway(
        factory=HistoryGateway,
        client_id=settings.client_id or config["ibkr"]["client_id"],
    )
    # Deep curve months and the HO/BZ backfill yield to a running options snapshot / settlements job (docs/collectors.md).
    summary = collect_history(
        gateway,
        store,
        source,
        root,
        if_due=args.if_due,
        yield_to=lambda: options_lane_busy(root),
    )
    if (
        not args.no_prepare
        and not summary.get("commodity_only")
        and (summary.get("inserted") or summary.get("revised"))
    ):
        try:  # contract_cl1_cl2_bars (pricing/build.py) is built from these bars
            from backend.markets.pricing.sync import main as prepare_pricing

            with redirect_stdout(io.StringIO()):
                prepare_pricing(["--prepare-only"], root=root)
            summary["published"] = (
                "data/derived/pricing/index.json (contract_cl1_cl2_bars)"
            )
        except (
            Exception
        ) as exc:  # the bars are stored; the next pricing sync publishes them
            summary["publish_error"] = f"{type(exc).__name__}: {exc}"
    return summary


def print_futures_history_summary(s):
    print(f"\nIBKR futures daily bars ({s['status']})\n")
    if s["status"] == "not_due":
        print(f"Not due: {s['reason']}")
        return
    print(
        f"Requests: {s['requests']}  bars inserted: {s['inserted']}  revised: {s['revised']}"
        + (f"  deferred to the next run: {s['deferred']}" if s.get("deferred") else "")
    )
    if s.get("yielded"):
        print(f"Optional curve/backfill requests yielded: {s['yielded']}")
    for product, item in s.get("products", {}).items():
        print(
            f"  {product:<4} {item['status']:<13} requested {item.get('requested', 0)}  new bars {item.get('bars', 0)}"
            + (f"  {item['error']}" if item.get("error") else "")
        )
    if s.get("error"):
        print(
            "\nError"
            + (f" ({s['error_kind']})" if s.get("error_kind") else "")
            + f": {s['error']}"
        )
    if s.get("last_sessions"):
        print(
            "Latest stored session: "
            + "  ".join(f"{p} {d}" for p, d in sorted(s["last_sessions"].items()))
            + f"  (expected {s.get('expected_session')})"
        )


def run_equity_history(args, config, symbol, store, make_gateway, root):
    """Adjusted daily closes of the comparison ETFs into data/clean/pricing/equities/ibkr (pricing/equity_history.py).
    Uses no options database."""
    from backend.analytics.events.reactions.history import HistoryGateway
    from backend.markets.pricing.equity_history import (
        EquitySettings,
        collect as collect_equities,
        require_unique_client_id,
    )
    from backend.markets.pricing.ibkr_futures import require_source

    source, _ = require_source(root)
    settings = EquitySettings.from_source(
        source
    )  # raises unless equity_history.client_id is set explicitly
    require_unique_client_id(
        settings.client_id, equity_client_id_peers(config, source, root)
    )
    gateway = make_gateway(factory=HistoryGateway, client_id=settings.client_id)
    return collect_equities(gateway, source, root, if_due=args.if_due)


def print_equity_history_summary(s):
    print(f"\nIBKR ETF adjusted daily closes ({s['status']})\n")
    if s["status"] == "not_due":
        print(f"Not due: {s['reason']}")
        return
    print(f"Requests: {s['requests']}")
    for symbol, item in s.get("symbols", {}).items():
        print(
            f"  {symbol:<5} {item['status']:<13}"
            + (
                f" {item['first_session']} .. {item['last_session']} ({item['sessions']} sessions, "
                f"{item['new_sessions']} new, {item['adjusted_revisions']} adjusted closes changed)"
                if item.get("status") == "ok"
                else ""
            )
            + (f"  {item['error']}" if item.get("error") else "")
        )
    if s.get("error"):
        print(
            "\nError"
            + (f" ({s['error_kind']})" if s.get("error_kind") else "")
            + f": {s['error']}"
        )
    if s.get("last_sessions"):
        print(
            "Latest stored session: "
            + "  ".join(f"{k} {d}" for k, d in sorted(s["last_sessions"].items()))
            + f"  (expected {s.get('expected_session')})"
        )


def run_futures_intraday(args, config, symbol, store, make_gateway, root):
    """15-min bars of the front CL/BZ contracts for the weekly price panel (pricing/futures_intraday.py)."""
    from backend.analytics.events.reactions.history import HistoryGateway
    from backend.markets.pricing.futures_history import options_lane_busy
    from backend.markets.pricing.futures_intraday import (
        IntradaySettings,
        collect as collect_intraday,
    )
    from backend.markets.pricing.ibkr_futures import require_source

    source, _ = require_source(root)
    settings = IntradaySettings.from_source(source)
    gateway = make_gateway(factory=HistoryGateway, client_id=settings.client_id)
    # The whole run yields to a running options snapshot / settlements job (docs/collectors.md); bars are caught up later.
    return collect_intraday(
        gateway,
        store,
        source,
        root,
        if_due=args.if_due,
        yield_to=lambda: options_lane_busy(root),
    )


def print_futures_intraday_summary(s):
    print(f"\nIBKR futures 15-min intraday bars ({s['status']})\n")
    if s["status"] == "not_due":
        print(f"Not due: {s['reason']}")
        return
    print(
        f"Requests: {s['requests']}  bars inserted: {s['bars_inserted']}  revised: {s['bars_revised']}"
        + (f"  pruned: {s['pruned']}" if s.get("pruned") else "")
    )
    for product, item in s.get("products", {}).items():
        contracts = ", ".join(c["local_symbol"] for c in item.get("contracts", []))
        print(
            f"  {product:<4} {item.get('status', '?'):<13} {contracts:<16}"
            + (
                f"  requests {item.get('requests', 0)}  inserted {item.get('bars_inserted', 0)}"
                f"  revised {item.get('bars_revised', 0)}"
                if "requests" in item
                else ""
            )
            + (f"  deferred {item['deferred']}" if item.get("deferred") else "")
            + (f"  {item['error']}" if item.get("error") else "")
        )
    if s.get("error"):
        print(f"\nError: {s['error']}")


def run_tws_check(args, config, symbol, store, make_gateway, root):
    """Read-only handshake: connect, read the server version, time and account mode, disconnect."""
    settings = config["ibkr"]
    summary = dict(
        job="tws-check",
        host=settings["host"],
        port=settings["port"],
        client_id=TWS_CHECK_CLIENT_ID,
    )
    gateway = make_gateway(client_id=TWS_CHECK_CLIENT_ID, connect_attempts=1)
    try:
        gateway.connect()
        summary.update(
            status="ok",
            server_version=gateway.ib.client.serverVersion(),
            server_time=gateway.ib.reqCurrentTime().isoformat(),
            account_mode=gateway.account_mode,
            readonly_guard=True,
        )
    except Exception as exc:  # GatewayError, PaperAccountError, ReadOnlyConfigError
        summary.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        gateway.close()
    return summary


def print_tws_check_summary(s):
    print(
        f"\nTWS API at {s['host']}:{s['port']} (client id {s['client_id']}): {s['status']}"
    )
    if s["status"] == "ok":
        print(
            f"Server version {s['server_version']}  server time {s['server_time']}  account {s['account_mode']}  "
            "read-only guard installed"
        )
    else:
        print(s.get("error"))


def run_futures_publish(args, config, symbol, store, make_gateway, root):
    """Curves imported from the collector host (wire schema 2) into the pricing store, then republish; no IBKR.

    Normally done right after each import (options.ingest analyze); this catches up after an interrupted publish."""
    from backend.markets.pricing.curve_sync import publish_imported

    return dict(
        job="futures-publish",
        **publish_imported(store, root, prepare=not args.no_prepare),
    )


def print_futures_publish_summary(s):
    print(f"\nImported futures curves ({s['status']})\n")
    print(
        f"Published: {s['published']} (new files {s['written']}), failed: {s['failed']}, "
        f"pricing republished: {'yes' if s['prepared'] else 'no'}"
    )
    if s.get("prepare_error"):
        print(f"Republishing failed (curves are retained): {s['prepare_error']}")


def print_futures_backfill_summary(s):
    print(f"\nIBKR settlement backfill from options-collector closes ({s['status']})\n")
    print(
        f"Captures read: {s['captures']}{' since ' + s['since'] if s.get('since') else ''}  "
        f"settlement snapshots written: {s['written']}"
    )
    if s["sessions"]:
        print(f"Sessions: {', '.join(s['sessions'])}")
    for reason, count in s["skipped"].items():
        print(f"  skipped {count}: {reason}")
    if s.get("published"):
        print(f"\nPublished: {s['published']}")
    if s.get("publish_error"):
        print(f"\nPublishing failed (snapshots are retained): {s['publish_error']}")


def print_futures_summary(s):
    print(f"\nIBKR futures curves ({s['status']})\n")
    if s["status"] == "not_due":
        print(f"Not due: {s['reason']}")
        return
    if s.get("account_mode"):
        print(
            f"Account: {s['account_mode']}  reused from options collector: {s.get('reused', 0)}  "
            f"requested: {s.get('requested', 0)}  snapshots written: {s.get('written', 0)}"
        )
    if s.get("reuse_skipped"):
        print(f"Not reused: {s['reuse_skipped']}")
    for product, status in s.get("products", {}).items():
        print(
            f"  {product:<4} {status['status']:<13} priced {status['priced']}/{status['requested']}"
            + (f"  {status['reason']}" if status.get("reason") else "")
        )
    for product, contracts in (
        s.get("contracts", {}).items() if s.get("dry_run") else ()
    ):
        print(f"  {product:<4} {', '.join(contracts)}")
    if s.get("curve"):
        print(
            f"\n{'M':>3} {'Contract':<8}{'Bid':>10}{'Ask':>10}{'Mid':>10}{'Prior':>10}  Status"
        )
        for row in s["curve"]:
            print(
                f"{row['rank']:>3} {row['contract']:<8}{fmt(row['bid'], '{:.4f}'):>10}{fmt(row['ask'], '{:.4f}'):>10}"
                f"{fmt(row['price'], '{:.4f}'):>10}{fmt(row['close'], '{:.4f}'):>10}  {row['status']}"
            )
    if s.get("live_skipped"):
        print(f"\nLive curve not retained: {s['live_skipped']}")
    if s.get("settlement_date"):
        print(f"\nPrior-session settlement curve retained for {s['settlement_date']}")
    elif s.get("settlement_skipped"):
        print(f"\nPrior-session settlement not retained: {s['settlement_skipped']}")
    if s.get("error"):
        print(f"\nError: {s['error']}")
    if s.get("published"):
        print(f"\nPublished: {s['published']}")
    if s.get("publish_error"):
        print(f"\nPublishing failed (snapshots are retained): {s['publish_error']}")
    if s.get("publish_deferred"):
        print(f"\nPublishing deferred: {s['publish_deferred']}")


# Each job: (runner, summary printer, statuses that exit 0). GEX/skew/flow jobs plug in here.
JOBS = {
    "snapshot": (run_snapshot, print_snapshot_summary, ("ok", "partial", "not_due")),
    "volatility": (
        run_volatility_job,
        print_volatility_summary,
        ("ok", "partial", "dry_run"),
    ),
    "publish": (run_publish, print_publish_summary, ("ok",)),
    "settlements": (
        run_settlements,
        print_settlements_summary,
        ("ok", "not_needed", "not_due", "disabled", "no_contracts", "unverified"),
    ),
    "chain": (run_chain, print_summary, ("ok", "partial", "dry_run")),
    "catalog": (run_catalog, print_summary, ("ok", "partial", "dry_run", "not_due")),
    "futures": (
        run_futures,
        print_futures_summary,
        ("ok", "partial", "dry_run", "no_quotes", "market_closed", "not_due"),
    ),
    "futures-backfill": (
        run_futures_backfill,
        print_futures_backfill_summary,
        ("ok", "not_needed", "no_quotes"),
    ),
    "futures-publish": (
        run_futures_publish,
        print_futures_publish_summary,
        ("ok", "not_needed"),
    ),
    "futures-history": (
        run_futures_history,
        print_futures_history_summary,
        ("ok", "partial", "not_due"),
    ),
    "futures-intraday": (
        run_futures_intraday,
        print_futures_intraday_summary,
        ("ok", "partial", "not_due"),
    ),
    "equity-history": (
        run_equity_history,
        print_equity_history_summary,
        ("ok", "partial", "not_due"),
    ),
    "tws-check": (run_tws_check, print_tws_check_summary, ("ok",)),
}


def main(argv=None, root=ROOT, gateway_factory=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--job",
        choices=tuple(JOBS),
        default="volatility",
        help="job to run (default volatility)",
    )
    parser.add_argument(
        "--symbol",
        default="CL",
        help="underlying key in config/options.json (default CL)",
    )
    parser.add_argument(
        "--contracts",
        "--months",
        dest="months",
        type=int,
        metavar="N",
        help="number of futures contracts (default from config: 6)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="discover/qualify only; no market data, no writes",
    )
    parser.add_argument(
        "--from-run",
        type=int,
        help="volatility: recalculate from a stored snapshot run (no IBKR)",
    )
    parser.add_argument(
        "--future-conid",
        type=int,
        help="chain: collect only this underlying future conId",
    )
    parser.add_argument(
        "--expiry", help="chain: collect only this option expiry (YYYYMMDD)"
    )
    parser.add_argument(
        "--trading-class",
        help="chain: collect only this option trading class (e.g. LO)",
    )
    parser.add_argument(
        "--limit", type=int, help="chain: cap contracts requested (debugging)"
    )
    parser.add_argument(
        "--if-due",
        action="store_true",
        help="snapshot: collect only inside a schedule window (config pipeline.windows) without a snapshot; "
        "futures: only when the cadence in config/contract_prices.json schedule is due; "
        "futures-history: at most every history.min_interval_hours; catalog: at most every "
        "catalog.max_age_days",
    )
    parser.add_argument(
        "--no-analytics",
        action="store_true",
        help="snapshot: collect and validate only; the dashboard host computes gamma/volatility after "
        "import (ibkr_sync.py)",
    )
    parser.add_argument(
        "--no-prepare",
        action="store_true",
        help="futures: retain snapshots only; pricing/sync.py publishes them later",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="futures-backfill: reread every retained options-collector capture, not only recent ones",
    )
    parser.add_argument("--config", help="alternative config file")
    parser.add_argument("--db", help="alternative SQLite path")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    if args.job != "chain" and any(
        getattr(args, name) is not None for name in CHAIN_ONLY
    ):
        parser.error(
            "--future-conid/--expiry/--trading-class/--limit apply to --job chain only"
        )
    if args.if_due and args.job not in IF_DUE_JOBS:
        parser.error(f"--if-due applies to --job {', '.join(IF_DUE_JOBS)} only")
    if args.full and args.job != "futures-backfill":
        parser.error("--full applies to --job futures-backfill only")
    if args.no_analytics and args.job != "snapshot":
        parser.error("--no-analytics applies to --job snapshot only")
    if args.job == "snapshot" and (args.dry_run or args.months is not None):
        parser.error(
            "--job snapshot collects the configured chain; use --job chain for --dry-run/--contracts"
        )
    if args.from_run is not None and (args.job != "volatility" or args.dry_run):
        parser.error("--from-run applies to --job volatility without --dry-run")
    if args.months is not None and args.months < 1:
        parser.error("--contracts must be at least 1")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not args.verbose:
        logging.getLogger("ib_async").setLevel(logging.WARNING)
    root = Path(root)
    local_jobs = {"publish", "futures-publish", "futures-backfill"}
    if (
        args.job not in local_jobs
        and args.from_run is None
        and not enabled("ibkr", root)
    ):
        print("IBKR collection is disabled in Data Sources settings")
        return 21
    config = load_config(root, args.config)
    symbol = "FUTURES" if args.job in SYMBOL_FREE_JOBS else args.symbol.upper()
    if args.job not in SYMBOL_FREE_JOBS and symbol not in config["underlyings"]:
        parser.error(
            f"unknown symbol {symbol}; configured: {', '.join(config['underlyings'])}"
        )
    if (
        args.job == "snapshot"
        and symbol not in ("CL", "MCL")
        and "snapshot_windows" not in config["underlyings"][symbol]
    ):
        parser.error(
            f"{symbol} has no snapshot schedule (underlyings.{symbol}.snapshot_windows)"
        )
    if args.job in ("publish", "settlements") and (
        args.dry_run or args.months is not None
    ):
        parser.error(f"--job {args.job} takes no --dry-run/--contracts")
    if (
        args.job in ("volatility", "publish", "settlements")
        and "volatility" not in config["underlyings"][symbol]
    ):
        parser.error(
            f"{symbol} has no volatility settings (underlyings.{symbol}.volatility)"
        )
    runner, printer, success = JOBS[args.job]

    # Options snapshot attempts are logged for the dashboard (options/sync_history.py).
    trigger = os.environ.get(sync_history.TRIGGER_ENV) or (
        "scheduled" if args.if_due else "cli"
    )
    lock_path = root / "state" / f"options_sync_{LOCK_NAMES.get(args.job, symbol)}.lock"
    with try_lock(lock_path, blocking=False) as acquired:
        if not acquired:
            print(f"Another {symbol} options sync is running ({lock_path}); exiting.")
            if args.job == "snapshot" and symbol == "CL" and trigger == "manual":
                sync_history.append(
                    root,
                    dict(
                        trigger=trigger,
                        status="busy",
                        error="another options snapshot was running",
                    ),
                )
            return LOCK_BUSY
        live = gateway_factory is None
        if live:
            from backend.markets.options.ibkr import IbkrGateway

            gateway_factory = IbkrGateway

        def make_gateway(factory=None, **overrides):
            # A job's own gateway class (futures-history) replaces only the live default, never an injected one.
            return (factory if factory and live else gateway_factory)(
                {**copy.deepcopy(config["ibkr"]), **overrides}
            )

        db_path = Path(args.db or default_path(root))
        if args.job in ("publish", "settlements") and not store_exists(
            db_path
        ):  # nothing collected yet: create nothing
            print(f"No options database at {db_path}; nothing to publish.")
            return 0
        store = (
            None
            if args.dry_run or args.job in ("tws-check", "equity-history")
            else OptionsStore(db_path)
        )
        logged = args.job == "snapshot" and symbol == "CL"
        if logged:
            sync_history.mark_running(root, trigger)
        try:
            summary = runner(args, config, symbol, store, make_gateway, root)
        except BaseException as error:
            if logged:
                sync_history.append(
                    root,
                    dict(
                        trigger=trigger,
                        status="error",
                        error=f"{type(error).__name__}: {error}",
                    ),
                )
                if isinstance(error, Exception):
                    from backend.markets.options.sync_notifications import (
                        notify_failure,
                    )

                    notify_failure(
                        root, f"{type(error).__name__}: {error}", trigger=trigger
                    )
            raise
        finally:
            if logged:
                sync_history.clear_running(root)
            if store is not None:
                store.close()
        if logged and summary.get("status") != "not_due":
            sync_history.append(root, sync_history.summary_entry(summary, trigger))
            from backend.markets.options import sync_notifications

            if summary["status"] not in success or not summary.get("as_of"):
                sync_notifications.notify_failure(
                    root,
                    summary.get("error") or "No options observations were collected.",
                    trigger=trigger,
                    window=summary.get("window"),
                )
            else:
                sync_notifications.notify_recovered(root, summary)
    printer(summary)
    return 0 if summary["status"] in success else 1


if __name__ == "__main__":
    from backend.common.process_group import exit_on_term

    import signal

    signal.signal(signal.SIGTERM, exit_on_term)
    raise SystemExit(main())
