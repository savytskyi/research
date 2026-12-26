"""Listed futures curves between the IBKR collector host and the dashboard host (wire schema 2).

Collector host (TWS/Gateway):
  ``sync_options.py --job futures --if-due --no-prepare`` retains content-addressed curve snapshots in the pricing
  store (data/clean/pricing/contracts/<source>/, intraday/<date>/) and its health in
  state/contract_prices_<source>_health.json. ``export_rows`` turns both into wire rows:
    futures_run    the last collector run (health summary), also when nothing new was retained
    futures_curve  every retained snapshot captured since the export checkpoint, with its original capture time

Dashboard host (remote collection):
  ``apply_curve`` / ``apply_run`` validate and upsert inside the import transaction on ibkr.duckdb (options/ingest.py,
  tables futures_curve_snapshots / futures_curve_points / futures_collector_runs): the curve is
  keyed by its sha256, so a resend is ``unchanged``. Each point is also stored relationally
  (futures_curve_points: exact contract identity, expiry, price, quote type, timestamps, provenance).
  ``publish_imported`` (after the response, and in the fast tier) writes accepted curves into the local pricing store
  with their original capture time and transfer record, refreshes the collector health that /pricing shows, and
  republishes the contract dashboard. Settlement selection by quality (pricing/contracts.select_settlements) keeps a
  derived fallback from ever replacing these direct observations.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import shutil

from backend.common.common import atomic_write_json

from .contracts import (
    METHODS,
    digest_of,
    readable_envelopes,
    record_collector_health,
    retain,
    snapshot_path,
    snapshot_provenance,
    source_config,
    store_directory,
    timestamp,
    validate_snapshot,
)

log = logging.getLogger("pricing.curve_sync")
CURVE_VERSION = 1
POINT_FIELDS = (
    "product",
    "rank",
    "contract_id",
    "local_symbol",
    "con_id",
    "exchange",
    "delivery_month",
    "expiration_date",
    "expires_at",
    "unit",
    "multiplier",
    "price",
    "price_at",
    "price_source",
    "quote_status",
    "bid",
    "ask",
    "mid",
    "last",
    "close",
    "volume",
    "open_interest",
    "market_data_type",
    "origin",
    "identity_source",
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def iso_now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def ibkr_source_id(root):
    config = source_config(root)
    source = next(
        (s for s in config["sources"] if s.get("type") == "ibkr" and s.get("enabled")),
        None,
    )
    return source and source["id"]


# Collector host ---------------------------------------------------------------------------------
def curve_row(envelope):
    snapshot = envelope["snapshot"]
    method, quality = snapshot_provenance(snapshot)
    return dict(
        curve_version=CURVE_VERSION,
        source=snapshot["source"],
        sha256=envelope["sha256"],
        captured_at=envelope["capturedAt"],
        price_type=snapshot["price_type"],
        trading_date=snapshot["trading_date"],
        observed_at=snapshot["observed_at"],
        method=method,
        quality=quality,
        snapshot=canonical(snapshot),
    )


def run_row(health):
    return dict(
        source=health["source"],
        started_at=health["started_at"],
        finished_at=health.get("finished_at"),
        status=health["status"],
        account_mode=health.get("account_mode"),
        summary=canonical({k: v for k, v in health.items() if k != "curve"}),
    )


def export_rows(root, since=None):
    """([(kind, data, group_key)], newest capturedAt) for curves captured at or after ``since`` and the last collector
    run. Curves that arrived from another host (``transfer`` in the envelope) are never sent back."""
    root = Path(root)
    source_id = ibkr_source_id(root)
    if not source_id:
        return [], None
    directory = store_directory(root, source_id)
    cutoff = timestamp(since) if since else None
    paths = sorted(directory.glob("*.json"))
    for day in sorted(p for p in (directory / "intraday").glob("*") if p.is_dir()):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day.name) and (
            cutoff is None
            or day.name >= (cutoff - timedelta(days=1)).date().isoformat()
        ):
            paths += sorted(day.glob("*.json"))
    rows, newest = [], None
    for _, envelope in readable_envelopes(root, paths):
        if envelope.get("transfer"):
            continue
        captured = timestamp(envelope["capturedAt"])
        if cutoff and captured < cutoff:
            continue
        newest = max(newest, captured) if newest else captured
        snapshot = envelope["snapshot"]
        rows.append(
            (
                captured,
                (
                    "futures_curve",
                    curve_row(envelope),
                    f"curve:{snapshot['trading_date']}",
                ),
            )
        )
    rows = [item for _, item in sorted(rows, key=lambda r: r[0])]
    try:
        health = json.loads(
            (root / f"state/contract_prices_{source_id}_health.json").read_text()
        )
    except (FileNotFoundError, json.JSONDecodeError):
        health = None
    if (
        health
        and health.get("started_at")
        and health.get("status")
        and not health.get("dry_run")
        and not health.get("transfer")
    ):  # a run imported from another host is not this host's to send
        rows.append(
            (
                "futures_run",
                run_row(dict(health, source=health.get("source") or source_id)),
                "curve:run",
            )
        )
    return rows, newest.isoformat() if newest else None


def prune_intraday(root, keep_days, busy_dates):
    """Collector host: drop intraday date directories older than ``keep_days`` once nothing of that trading date waits
    in the outbox. Settlement curves (one small file per session) are kept: they are the collector's own merge base."""
    root = Path(root)
    source_id = ibkr_source_id(root)
    if not source_id or keep_days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).date().isoformat()
    removed = 0
    for day in (store_directory(root, source_id) / "intraday").glob("*"):
        if (
            day.is_dir()
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day.name)
            and day.name < cutoff
            and day.name not in busy_dates
        ):
            shutil.rmtree(day, ignore_errors=True)
            removed += 1
    return removed


