"""A small explicit FMP endpoint check, using the same cooldown as collection."""

from datetime import datetime

from backend.common.common import atomic_write_json
from backend.common.common import read_json

from .catalog import load_catalog
from .providers import DAY, UTC, Unavailable, Window


def probe_fmp(root, feed, now=None):
    if feed is None:
        return {"status": "disabled", "requires": "FMP_API_KEY"}
    if feed.blocked:
        return {"status": feed.blocked, "retry_after": feed.retry_after}
    now = now or datetime.now(UTC)
    item = load_catalog(root / "config/equities.json")["301"]
    # Use one completed weekday (after the catalog binding) for each implemented endpoint.
    day = now.date() - DAY
    while day.weekday() > 4:
        day -= DAY
    window = Window(day, day + DAY)
    path = root / "state/equity_fmp_probe.json"
    evidence = read_json(path, {}) or {}
    for series in (*feed.series(item, "1d"), *feed.series(item, "1m")):
        key = f"{series.interval}:{series.basis}"
        if feed.blocked:
            break
        try:
            rows = feed.fetch(item, item.references["fmp"], series, window, now)
            outcome = dict(status="available" if rows else "empty", bars=len(rows))
        except Unavailable as exc:
            outcome = dict(status="unavailable", reason=str(exc))
        evidence[key] = dict(outcome, checked_at=now.isoformat(), session=str(day))
        if feed.retry_after:
            evidence[key]["retry_after"] = feed.retry_after
        atomic_write_json(evidence, path)
    return evidence
