"""JSON API over recovery tasks for the dashboard server (frontend/server/operations/recovery.ts).

    python -m backend.recovery.api <action> '<json params>'

Prints {"ok": true, "data": ...} or {"ok": false, "status": <http status>, "error": "..."}.
Actions: list, manual, task, sources, create, retry, reopen, opened, register-upload.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlparse


from backend.recovery import filetypes  # noqa: E402
from backend.recovery.registry import (
    BLOCKING,
    REASONS,
    RecoveryError,
    adapter,
    load_config,
    report_spec,
    tracking_spec,
)  # noqa: E402
from backend.recovery.store import OPEN, Store, utc_now  # noqa: E402
from backend.common.paths import CHECKOUT, ROOT

from backend.common.data_providers import disabled_sources

INCOMING = "data/recovery/incoming"
ACTION_STATES = (
    "pending_download",
    "pending_upload",
    "validation_failed",
    "processing_failed",
)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap_interrupted(store, config, now=None):
    """Uploads whose processor died (or ran past the timeout) fail instead of showing 'processing' forever."""
    now = now or datetime.now(timezone.utc)
    limit = timedelta(minutes=config.get("processing_timeout_minutes", 60))
    for row in store.active_uploads():
        started = datetime.fromisoformat(row["started_at"] or row["uploaded_at"])
        dead = row["status"] == "processing" and not _pid_alive(row["pid"])
        if dead or now - started > limit:
            from backend.recovery.process import fail

            fail(
                store,
                store.task(row["task_id"]),
                row["id"],
                row["stage"] or "validation",
                "interrupted",
                "Processing stopped before it finished (the process exited or timed out). Nothing was published; upload the file again.",
            )


def _info(config, task):
    spec = report_spec(config, task["source"], task["report"])
    tracking = tracking_spec(config, task["source"])
    return {
        "file_types": (spec or tracking or {}).get("file_types", []),
        "adapter_note": None if spec else (tracking or {}).get("adapter_note"),
        "scheduler_source": (spec or {}).get("scheduler_source") or task["source"],
        "manual_only": bool((spec or {}).get("manual_only")),
    }


def summary(tasks, config, now=None):
    now = now or datetime.now(timezone.utc)
    recent_since = (now - timedelta(days=config.get("recent_days", 14))).isoformat()
    open_tasks = [t for t in tasks if t["status"] in OPEN]
    blocked = sorted({t["source_name"] for t in open_tasks if t["reason"] in BLOCKING})
    recovered = [
        t
        for t in tasks
        if t["status"] == "completed" and (t["resolved_at"] or "") >= recent_since
    ]
    return {
        "outstanding": len(open_tasks),
        "actions": sum(t["status"] in ACTION_STATES for t in open_tasks),
        "processing": sum(t["status"] == "processing" for t in open_tasks),
        "blocked_sources": blocked,
        "recently_recovered": [
            {
                k: t[k]
                for k in (
                    "id",
                    "source_name",
                    "report_name",
                    "period",
                    "resolution",
                    "resolved_at",
                )
            }
            for t in sorted(recovered, key=lambda t: t["resolved_at"], reverse=True)[
                :10
            ]
        ],
    }


def action_list(root, params):
    config = load_config(root)
    with Store(root) as store:
        reap_interrupted(store, config)
        tasks = store.tasks()
        uploads = store.upload_counts()
    rows = [
        {**t, **_info(config, t), "uploads": uploads.get(t["id"], 0)} for t in tasks
    ]
    if params.get("summary_only"):
        disabled = disabled_sources(root)
        return summary(
            [
                t
                for t in tasks
                if not _info(config, t)["manual_only"]
                and _info(config, t)["scheduler_source"] not in disabled
            ],
            config,
        )
    return {
        "generated_at": utc_now(),
        "summary": summary(tasks, config),
        "tasks": rows,
        "reasons": REASONS,
        "max_upload_bytes": config["max_upload_bytes"],
    }


def action_manual(root, params):
    from backend.recovery.manual import build

    config = load_config(root)
    with Store(root) as store:
        history = (
            store if not params.get("summary_only") and store.path.is_file() else None
        )
        if history is not None:
            reap_interrupted(history, config)
        report = build(root, config, history)
    return {"attention": report["attention"]} if params.get("summary_only") else report


def action_task(root, params):
    config = load_config(root)
    with Store(root) as store:
        reap_interrupted(store, config)
        task = _task(store, params)
        return {
            **task,
            **_info(config, task),
            "events": store.events(task["id"]),
            "upload_history": store.uploads(task["id"]),
            "max_upload_bytes": config["max_upload_bytes"],
        }


def action_sources(root, params):
    config = load_config(root)
    return {
        "reports": [
            {
                k: r.get(k)
                for k in (
                    "source",
                    "report",
                    "source_name",
                    "name",
                    "period_kind",
                    "file_types",
                    "official_url",
                )
            }
            for r in config["reports"]
            if r.get("adapter")
        ],
        "tracking": config["tracking"],
        "reasons": REASONS,
        "max_upload_bytes": config["max_upload_bytes"],
    }


def _task(store, params):
    try:
        task = store.task(int(params.get("id")))
    except (TypeError, ValueError):
        task = None
    if task is None:
        raise ApiError(404, "Recovery task not found")
    return task


def _check_url(spec, url):
    if not url:
        return None
    parsed = urlparse(url)
    official = urlparse(spec.get("official_url") or "")
    host, domain = (
        parsed.hostname or "",
        ".".join((official.hostname or "").split(".")[-2:]),
    )
    if (
        parsed.scheme != "https"
        or not domain
        or not (host == domain or host.endswith("." + domain))
    ):
        raise ApiError(
            400,
            f"The download link must be an https URL on {domain or 'the official site'}.",
        )
    return url


def action_create(root, params):
    config = load_config(root)
    spec = report_spec(config, params.get("source"), params.get("report"))
    if not spec or not spec.get("adapter"):
        raise ApiError(
            400,
            "Manual entries can be created only for reports with a manual-ingestion adapter.",
        )
    handler = adapter(spec)
    try:
        period = handler.validate_period(str(params.get("period") or ""))
    except RecoveryError as error:
        raise ApiError(400, error.message)
    if handler.stored(root, period):
        raise ApiError(
            409,
            f"{period} is already stored; reopen its task or upload a revision from it instead.",
        )
    url = _check_url(spec, params.get("download_url"))
    note = str(params.get("note") or "")[:1000] or None
    with Store(root) as store:
        existing = store.open_task(spec["source"], spec["report"], period)
        if existing:
            return {**existing, "existing": True}
        with store.transaction():
            task = store.create(
                source=spec["source"],
                source_name=spec["source_name"],
                report=spec["report"],
                report_name=handler.report_name(period),
                period=period,
                origin="manual",
                upload_supported=True,
                status="pending_download",
                official_url=spec.get("official_url"),
                download_url=url,
                reason="not_discovered",
                detail=note
                or "Obtain the report from the publisher and upload the file.",
                note=note,
            )
        return task


def action_retry(root, params):
    config = load_config(root)
    with Store(root) as store:
        task = _task(store, params)
        info = _info(config, task)
        if info["manual_only"]:
            raise ApiError(
                409, "Obtain the report from the publisher and upload the file."
            )
        source = info["scheduler_source"]
        sources = json.loads((Path(root) / "config/data_sources.json").read_text())[
            "sources"
        ]
        entry = next((s for s in sources if s["id"] == source), None)
        if entry is None:
            raise ApiError(
                409, f"{source} is not a scheduled source; run its collector manually."
            )
        if source in disabled_sources(root):
            raise ApiError(
                409, f"{source} collection is disabled in Data Sources settings"
            )
        if entry.get("frozen"):
            raise ApiError(
                409, f"{source} is frozen, so it is never scheduled; run it manually."
            )
        directory = Path(root) / "state/scheduler_requests"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{source}.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"id": source, "requested_at": utc_now(), "recovery_task": task["id"]}
            )
        )
        os.replace(tmp, target)
        with store.transaction():
            store.update(task["id"], retry_requested_at=utc_now())
            store.event(
                task["id"],
                "retry_requested",
                message=f"Automatic download of {source} queued for the scheduler",
            )
    status = (
        json.loads((Path(root) / "reports/source_status.json").read_text())
        if (Path(root) / "reports/source_status.json").exists()
        else {}
    )
    return {
        "queued": source,
        "scheduler_running": bool((status.get("scheduler") or {}).get("running")),
    }


def action_reopen(root, params):
    with Store(root) as store:
        task = _task(store, params)
        if task["status"] != "completed":
            raise ApiError(409, "Only a completed task can be reopened.")
        if store.open_task(task["source"], task["report"], task["period"]):
            raise ApiError(409, "Another open task already covers this report.")
        with store.transaction():
            task = store.update(
                task["id"],
                status="pending_download"
                if task["upload_supported"]
                else "download_failed",
                resolved_at=None,
                resolution=None,
                reopened=task["reopened"] + 1,
            )
            store.event(
                task["id"],
                "reopened",
                message=str(params.get("note") or "Reopened from the dashboard")[:1000],
            )
        return task


def action_opened(root, params):
    with Store(root) as store:
        task = _task(store, params)
        if (
            task["status"] in ("pending_download", "download_failed")
            and task["upload_supported"]
        ):
            with store.transaction():
                task = store.update(
                    task["id"], status="pending_upload", link_opened_at=utc_now()
                )
                store.event(
                    task["id"],
                    "link_opened",
                    message="Official link opened for a manual download",
                )
        return task


def spawn_processor(root, upload_id):
    log = Path(root) / "logs/recovery" / f"upload_{upload_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "backend.recovery.process", str(upload_id)],
            cwd=CHECKOUT,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1", "SR_RUNTIME_ROOT": str(root)},
        )
    return process.pid


def _manual_upload_task(store, config, params):
    spec = report_spec(config, params.get("source"), params.get("report"))
    if not spec or not spec.get("manual_only") or not spec.get("adapter"):
        raise ApiError(400, "Select a source that accepts manual files.")
    period = "auto"
    if params.get("period"):
        try:
            period = adapter(spec).validate_period(str(params["period"]))
        except RecoveryError as error:
            raise ApiError(400, error.message) from error
    source, report = spec["source"], spec["report"]
    task = store.open_task(source, report, period)
    if task:
        return task
    return store.create(
        source=source,
        source_name=spec["source_name"],
        report=report,
        report_name=spec["name"],
        period=period,
        origin="manual",
        upload_supported=True,
        status="pending_upload",
        official_url=spec["official_url"],
    )


def action_register_upload(root, params, spawn=spawn_processor):
    """Validate the received file, keep it with provenance and start processing (or record the rejection)."""
    root = Path(root)
    config = load_config(root)
    name = str(params.get("incoming") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}\.part", name):
        raise ApiError(400, "Invalid upload reference")
    incoming = root / INCOMING / name
    filename = Path(str(params.get("filename") or "upload")).name[:200] or "upload"
    try:
        try:
            content = incoming.read_bytes()
        except OSError as error:
            raise ApiError(400, "The uploaded file was not received") from error
        if len(content) > config["max_upload_bytes"]:
            raise ApiError(
                413,
                f"The file exceeds the {config['max_upload_bytes'] // 1048576} MB limit.",
            )
        with Store(root) as store, store.transaction():
            task = (
                _manual_upload_task(store, config, params)
                if params.get("direct")
                else _task(store, params)
            )
            spec = report_spec(config, task["source"], task["report"])
            if not task["upload_supported"] or not spec or not spec.get("adapter"):
                raise ApiError(
                    409,
                    "This source supports failure tracking only; uploads cannot be ingested yet.",
                )
            if spec.get("scheduler_source") in disabled_sources(root):
                raise ApiError(
                    409,
                    "Collection is disabled for this source in Data Sources settings",
                )
            if task["status"] == "completed":
                raise ApiError(
                    409, "This task is completed. Reopen it to upload a revision."
                )
            if task["status"] == "processing":
                raise ApiError(
                    409, "An upload for this task is already being processed."
                )
            sha = hashlib.sha256(content).hexdigest()
            allow_revision = bool(params.get("allow_revision"))
            reject = None
            for previous in store.uploads_by_sha(sha):
                if previous["status"] == "completed" and (
                    not params.get("direct") or previous["task_id"] == task["id"]
                ):
                    reject = RecoveryError(
                        "validation",
                        "duplicate",
                        f"This exact file was already published from upload #{previous['id']} "
                        f"(task #{previous['task_id']}).",
                    )
                elif (
                    previous["task_id"] == task["id"]
                    and previous["status"] in ("failed", "rejected")
                    and bool(previous["allow_revision"]) == allow_revision
                    and previous["reason"] != "interrupted"
                    and not (
                        params.get("direct")
                        and previous["reason"] == "ambiguous_period"
                    )
                    and not (
                        spec.get("manual_only")
                        and previous["status"] == "failed"
                        and previous["stage"] == "publication"
                    )
                ):
                    reject = RecoveryError(
                        "validation",
                        "duplicate",
                        f"This exact file was already rejected (upload #{previous['id']}): {previous['error']}",
                    )
                if reject:
                    break
            kind = None
            if reject is None:
                try:
                    kind = filetypes.verify(
                        content,
                        spec["file_types"],
                        max_zip_members=config["max_zip_members"],
                        max_zip_bytes=config["max_zip_uncompressed_bytes"],
                    )
                except RecoveryError as error:
                    reject = error
            if reject is not None:
                upload = store.add_upload(
                    task["id"],
                    filename=filename,
                    size=len(content),
                    sha256=sha,
                    file_type=kind,
                    stored_path=None,
                    allow_revision=allow_revision,
                    status="rejected",
                    stage=reject.stage,
                    reason=reject.reason,
                    error=reject.message,
                )
                store.update_upload(upload["id"], finished_at=utc_now())
                if reject.reason != "duplicate":
                    store.update(
                        task["id"],
                        status="validation_failed",
                        stage=reject.stage,
                        reason=reject.reason,
                        detail=reject.message,
                    )
                store.event(
                    task["id"],
                    "upload",
                    stage=reject.stage,
                    reason=reject.reason,
                    message=f"{filename}: {reject.message}",
                    data={
                        "upload": upload["id"],
                        "sha256": sha,
                        "size": len(content),
                    },
                )
                return {
                    "upload": store.upload(upload["id"]),
                    "task": store.task(task["id"]),
                }
            stored = (
                Path("data/raw/recovery")
                / task["source"]
                / f"{sha}{filetypes.EXTENSIONS[kind]}"
            )
            target = root / stored
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_bytes(content)
                os.replace(tmp, target)
            upload = store.add_upload(
                task["id"],
                filename=filename,
                size=len(content),
                sha256=sha,
                file_type=kind,
                stored_path=str(stored),
                allow_revision=allow_revision,
                status="queued",
                stage="validation",
            )
            store.update(task["id"], status="processing")
            store.event(
                task["id"],
                "upload",
                stage="validation",
                message=f"Received {filename} ({len(content):,} bytes, {kind.upper()})",
                data={
                    "upload": upload["id"],
                    "sha256": sha,
                    "size": len(content),
                    "stored_path": str(stored),
                    "allow_revision": allow_revision,
                },
            )
        pid = spawn(root, upload["id"])
        with Store(root) as store:
            if pid:
                store.update_upload(upload["id"], pid=pid)
            return {
                "upload": store.upload(upload["id"]),
                "task": store.task(task["id"]),
            }
    finally:
        incoming.unlink(missing_ok=True)


ACTIONS = {
    "list": action_list,
    "task": action_task,
    "manual": action_manual,
    "sources": action_sources,
    "create": action_create,
    "retry": action_retry,
    "reopen": action_reopen,
    "opened": action_opened,
    "register-upload": action_register_upload,
}


def handle(root, action, params):
    if action not in ACTIONS:
        return {
            "ok": False,
            "status": 404,
            "error": f"Unknown recovery action: {action}",
        }
    try:
        return {"ok": True, "data": ACTIONS[action](root, params)}
    except ApiError as error:
        return {"ok": False, "status": error.status, "error": str(error)}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__, file=sys.stderr)
        return 64
    params = json.loads(argv[1]) if len(argv) > 1 else {}
    print(
        json.dumps(
            handle(ROOT, argv[0], params if isinstance(params, dict) else {}),
            ensure_ascii=False,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
