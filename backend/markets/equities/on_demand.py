"""Fill a bounded chart window without changing collection settings."""

from datetime import UTC, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from .providers import Window
from .sessions import calendar, latest_daily_session, regular_hours

DAY = timedelta(days=1)
COOLDOWN = timedelta(minutes=15)
DAILY_RANGES = (7, 30, 90, 365)


def requested_window(item, interval, days, now):
    if interval == "1d":
        latest = latest_daily_session(now)
        return Window(latest - timedelta(days=days - 1), latest + DAY)
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    hours = regular_hours(item, today)
    active = today.weekday() < 5 if hours is None else bool(hours and now >= hours[0])
    latest = today if active else latest_daily_session(now, completed=True)
    return Window(latest, latest + DAY)


def missing_windows(item, interval, window, bars, now):
    if interval == "1m":
        hours = regular_hours(item, window.start)
        cutoff = min(now, hours[1]) if hours else now
        if bars and bars[-1]["date"] == str(window.start):
            last = datetime.fromtimestamp(bars[-1]["time"] / 1000, UTC)
            if cutoff - last < timedelta(minutes=20):
                return []
        return [window]

    first = window.start
    last = window.end - DAY
    observed = {bar["date"] for bar in bars}
    missing = []
    start = end = None
    for stamp in calendar(first.year).sessions_in_range(first, last):
        day = stamp.date()
        if day.isoformat() not in observed:
            start = start or day
            end = day + DAY
        elif start:
            missing.append(Window(start, end))
            start = end = None
    if start:
        missing.append(Window(start, end))
    # Prefer the recent edge when multiple gaps exist.
    return list(reversed(missing))


def refresh(
    root, store, item, interval, window, bars, selected, now, *, explicit=False
):
    from backend.storage.locks import try_flock
    from .sync import (
        broker_busy,
        candidates,
        configured_feeds,
        fetch_window,
        load_cooldowns,
        save_cooldowns,
    )

    gaps = missing_windows(item, interval, window, bars, now)
    if not gaps:
        return "current"
    lock = try_flock(
        store.db.storage.settings.lock_dir / "equity_sync.lock", exclusive=True
    )
    if lock is None:
        return "deferred"
    feeds = {}
    cooldown_path = None
    try:
        # Fill short gaps on the existing series. If the archive falls behind and its
        # provider is unavailable, the default view can select a fresher fallback series.
        requested = ("ibkr", "fmp") if not broker_busy(root) else ("fmp",)
        feeds = configured_feeds(root, requested, {}, interactive=True)
        cooldown_path, cooldowns = load_cooldowns(root, feeds, now)
        sources = list(
            candidates(item, interval, feeds, selected["basis"] if selected else None)
        )
        if explicit and selected:
            sources = [
                source
                for source in sources
                if source[2].provider == selected["provider"]
            ]
        if selected:
            sources.sort(key=lambda source: source[2].provider != selected["provider"])
        if not sources:
            return "unavailable" if "ibkr" in requested else "deferred"
        status = "unavailable"
        started = monotonic()
        for gap in gaps[: 2 if interval == "1d" else 1]:
            key = f"on-demand:{item.id}:{interval}:{selected['basis'] if selected else 'default'}"
            cached = store.checkpoint(key, gap)
            if cached and now - datetime.fromisoformat(cached["checked_at"]) < COOLDOWN:
                if status != "updated":
                    status = "recently checked"
                continue
            store.register([item])
            result = fetch_window(
                store, item, interval, gap, sources, now, lambda: datetime.now(UTC)
            )
            store.save_checkpoint(
                key, gap, dict(status=result["status"], checked_at=now.isoformat()), now
            )
            if result["status"] == "ok":
                status = "updated"
            if result["status"] == "unavailable" or monotonic() - started > 8:
                break
        return status
    finally:
        if cooldown_path:
            save_cooldowns(cooldown_path, feeds, cooldowns)
        if "ibkr" in feeds:
            feeds["ibkr"].gateway.close()
        lock.release()
