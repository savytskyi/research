"""Read development schema capabilities and classify reported supply evidence."""


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def ready(db):
    return "origin" in _columns(db, "driver_events") and bool(
        _columns(db, "driver_event_reports")
    )


def supply_view(dev):
    """Hermes ``physical_supply_confirmed`` is a source's own claim. One unverified report (e.g. a tanker attack said to
    cut supply) is a reported event, not a confirmed supply loss: ``physical`` counts only for a corroborated
    development; the raw claim stays visible as ``physical_claimed``. Modifies and returns ``dev``."""
    claimed = bool(dev.get("physical_claimed", dev.get("physical")))
    dev["physical_claimed"] = int(claimed)
    dev["physical"] = int(claimed and dev.get("verification") == "corroborated")
    return dev


def important(dev):
    """Developments that get a WTI move: corroborated, physically confirmed, or reported more than once."""
    return bool(
        dev.get("verification") == "corroborated"
        or dev.get("physical")
        or (dev.get("report_count") or 1) > 1
    )
