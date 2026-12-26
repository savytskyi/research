"""Parse an explicitly zoned instant for point-in-time comparisons."""

from datetime import datetime, timezone


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Point-in-time cutoff requires a timezone")
    return result.astimezone(timezone.utc)
