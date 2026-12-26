"""Backups and restores as recorded jobs: one at a time, with progress, history, retention and a schedule."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from backend.common import app_settings, sealed
from backend.common.common import atomic_write_json, read_json
from backend.common.file_lock import locked, state_lock
from backend.common.paths import CHECKOUT
from backend.storage import backup as storage_backup

from . import PortabilityError, adopt, bundle, full, inventory, restore

HISTORY = "state/portability/history.json"
JOBS = "state/portability/jobs"
KEEP_HISTORY = 100
PERIODS = {"daily": 1, "weekly": 7, "monthly": 30}
KINDS = ("configuration", "full", "verify", "restore", "adopt")
JOB_ID = re.compile(r"[0-9a-f]{32}")


def _now():
    return datetime.now(timezone.utc).isoformat()


def destination(st):
    configured = app_settings.get("SR_BACKUP_DIR", st.root)
    return (
        Path(configured).expanduser() if configured else storage_backup.default_dir(st)
    )


def history(root):
    return read_json(Path(root) / HISTORY, []) or []


def _record(root, row):
    with locked(root, "portability_history"):
        rows = [row, *(r for r in history(root) if r["id"] != row["id"])]
        atomic_write_json(rows[:KEEP_HISTORY], Path(root) / HISTORY)


def _number(root, name):
    try:
        return max(1, int(app_settings.get(name, root)))
    except ValueError:
        return int(app_settings.registry()[name]["default"])


def execute(st, kind, params, secret=None, progress=lambda **_: None):
    """Run one operation; the dashboard, the command line and the schedule all use this function."""
    if kind in ("configuration", "full"):
        dest = Path(params.get("dir") or destination(st)).expanduser()
    if kind == "configuration":
        progress(stage="Settings")
        path = bundle.create(st, dest, credentials=bool(params.get("credentials")))
        prune_configuration(st, dest)
        return dict(
            path=str(path),
            bytes=path.stat().st_size,
            credentials=bool(params.get("credentials")),
            verified=True,
        )
    if kind == "full":
        path = full.create(
            st,
            dest,
            skip_same_device=bool(params.get("skip_same_disk")),
            progress=progress,
        )
        progress(stage="Verifying")
        report = full.verify(path, progress=progress)
        value = full.manifest(path)
        result = dict(
            path=str(path),
            bytes=sum(c["bytes"] for c in value["components"].values())
            + sum(
                e.get("bytes", 0)
                for e in json.loads((path / storage_backup.MANIFEST).read_text())[
                    "databases"
                ].values()
            ),
            copied_bytes=value["copied_bytes"],
            files=report["files"],
            credentials=value["credentials"] == "encrypted",
            excluded=value["excluded"],
            verified=report["ok"],
        )
        if params.get("prune"):
            result["freed_bytes"] = full.prune(
                st, dest, _number(st.root, "SR_BACKUP_FULL_KEEP")
            )
        if not report["ok"]:
            raise PortabilityError(
                "The backup was written but is not complete: "
                + "; ".join(report["problems"][:5])
            )
        return result
    if kind == "verify":
        path = Path(params["path"]).expanduser()
        if path.is_file():
            bundle.read(path)
            return dict(path=str(path), verified=True)
        report = full.verify(path, quick=bool(params.get("quick")), progress=progress)
        if not report["ok"]:
            raise PortabilityError("; ".join(report["problems"][:10]))
        return dict(
            path=str(path),
            verified=True,
            files=report["files"],
            databases=report["databases"],
            excluded=report["excluded"],
        )
    if kind == "restore":
        return restore.run(
            st,
            params["path"],
            passphrase=secret,
            storage_dir=params.get("storage_dir"),
            maps=params.get("maps"),
            replace=bool(params.get("replace")),
            progress=progress,
        )
    if kind == "adopt":
        return adopt.run(
            st,
            params["path"],
            params.get("choices"),
            replace=bool(params.get("replace")),
            progress=progress,
        )
    raise PortabilityError("Unknown operation")


def prune_configuration(st, dest):
    keep = _number(st.root, "SR_BACKUP_KEEP")
    for path in sorted(Path(dest).glob("research-config-*.zip"), reverse=True)[keep:]:
        path.unlink()


@contextmanager
def _job_lock(root):
    """Held while a job runs. ``_running`` tests it for an instant, so a new job tries for a few seconds."""
    for attempt in range(20):
        with state_lock("portability_job", blocking=False, root=root) as free:
            if free:
                yield
                return
        time.sleep(0.25)
    raise PortabilityError("Another backup or restore is running")


def recorded(st, kind, params, secret=None, *, job=None, origin="manual"):
    """``execute`` with a job file for progress and a history row for the result."""
    root = Path(st.root)
    job = job or uuid.uuid4().hex
    path = root / JOBS / f"{job}.json"
    row = dict(
        id=job,
        kind=kind,
        origin=origin,
        started_at=_now(),
        status="running",
        pid=os.getpid(),
        progress={},
    )
    written = [float("-inf")]
    started = time.monotonic()

    def progress(**values):
        row["progress"].update(values)
        if "stage" in values or time.monotonic() - written[0] > 1:
            written[0] = time.monotonic()
            atomic_write_json(row, path)

    with _job_lock(root):
        progress(stage="Starting")
        try:
            row["result"] = execute(st, kind, params, secret, progress)
            row["status"] = "ok"
            return row["result"]
        except BaseException as error:
            row["status"] = "failed"
            row["error"] = (
                str(error)[:1000]
                if isinstance(error, (ValueError, RuntimeError, OSError))
                else type(error).__name__
            )
            raise
        finally:
            row.update(finished_at=_now(), seconds=round(time.monotonic() - started, 1))
            row.pop("pid")
            atomic_write_json(row, path)
            _record(root, {k: v for k, v in row.items() if k != "progress"})


def start(st, kind, params, secret=None):
    """Start a job in its own process and return its id. The passphrase goes through a pipe, never to disk."""
    if kind not in KINDS:
        raise PortabilityError("Unknown operation")
    if current(st.root):
        raise PortabilityError("Another backup or restore is running")
    root = Path(st.root)
    job = uuid.uuid4().hex
    directory = root / JOBS
    directory.mkdir(parents=True, exist_ok=True)
    for old in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-20]:
        old.unlink()
    with open(directory / "last.log", "wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "backend.portability", "job", job],
            cwd=CHECKOUT,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=log,
            start_new_session=True,
        )
    atomic_write_json(
        dict(
            id=job,
            kind=kind,
            status="running",
            pid=process.pid,
            started_at=_now(),
            progress={"stage": "Starting"},
        ),
        directory / f"{job}.json",
    )
    process.stdin.write(
        json.dumps(dict(kind=kind, params=params, secret=secret)).encode()
    )
    process.stdin.close()
    return job


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, TypeError, ValueError):
        return False
    except PermissionError:
        return True
    return True


def _running(root, row):
    """Whether a job marked as running still is. Its process number alone could belong to another program by now."""
    if row.get("status") != "running" or not _alive(row.get("pid")):
        return False
    started = datetime.fromisoformat(row["started_at"])
    if datetime.now(timezone.utc) - started < timedelta(seconds=30):
        return True  # may not have taken the lock yet
    with state_lock("portability_job", blocking=False, root=root) as free:
        return not free


def job(root, job_id):
    if not JOB_ID.fullmatch(job_id):
        raise PortabilityError("Unknown job")
    row = read_json(Path(root) / JOBS / f"{job_id}.json")
    if row is None:
        raise PortabilityError("Unknown job")
    if row["status"] == "running" and not _running(root, row):
        row.update(
            status="failed",
            error="The operation was interrupted. Run it again; finished parts are reused",
        )
    return row


def current(root):
    for path in (Path(root) / JOBS).glob("*.json"):
        row = read_json(path) or {}
        if _running(root, row):
            return row
    return None


def _due(root, kind, schedule, now):
    period = PERIODS.get(app_settings.get(schedule, root))
    if period is None:
        return False
    local = now.astimezone()
    try:
        hour = int(app_settings.get("SR_BACKUP_HOUR", root))
    except ValueError:
        hour = 5
    if local.hour < hour:
        return False
    rows = [
        r for r in history(root) if r["kind"] == kind and r.get("origin") == "schedule"
    ]
    today = local.date()

    def day(row):
        return datetime.fromisoformat(row["started_at"]).astimezone().date()

    if rows and day(rows[0]) == today:
        return False  # one attempt a day; a failed backup is retried tomorrow
    good = next((day(r) for r in rows if r["status"] == "ok"), None)
    return good is None or today - good >= timedelta(days=period)


def paused(root):
    """Automatic backups are switched off. Also asked by deploy/storage/backup-storage.sh; manual backups still run."""
    return app_settings.get("SR_BACKUP_AUTOMATIC", root) == "off"


def due(root, now):
    if paused(root) or current(root):
        return []
    return [
        kind
        for kind, schedule in (
            ("configuration", "SR_BACKUP_SCHEDULE"),
            ("full", "SR_BACKUP_FULL_SCHEDULE"),
        )
        if _due(root, kind, schedule, now)
    ]


def scheduled(st):
    """Run what is due. Credentials are included, encrypted, once a recovery passphrase exists."""
    failed = []
    credentials = sealed.envelope(st.root) is not None
    for kind in due(st.root, datetime.now(timezone.utc)):
        try:
            recorded(
                st, kind, dict(credentials=credentials, prune=True), origin="schedule"
            )
        except (ValueError, RuntimeError, OSError) as error:
            failed.append(f"{kind}: {error}")
    return failed


def backups(st):
    """Backups at the destination, newest first."""
    dest, rows = destination(st), []
    verified = {}
    for row in reversed(history(st.root)):
        path = (row.get("result") or {}).get("path")
        if path and row["status"] == "ok" and row["result"].get("verified"):
            verified[path] = row["finished_at"]
    if not dest.is_dir():
        return rows
    for path in dest.glob("research-config-*.zip"):
        try:
            manifest, _ = bundle.read(path)
            rows.append(
                dict(
                    kind="configuration",
                    path=str(path),
                    name=path.name,
                    created_at=manifest["created_at"],
                    bytes=path.stat().st_size,
                    credentials=manifest["credentials"],
                    problem=None,
                    verified_at=verified.get(str(path)),
                )
            )
        except PortabilityError as error:
            rows.append(
                dict(
                    kind="configuration",
                    path=str(path),
                    name=path.name,
                    created_at=None,
                    problem=str(error),
                )
            )
    for path in full.sets(dest):
        try:
            manifest = full.manifest(path)
            if manifest is None:
                rows.append(
                    dict(
                        kind="databases",
                        path=str(path),
                        name=path.name,
                        created_at=None,
                        problem=None,
                    )
                )
                continue
            rows.append(
                dict(
                    kind="full",
                    path=str(path),
                    name=path.name,
                    created_at=manifest["created_at"],
                    credentials=manifest["credentials"],
                    excluded=manifest["excluded"],
                    problem=f"{len(manifest['problems'])} items missing"
                    if manifest["problems"]
                    else None,
                    verified_at=verified.get(str(path)),
                )
            )
        except PortabilityError as error:
            rows.append(
                dict(
                    kind="full",
                    path=str(path),
                    name=path.name,
                    created_at=None,
                    problem=str(error),
                )
            )
    return sorted(rows, key=lambda r: r["name"].split("-", 2)[-1], reverse=True)


def status(st):
    """Everything the Storage & Recovery page shows besides the inventory."""
    root, dest = Path(st.root), destination(st)
    rows = history(root)
    available = dest.is_dir()
    same = []
    if available:
        disk = inventory.device(dest)
        same = sorted(
            {
                f"database {n}"
                for n, db in st.databases.items()
                if db.path.exists() and inventory.device(db.path) == disk
            }
            | {
                b
                for b, p in inventory.bases(st).items()
                if b in ("state", "data", "reports")
                and Path(p).exists()
                and inventory.device(p) == disk
            }
        )

    def last(kind, state):
        return next(
            (r for r in rows if r["kind"] == kind and r["status"] == state), None
        )

    held = (
        read_json(root / restore.data_providers.HOLD)
        if restore.data_providers.held(root)
        else None
    )
    return dict(
        destination=dict(path=str(dest), available=available, same_disk=same),
        recovery_passphrase=sealed.envelope(root) is not None,
        schedule={
            n: app_settings.get(n, root)
            for n in (
                "SR_BACKUP_AUTOMATIC",
                "SR_BACKUP_SCHEDULE",
                "SR_BACKUP_FULL_SCHEDULE",
                "SR_BACKUP_HOUR",
                "SR_BACKUP_KEEP",
                "SR_BACKUP_FULL_KEEP",
            )
        },
        last={
            k: dict(success=last(k, "ok"), failure=last(k, "failed"))
            for k in ("configuration", "full")
        },
        history=rows[:20],
        backups=backups(st),
        job=current(root),
        hold=held,
    )
