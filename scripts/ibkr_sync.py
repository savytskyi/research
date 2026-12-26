"""IBKR collector host -> dashboard host sync. Run on the computer where TWS / IB Gateway runs.

    IBKR TWS/Gateway -> sync_options.py --job snapshot --if-due --no-analytics (local collector database: the
                        DuckDB storage root named by IBKR_SYNC_COLLECTOR_DB, see options/store.py)
                     -> sync_options.py --job futures --if-due --no-prepare (CL/MCL/HO/RB/BZ curves, pricing store)
                     -> export finished runs and new curves into the local spool/outbox (data/ibkr_sync/ibkr_spool.sqlite3)
                     -> HTTP POST batches to the dashboard host (SR_INGEST_URL, bearer token): options rows
                        as wire schema 1, futures curves as wire schema 2

Each invocation does one bounded pass and exits; schedule it with launchd (macOS) or cron:

    python -m scripts.ibkr_sync                    # run: upload pending -> collect if due -> export -> upload -> cleanup
    python -m scripts.ibkr_sync run --no-collect   # sync only, no IBKR connection
    python -m scripts.ibkr_sync status [--json]    # spool health: pending, oldest pending, last success / error, size
    python -m scripts.ibkr_sync export|upload|cleanup
    python -m scripts.ibkr_sync requeue-rejected   # retry rows the dashboard refused (after fixing the cause)

Exit codes: 0 ok, 1 collection failed or rows rejected, 2 configuration / authentication / wire-schema error,
75 dashboard unavailable (rows stay queued) or another ibkr_sync is running.
"""

import argparse
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys


from backend.markets.options.ibkr_spool import Spool, TransportError
from backend.markets.options.store import (
    OptionsStore,
    database_path,
    default_path,
    exists as store_exists,
)
from backend.common.file_lock import LOCK_BUSY, try_lock
from backend.common.paths import CHECKOUT, ROOT

from backend.common.data_providers import enabled
from backend.storage.path_io import storage_root

log = logging.getLogger("ibkr-sync")
EXIT_OK, EXIT_FAILED, EXIT_CONFIG, EXIT_TEMPFAIL = 0, 1, 2, LOCK_BUSY


def settings(root=ROOT, environ=None):
    if environ is None:
        try:
            from backend.common.app_settings import load_environment

            load_environment(root)
        except ImportError:
            pass
        environ = os.environ

    def path(name, default):
        value = Path(environ.get(name) or default)
        return value if value.is_absolute() else root / value

    def number(name, default, cast=int):
        return cast(environ.get(name) or default)

    return dict(
        url=environ.get("SR_INGEST_URL", ""),
        token=environ.get("SR_INGEST_TOKEN", ""),
        origin=environ.get("IBKR_SYNC_ORIGIN") or socket.gethostname(),
        spool=path("IBKR_SYNC_SPOOL_PATH", "data/ibkr_sync/ibkr_spool.sqlite3"),
        collector_db=path("IBKR_SYNC_COLLECTOR_DB", "data/ibkr_sync/collector.sqlite3"),
        batch_size=max(1, min(number("IBKR_SYNC_BATCH_SIZE", 500), 5000)),
        max_batches=max(1, number("IBKR_SYNC_MAX_BATCHES", 100)),
        max_upload_seconds=number(
            "IBKR_SYNC_MAX_UPLOAD_SECONDS", 600, float
        ),  # per upload pass
        connect_timeout=number("IBKR_SYNC_CONNECT_TIMEOUT", 5, float),
        read_timeout=number(
            "IBKR_SYNC_READ_TIMEOUT", 150, float
        ),  # above the server's 120 s import limit
        retention_days=number("IBKR_SYNC_RETENTION_DAYS", 7, float),
        collector_retention_days=number("IBKR_SYNC_COLLECTOR_RETENTION_DAYS", 7, float),
        overlap_runs=max(0, number("IBKR_SYNC_EXPORT_OVERLAP_RUNS", 3)),
        collect=(environ.get("IBKR_SYNC_COLLECT") or "snapshot,futures").lower(),
        collect_timeout=number("IBKR_SYNC_COLLECT_TIMEOUT", 3600, float),
        futures_timeout=number("IBKR_SYNC_FUTURES_TIMEOUT", 600, float),
        root=Path(root),
        symbol=(environ.get("IBKR_SYNC_SYMBOL") or "CL").upper(),
    )


