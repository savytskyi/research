"""Process one queued upload: adapter validation, parsing and publication; then resolve or keep the task open.

    python -m backend.recovery.process <upload id>

Started detached by recovery.api (register-upload) so it outlives a web-server restart. Progress
(stage + message) is written to the upload row and the task's event log; the page polls them.
"""

import hashlib
import os
from pathlib import Path
import sys
import traceback


from backend.recovery.registry import RecoveryError, adapter, load_config, report_spec  # noqa: E402
from backend.recovery.store import Store, task_key, utc_now  # noqa: E402
from backend.common.paths import ROOT

from backend.common.data_providers import disabled_sources


def run(root, upload_id):
    root = Path(root)
    with Store(root) as store:
        upload = store.upload(upload_id)
        if upload is None or upload["status"] != "queued":
            return 1
        task = store.task(upload["task_id"])
        with store.transaction():
            store.update_upload(
                upload_id,
                status="processing",
                stage="validation",
                started_at=utc_now(),
                pid=os.getpid(),
            )
            store.update(task["id"], status="processing")
            store.event(
                task["id"],
                "processing",
                stage="validation",
                message=f"Processing upload #{upload_id} ({upload['filename']})",
            )

        def progress(stage, message):
            with store.transaction():
                store.update_upload(upload_id, stage=stage, reason=None, error=message)
                store.event(
                    task["id"],
                    "processing",
                    stage=stage,
                    message=message,
                    data={"upload": upload_id},
                )

        try:
            spec = report_spec(load_config(root), task["source"], task["report"])
            if spec is None or not spec.get("adapter"):
                raise RecoveryError(
                    "validation",
                    "unsupported_type",
                    "This report has no manual-ingestion adapter.",
                )
            if spec.get("scheduler_source") in disabled_sources(root):
                raise RecoveryError(
                    "validation", "disabled", "Provider collection is disabled"
                )
            content = (root / upload["stored_path"]).read_bytes()
            if hashlib.sha256(content).hexdigest() != upload["sha256"]:
                raise RecoveryError(
                    "validation",
                    "invalid_file",
                    "The stored upload no longer matches its checksum.",
                )
            result = adapter(spec).ingest(root, task, upload, content, progress)
        except RecoveryError as error:
            fail(
                store,
                task,
                upload_id,
                error.stage,
                error.reason,
                error.message,
                error.detail,
            )
            return 2
        except (
            Exception
        ) as error:  # unexpected: keep the task open with the traceback in the log
            fail(
                store,
                task,
                upload_id,
                "publication",
                "error",
                f"Unexpected error: {error}",
                traceback.format_exc(limit=8),
            )
            return 3
        now = utc_now()
        identity = {}
        if task["period"] == "auto" and result.get("vintage"):
            period = result["vintage"]
            identity = {
                "period": period,
                "task_key": task_key(task["source"], task["report"], period),
                "report_name": adapter(spec).report_name(period),
            }
        with store.transaction():
            store.update_upload(
                upload_id,
                status="completed",
                stage="completed",
                error=None,
                finished_at=now,
                result=result,
                warnings=result.get("warnings") or [],
            )
            store.update(
                task["id"],
                status="completed",
                resolution="manual_upload",
                **identity,
                resolved_at=now,
                stage=None,
                reason=None,
                detail=result.get("message") or f"Published from upload #{upload_id}",
            )
            store.event(
                task["id"],
                "resolved",
                stage="publication",
                message=result.get("message")
                or f"Published {result.get('vintage')} from upload #{upload_id}",
                data=result,
            )
        if identity and task["source"] == "opec":
            from backend.recovery.track import record_success

            record_success(
                root,
                source=task["source"],
                report=task["report"],
                period=period,
                resolution="manual_upload",
                message=f"Published from upload #{upload_id}",
            )
        return 0


def fail(store, task, upload_id, stage, reason, message, detail=None):
    status = "processing_failed" if stage == "publication" else "validation_failed"
    with store.transaction():
        store.update_upload(
            upload_id,
            status="failed",
            stage=stage,
            reason=reason,
            error=message,
            finished_at=utc_now(),
        )
        store.update(
            task["id"], status=status, stage=stage, reason=reason, detail=message
        )
        store.event(
            task["id"],
            "upload",
            stage=stage,
            reason=reason,
            message=message,
            data={"upload": upload_id, "detail": detail}
            if detail
            else {"upload": upload_id},
        )


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 1 or not argv[0].isdigit():
        print("usage: python -m backend.recovery.process <upload id>", file=sys.stderr)
        return 64
    return run(ROOT, int(argv[0]))


if __name__ == "__main__":
    raise SystemExit(main())
