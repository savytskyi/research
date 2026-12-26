"""Determine the expected OPEC reporting vintages from release evidence."""

from datetime import date, timedelta


GRACE_DAYS = 3  # catalysts calendar: 'overdue' 3 days after the release window


MAX_MISSING = 3


def missing_vintages(pages, today):
    """Vintages after the newest stored report whose release window ended GRACE_DAYS before ``today``."""
    from backend.analytics.events.catalysts.schedule import monthly_estimate

    history = sorted(
        (v, date.fromisoformat(p["released"][:10]))
        for v, p in pages.items()
        if p.get("released") and p["released"][:7] == v
    )
    latest = max(pages) if pages else None
    out = []
    while latest and len(out) < MAX_MISSING:
        estimate = monthly_estimate(history, latest)
        if not estimate or today <= estimate["window"][1] + timedelta(days=GRACE_DAYS):
            break
        out.append(estimate["vintage"])
        latest = estimate["vintage"]
    return out