# Dashboard host: import -------------------------------------------------------------------------
class CurveError(ValueError):
    pass


def apply_curve(db, data, origin, now=None):
    """Validate one futures_curve row and upsert it by sha256. Returns 'inserted' or 'unchanged'."""
    from backend.markets.options.ibkr_wire import CURVE_VERSIONS

    now = now or datetime.now(timezone.utc)
    if data["curve_version"] not in CURVE_VERSIONS:
        raise CurveError(
            f"unsupported curve_version {data['curve_version']!r}; this dashboard accepts "
            f"{', '.join(map(str, CURVE_VERSIONS))}"
        )
    try:
        snapshot = json.loads(data["snapshot"])
    except ValueError as exc:
        raise CurveError(f"snapshot is not valid JSON: {exc}") from exc
    if not isinstance(snapshot, dict) or not isinstance(
        snapshot.get("contracts"), list
    ):
        raise CurveError("snapshot must be a curve object with contracts")
    digest = digest_of(snapshot)
    if digest != data["sha256"]:
        raise CurveError(
            f"sha256 {data['sha256']} does not match the snapshot ({digest})"
        )
    method, quality = snapshot_provenance(snapshot)
    header = dict(
        source=snapshot.get("source"),
        price_type=snapshot.get("price_type"),
        trading_date=snapshot.get("trading_date"),
        observed_at=snapshot.get("observed_at"),
        method=method,
        quality=quality,
    )
    differs = [k for k, v in header.items() if data[k] != v]
    if differs:
        raise CurveError(
            f"header field(s) {', '.join(differs)} differ from the snapshot"
        )
    if method not in METHODS or method == "export":
        raise CurveError(f"unknown collection method {method!r}")
    timestamp(data["captured_at"])
    try:
        validate_snapshot(
            snapshot, data["source"], now + timedelta(seconds=60)
        )  # clocks of two hosts
    except (KeyError, TypeError) as exc:
        raise CurveError(f"snapshot is missing {exc}") from exc
    if db.execute(
        "SELECT 1 FROM futures_curve_snapshots WHERE sha256 = ?", (digest,)
    ).fetchone():
        return "unchanged"
    snapshot_id = db.execute(
        "INSERT INTO futures_curve_snapshots(sha256, curve_version, source, price_type, method, quality, trading_date, "
        "observed_at, captured_at, origin, received_at, products, contracts, priced, snapshot) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
        (
            digest,
            data["curve_version"],
            data["source"],
            data["price_type"],
            method,
            quality,
            data["trading_date"],
            data["observed_at"],
            data["captured_at"],
            origin,
            iso_now(),
            ",".join(sorted({r["product"] for r in snapshot["contracts"]})),
            len(snapshot["contracts"]),
            sum(r.get("price") is not None for r in snapshot["contracts"]),
            data["snapshot"],
        ),
    ).fetchone()[0]
    ranks, points = {}, []
    for row in sorted(
        snapshot["contracts"], key=lambda r: (r["product"], r["delivery_month"])
    ):
        ranks[row["product"]] = ranks.get(row["product"], 0) + 1
        point = {name: row.get(name) for name in POINT_FIELDS}
        point["rank"] = row.get("rank") or ranks[row["product"]]
        points.append(dict(point, snapshot_id=snapshot_id, quality=quality))
    if points:  # one set-based insert per snapshot
        from backend.markets.options.store import typed_table, registered

        columns = ["snapshot_id", "quality", *POINT_FIELDS]
        names = ", ".join(f'"{c}"' for c in columns)
        with registered(
            db, typed_table(db, "futures_curve_points", points, columns)
        ) as view:
            db.execute(
                f"INSERT INTO futures_curve_points ({names}) SELECT {names} FROM {view}"
            )
    return "inserted"


