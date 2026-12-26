"""TCP preflight of TWS/IB Gateway, so a closed one skips the IBKR steps instead of failing them."""

from datetime import datetime, timezone
import json
import os
import socket
import time

from backend.common import obs
from backend.common.common import atomic_write_json, utc_now
from backend.common.data_providers import enabled
from backend.common.redaction import redact_sensitive_text as redact
from backend.markets.options.availability import CLOSED, availability_status
from backend.orchestration.tiers import options_job


PREFLIGHT_ATTEMPTS = 2


PREFLIGHT_RETRY_SECONDS = 2


def ibkr_reachable(root):
    """TCP preflight so a closed TWS/IB Gateway is a skip, not a failure."""
    if not enabled("ibkr", root):
        return False, "IBKR collection is disabled in Data Sources settings"
    try:
        config = json.loads((root / "config/options.json").read_text())["ibkr"]
        try:
            from backend.common.app_settings import load_environment

            load_environment(root)
        except ImportError:
            pass
        host = os.environ.get("IBKR_HOST", "").strip()
        port = int(os.environ.get("IBKR_PORT") or config["port"])
    except (OSError, ValueError, KeyError) as error:
        return False, f"IBKR configuration unavailable: {error}"
    if (
        os.environ.get("IBKR_COLLECTION_MODE", "").lower() == "remote"
    ):  # The TWS host pushes its runs
        return (
            False,
            "IBKR data is collected on the TWS/Gateway host and imported via /api/ibkr/import",
        )
    if not host:
        return (
            False,
            "IBKR collection is disabled. Set IBKR_HOST to your read-only TWS or Gateway endpoint.",
        )
    availability = availability_status(root)
    if availability.get("expected_offline"):
        record_tws_reachability(root, host, port, None, CLOSED, **availability)
        return False, CLOSED
    for attempt in range(
        PREFLIGHT_ATTEMPTS
    ):  # one retry: a Wi-Fi or mDNS blip is not a skipped run
        try:
            with socket.create_connection((host, port), timeout=3):
                result = True, ""
            break
        except OSError as error:  # TWS closed, its computer asleep, or the LAN down: the steps skip, nothing fails
            result = (
                False,
                f"IBKR TWS/Gateway not reachable at {host}:{port} ({unreachable_reason(error)})",
            )
            if attempt + 1 < PREFLIGHT_ATTEMPTS:
                time.sleep(PREFLIGHT_RETRY_SECONDS)
    record_tws_reachability(root, host, port, *result, **availability)
    return result


def unreachable_reason(error):
    """Which layer failed, so a skipped IBKR run says what to fix."""
    import errno

    name = error.__class__.__name__
    if isinstance(error, socket.gaierror):
        return f"{name}: the host name does not resolve (TWS host asleep or off the LAN; mDNS)"
    if isinstance(error, ConnectionRefusedError):
        return f"{name}: the host answers but nothing listens on the port (TWS closed, logged out or its API disabled)"
    if isinstance(error, (TimeoutError, socket.timeout)):
        return f"{name}: no answer in 3 s (host asleep or the network down)"
    if error.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return (
            f"{name} {errno.errorcode[error.errno]}: no route to the host. On macOS a launchd process without "
            "Local Network permission gets this for every LAN host (the scheduler must start via "
            "deploy/node-launch.mjs); otherwise the host is off the network"
        )
    return f"{name}{' ' + errno.errorcode.get(error.errno, '') if error.errno else ''}: {error}"


def record_tws_reachability(root, host, port, reachable, detail, **availability):
    """state/ibkr_tws.json: the scheduler's last TCP preflight, read by the collection status."""
    path = root / "state" / "ibkr_tws.json"
    try:
        previous = json.loads(path.read_text())
    except (OSError, ValueError):
        previous = {}
    now = utc_now()
    state = dict(
        host=host,
        port=port,
        checked_at=now,
        reachable=reachable,
        detail=detail or None,
        last_reachable_at=now if reachable else previous.get("last_reachable_at"),
        unreachable_since=None
        if reachable is not False
        else (previous.get("unreachable_since") or now),
        **availability,
    )
    try:
        atomic_write_json(state, path)
    except OSError as error:
        obs.event(
            "sync.options.reachability_unavailable",
            level="warning",
            detail=redact(error),
        )


def record_snapshot_skip(root, steps, detail):
    """Log an options snapshot the scheduler could not start because TWS was unreachable, only inside a collection
    window (where a snapshot was due), for the dashboard's sync history (options/sync_history.py)."""
    if not any(options_job(step) == "snapshot" for step in steps):
        return
    try:
        from backend.markets.options import sync_history
        from backend.markets.options.pipeline import current_window, schedule_settings

        window = current_window(
            schedule_settings(json.loads((root / "config/options.json").read_text())),
            datetime.now(timezone.utc),
        )
        if window:
            sync_history.append(
                root,
                dict(
                    trigger="scheduled",
                    status="skipped",
                    window=window[0],
                    error=detail,
                ),
            )
            from backend.markets.options.sync_notifications import notify_failure

            notify_failure(root, detail, trigger="scheduled", window=window[0])
    except Exception as error:  # the history is informational
        obs.event(
            "sync.options.skip_history_unavailable",
            level="warning",
            detail=redact(error),
        )