def http_post(config):
    """``post(body) -> (status, json)`` with connect/read timeouts; never logs or echoes the token."""
    import requests

    session = requests.Session()
    headers = {
        "Authorization": f"Bearer {config['token']}",
        "Content-Type": "application/json",
    }

    def post(body):
        try:
            response = session.post(
                config["url"],
                data=json.dumps(body, separators=(",", ":")).encode(),
                headers=headers,
                timeout=(config["connect_timeout"], config["read_timeout"]),
            )
        except requests.Timeout as exc:
            raise TransportError(
                f"timeout ({type(exc).__name__})", timeout=True
            ) from exc
        except requests.ConnectionError as exc:
            raise TransportError(f"connection failed ({type(exc).__name__})") from exc
        except requests.RequestException as exc:
            raise TransportError(f"{type(exc).__name__}") from exc
        try:
            parsed = response.json()
        except ValueError:
            parsed = {"error": response.text[:300]}
        return response.status_code, parsed

    return post


# Steps ------------------------------------------------------------------------------------------
COLLECT_JOBS = ("snapshot", "futures")


def collect_jobs(config):
    jobs = [j.strip() for j in config["collect"].split(",") if j.strip()]
    if jobs in ([], ["none"], ["off"], ["0"]):
        return []
    unknown = [j for j in jobs if j not in COLLECT_JOBS]
    if unknown:
        raise SystemExit(
            f'IBKR_SYNC_COLLECT must list jobs from {", ".join(COLLECT_JOBS)} (or be "none"), '
            f"not {config['collect']!r}"
        )
    return [j for j in COLLECT_JOBS if j in jobs]


