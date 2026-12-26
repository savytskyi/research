"""Collector host: the local outbox between IBKR collection and the dashboard host.

The spool is NOT a market-data database. Rows wait in ``outbox`` until the dashboard host confirms the batch that
carried them, are kept a few days after that for debugging, then deleted. Unsent rows are never deleted.

    outbox         one row per wire event: unique event_key, payload (zlib-compressed JSON), content hash,
                   created/uploaded, attempts, last_error; rejected_at once the server refused the row (HTTP 422)
    sync_state     export checkpoints: the local run id up to which every run is finished and queued, the
                   contract-catalog last_seen_at up to which identities are queued, and the newest futures-curve
                   capture queued (pricing/curve_sync.py)
    exported_runs  runs queued (and later pruned from the collector database)
    meta           last success / last error / last vacuum

The spool stays a small SQLite file of its own (IBKR_SYNC_SPOOL_PATH): it is operational state (an outbox with
retry bookkeeping), not market data, and it must stay writable while the collector's DuckDB databases are busy. The
collector database it exports from is an OptionsStore (options.duckdb of the collector's storage root), read in short
read-only blocks.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
import time
import zlib

from .ibkr_export import catalog_rows, clean_row, key_of, run_rows
from .ibkr_wire import (
    CURVE_KINDS,
    CURVE_WIRE_SCHEMA,
    KINDS,
    WIRE_SCHEMA,
    canonical,
    content_hash,
    event_key,
    project,
)
from .store import now_iso

log = logging.getLogger("ibkr-sync")
RUNS_DATASET = ("option_snapshot_runs", "*", "run")
CATALOG_DATASET = ("contract_catalog", "*", "last_seen_at")
CATALOG_GROUP = "catalog"
CURVES_DATASET = ("futures_curves", "*", "captured_at")
# Upload lanes: options rows go as wire schema 1 (accepted by every dashboard version), futures curves as schema 2.
# A dashboard that predates schema 2 refuses only the curve lane; options keep flowing and curves wait in the outbox.
LANES = ((WIRE_SCHEMA, KINDS), (CURVE_WIRE_SCHEMA, CURVE_KINDS))
SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    group_key TEXT,
    payload BLOB NOT NULL,
    payload_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    uploaded_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    rejected_at TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(id) WHERE uploaded_at IS NULL AND rejected_at IS NULL;
CREATE INDEX IF NOT EXISTS outbox_uploaded ON outbox(uploaded_at) WHERE uploaded_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS outbox_group ON outbox(group_key);
CREATE TABLE IF NOT EXISTS sync_state (
    dataset TEXT NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    last_completed TEXT, updated_at TEXT NOT NULL,
    PRIMARY KEY (dataset, symbol, timeframe)
);
CREATE TABLE IF NOT EXISTS exported_runs (
    run_key TEXT PRIMARY KEY,
    local_run_id INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    rows INTEGER NOT NULL,
    run_hash TEXT,                         -- the run row as exported: a later change (revalidation) re-exports it
    exported_at TEXT NOT NULL,
    pruned_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL);
"""


@contextmanager
def _reading(collector):
    """A read-only connection to the collector database: ``collector`` is an OptionsStore (a short read block is
    opened) or already a connection."""
    if hasattr(collector, "storage") and hasattr(collector, "read"):
        with collector.read() as db:
            yield db
    else:
        yield collector


class TransportError(Exception):
    """The dashboard host could not be reached (``timeout=False``) or did not answer in time (``timeout=True``)."""

    def __init__(self, message, timeout=False):
        super().__init__(message)
        self.timeout = timeout


