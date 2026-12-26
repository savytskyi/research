"""Persistent recovery tasks, their event log and manual uploads.

Operational state in system.sqlite (storage.for_root(root).read/write('system'); tables tasks, events, uploads from
storage/schema/system/recovery/), formerly data/recovery/recovery.sqlite3. No connection is held between operations:
each read opens a short read connection, each write outside ``transaction()`` is its own transaction, and everything
inside ``transaction()`` shares one IMMEDIATE transaction.

A task is one missing report: (source, report, period). At most one task per key is open at a time;
resolved tasks stay as history and are reopened (not duplicated) when the same report fails again.

Status (what the operator should do next):
  download_failed     the collector failed and keeps retrying; nothing to do yet unless it persists
  pending_download    needs a manual download from the official site (failure persisted / blocked)
  pending_upload      the official link was opened; waiting for the file
  processing          an uploaded file is being validated and published
  validation_failed   the last file (uploaded or downloaded) failed validation or parsing
  processing_failed   publication failed and was rolled back
  completed           the report is stored and published (automatically or from an upload)
"""

from contextlib import contextmanager
import json
from pathlib import Path

import backend.storage as storage
from backend.common.paths import ROOT
from backend.common.common import utc_now

DB_PATH = "data/recovery/recovery.sqlite3"  # former location; a path given to Store selects its root
OPEN = (
    "download_failed",
    "pending_download",
    "pending_upload",
    "processing",
    "validation_failed",
    "processing_failed",
)
STATUSES = OPEN + ("completed",)
STAGES = ("discovery", "download", "validation", "parsing", "publication")

SYSTEM = "system"  # schema: storage/schema/system/recovery/0001_recovery.sql


def task_key(source, report, period):
    return f"{source}|{report}|{period}"


def _row(row, json_fields=()):
    if row is None:
        return None
    out = dict(row)
    for field in json_fields:
        if out.get(field):
            out[field] = json.loads(out[field])
    return out


def legacy_root(path):
    """Root named by a former recovery.sqlite3 path: ``<root>/data/recovery/recovery.sqlite3`` -> ``<root>``; any other
    path -> its directory (a self-contained root). The SQLite file is never opened."""
    path = Path(path).expanduser().absolute()
    parts = Path(DB_PATH).parts
    if len(path.parts) > len(parts) and path.parts[-len(parts) :] == parts:
        return path.parents[len(parts) - 1]
    return path.parent


