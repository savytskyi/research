"""Send options snapshot failure and recovery alerts using the dashboard's Telegram settings.

A sent failure alert is remembered in state/options_sync_alert.json until a snapshot succeeds; that success sends
one recovery message with the collected share and removes the marker.
"""

from datetime import datetime
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common import telegram
from backend.common.common import atomic_write_json
from backend.common.redaction import redact_sensitive_text

log = logging.getLogger(__name__)

OPEN_ALERT = "state/options_sync_alert.json"
LOCAL_TIMEZONE = "Europe/Ljubljana"
DROPPED_CONNECTION = (
    "Socket disconnect",
    "Broken pipe",
    "BrokenPipeError",
    "ConnectionResetError",
    "Connection reset",
)


def advice(detail):
    """What to do about a failure, by its cause."""
    if any(marker in detail for marker in DROPPED_CONNECTION):
        return (
            "TWS was reachable but the connection dropped mid-run. The scheduler retries while the window is "
            "open. Act only if no recovery message follows."
        )
    if "market-data lines still held" in detail:
        return "Another IBKR job held the market-data lines; TWS needs no action."
    return "Check TWS/IB Gateway on the IBKR computer and restart it if needed."


def notify_failure(root, detail, *, trigger, window=None):
    attempt = f"{trigger}, {window}" if window else trigger
    safe_detail = redact_sensitive_text(detail, include_environment=True)[:800]
    message = (
        f"Savytskyi Research: IBKR options sync failed ({attempt}).\n{safe_detail}\n"
        f"{advice(detail)}"
    )
    if _send(root, message):
        _remember_alert(root, safe_detail)


def notify_recovered(root, summary):
    """After a successful snapshot, close an open failure alert with what this snapshot collected."""
    path = Path(root) / OPEN_ALERT
    try:
        alert = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    if _send(root, recovery_message(summary, alert)):
        path.unlink(missing_ok=True)


def recovery_message(summary, alert):
    window = summary.get("window")
    attempt = f"{summary.get('symbol') or 'CL'} snapshot run {summary.get('run_id')}"
    lines = [
        f"Savytskyi Research: IBKR options sync recovered ({window or 'manual'}).",
        f"{attempt}: {collected(summary)}",
    ]
    failures = alert.get("count", 1)
    since = _local_time(alert.get("since"))
    lines.append(
        f"Earlier: {failures} failed attempt{'s' if failures != 1 else ''} since {since} "
        f"(last: {str(alert.get('detail', ''))[:200]})."
    )
    return "\n".join(lines)


def collected(summary):
    stage = (summary.get("stages") or {}).get("collection") or {}
    requested = stage.get("contracts_requested")
    if not requested:
        return "collected (contract counts unavailable)."
    share = (stage.get("validation") or {}).get("data_share")
    counts = [
        (stage.get("complete_count") or 0, "complete"),
        (stage.get("partial_count") or 0, "partial (some fields missing)"),
        (stage.get("failed_count") or 0, "no data"),
    ]
    detail = ", ".join(f"{100 * n / requested:.0f}% {label}" for n, label in counts)
    got = f"data for {100 * share:.0f}% of" if share is not None else "requested"
    return f"{got} {requested} contracts ({detail})."


def _local_time(iso):
    try:
        moment = datetime.fromisoformat(iso).astimezone(ZoneInfo(LOCAL_TIMEZONE))
    except (TypeError, ValueError):
        return "earlier"
    return moment.strftime("%H:%M")


def _remember_alert(root, detail):
    path = Path(root) / OPEN_ALERT
    try:
        alert = json.loads(path.read_text())
    except (OSError, ValueError):
        alert = dict(since=datetime.now().astimezone().isoformat(timespec="seconds"))
    alert.update(count=alert.get("count", 0) + 1, detail=detail)
    try:
        atomic_write_json(alert, path)
    except OSError as error:
        log.warning("Could not record the open options sync alert (%s)", error)


def _send(root, message):
    return telegram.send(root, message)
