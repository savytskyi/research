"""Event release clock status and response serialization."""

from datetime import timedelta

from .store import parse_time


def display_status(store, row, now):
    """scheduled -> upcoming | awaiting (release time passed, not collected) | overdue; else the stored status."""
    if row["status"] != "scheduled":
        return row["status"]
    scheduled = parse_time(row["scheduled_at"])
    if scheduled is None or now < scheduled:
        return "upcoming"
    grace = (
        store.type_config(row["event_type"]).get("release", {}).get("grace_hours", 30)
    )
    return "awaiting" if now < scheduled + timedelta(hours=grace) else "overdue"


def serialize(store, row, now, *, detail=False):
    scheduled = parse_time(row["scheduled_at"])
    metrics = store.metrics(row["id"])
    for metric in metrics:
        metric.pop("event_id", None)
    body = dict(row)
    body.update(
        display_status=display_status(store, row, now),
        seconds_to_release=None
        if scheduled is None
        else int((scheduled - now).total_seconds()),
        expectations_locked=store.is_locked(row, now),
        consensus_entered=sum(m["expected"] is not None for m in metrics),
        metrics=metrics,
    )
    if detail:
        body["expectation_log"] = store.expectation_log(row["id"])
        body["revisions"] = store.revisions(row["id"])
        previous = store.previous_event(row)
        body["previous_event_id"] = previous["id"] if previous else None
    return body