class Store:
    def __init__(self, root=ROOT, path=None):
        self.root = legacy_root(path) if path else Path(root)
        self.storage = storage.for_root(self.root)
        self.path = self.storage.database(SYSTEM).path

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @contextmanager
    def transaction(self):
        """One IMMEDIATE transaction on system.sqlite; reads and writes inside it join it."""
        with self.storage.write(SYSTEM):
            yield

    def _all(self, sql, args=()):
        with self.storage.read(SYSTEM) as con:
            return con.execute(sql, tuple(args)).fetchall()

    def _first(self, sql, args=()):
        found = self._all(sql, args)
        return found[0] if found else None

    def _write(self, sql, args=()):
        with self.storage.write(SYSTEM) as con:
            return con.execute(sql, tuple(args)).lastrowid

    # ------------------------------------------------------------------ reads
    def task(self, task_id):
        return _row(self._first("SELECT * FROM tasks WHERE id=?", (task_id,)))

    def open_task(self, source, report, period):
        return _row(
            self._first(
                "SELECT * FROM tasks WHERE task_key=? AND status!='completed'",
                (task_key(source, report, period),),
            )
        )

    def latest_task(self, source, report, period):
        return _row(
            self._first(
                "SELECT * FROM tasks WHERE task_key=? ORDER BY id DESC LIMIT 1",
                (task_key(source, report, period),),
            )
        )

    def tasks(self, status=None):
        if status:
            rows = self._all(
                "SELECT * FROM tasks WHERE status=? ORDER BY updated_at DESC", (status,)
            )
        else:
            rows = self._all("SELECT * FROM tasks ORDER BY updated_at DESC")
        return [_row(r) for r in rows]

    def open_tasks(self, source=None, origin=None):
        sql, args = "SELECT * FROM tasks WHERE status!='completed'", []
        if source:
            sql, args = sql + " AND source=?", args + [source]
        if origin:
            sql, args = sql + " AND origin=?", args + [origin]
        return [_row(r) for r in self._all(sql, args)]

    def events(self, task_id, limit=200):
        rows = self._all(
            "SELECT * FROM events WHERE task_id=? ORDER BY id DESC LIMIT ?",
            (task_id, limit),
        )
        return [_row(r, ("data",)) for r in rows]

    def uploads(self, task_id):
        rows = self._all(
            "SELECT * FROM uploads WHERE task_id=? ORDER BY id DESC", (task_id,)
        )
        return [_row(r, ("warnings", "result")) for r in rows]

    def upload(self, upload_id):
        return _row(
            self._first("SELECT * FROM uploads WHERE id=?", (upload_id,)),
            ("warnings", "result"),
        )

    def latest_report_upload(self, source, report, *, published_only=False):
        published = "AND uploads.status = 'completed'" if published_only else ""
        order = (
            "uploads.finished_at DESC, uploads.id DESC"
            if published_only
            else "uploads.id DESC"
        )
        row = self._first(
            "SELECT uploads.* FROM uploads JOIN tasks ON tasks.id = uploads.task_id "
            f"WHERE tasks.source = ? AND tasks.report = ? {published} ORDER BY {order} LIMIT 1",
            (source, report),
        )
        return _row(row, ("warnings", "result"))

    def uploads_by_sha(self, sha256):
        return [
            _row(r, ("warnings", "result"))
            for r in self._all(
                "SELECT * FROM uploads WHERE sha256=? ORDER BY id", (sha256,)
            )
        ]

    def active_uploads(self):
        """Uploads still queued or processing (candidates for reap_interrupted)."""
        return [
            _row(r, ("warnings", "result"))
            for r in self._all(
                "SELECT * FROM uploads WHERE status IN ('queued','processing')"
            )
        ]

    def upload_counts(self):
        """{task id: number of uploads}."""
        return {
            r["task_id"]: r["n"]
            for r in self._all(
                "SELECT task_id, COUNT(*) AS n FROM uploads GROUP BY task_id"
            )
        }

    # ------------------------------------------------------------------ writes
    def event(
        self,
        task_id,
        kind,
        *,
        stage=None,
        reason=None,
        message=None,
        data=None,
        at=None,
    ):
        self._write(
            "INSERT INTO events(task_id, at, kind, stage, reason, message, data) VALUES (?,?,?,?,?,?,?)",
            (
                task_id,
                at or utc_now(),
                kind,
                stage,
                reason,
                (message or "")[:4000] or None,
                json.dumps(data, ensure_ascii=False, default=str)
                if data is not None
                else None,
            ),
        )

    def create(
        self,
        *,
        source,
        source_name,
        report,
        report_name,
        period,
        origin,
        upload_supported,
        status,
        official_url=None,
        download_url=None,
        stage=None,
        reason=None,
        detail=None,
        http_status=None,
        note=None,
        at=None,
    ):
        now = at or utc_now()
        failed = origin != "manual"
        task_id = self._write(
            "INSERT INTO tasks(task_key, source, source_name, report, report_name, period, origin, upload_supported, official_url,"
            " download_url, status, stage, reason, detail, http_status, attempts, created_at, updated_at, first_failed_at,"
            " last_attempted_at, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_key(source, report, period),
                source,
                source_name,
                report,
                report_name,
                period,
                origin,
                int(bool(upload_supported)),
                official_url,
                download_url,
                status,
                stage,
                reason,
                (detail or "")[:4000] or None,
                http_status,
                1 if failed else 0,
                now,
                now,
                now if failed else None,
                now if failed else None,
                note,
            ),
        )
        self.event(
            task_id,
            "created",
            stage=stage,
            reason=reason,
            message=detail or note,
            at=now,
            data={"origin": origin, "period": period},
        )
        return self.task(task_id)

    def update(self, task_id, **fields):
        fields["updated_at"] = fields.get("updated_at") or utc_now()
        if "detail" in fields and fields["detail"]:
            fields["detail"] = fields["detail"][:4000]
        names = ", ".join(f"{name}=?" for name in fields)
        self._write(f"UPDATE tasks SET {names} WHERE id=?", (*fields.values(), task_id))
        return self.task(task_id)

    def add_upload(
        self,
        task_id,
        *,
        filename,
        size,
        sha256,
        file_type,
        stored_path,
        allow_revision,
        status,
        stage=None,
        reason=None,
        error=None,
    ):
        upload_id = self._write(
            "INSERT INTO uploads(task_id, filename, size, sha256, file_type, stored_path, allow_revision, status, stage, reason,"
            " error, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_id,
                filename,
                size,
                sha256,
                file_type,
                stored_path,
                int(bool(allow_revision)),
                status,
                stage,
                reason,
                error,
                utc_now(),
            ),
        )
        return self.upload(upload_id)

    def update_upload(self, upload_id, **fields):
        for field in ("warnings", "result"):
            if (
                field in fields
                and fields[field] is not None
                and not isinstance(fields[field], str)
            ):
                fields[field] = json.dumps(
                    fields[field], ensure_ascii=False, default=str
                )
        names = ", ".join(f"{name}=?" for name in fields)
        self._write(
            f"UPDATE uploads SET {names} WHERE id=?", (*fields.values(), upload_id)
        )
        return self.upload(upload_id)
