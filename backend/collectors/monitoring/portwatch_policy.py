"""Recorded terms and access checks for IMF PortWatch transport and history."""

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
from typing import Literal

from backend.common.paths import ROOT


TERMS_URL = "https://www.imf.org/en/About/copyright-and-terms"


USAGE_PATH = "config/portwatch_usage.json"


ACCESS_REASON = (
    "PortWatch automated collection disabled: record written permission for the layers and automated history in "
    f"{USAGE_PATH}. IMF terms require explicit permission for automated bulk downloads and a "
    "permission request for potential commercial reuse. See docs/data-sources.md."
)


HISTORY_REASON = (
    "PortWatch history requires documented permission for local storage and processing in "
    f"{USAGE_PATH}. See docs/data-sources.md."
)


def portwatch_usage(root=None, *, history=False):
    """History-only permission never authorizes a request, including a backfill."""
    root = Path(root) if root is not None else ROOT
    try:
        usage = json.loads((root / USAGE_PATH).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(usage, dict):
        return None
    basis = usage.get("basis")
    if basis != "written_permission" and not (history and basis == "history_only"):
        return None
    reference = usage.get("permission_reference")
    if (
        usage.get("written_permission") is not True
        or not isinstance(reference, str)
        or not reference.strip()
    ):
        return None
    try:
        date.fromisoformat(usage.get("decided_on"))
    except (TypeError, ValueError):
        return None
    return usage


class ShippingAccessUnavailable(RuntimeError):
    """The source cannot currently be used for the requested automated collection."""


@dataclass(frozen=True)
class ProviderStatus:
    provider: str
    state: Literal["available", "permission_required", "unavailable"]
    reason: str
    terms_url: str
    reviewed_on: date


def portwatch_status(root=None, *, history=False):
    usage = portwatch_usage(root, history=history)
    if not usage:
        return ProviderStatus(
            "IMF PortWatch",
            "permission_required",
            HISTORY_REASON if history else ACCESS_REASON,
            TERMS_URL,
            date(2026, 12, 18),
        )
    reason = f"Usage basis {usage['basis']} recorded {usage['decided_on']}: {usage.get('decision', '')}"
    return ProviderStatus(
        "IMF PortWatch",
        "available",
        reason,
        TERMS_URL,
        date.fromisoformat(usage["decided_on"]),
    )


def require_portwatch_access(root=None, *, history=False):
    if not portwatch_usage(root, history=history):
        raise ShippingAccessUnavailable(HISTORY_REASON if history else ACCESS_REASON)