def _utc(days_ago):
    return (
        (datetime.now(timezone.utc) - timedelta(days=days_ago))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def pack(data):
    return zlib.compress(canonical(data).encode(), 6)


def unpack(payload):
    return json.loads(zlib.decompress(payload))


class Spool:
    def __init__(self, path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # Meta / checkpoint ---------------------------------------------------------------------------
    def meta(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_meta(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT INTO meta(key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (key, json.dumps(value), now_iso()),
            )

    def checkpoint(self, dataset=RUNS_DATASET):
        row = self.db.execute(
            "SELECT last_completed FROM sync_state WHERE dataset = ? AND symbol = ? AND timeframe = ?",
            dataset,
        ).fetchone()
        return row[0] if row else None

    def set_checkpoint(self, value, dataset=RUNS_DATASET):
        with self.db:
            self.db.execute(
                "INSERT INTO sync_state(dataset, symbol, timeframe, last_completed, updated_at) VALUES "
                "(?, ?, ?, ?, ?) ON CONFLICT(dataset, symbol, timeframe) DO UPDATE SET "
                "last_completed = excluded.last_completed, updated_at = excluded.updated_at",
                (*dataset, str(value), now_iso()),
            )

    # Outbox --------------------------------------------------------------------------------------
    def _enqueue(self, rows, group_key):
        """Queue rows inside the caller's transaction. Unchanged content is not queued again (whether or not it was
        uploaded). Changed content of a row still waiting is replaced in place, so it keeps its position ahead of the
        rows that depend on it; changed content of an uploaded row is queued again at the end (its dependents are
        already on the dashboard host)."""
        queued = 0
        now = now_iso()
        for kind, data in rows:
            key, digest = event_key(kind, data), content_hash(kind, data)
            existing = self.db.execute(
                "SELECT id, payload_hash, uploaded_at FROM outbox WHERE event_key = ?",
                (key,),
            ).fetchone()
            if existing and existing["payload_hash"] == digest:
                continue
            if existing and existing["uploaded_at"] is None:
                self.db.execute(
                    "UPDATE outbox SET group_key = ?, payload = ?, payload_hash = ?, created_at = ?, "
                    "attempts = 0, last_error = NULL, rejected_at = NULL WHERE id = ?",
                    (group_key, pack(data), digest, now, existing["id"]),
                )
                queued += 1
                continue
            if existing:
                self.db.execute("DELETE FROM outbox WHERE id = ?", (existing["id"],))
            self.db.execute(
                "INSERT INTO outbox(event_key, kind, group_key, payload, payload_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, kind, group_key, pack(data), digest, now),
            )
            queued += 1
        return queued

    def enqueue(self, rows, group_key=None):
        with self.db:
            return self._enqueue(rows, group_key)

    def pending(self, limit, kinds=None):
        marks = f" AND kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        return self.db.execute(
            "SELECT id, event_key, kind, payload, attempts FROM outbox WHERE uploaded_at IS NULL AND "
            f"rejected_at IS NULL{marks} ORDER BY id LIMIT ?",
            (*(kinds or ()), limit),
        ).fetchall()

    def mark_uploaded(self, ids):
        with self.db:
            self.db.executemany(
                "UPDATE outbox SET uploaded_at = ?, attempts = attempts + 1, last_error = NULL "
                "WHERE id = ?",
                [(now_iso(), i) for i in ids],
            )

    def mark_failed(self, ids, error):
        with self.db:
            self.db.executemany(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                [(error[:1000], i) for i in ids],
            )

    def mark_rejected(self, items):
        """items: [(outbox id, error)] the server refused as invalid: kept, never retried automatically."""
        with self.db:
            self.db.executemany(
                "UPDATE outbox SET rejected_at = ?, attempts = attempts + 1, last_error = ? WHERE id = ?",
                [(now_iso(), error[:1000], i) for i, error in items],
            )

    def requeue_rejected(self):
        with self.db:
            return self.db.execute(
                "UPDATE outbox SET rejected_at = NULL, attempts = 0 WHERE rejected_at IS NOT NULL "
                "AND uploaded_at IS NULL"
            ).rowcount

    # Export ----------------------------------------------------------------------------------------
    def export_catalog(self, collector, overlap_days=1):
        """Queue contract identities (futures, option expiries, option contracts) seen since the catalog checkpoint
        minus ``overlap_days``, including contracts no run has observed yet (e.g. the MCL catalog the portfolio
        selects from). Unchanged identities are skipped by content hash."""
        checkpoint = self.checkpoint(CATALOG_DATASET)
        since = ""
        if checkpoint:
            since = (
                (
                    datetime.fromisoformat(checkpoint.replace("Z", "+00:00"))
                    - timedelta(days=overlap_days)
                )
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        with _reading(collector) as collector_db:
            rows, latest = catalog_rows(collector_db, since)
        with self.db:
            queued = self._enqueue(rows, CATALOG_GROUP)
        if latest and latest != checkpoint:
            self.set_checkpoint(latest, CATALOG_DATASET)
        if queued:
            log.info(
                "IBKR export: contract catalog rows=%s queued=%s", len(rows), queued
            )
        return dict(
            rows_seen=len(rows), rows_queued=queued, checkpoint=latest or checkpoint
        )

    def export_runs(self, collector, overlap_runs=3):
        """Queue every finished collector run (all its rows, then its run_complete marker) in one spool transaction
        per run. The checkpoint is the highest run id below which every run is finished and queued; each export
        re-reads ``overlap_runs`` runs before it, so a run changed after export (revalidated, aborted) is re-queued.
        Unchanged rows are skipped by content hash; the server deduplicates whatever is sent again."""
        checkpoint = int(self.checkpoint() or 0)
        start = max(0, checkpoint - overlap_runs)
        exported = {
            r["run_key"]: r
            for r in self.db.execute(
                "SELECT run_key, run_hash, pruned_at FROM exported_runs"
            )
        }
        # Every collection revalidates ALL stored runs (collector.revalidate_runs): a run row older than the overlap
        # whose content changed since its export is exported again too. Run rows are small; observations are only
        # read for runs being exported.
        with _reading(collector) as collector_db:
            runs = collector_db.execute(
                "SELECT * FROM option_snapshot_runs ORDER BY id"
            ).fetchall()
        summary = dict(runs_seen=0, runs_queued=0, rows_queued=0, unfinished=[])
        contiguous, watermark = True, checkpoint
        for run in runs:
            key, run_hash = (
                key_of(run),
                content_hash("run", project("run", clean_row(run))),
            )
            previous = exported.get(key)
            if (
                run["id"] <= start
                and previous is not None
                and previous["run_hash"] in (None, run_hash)
            ):
                continue  # before the overlap, exported and unchanged
            summary["runs_seen"] += 1
            if run["status"] == "running" or run["finished_at"] is None:
                summary["unfinished"].append(
                    run["id"]
                )  # exported once it finishes (or the collector aborts it)
                contiguous = False
                continue
            # A pruned run no longer has its observations here; re-sending it would fail the completeness check.
            if previous is None or previous["pruned_at"] is None:
                with _reading(collector) as collector_db:
                    rows = run_rows(collector_db, run)
                with self.db:
                    queued = self._enqueue(rows, key)
                    self.db.execute(
                        "INSERT INTO exported_runs(run_key, local_run_id, started_at, rows, run_hash, "
                        "exported_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(run_key) DO UPDATE SET "
                        "rows = excluded.rows, run_hash = excluded.run_hash, exported_at = CASE WHEN ? > 0 "
                        "THEN excluded.exported_at ELSE exported_runs.exported_at END",
                        (
                            key,
                            run["id"],
                            run["started_at"],
                            len(rows),
                            run_hash,
                            now_iso(),
                            queued,
                        ),
                    )
                if queued:
                    summary["runs_queued"] += 1
                    summary["rows_queued"] += queued
                    log.info(
                        "IBKR export: run=%s key=%s status=%s rows=%s queued=%s",
                        run["id"],
                        key,
                        run["status"],
                        len(rows),
                        queued,
                    )
            if contiguous:
                watermark = max(watermark, run["id"])
        if watermark != checkpoint:
            self.set_checkpoint(watermark)
        summary["checkpoint"] = watermark
        return summary

    def export_futures(self, root, overlap_hours=24):
        """Queue futures-curve snapshots retained by ``sync_options.py --job futures`` since the curve checkpoint minus
        ``overlap_hours``, plus the last collector run. Unchanged content is skipped by hash; each trading date is its
        own group so a pruned intraday directory never holds back another date."""
        from backend.markets.pricing.curve_sync import export_rows

        checkpoint = self.checkpoint(CURVES_DATASET)
        since = None
        if checkpoint:
            since = (
                datetime.fromisoformat(checkpoint.replace("Z", "+00:00"))
                - timedelta(hours=overlap_hours)
            ).isoformat()
        rows, newest = export_rows(root, since)
        queued = 0
        with self.db:
            for kind, data, group in rows:
                queued += self._enqueue([(kind, data)], group)
        if newest and (not checkpoint or newest > checkpoint):
            self.set_checkpoint(newest, CURVES_DATASET)
        if queued:
            log.info("IBKR export: futures curve rows=%s queued=%s", len(rows), queued)
        return dict(
            rows_seen=len(rows), rows_queued=queued, checkpoint=newest or checkpoint
        )

    def busy_curve_dates(self):
        """Trading dates with futures-curve rows not yet confirmed by the dashboard (never pruned locally)."""
        return {
            r[0][len("curve:") :]
            for r in self.db.execute(
                "SELECT DISTINCT group_key FROM outbox WHERE group_key LIKE 'curve:%' AND uploaded_at IS NULL"
            )
        }

    # Upload ----------------------------------------------------------------------------------------
    def upload(
        self,
        post,
        *,
        origin,
        batch_size=500,
        max_batches=100,
        max_rejections=5,
        max_seconds=None,
    ):
        """Send pending rows oldest first in batches; mark them uploaded only after the server confirmed the batch.

        ``post(body) -> (http_status, parsed_json_or_None)`` raises TransportError when the host is unreachable.
        Stops (status 'deferred') at the first transport/server failure so the next invocation retries, never loops.
        No new batch starts after ``max_seconds``; the rest waits for the next invocation.

        Lanes (``LANES``): options rows first as wire schema 1, then futures curves as schema 2. A dashboard that
        refuses schema 2 ('incompatible') stops only the curve lane, after the options rows went up.
        """
        deadline = None if max_seconds is None else time.monotonic() + max_seconds
        result = dict(
            status="ok",
            batches=0,
            uploaded=0,
            inserted=0,
            updated=0,
            unchanged=0,
            rejected=0,
        )
        budget = dict(batches=max_batches, rejections=max_rejections)
        pending = self.counts()["pending"]
        if pending:
            log.info("IBKR sync: pending=%s batch_size=%s", pending, batch_size)
        for schema, kinds in LANES:
            self._upload_lane(
                post,
                origin,
                schema,
                kinds,
                batch_size,
                budget,
                deadline,
                max_seconds,
                result,
            )
            if result["status"] not in ("ok", "rejected"):
                break
        if result["rejected"] and result["status"] == "ok":
            result["status"] = "rejected"
        return result

    def _upload_lane(
        self,
        post,
        origin,
        schema,
        kinds,
        batch_size,
        budget,
        deadline,
        max_seconds,
        result,
    ):
        size = batch_size
        while budget["batches"] > 0:
            budget["batches"] -= 1
            if deadline is not None and time.monotonic() > deadline:
                log.info(
                    "IBKR sync: time budget of %ss used; %s records left for the next run",
                    max_seconds,
                    self.counts()["pending"],
                )
                budget["batches"] = 0
                break
            rows = self.pending(size, kinds)
            if not rows:
                break
            ids = [r["id"] for r in rows]
            body = dict(
                schema=schema,
                origin=origin,
                rows=[
                    dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
                    for r in rows
                ],
            )
            try:
                status, response = post(body)
            except TransportError as exc:
                if (
                    exc.timeout and len(ids) > 1
                ):  # reachable but too slow for this batch: smaller batches, same pass
                    size = self._shrink(ids, f"dashboard timeout: {exc}")
                    continue
                return self._failed(
                    result, ids, "deferred", f"dashboard unavailable: {exc}"
                )
            response = response if isinstance(response, dict) else {}
            if status == 200 and response.get("ok"):
                data = response.get("data") or {}
                self.mark_uploaded(ids)
                result["batches"] += 1
                result["uploaded"] += len(ids)
                for name in ("inserted", "updated", "unchanged"):
                    result[name] += int(data.get(name) or 0)
                self.set_meta(
                    "last_success",
                    dict(
                        at=now_iso(),
                        rows=len(ids),
                        schema=schema,
                        **{
                            k: data.get(k)
                            for k in ("inserted", "updated", "unchanged", "duration_ms")
                        },
                    ),
                )
                log.info(
                    "IBKR sync: schema=%s batch=%s uploaded=%s inserted=%s updated=%s unchanged=%s remaining=%s",
                    schema,
                    len(ids),
                    result["uploaded"],
                    data.get("inserted"),
                    data.get("updated"),
                    data.get("unchanged"),
                    self.counts()["pending"],
                )
                continue
            error = response.get("error") or f"HTTP {status}"
            if status == 422 and response.get("rejected"):
                items = [
                    (ids[item["index"]], item.get("error") or error)
                    for item in response["rejected"]
                    if isinstance(item, dict)
                    and isinstance(item.get("index"), int)
                    and 0 <= item["index"] < len(ids)
                ]
                if items:
                    self.mark_rejected(items)
                    result["rejected"] += len(items)
                    self._error(
                        f"{len(items)} row(s) rejected by the dashboard: {items[0][1]}"
                    )
                    log.error(
                        "IBKR sync: %s row(s) rejected by the dashboard (kept in the spool, see status): %s",
                        len(items),
                        items[0][1],
                    )
                    budget["rejections"] -= 1
                    if budget["rejections"] <= 0:
                        result["status"] = "rejected"
                        budget["batches"] = 0
                        return result
                    continue  # the rest of the batch is valid: send it again without the rejected rows
            if (
                status in (500, 504) and len(ids) > 1
            ):  # e.g. the import process was killed at its time limit
                size = self._shrink(ids, f"HTTP {status}: {error}")
                continue
            if (
                status == 400 and "supported_schemas" in response
            ):  # a protocol mismatch, not bad rows: park nothing
                what = (
                    "futures curves" if schema == CURVE_WIRE_SCHEMA else "options rows"
                )
                return self._failed(
                    result,
                    ids,
                    "incompatible",
                    f"wire schema {schema} ({what}) not accepted by the dashboard (it accepts "
                    f"{response['supported_schemas']}): {error}",
                )
            if status in (401, 403):
                return self._failed(
                    result,
                    ids,
                    "auth_failed",
                    f"authentication rejected (HTTP {status}): {error}",
                )
            return self._failed(
                result,
                ids,
                "deferred" if status >= 500 or status in (408, 429) else "failed",
                f"HTTP {status}: {error}",
            )
        return result

    def _shrink(self, ids, error):
        self.mark_failed(ids, error)
        size = max(1, len(ids) // 2)
        log.warning("IBKR sync: %s; retrying with batches of %s", error, size)
        return size

    def _failed(self, result, ids, status, error):
        self.mark_failed(ids, error)
        self._error(error)
        counts = self.counts()
        log.warning("IBKR sync: %s; %s records remain queued", error, counts["pending"])
        result["status"] = status
        result["error"] = error
        return result

    def _error(self, error):
        self.set_meta("last_error", dict(at=now_iso(), error=error[:1000]))

    # Retention -------------------------------------------------------------------------------------
    def cleanup(self, retention_days=7, vacuum_every_days=7, vacuum_min_free_ratio=0.2):
        """Delete rows uploaded more than ``retention_days`` ago. Pending and rejected rows are never deleted.
        VACUUM only when at least ``vacuum_min_free_ratio`` of the file is free pages and the last vacuum is older
        than ``vacuum_every_days`` (a WAL-mode database reuses free pages anyway)."""
        cutoff = _utc(retention_days)
        with self.db:
            deleted = self.db.execute(
                "DELETE FROM outbox WHERE uploaded_at IS NOT NULL AND uploaded_at < ?",
                (cutoff,),
            ).rowcount
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        free = self.db.execute("PRAGMA freelist_count").fetchone()[0]
        last = (self.meta("last_vacuum") or {}).get("at") or ""
        vacuumed = False
        if (
            pages
            and free / pages >= vacuum_min_free_ratio
            and last < _utc(vacuum_every_days)
            and str(self.path) != ":memory:"
        ):
            self.db.execute("VACUUM")
            self.set_meta("last_vacuum", dict(at=now_iso(), freed_pages=free))
            vacuumed = True
        if deleted or vacuumed:
            log.info(
                "IBKR spool cleanup: deleted=%s uploaded rows older than %s days vacuum=%s",
                deleted,
                retention_days,
                vacuumed,
            )
        return dict(deleted=deleted, vacuumed=vacuumed)

    def prunable_runs(self, older_than_days):
        """Exported runs started before the cutoff, at or below the checkpoint, whose every row was uploaded."""
        checkpoint = int(self.checkpoint() or 0)
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT e.run_key, e.local_run_id FROM exported_runs e WHERE e.pruned_at IS NULL AND e.local_run_id <= ? "
                "AND e.started_at < ? AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.group_key = e.run_key AND "
                "o.uploaded_at IS NULL)",
                (checkpoint, _utc(older_than_days)),
            )
        ]

    def mark_pruned(self, run_key):
        with self.db:
            self.db.execute(
                "UPDATE exported_runs SET pruned_at = ? WHERE run_key = ?",
                (now_iso(), run_key),
            )

    # Status ----------------------------------------------------------------------------------------
    def counts(self):
        row = self.db.execute(
            "SELECT SUM(uploaded_at IS NULL AND rejected_at IS NULL) AS pending, SUM(rejected_at IS NOT NULL AND "
            "uploaded_at IS NULL) AS rejected, SUM(uploaded_at IS NOT NULL) AS uploaded FROM outbox"
        ).fetchone()
        return {k: row[k] or 0 for k in ("pending", "rejected", "uploaded")}

    def status(self):
        oldest = self.db.execute(
            "SELECT created_at, attempts, last_error FROM outbox WHERE uploaded_at IS NULL AND "
            "rejected_at IS NULL ORDER BY id LIMIT 1"
        ).fetchone()
        size = sum(
            p.stat().st_size
            for p in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm"))
            if p.exists()
        )
        latest = self.db.execute(
            "SELECT run_key, local_run_id, started_at, rows, exported_at, pruned_at FROM exported_runs "
            "ORDER BY local_run_id DESC LIMIT 1"
        ).fetchone()
        return dict(
            spool=str(self.path),
            spool_bytes=size,
            **self.counts(),
            oldest_pending=oldest and oldest["created_at"],
            oldest_pending_attempts=oldest and oldest["attempts"],
            max_attempts=self.db.execute(
                "SELECT MAX(attempts) FROM outbox WHERE uploaded_at IS NULL"
            ).fetchone()[0],
            last_success=self.meta("last_success"),
            last_error=self.meta("last_error"),
            last_vacuum=self.meta("last_vacuum"),
            export_checkpoint=self.checkpoint(),
            latest_exported_run=dict(latest) if latest else None,
        )
