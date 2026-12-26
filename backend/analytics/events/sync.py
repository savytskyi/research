"""Sync the event database from committed collector data (fast-tier stage).

    python -m backend.analytics.events.sync            # all event types with an adapter
    python -m backend.analytics.events.sync eia_wpsr

Reads clean tables only; never fetches. Writes the event tables (fundamentals.duckdb; formerly
data/events/events.sqlite3) and state/events.json.
"""

import argparse
from datetime import datetime, timezone
from functools import partial
from pathlib import Path


from backend.collectors.api_weekly import service as api_weekly  # noqa: E402
from backend.analytics.events import eia_wpsr  # noqa: E402
from backend.analytics.events.store import EventStore, default_path, iso  # noqa: E402
from backend.common.common import ROOT, atomic_write_json, read_json
from backend.storage.system import append_run_log

ADAPTERS = {
    "eia_wpsr": eia_wpsr.sync,
    "api_weekly": api_weekly.sync,
    "eia_wngsr": partial(eia_wpsr.sync, event_type="eia_wngsr"),
}


def sync_reactions(store, root, now):
    """Recompute event reactions from the local IBKR bar cache (offline). Bars are fetched
    separately by python -m backend.analytics.events.reactions.cli fetch, which needs TWS/Gateway."""
    from backend.analytics.events.reactions import load_config
    from backend.analytics.events.reactions.bars import BarCache
    from backend.analytics.events.reactions.store import compute_all

    if not (Path(root) / "config/event_reactions.json").exists():
        return dict(status="not_configured")
    try:
        cfg = load_config(root)
        cache = BarCache(
            Path(root) / cfg["bars_db"]
        )  # fundamentals tables; bars_db is the former SQLite path
        try:
            if not cache.db.execute("SELECT COUNT(*) FROM bar_requests").fetchone()[0]:
                return dict(status="no_bar_cache")
            counts = compute_all(store.db, cache, cfg, now)
        finally:
            cache.close()
        print(
            "reactions: "
            + (
                ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
                or "no events in window"
            )
        )
        return dict(status="ok", counts=counts)
    except Exception as error:  # reactions never block the event database sync
        print(f"reactions: ERROR {error}")
        return dict(status="error", error=str(error))


def main(argv=None, root=ROOT, now=None, db_path=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collections-only", action="store_true")
    mode.add_argument("--reactions-only", action="store_true")
    parser.add_argument("types", nargs="*")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    store = EventStore(db_path or default_path(root))
    path = Path(root) / "state/events.json"
    failed, state = [], {"checked_at": iso(now), "types": {}}
    try:
        if args.reactions_only:
            report = sync_reactions(store, root, now)
            atomic_write_json(
                dict(checked_at=iso(now), **report),
                Path(root) / "state/event_reactions_health.json",
            )
            return int(report["status"] == "error")
        names = args.types or [
            name for name, cfg in store.config["types"].items() if cfg.get("adapter")
        ]
        for name in names:
            adapter = ADAPTERS.get(store.type_config(name).get("adapter"))
            if adapter is None:
                print(f"{name}: no adapter yet (schema only)")
                continue
            try:
                report = adapter(store, root, now)
            except Exception as error:  # one type failing must not block the others
                failed.append(name)
                state["types"][name] = dict(status="error", error=str(error))
                append_run_log("Events", name, "error", note=str(error))
                print(f"{name}: ERROR {error}")
                continue
            state["types"][name] = dict(
                status="partial" if report["errors"] else "ok", **report
            )
            append_run_log(
                "Events",
                name,
                "ok",
                0,
                report["events"],
                report["attached"],
                len(report["revisions"]),
                f"{len(report['anomalies'])} anomalies, {len(report['errors'])} dataset errors",
            )
            print(
                f"{name}: {report['events']} events, {report['attached']} newly released, "
                f"{len(report['revisions'])} revisions, {len(report['upcoming'])} upcoming"
            )
            for item in report["errors"] + report["anomalies"][:20]:
                print(f"  ! {item}")
        if args.collections_only:
            previous = read_json(path, {}) or {}
            if reactions := previous.get("reactions"):
                state["reactions"] = reactions
        else:
            state["reactions"] = sync_reactions(store, root, now)
    finally:
        store.close()
    atomic_write_json(state, path)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
