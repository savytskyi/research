"""Telegram-ready post-release alerts for the Hermes no_agent cron.

    python -m backend.analytics.events.catalysts.notify            # print new alerts, remember them, stay silent otherwise
    python -m backend.analytics.events.catalysts.notify --dry-run  # print what would be sent; remember nothing
    python -m backend.analytics.events.catalysts.notify --prime    # remember everything current without printing

Hermes delivers non-empty stdout to the job's configured destination, so the
routing stays in Hermes. This script only decides *whether* to say something:
  * a release is alerted once, ever (state/catalyst_notifications.json);
  * only fresh releases (attached or due within notify.max_age_hours) captured first-hand, so a backfill
    or a late sync never replays history;
  * notable and high-impact types get a short post-release summary; routine types only when a metric
    deviates significantly (deviation.notable_z);
  * the first run without a state file primes silently instead of sending the backlog.
"""

from datetime import datetime, timedelta, timezone
import argparse
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common import app_settings


from backend.analytics.events.catalysts.calendar import Context, upcoming  # noqa: E402
from backend.analytics.events.catalysts.detail import recent_releases  # noqa: E402
from backend.analytics.events.store import EventStore, default_path  # noqa: E402
from backend.common.common import atomic_write_json  # noqa: E402
from backend.common.paths import ROOT

TELEGRAM_LIMIT = 4096
NEW_YORK = ZoneInfo("America/New_York")
LEVEL_WORD = {"routine": "routine", "notable": "notable", "high_impact": "high impact"}


def _time(text):
    return None if not text else datetime.fromisoformat(text.replace("Z", "+00:00"))


def et(text):
    moment = _time(text)
    return (
        moment.astimezone(NEW_YORK).strftime("%a %d %b %H:%M ET")
        if moment
        else "time not observed"
    )


def fresh(release, now, max_age):
    stamps = [
        t
        for t in (_time(release["attached_at"]), _time(release["expected_at"]))
        if t is not None
    ]
    return bool(stamps) and now - max(stamps) <= max_age and min(stamps) <= now


def wanted(release):
    if not release["first_hand"]:
        return False
    if release["significance"]:
        return True
    return release["importance"]["level"] in ("notable", "high_impact")


def format_release(release, base_url):
    mark = (
        "⚠ "
        if release["significance"] == "high"
        else "• "
        if release["significance"]
        else ""
    )
    lines = [
        f"{mark}{release['short']} · {release['reference_period']} · {et(release['expected_at'])}"
    ]
    lines.append(" · ".join(release["headline"]))
    for deviation in release["deviations"][:4]:
        lines.append(f"Significant: {deviation['text']}")
    for picture in release["picture"][:2]:
        lines.append(picture["text"])
    importance = release["importance"]
    lines.append(
        f"Importance: {LEVEL_WORD[importance['level']]} ({importance['basis']}). No consensus is implied unless shown."
    )
    lines.append(f"{base_url}{release['link']}")
    return "\n".join(lines)


def format_preview(entry, base_url):
    return (
        f"Upcoming {LEVEL_WORD[entry['importance']['level']]}: {entry['title']} · {et(entry['at'])} "
        f"({entry['confirmation']})\n{base_url}/catalysts/{entry['id']}"
    )


def split(messages):
    out, current = [], ""
    for message in messages:
        message = message[:TELEGRAM_LIMIT]
        if current and len(current) + 2 + len(message) > TELEGRAM_LIMIT:
            out.append(current)
            current = message
        else:
            current = f"{current}\n\n{message}" if current else message
    if current:
        out.append(current)
    return out


def run(ctx, state, *, preview_hours=0):
    """(messages, keys) for everything not yet sent."""
    cfg = ctx.cfg.get("notify", {})
    base_url = app_settings.get("SR_CATALYST_BASE_URL", ctx.root)
    base_url = (base_url or cfg.get("base_url") or "http://127.0.0.1:5310").rstrip("/")
    max_age = timedelta(hours=cfg.get("max_age_hours", 36))
    sent = state.get("sent", {})
    messages, keys = [], []
    for release in sorted(
        recent_releases(ctx, 3)["releases"], key=lambda r: r["expected_at"] or ""
    ):
        key = f"release:{release['id']}"
        if key in sent or not fresh(release, ctx.now, max_age) or not wanted(release):
            continue
        messages.append(format_release(release, base_url))
        keys.append(key)
    if preview_hours:
        horizon = ctx.now + timedelta(hours=preview_hours)
        for entry in upcoming(ctx, 2)[0]:
            at = _time(entry["at"])
            key = f"preview:{entry['id']}"
            if (
                at is None
                or not ctx.now < at <= horizon
                or key in sent
                or entry["importance"]["level"] != "high_impact"
            ):
                continue
            messages.append(format_preview(entry, base_url))
            keys.append(key)
    return messages, keys


def main(argv=None, root=ROOT, now=None, db_path=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--dry-run", action="store_true", help="print without remembering"
    )
    parser.add_argument(
        "--prime",
        action="store_true",
        help="remember everything current without printing",
    )
    parser.add_argument(
        "--preview-hours",
        type=int,
        default=0,
        help="also announce high-impact events due within N hours",
    )
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    path = Path(root) / "state/catalyst_notifications.json"
    first_run = not path.exists()
    state = {"sent": {}} if first_run else json.loads(path.read_text())
    store = EventStore(db_path or default_path(root))
    try:
        messages, keys = run(
            Context(store, now, root), state, preview_hours=args.preview_hours
        )
    finally:
        store.close()
    silent = args.prime or (first_run and not args.dry_run)
    if not silent:
        for chunk in split(messages):
            print(chunk)
            print()
    if not args.dry_run and keys:
        stamp = now.isoformat(timespec="seconds")
        state.setdefault("sent", {}).update({key: stamp for key in keys})
        # Keep the state small: entries older than 60 days can no longer be fresh.
        cutoff = (now - timedelta(days=60)).isoformat()
        state["sent"] = {k: v for k, v in state["sent"].items() if v >= cutoff}
    if not args.dry_run and (keys or first_run):
        state["updated_at"] = now.isoformat(timespec="seconds")
        atomic_write_json(state, path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
