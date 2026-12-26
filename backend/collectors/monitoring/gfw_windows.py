"""Shared bounded refresh/backfill scheduling for GFW query scopes."""

from datetime import date, timedelta


def next_window(scope, cutoff, target, config, now):
    chunk = timedelta(days=config["chunk_days"])
    if not scope or not scope.get("start") or not scope.get("end"):
        return max(target, cutoff - chunk), cutoff, "initial"
    newest, oldest = (
        date.fromisoformat(scope["end"]),
        date.fromisoformat(scope["start"]),
    )
    # Alternate refresh and backfill once initial coverage exists. Otherwise a
    # once-a-day run would refresh forever and never reach its historical target.
    if scope.get("next_mode") == "backfill" and oldest > target:
        return max(target, oldest - chunk), oldest, "backfill"
    if newest < cutoff:
        return (
            max(target, newest - timedelta(days=config["revision_days"])),
            min(cutoff, newest + chunk),
            "incremental",
        )
    # Replay recent data once per day, including open events in OVERLAP mode.
    if scope.get("refreshed_on") != now[:10]:
        return (
            max(oldest, cutoff - timedelta(days=config["revision_days"])),
            cutoff,
            "refresh",
        )
    if oldest > target:
        return max(target, oldest - chunk), oldest, "backfill"
    return None
