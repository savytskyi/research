"""Check the configured historical Depth Archive on the existing schedule."""

import fcntl
from pathlib import Path
import sys


from backend.common.common import ROOT  # noqa: E402
from backend.storage.system import append_run_log  # noqa: E402
from backend.markets.market_depth import depth_import  # noqa: E402


LOCK = "state/market_depth_sync.lock"


def main(argv=None, root=ROOT):
    """One import at a time: a run that finds another one (e.g. the scheduled job during a manual historical import)
    exits 0 without touching its progress summary."""
    lock_path = Path(root) / LOCK
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Depth Archive: another market_depth sync is running; skipped")
            return 0
        return _run(sys.argv[1:] if argv is None else argv, root)


def _run(argv, root):
    try:
        config = depth_import.host_config(root)
    except depth_import.NotConfigured as exc:
        print(f"Depth Archive: skipped ({exc})")
        append_run_log("Depth Archive", depth_import.DATASET, "skipped", note=str(exc))
        depth_import.write_summary(
            root,
            depth_import.summary(
                root, status="not_configured", missing=["SR_DEPTH_ARCHIVE_ROOT"]
            ),
        )
        return 0
    except depth_import.CatalogError as exc:
        append_run_log("Depth Archive", depth_import.DATASET, "error", note=str(exc))
        return 1
    if config.check_only:
        return check_publication(argv, root, config)
    try:
        missing = depth_import.unavailable(config)
    except depth_import.CatalogError as exc:
        print(f"Depth Archive: ERROR {exc}")
        append_run_log("Depth Archive", depth_import.DATASET, "error", note=str(exc))
        return 1
    if missing:
        note = "; ".join(missing)
        print(f"Depth Archive: skipped ({note})")
        append_run_log("Depth Archive", depth_import.DATASET, "skipped", note=note)
        depth_import.write_summary(
            root,
            depth_import.summary(root, config, status="unavailable", missing=missing),
        )
        return 0
    progress = depth_import.Progress(root, config)
    try:
        report = depth_import.sync(
            root, config, rehash="--rehash" in argv, progress=progress
        )
    except (depth_import.NotConfigured, depth_import.CatalogError, OSError) as exc:
        print(f"Depth Archive: ERROR {exc}")
        append_run_log("Depth Archive", depth_import.DATASET, "error", note=str(exc))
        state = dict(progress.state or {}, pending=False, state="failed", eta=None)
        depth_import.write_summary(
            root,
            depth_import.summary(
                root, config, status="error", error=exc, progress=state
            ),
        )
        return 1
    state = progress.state
    if report.problems:
        state = dict(state or {}, pending=False, state="failed", eta=None)
    result = depth_import.summary(
        root,
        config,
        status="partial" if report.problems else "ok",
        progress=state,
    )
    result["errors"].extend(report.errors)
    depth_import.write_summary(root, result)
    status = "partial" if report.problems else "ok"
    append_run_log(
        "Depth Archive",
        depth_import.DATASET,
        status,
        rows_after=report.recordings,
        new_rows=report.inserted,
        revised_rows=report.revised,
        note=f"{report.rows} raw events, {report.verified} verified, {report.hashed} hashed, "
        f"{report.problems} problems, {report.retired} retired, publication {report.publication_id}",
    )
    print(
        f"Depth Archive: {report.recordings} recordings ({report.rows} raw events), {report.verified} verified, "
        f"{report.inserted} new, {report.revised} revised, {report.retired} retired, {report.problems} problems; "
        f"publication {report.publication_id}{' (new)' if report.new_publication else ''}"
    )
    return 1 if report.problems else 0


def check_publication(argv, root, config):
    try:
        missing = depth_import.unavailable(config)
        result = (
            dict(status="unavailable", missing=missing)
            if missing
            else depth_import.check_archive(config, rehash="--rehash" in argv)
        )
    except (depth_import.CatalogError, OSError, ValueError, KeyError) as exc:
        result = dict(status="error", errors=[dict(item="publication", error=str(exc))])
    counts = result.get("counts", {})
    status = result["status"]
    note = (
        "; ".join(missing)
        if missing
        else f"Publication {counts.get('publication')}, {counts.get('verified_recordings', 0)} "
        f"recordings verified, {len(result.get('errors', []))} problems"
    )
    print(f"Depth Archive: {note}")
    depth_import.write_summary(root, result)
    append_run_log(
        "Depth Archive",
        depth_import.DATASET,
        "skipped" if missing else status,
        rows_after=counts.get("recordings"),
        note=note,
    )
    return int(status in ("error", "partial"))


if __name__ == "__main__":
    raise SystemExit(main())