def collect(config):
    """The due collections into the local collector database, one after the other: the options snapshot (no-op outside
    its schedule windows), then the futures curves (no-op until their cadence is due), which reuse the snapshot's fresh
    underlying quotes. Each is a subprocess with a hard timeout, so a hung TWS session can never block the sync."""
    jobs = collect_jobs(config)
    if not jobs:
        return dict(status="skipped")
    results = {}
    for job in jobs:
        if job == "snapshot":
            command = [
                "--job",
                "snapshot",
                "--if-due",
                "--no-analytics",
                "--symbol",
                config["symbol"],
            ]
            timeout = config["collect_timeout"]
        else:
            command = ["--job", "futures", "--if-due", "--no-prepare"]
            timeout = config["futures_timeout"]
        command = [
            sys.executable,
            "-m",
            "scripts.sync_options",
            *command,
            "--db",
            str(config["collector_db"]),
        ]
        log.info("IBKR collect: %s", " ".join(command[1:]))
        try:
            code = subprocess.run(command, cwd=CHECKOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            log.error(
                "IBKR collect %s: timed out after %ss (killed); the next invocation retries",
                job,
                timeout,
            )
            results[job] = dict(status="failed", error="timeout")
            continue
        status = "ok" if code == 0 else "busy" if code == EXIT_TEMPFAIL else "failed"
        (log.info if status != "failed" else log.error)(
            "IBKR collect %s: exit=%s status=%s", job, code, status
        )
        results[job] = dict(status=status, exit_code=code)
    failed = [j for j, r in results.items() if r["status"] == "failed"]
    return dict(status="failed" if failed else "ok", jobs=results)


def open_collector(config):
    """The collector database (an OptionsStore of the storage root behind IBKR_SYNC_COLLECTOR_DB), None before the
    first collection created it."""
    path = config["collector_db"]
    if not store_exists(path):
        return None
    return OptionsStore(path)  # also applies pending schema steps


def export(config, spool):
    curves = export_curves(config, spool)
    store = open_collector(config)
    if store is None:
        log.info("IBKR export: no collector database at %s yet", config["collector_db"])
        return dict(runs_seen=0, runs_queued=0, rows_queued=0, curves=curves)
    try:
        catalog = spool.export_catalog(store)
        return dict(
            spool.export_runs(store, overlap_runs=config["overlap_runs"]),
            catalog=catalog,
            curves=curves,
        )
    finally:
        store.close()


def export_curves(config, spool):
    """Futures curves the futures job retained in this checkout's pricing store (never fails the options export)."""
    try:
        return spool.export_futures(config.get("root", ROOT))
    except (OSError, ValueError, KeyError) as exc:
        log.error("IBKR export: futures curves not exported: %s", exc)
        return dict(error=str(exc))


def upload(config, spool, post=None):
    if not config["url"] or not config["token"]:
        error = "SR_INGEST_URL and SR_INGEST_TOKEN must be set (environment or .env)"
        log.error(
            "IBKR sync: %s; %s records remain queued", error, spool.counts()["pending"]
        )
        return dict(status="config_error", error=error)
    return spool.upload(
        post or http_post(config),
        origin=config["origin"],
        batch_size=config["batch_size"],
        max_batches=config["max_batches"],
        max_seconds=config["max_upload_seconds"],
    )


def prune_collector(config, spool):
    """Drop observations/quotes/events of runs the dashboard has confirmed, once older than the collector
    retention: the collector database is a working store, not a second permanent history. Run rows and contract
    identities stay (the schedule check and conId mapping need them). Never prunes the dashboard's own database."""
    days = config["collector_retention_days"]
    if days <= 0:
        return dict(pruned=0)
    if storage_root(config["collector_db"]) == storage_root(default_path(ROOT)):
        log.info(
            "IBKR prune: skipped, %s is the dashboard database path",
            config["collector_db"],
        )
        return dict(pruned=0)
    runs = spool.prunable_runs(days)
    if not runs:
        return dict(pruned=0)
    store = open_collector(config)
    if store is None:
        return dict(pruned=0)
    pruned = 0
    try:
        for run in runs:
            try:
                with store.write() as db:
                    for table in (
                        "option_observations",
                        "option_underlying_quotes",
                        "option_run_events",
                    ):
                        db.execute(
                            f"DELETE FROM {table} WHERE run_id = ?",
                            (run["local_run_id"],),
                        )
            except (
                Exception
            ) as exc:  # busy (LockTimeout) or I/O: the run is pruned by a later cleanup
                log.warning("IBKR prune: run %s kept: %s", run["local_run_id"], exc)
                continue
            spool.mark_pruned(run["run_key"])
            pruned += 1
    finally:
        store.close()
    log.info(
        "IBKR prune: %s uploaded run(s) older than %s days removed from the collector database",
        pruned,
        days,
    )
    return dict(pruned=pruned)


def prune_curves(config, spool):
    """Intraday curve files older than the collector retention whose rows the dashboard confirmed."""
    from backend.markets.pricing.curve_sync import prune_intraday

    try:
        removed = prune_intraday(
            config.get("root", ROOT),
            config["collector_retention_days"],
            spool.busy_curve_dates(),
        )
    except (OSError, ValueError) as exc:
        log.warning("IBKR prune: intraday curves kept: %s", exc)
        return dict(pruned=0)
    if removed:
        log.info("IBKR prune: %s uploaded intraday curve date(s) removed", removed)
    return dict(pruned=removed)


def cleanup(config, spool):
    return dict(
        spool=spool.cleanup(config["retention_days"]),
        collector=prune_collector(config, spool),
        curves=prune_curves(config, spool),
    )


def exit_code(upload_result, collect_result=None):
    status = (upload_result or {}).get("status", "ok")
    if status in ("config_error", "auth_failed", "incompatible"):
        return EXIT_CONFIG
    if status == "deferred":
        return EXIT_TEMPFAIL
    if (
        status in ("failed", "rejected")
        or (collect_result or {}).get("status") == "failed"
    ):
        return EXIT_FAILED
    return EXIT_OK


def run(config, spool, *, collect_data=True, post=None):
    first = upload(config, spool, post)  # rows left by an earlier outage go first
    # Collection and export happen whatever the upload did: with the dashboard down or misconfigured (URL, token)
    # snapshots are still saved to the outbox and go up once it is fixed.
    collected = collect(config) if collect_data else None
    export(config, spool)
    # 'incompatible' here is the curve lane of a dashboard without wire schema 2: options rows still go up.
    final = (
        upload(config, spool, post)
        if first["status"] in ("ok", "rejected", "incompatible")
        else first
    )
    cleanup(config, spool)
    code = exit_code(final, collected)
    return EXIT_FAILED if code == EXIT_OK and first["status"] == "rejected" else code


def print_status(config, spool, as_json=False):
    data = spool.status()
    collector_file = database_path(config["collector_db"])
    data["collector_db"] = str(collector_file)
    data["collector_db_bytes"] = (
        collector_file.stat().st_size if collector_file.exists() else None
    )
    data["dashboard_url"] = config["url"] or None
    data["curves"] = curve_status(config, spool)
    if as_json:
        print(json.dumps(data, indent=2, default=str))
        return
    mb = (data["spool_bytes"] or 0) / 1e6
    print(f"IBKR sync spool: {data['spool']} ({mb:.1f} MB)")
    print(
        f"  pending rows:        {data['pending']:,}"
        + (
            f"  (oldest {data['oldest_pending']}, "
            f"attempts {data['oldest_pending_attempts']})"
            if data["pending"]
            else ""
        )
    )
    print(
        f"  rejected rows:       {data['rejected']:,}"
        + (
            "  -> see last error; `ibkr_sync.py requeue-rejected` after a fix"
            if data["rejected"]
            else ""
        )
    )
    print(f"  uploaded (retained): {data['uploaded']:,}")
    success = data["last_success"] or {}
    print(
        f"  last success:        {success.get('at') or 'never'}"
        + (
            f"  ({success.get('rows')} rows: {success.get('inserted')} inserted, {success.get('updated')} updated, "
            f"{success.get('unchanged')} unchanged)"
            if success
            else ""
        )
    )
    error = data["last_error"] or {}
    print(
        f"  last error:          {error.get('at') + '  ' + error.get('error') if error else 'none'}"
    )
    run = data["latest_exported_run"] or {}
    print(
        f"  export checkpoint:   local run {data['export_checkpoint'] or '-'}; latest exported "
        f"{run.get('run_key') or '-'}"
    )
    size = data["collector_db_bytes"]
    print(
        f"  collector database:  {data['collector_db']}"
        + (f" ({size / 1e6:.1f} MB)" if size else " (not created yet)")
    )
    print(f"  dashboard:           {data['dashboard_url'] or 'SR_INGEST_URL not set'}")
    curves = data["curves"]
    run = curves.get("last_run") or {}
    print(
        f"  futures curves:      {curves['pending']} pending, {curves['rejected']} rejected; export checkpoint "
        f"{curves['checkpoint'] or '-'}"
    )
    print(
        f"  last futures run:    {run.get('started_at') or 'never'}"
        + (
            f"  ({run.get('status')}: "
            + ", ".join(f"{p} {s}" for p, s in (run.get("products") or {}).items())
            + ")"
            if run
            else ""
        )
    )


def curve_status(config, spool):
    from backend.markets.options.ibkr_spool import CURVES_DATASET
    from backend.markets.options.ibkr_wire import CURVE_KINDS

    marks = ",".join("?" * len(CURVE_KINDS))
    row = spool.db.execute(
        f"SELECT SUM(uploaded_at IS NULL AND rejected_at IS NULL), SUM(rejected_at IS NOT NULL AND "
        f"uploaded_at IS NULL) FROM outbox WHERE kind IN ({marks})",
        CURVE_KINDS,
    ).fetchone()
    last_run = None
    try:
        from backend.markets.pricing.curve_sync import ibkr_source_id

        source_id = ibkr_source_id(config.get("root", ROOT))
        health = json.loads(
            (
                config.get("root", ROOT)
                / f"state/contract_prices_{source_id}_health.json"
            ).read_text()
        )
        last_run = dict(
            started_at=health.get("started_at"),
            status=health.get("status"),
            products={
                p: v.get("status") for p, v in (health.get("products") or {}).items()
            },
        )
    except (OSError, ValueError, TypeError):
        pass
    return dict(
        pending=row[0] or 0,
        rejected=row[1] or 0,
        checkpoint=spool.checkpoint(CURVES_DATASET),
        last_run=last_run,
    )


def main(argv=None, root=ROOT, post=None, environ=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=(
            "run",
            "collect",
            "export",
            "upload",
            "cleanup",
            "status",
            "requeue-rejected",
        ),
    )
    parser.add_argument(
        "--no-collect",
        action="store_true",
        help="run: do not contact IBKR, only sync the spool",
    )
    parser.add_argument(
        "--json", action="store_true", help="status: machine-readable output"
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    if args.command in {"run", "collect", "export", "upload"} and not enabled(
        "ibkr", root
    ):
        print("IBKR collection is disabled in Data Sources settings")
        return 21
    config = settings(Path(root), environ)
    spool = Spool(config["spool"])
    try:
        if args.command == "status":
            print_status(config, spool, args.json)
            return EXIT_OK
        if args.command == "requeue-rejected":
            print(f"{spool.requeue_rejected()} rejected row(s) queued again")
            return EXIT_OK
        lock_path = config["spool"].with_name("ibkr_sync.lock")
        with try_lock(lock_path, blocking=False) as acquired:
            if not acquired:
                log.info("Another ibkr_sync is running (%s); exiting.", lock_path)
                return EXIT_TEMPFAIL
            if args.command == "run":
                return run(config, spool, collect_data=not args.no_collect, post=post)
            if args.command == "collect":
                return EXIT_FAILED if collect(config)["status"] == "failed" else EXIT_OK
            if args.command == "export":
                print(json.dumps(export(config, spool), default=str))
                return EXIT_OK
            if args.command == "upload":
                return exit_code(upload(config, spool, post))
            print(json.dumps(cleanup(config, spool), default=str))
            return EXIT_OK
    finally:
        spool.close()


if __name__ == "__main__":
    raise SystemExit(main())
