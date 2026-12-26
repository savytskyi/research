"""Supported Python interface for QuantLab research extensions.

Keep this module small. Existing imports from the underlying modules continue to
work, but extensions should import their registration types and helpers here.
"""

from .signals.model import (
    EVENT,
    FEATURE,
    RECONSTRUCTED,
    STATE,
    STRICT,
    ExecutionModel,
    Observations,
    Outcome,
    Param,
    Request,
    Signal,
    Unavailable,
)
from .signals.outcomes import exits, measured
from .signals.timeline import DAY, HOUR, MINUTE, SECOND, duration, iso, nanoseconds

API_VERSION = 1

__all__ = [
    "API_VERSION",
    "DAY",
    "EVENT",
    "ExecutionModel",
    "FEATURE",
    "HOUR",
    "MINUTE",
    "Observations",
    "Outcome",
    "Param",
    "RECONSTRUCTED",
    "Request",
    "SECOND",
    "STATE",
    "STRICT",
    "Signal",
    "Unavailable",
    "duration",
    "exits",
    "iso",
    "measured",
    "nanoseconds",
    "require_version",
]


def require_version(version: int) -> None:
    """Fail early when an extension needs a different Python contract."""
    if type(version) is not int or version != API_VERSION:
        raise RuntimeError(
            f"QuantLab plugin Python API {version} is unsupported; "
            f"this core provides {API_VERSION}"
        )