def apply_run(db, data, origin):
    """Upsert one futures_run row by (source, started_at)."""
    try:
        summary = json.loads(data.get("summary") or "{}")
    except ValueError as exc:
        raise CurveError(f"summary is not valid JSON: {exc}") from exc
    if not isinstance(summary, dict):
        raise CurveError("summary must be an object")
    timestamp(data["started_at"])
    values = dict(
        finished_at=data.get("finished_at"),
        status=data["status"],
        account_mode=data.get("account_mode"),
        summary=data.get("summary") or "{}",
    )
    existing = db.execute(
        "SELECT finished_at, status, account_mode, summary FROM futures_collector_runs WHERE "
        "source = ? AND started_at = ?",
        (data["source"], data["started_at"]),
    ).fetchone()
    if existing is None:
        db.execute(
            "INSERT INTO futures_collector_runs(source, started_at, finished_at, status, account_mode, summary, "
            "origin, received_at) VALUES (?,?,?,?,?,?,?,?)",
            (data["source"], data["started_at"], *values.values(), origin, iso_now()),
        )
        return "inserted"
    if dict(existing) == values:
        return "unchanged"
    db.execute(
        "UPDATE futures_collector_runs SET finished_at = ?, status = ?, account_mode = ?, summary = ?, origin = ?, "
        "received_at = ? WHERE source = ? AND started_at = ?",
        (*values.values(), origin, iso_now(), data["source"], data["started_at"]),
    )
    return "updated"


def pending_publish(db):
    return db.execute(
        "SELECT COUNT(*) FROM futures_curve_snapshots WHERE published_at IS NULL"
    ).fetchone()[0]


# Dashboard host: publish ------------------------------------------------------------------------
def write_collector_health(db, root, source_id):
    """state/contract_prices_<source>_health.json from the newest imported collector run, so /pricing and the data
    sources page report the remote collector (and when its run arrived) instead of 'Collector has not run'."""
    row = db.execute(
        "SELECT * FROM futures_collector_runs WHERE source = ? ORDER BY started_at DESC LIMIT 1",
        (source_id,),
    ).fetchone()
    if row is None:
        return None
    path = Path(root) / f"state/contract_prices_{source_id}_health.json"
    try:
        current = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        current = {}
    if (current.get("started_at") or "") > row["started_at"] and not current.get(
        "transfer"
    ):
        return current  # a newer run collected on this host itself
    health = dict(
        json.loads(row["summary"] or "{}"),
        source=source_id,
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        transfer=dict(
            via="ibkr_sync", collector=row["origin"], received_at=row["received_at"]
        ),
    )
    if health != current:
        atomic_write_json(health, path)
    return health


