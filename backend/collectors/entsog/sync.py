"""Recent-first, resumable monthly ENTSOG backfill; 35-day revision overlap."""

from pathlib import Path
from datetime import date, timedelta, datetime, timezone
import argparse
import hashlib
import json
import re
import signal
import sys
import threading
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.common.file_lock import locked
from backend.common.source_hold import clear_hold, set_hold
from backend.collectors.entsog.adapter import config_validate, normalize, instant
from backend.markets.energy.models import digest
from backend.collectors.entsog.inventory import discover, migrate
from backend.collectors.entsog.archives import ingest_archives
from backend.collectors.entsog.quality import daily_quality
from backend.collectors.entsog.client import (
    Client,
    BudgetExhausted,
    ArchivedData,
    UpstreamUnavailable,
)


class _SyncInterrupted(RuntimeError):
    """Raised when SIGTERM interrupts an ENTSOG sync so partial batches commit cleanly."""


def windows(start, end):
    """Newest month first; each inclusive window contains at most 31 gas days."""
    stop = date.fromisoformat(end)
    first = date.fromisoformat(start)
    while stop >= first:
        begin = max(first, stop.replace(day=1))
        yield begin.isoformat(), stop.isoformat()
        stop = begin - timedelta(days=1)


def archive(root, payload):
    content = json.dumps(
        payload, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()
    sha = hashlib.sha256(content).hexdigest()
    atomic_write_bytes(root / "data/raw/entsog" / f"{sha}.json", content)
    return sha, content


def sync(root=ROOT, *, budget=180, client=None, end=None, full=False):
    root = Path(root)
    end = end or (date.today() - timedelta(days=1)).isoformat()
    config_path = root / "config/entsog.json"
    if not config_path.is_file():
        print(
            "ENTSOG collection requires an operator-supplied config/entsog.json.",
            file=sys.stderr,
        )
        return 1
    config = config_validate(json.loads(config_path.read_text()))
    with locked(root, "entsog"):
        path = root / "data/clean/entsog/flows.json"
        state_path = root / "state/entsog_sync.json"
        previous_state = (
            json.loads(state_path.read_text()) if state_path.exists() else {}
        )
        pending = {
            match[0]
            for error in previous_state.get("errors", [])
            if (
                match := re.match(
                    r"[a-f0-9]{12}:\d{4}-\d{2}-\d{2}:\d{4}-\d{2}-\d{2}", error
                )
            )
        }
        pending.update(previous_state.get("retry_requests", []))
        snapshot = (
            json.loads(path.read_text())
            if path.exists()
            else dict(config=config, records=[], windows={})
        )
        if path.exists() and snapshot.get("integrity_sha256") != digest(
            {k: v for k, v in snapshot.items() if k != "integrity_sha256"}
        ):
            raise ValueError("ENTSOG snapshot integrity mismatch")
        previous_config = snapshot["config"]
        config = config_validate(migrate(previous_config, config))
        snapshot["config"] = config
        last_fetch = max(
            (
                w["checked_at"]
                for w in snapshot.get("windows", {}).values()
                if w.get("checked_at")
            ),
            default=previous_state.get("last_success"),
        )
        state = dict(
            last_attempt=utc_now(),
            last_success=last_fetch,
            status="running",
            errors=[],
            detail="Monthly backfill and revision refresh",
        )
        atomic_write_json(state, state_path)
        client = client or Client(budget)
        exhausted = False
        interrupted = False
        refreshed_points = set()
        committed_batches = 0
        upstream_outage_errors = []
        dirty = False
        # Bound both date and point dimensions; inventory expansion must not
        # turn a historical request into an unbounded network download.
        batch_size = config.get("batch_size", 24)
        monitored = [p for p in config["points"] if p.get("monitor", True)]
        batches = [
            monitored[i : i + batch_size] for i in range(0, len(monitored), batch_size)
        ]
        registry = []

        def commit():
            snapshot["updated_at"] = utc_now()
            snapshot["integrity_sha256"] = digest(
                {k: v for k, v in snapshot.items() if k != "integrity_sha256"}
            )
            content = json.dumps(
                snapshot,
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
            ).encode()
            sha = hashlib.sha256(content).hexdigest()
            atomic_write_bytes(path, content)
            return sha

        def flush_snapshot():
            nonlocal dirty
            if not dirty:
                return
            snapshot["records"] = sorted(
                old.values(),
                key=lambda r: (r["point"], r["indicator"], r["day"]),
            )
            sha = commit()
            state.update(
                snapshot_sha256=sha,
                windows=len(snapshot["windows"]),
            )
            atomic_write_json(state, state_path)
            dirty = False

        if previous_config != config:
            config_sha, _ = archive(root, previous_config)
            snapshot.setdefault("config_history", {})[digest(previous_config)] = (
                config_sha
            )
        old = {(r["point"], r["indicator"], r["day"]): r for r in snapshot["records"]}
        stopping = fetching = False
        previous_sigterm = None

        def check_interruption():
            if stopping:
                raise _SyncInterrupted("ENTSOG sync interrupted by SIGTERM")

        def handle_sigterm(signum, frame):
            nonlocal stopping
            stopping = True
            if fetching:
                check_interruption()

        def fetch(method, *args):
            nonlocal fetching
            try:
                fetching = True
                check_interruption()
                return method(*args)
            finally:
                fetching = False

        if threading.current_thread() is threading.main_thread():
            previous_sigterm = signal.signal(signal.SIGTERM, handle_sigterm)
        try:
            # Retain registry evidence and reject disappeared/ambiguous identities.
            if (
                not snapshot.get("reference_sha256")
                or full
                or config.get("discover_inventory")
                or config.get("archives_enabled")
            ):
                payload, registry = fetch(
                    client.get, "operatorPointDirections", {"limit": -1}
                )
                if config.get("discover_inventory"):
                    connection_payload, connections = fetch(
                        client.get, "connectionPoints", {"limit": -1}
                    )
                    snapshot["connections_sha256"], _ = archive(
                        root, connection_payload
                    )
                    config, audit = discover(config, registry, connections)
                    config = config_validate(config)
                    snapshot["config"] = config
                    state["inventory"] = dict(
                        total_directions=len(registry),
                        monitored_points=sum(
                            p.get("monitor", True) for p in config["points"]
                        ),
                        excluded_directions=sum(not r["monitored"] for r in audit),
                    )
                    atomic_write_json(
                        dict(inventory=audit, checked_at=utc_now()),
                        root / "state/entsog_inventory.json",
                    )
                    monitored = [p for p in config["points"] if p.get("monitor", True)]
                    batches = [
                        monitored[i : i + batch_size]
                        for i in range(0, len(monitored), batch_size)
                    ]
                available = {
                    (r["operatorKey"], r["pointKey"], r["directionKey"])
                    for r in registry
                }
                for p in config["points"]:
                    if (
                        p["operator_id"],
                        p["point_key"],
                        p["direction"],
                    ) not in available:
                        state.setdefault("missing_registry_points", []).append(p["id"])
                snapshot["reference_sha256"], _ = archive(root, payload)
            if previous_config != config:
                config_sha, _ = archive(root, previous_config)
                snapshot.setdefault("config_history", {})[digest(previous_config)] = (
                    config_sha
                )
            overlap = (date.fromisoformat(end) - timedelta(days=35)).isoformat()
            for start, stop in windows(config["start_date"], end):
                ordered = sorted(
                    enumerate(batches),
                    key=lambda item: (
                        f"{digest(sorted(p['id'] for p in item[1]))[:12]}:{start}:{stop}"
                        not in pending
                    ),
                )
                for index, batch in ordered:
                    check_interruption()
                    window_id = (
                        f"{digest(sorted(p['id'] for p in batch))[:12]}:{start}:{stop}"
                    )
                    # Recognize previously committed smaller batches as well as a
                    # complete monthly query. Partial-month windows never qualify.
                    cutoff = (
                        date.today()
                        - timedelta(days=config.get("historical_revision_days", 180))
                    ).isoformat()
                    covered = {
                        pid
                        for w in snapshot["windows"].values()
                        if w["start"] == start
                        and w["end"] == stop
                        and not w.get("raw_extension")
                        and w.get("checked_at", "")[:10] >= cutoff
                        for pid in w["components"]
                    }
                    if (
                        not full
                        and window_id not in pending
                        and stop < overlap
                        and {p["id"] for p in batch} <= covered
                    ):
                        continue
                    try:
                        payload, rows = fetch(client.records, batch, start, stop)
                        normalized = normalize(rows, batch, start, stop)
                        # A stale API replica must not roll a newer source revision
                        # backwards. Preserve original records, including provenance.
                        for position, record in enumerate(normalized):
                            previous = old.get(
                                (record["point"], record["indicator"], record["day"])
                            )
                            if (
                                previous
                                and previous.get("updated_at")
                                and (
                                    not record.get("updated_at")
                                    or instant(previous["updated_at"])
                                    > instant(record["updated_at"])
                                )
                            ):
                                normalized[position] = previous
                        ids = {p["id"] for p in batch}
                        # Empty responses replacing known values may be temporary source outages.
                        existing_series = {
                            (p, i)
                            for (p, i, d), r in old.items()
                            if p in ids
                            and start <= d <= stop
                            and r["value"] is not None
                        }
                        incoming_series = {
                            (r["point"], r["indicator"]) for r in normalized
                        }
                        missing_series = existing_series - incoming_series
                        if missing_series and not normalized:
                            raise ValueError(
                                "Empty replacement of previously reported series refused"
                            )
                        if missing_series:
                            state.setdefault("response_warnings", []).append(
                                dict(
                                    window=window_id,
                                    absent_series=[
                                        dict(point=p, indicator=i)
                                        for p, i in sorted(missing_series)
                                    ],
                                    detail="Sparse source response: valid returned observations committed; previously saved absent rows retained with original provenance.",
                                )
                            )
                        raw_sha, _ = archive(
                            root,
                            dict(
                                request=dict(points=sorted(ids), start=start, end=stop),
                                response=payload,
                                retrieved_at=utc_now(),
                            ),
                        )
                        checkpoint = dict(
                            start=start,
                            end=stop,
                            components=sorted(ids),
                            raw_sha256=raw_sha,
                            checked_at=utc_now(),
                        )
                        snapshot["windows"][window_id] = checkpoint
                        # Returned rows update their keys. Absent observations retain
                        # their last valid value and provenance.
                        old.update(
                            ((r["point"], r["indicator"], r["day"]), r)
                            for r in normalized
                        )
                        dirty = True
                        committed_batches += 1
                        if window_id in pending:
                            state.setdefault("recovered_requests", []).append(window_id)
                        if start <= end <= stop:
                            refreshed_points.update(ids)
                        state.update(
                            last_success=checkpoint["checked_at"],
                            windows=len(snapshot["windows"]),
                        )
                        print(
                            f"ENTSOG {start}..{stop} batch {index + 1}/{len(batches)}: {len(normalized)} records",
                            flush=True,
                        )
                    except ArchivedData:
                        state["archive_boundary"] = dict(start=start, end=stop)
                        raise
                    except (BudgetExhausted, _SyncInterrupted):
                        raise
                    except Exception as exc:
                        pending.add(window_id)
                        message = f"{window_id}: {type(exc).__name__}: {str(exc)[:180]}"
                        state["errors"].append(message)
                        if isinstance(exc, UpstreamUnavailable):
                            upstream_outage_errors.append(message)
                        # Keep independent batches available; do not retry a failing batch this run.
                        print(
                            f"ENTSOG {window_id}: {type(exc).__name__}; previous snapshot retained",
                            flush=True,
                        )
                        if len(state["errors"]) >= 6:
                            break
                flush_snapshot()
                if len(state["errors"]) >= 6:
                    break
            check_interruption()
        except ArchivedData:
            # Newest-first traversal has reached the API's rolling archive.
            # This is not an empty observation window or a failed live source.
            pass
        except BudgetExhausted:
            exhausted = True
        except _SyncInterrupted as exc:
            interrupted = True
            state["errors"].append(str(exc))
        except Exception as exc:
            message = f"{type(exc).__name__}: {str(exc)[:180]}"
            state["errors"].append(message)
            if isinstance(exc, UpstreamUnavailable):
                upstream_outage_errors.append(message)
        finally:
            try:
                flush_snapshot()
            finally:
                if previous_sigterm is not None:
                    signal.signal(signal.SIGTERM, previous_sigterm)
        if stopping and not interrupted:
            interrupted = True
            state["errors"].append("ENTSOG sync interrupted by SIGTERM")
        if config.get("archives_enabled") and registry and not interrupted:
            try:
                ingest_archives(
                    root,
                    snapshot,
                    registry,
                    client,
                    commit,
                    files_per_sync=config.get("archive_files_per_sync", 1),
                    full=full,
                )
                state["archive_files_completed"] = sum(
                    a.get("status", "ingested") == "ingested"
                    for a in snapshot.get("archive_files", {}).values()
                )
                state["archive_files_quarantined"] = [
                    dict(
                        file=k,
                        reason=a.get("reason"),
                        diagnostics={
                            field: value
                            for field, value in a.items()
                            if field.endswith("_rows")
                        },
                    )
                    for k, a in snapshot.get("archive_files", {}).items()
                    if a.get("status") == "quarantined"
                ]
                # Archive reprocessing can advance snapshot.updated_at without a
                # live request. Do not turn that local work into fetch evidence.
                state["last_success"] = max(
                    (
                        w["checked_at"]
                        for w in snapshot.get("windows", {}).values()
                        if w.get("checked_at")
                    ),
                    default=state.get("last_success"),
                )
            except Exception as exc:
                state["errors"].append(
                    f"Archive ingestion: {type(exc).__name__}: {str(exc)[:180]}"
                )
        if (
            path.exists()
            and snapshot["config"] != json.loads(path.read_text())["config"]
        ):
            commit()
        if path.exists():
            state["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            state["daily_quality"] = daily_quality(snapshot, end)
            active = {
                p["id"]
                for p in config["points"]
                if p.get("monitor", True)
                and (not p.get("valid_from") or p["valid_from"] <= end)
                and (not p.get("valid_to") or end <= p["valid_to"])
            }
            recent_cutoff = (
                datetime.now(timezone.utc) - timedelta(hours=24)
            ).isoformat()
            recent_queries = {
                pid
                for w in snapshot["windows"].values()
                if not w.get("raw_extension")
                and w["start"] <= end <= w["end"]
                and w.get("checked_at", "") >= recent_cutoff
                for pid in w["components"]
            }
            state["daily_sync"] = dict(
                date=end,
                active_points=len(active),
                refreshed_points=len(active & refreshed_points),
                queried_points_last_24h=len(active & recent_queries),
                status="ok" if active <= refreshed_points else "partial",
                interpretation="Successful requests, independent of source reporting completeness and unfinished historical backfill.",
            )
        state["retry_requests"] = sorted(
            pending - set(state.get("recovered_requests", []))
        )
        state.update(
            status="error"
            if state["errors"]
            else "partial"
            if exhausted
            or state.get("archive_files_quarantined")
            or state.get("archive_boundary")
            else "ok",
            detail=f"{len(state['errors'])} request failures; prior committed data retained."
            if state["errors"]
            else "Request budget reached; recent observations committed and historical backfill resumes next sync."
            if exhausted
            else "Some official archive files are quarantined for ambiguous source formatting; see archive diagnostics. Valid history retained."
            if state.get("archive_files_quarantined")
            else "Live API archive boundary reached; configured annual archive ingestion progresses separately."
            if state.get("archive_boundary")
            else "Configured daily windows synchronized; missing source observations remain null.",
        )
        atomic_write_json(state, state_path)
        if not state["errors"]:
            clear_hold(root, "entsog")
        elif (
            upstream_outage_errors
            and committed_batches == 0
            and not interrupted
            and len(upstream_outage_errors) == len(state["errors"])
        ):
            now = datetime.now(timezone.utc)
            set_hold(
                root,
                "entsog",
                now + timedelta(hours=3),
                kind="upstream_outage",
                now=now,
                reason=upstream_outage_errors[0],
            )
        print(state["detail"], flush=True)
        # Independent committed batches may still be published; health carries partial failures.
        return 0 if path.exists() else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--budget",
        type=int,
        default=180,
        help="Maximum live-API attempts; annual downloads have a separate bounded allowance",
    )
    parser.add_argument("--end", help="Last gas-day label (default yesterday)")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Revisit historical windows for older revisions",
    )
    args = parser.parse_args()
    if args.budget < 1:
        parser.error("--budget must be positive")
    raise SystemExit(sync(budget=args.budget, end=args.end, full=args.full))