def publish_imported(store, root, prepare=True):
    """Retain every imported, unpublished curve in this host's pricing store, refresh the collector health and
    republish the contract dashboard once. Safe to rerun: retention is content-addressed and rows are marked only
    after their file exists, so a crash between the two republishes nothing twice. ``store``: an OptionsStore (its
    ibkr.duckdb holds the imported curves)."""
    from backend.markets.options.storage_map import IBKR

    root = Path(root)
    summary = dict(published=0, written=0, failed=0, prepared=False)
    with store.read(IBKR) as db:
        rows = db.execute(
            "SELECT id, sha256, source, captured_at, origin, received_at, snapshot FROM "
            "futures_curve_snapshots WHERE published_at IS NULL ORDER BY captured_at, id"
        ).fetchall()
    for row in rows:
        snapshot = json.loads(row["snapshot"])
        try:
            target = snapshot_path(root, row["source"], snapshot, row["sha256"])
            written = retain(
                root,
                row["source"],
                snapshot,
                intraday=snapshot["price_type"] != "settlement",
                captured_at=row["captured_at"],
                transfer=dict(
                    via="ibkr_sync",
                    collector=row["origin"],
                    received_at=row["received_at"],
                ),
            )
            if not target.exists():
                raise OSError(f"{target} was not written")
            error = None
        except (OSError, ValueError, KeyError) as exc:
            written, error = False, f"{type(exc).__name__}: {exc}"
            summary["failed"] += 1
            log.warning("Imported curve %s not published: %s", row["sha256"], error)
        with store.write(IBKR) as db:
            db.execute(
                "UPDATE futures_curve_snapshots SET published_at = ?, publish_error = ? WHERE id = ?",
                (None if error else iso_now(), error, row["id"]),
            )
        if not error:
            summary["published"] += 1
            summary["written"] += bool(written)
    health_changed = False
    with store.read(IBKR) as db:
        sources = {
            r["source"]
            for r in db.execute("SELECT DISTINCT source FROM futures_collector_runs")
        }
        for source_id in sorted(sources):
            before = root / f"state/contract_prices_{source_id}_health.json"
            old = before.read_text() if before.exists() else None
            write_collector_health(db, root, source_id)
            health_changed |= (before.read_text() if before.exists() else None) != old
    if health_changed:
        record_collector_health(root)
    if prepare and (summary["written"] or health_changed):
        from contextlib import redirect_stdout
        import io
        from .sync import main as prepare_pricing

        try:
            with redirect_stdout(io.StringIO()):
                prepare_pricing(["--prepare-only"], root=root)
            summary["prepared"] = True
        except (
            Exception
        ) as exc:  # the curves are retained; the next pricing sync publishes them
            summary["prepare_error"] = f"{type(exc).__name__}: {exc}"
            log.warning(
                "Pricing republish after curve import failed: %s",
                summary["prepare_error"],
            )
    summary["status"] = (
        "failed"
        if summary["failed"]
        else "ok"
        if summary["published"] or health_changed
        else "not_needed"
    )
    return summary


# Dashboard host: monitoring ---------------------------------------------------------------------
def status(db, now=None):
    """Curve transfer health for /api/ibkr/status: newest settlement and live curve per product (with quality and age),
    unpublished or failed imports, and the newest collector run."""
    now = now or datetime.now(timezone.utc)
    products = {}
    for row in db.execute(
        "SELECT p.product, s.price_type, s.quality, MAX(s.trading_date) AS trading_date, MAX(s.observed_at) AS observed_at, "
        "MAX(s.received_at) AS received_at FROM futures_curve_points p JOIN futures_curve_snapshots s ON s.id = p.snapshot_id "
        "WHERE p.price IS NOT NULL GROUP BY p.product, s.price_type, s.quality"
    ):
        entry = products.setdefault(row["product"], {})
        kind = "live" if row["price_type"] != "settlement" else row["quality"]
        entry[kind] = dict(
            trading_date=row["trading_date"],
            observed_at=row["observed_at"],
            received_at=row["received_at"],
            age_hours=round(
                (now - timestamp(row["observed_at"])).total_seconds() / 3600, 1
            ),
        )
    run = db.execute(
        "SELECT source, started_at, finished_at, status, origin, received_at, summary FROM "
        "futures_collector_runs ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    last_run = None
    if run:
        summary = json.loads(run["summary"] or "{}")
        last_run = dict(
            {
                k: run[k]
                for k in (
                    "source",
                    "started_at",
                    "finished_at",
                    "status",
                    "origin",
                    "received_at",
                )
            },
            products={
                p: v.get("status") for p, v in (summary.get("products") or {}).items()
            },
            error=summary.get("error"),
        )
    failed = db.execute(
        "SELECT COUNT(*) FROM futures_curve_snapshots WHERE publish_error IS NOT NULL"
    ).fetchone()[0]
    count = db.execute("SELECT COUNT(*) FROM futures_curve_snapshots").fetchone()[0]
    return dict(
        snapshots=count,
        pending_publish=pending_publish(db),
        publish_failures=failed,
        products=products,
        last_collector_run=last_run,
    )
