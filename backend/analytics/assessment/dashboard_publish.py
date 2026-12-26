"""Publish current dashboard views from the same overview calculations."""

import argparse
from contextlib import ExitStack
from datetime import datetime, time, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import sys
from time import perf_counter

from backend.analytics.assessment.dashboard_inputs import (
    OPEC_INDEX,
    PRICING_INDEX,
    STEO_INDEX,
    market_series,
    scoped_inputs,
)
from backend.analytics.assessment.response_publication import (
    DASHBOARDS,
    _version,
    publication_path,
    read_manifest,
    refresh_response,
)
from backend.analytics.inventory_intel import api as inventory
from backend.analytics.inventory_intel.data import inventory_series
from backend.analytics.market_structure import api as market
from backend.analytics.market_structure.data import WeeklyHistory
from backend.analytics.supply_demand import api as supply
from backend.analytics.supply_demand.data import (
    InputError,
    steo_edition_stamps,
    steo_index,
)
from backend.collectors.steo.publication import (
    available_at,
    edition_entries,
    evidence_instant,
)
from backend.common import obs
from backend.common.file_lock import state_lock
from backend.common.paths import ROOT
from backend.common.release_schedule import release_status
from backend.markets.energy.db import catalog_snapshot
from backend.markets.pricing.contracts import (
    LIVE_STALE_SECONDS,
    settlement_stale_at,
    timestamp,
)
from backend.storage import for_root

INVENTORY, SUPPLY, MARKET = DASHBOARDS
VIEWS = ("overview", "signals")
DEPENDENCIES = (
    (INVENTORY, "overview", "Inventory Intelligence"),
    (SUPPLY, "signals", "Supply & Demand Intelligence"),
)
MAX_AGE = 180
READ_ONLY_ERRORS = (errno.EROFS, errno.EACCES, errno.EPERM)

STAGE_FILES = {
    INVENTORY: (inventory.CONFIG, "config/data_sources.json", STEO_INDEX),
    SUPPLY: (supply.CONFIG, STEO_INDEX, OPEC_INDEX),
    MARKET: (market.CONFIG, PRICING_INDEX),
}


def _midnight(now):
    return datetime.combine(now.date() + timedelta(days=1), time.min, timezone.utc)


def _inventory_deadline(overview, now):
    dates = {_midnight(now)}
    periods = {
        row["latest"]["period"]
        for row in overview["metrics"]
        if row.get("freshness", {}).get("next_release")
    } | {
        row["period"]
        for row in overview["flows"]
        if row.get("freshness", {}).get("next_release")
    }
    for period in periods:
        rule = release_status("eia_wpsr", period, now)
        dates.update(
            datetime.fromisoformat(rule[key]) for key in ("expected_at", "overdue_at")
        )
    return min(d for d in dates if d > now).timestamp()


def _market_deadline(dashboard, now):
    # Keep the existing ten-minute precision for days to expiry, with earlier
    # cutoffs for live quote and settlement freshness.
    dates = [600 * (int(now.timestamp()) // 600 + 1)]
    latest = (dashboard or {}).get("latest")
    if latest and latest["price_type"] == "settlement":
        if cutoff := settlement_stale_at(latest):
            dates.append(cutoff.timestamp())
    elif latest:
        allowance = dashboard.get("liveStaleAfterSeconds") or LIVE_STALE_SECONDS
        dates.append(
            timestamp(latest["observed_at"]).timestamp()
            + latest["delay_seconds"]
            + allowance
        )
        if closed := dashboard.get("marketClosed"):
            dates.extend(
                timestamp(closed[key]).timestamp() for key in ("closedAt", "until")
            )
    return min(d for d in dates if d > now.timestamp())


def _next_steo(root, now):
    deadline = _midnight(now)
    try:
        index = json.loads((root / STEO_INDEX).read_bytes())
    except (OSError, ValueError):
        return deadline.timestamp()
    for conflict in index.get("edition_conflicts", []):
        for field in ("edition_conflict_at", "resolved_at"):
            at = evidence_instant(conflict.get(field))
            if at and now < at < deadline:
                deadline = at
    for item in edition_entries(index):
        if item.get("released") and item.get("file"):
            instant = available_at(item)
            if instant is not None and now < instant < deadline:
                deadline = instant
    return deadline.timestamp()


def _project(name, overview, cfg):
    if name == INVENTORY:
        return inventory.project_signals(overview, cfg)
    if name == SUPPLY:
        return supply.project_signals(overview, cfg)
    return market.project_signals(overview)


def _views(overview, project, views, deadline, **metadata):
    bundle = dict(deadline=deadline, **metadata)
    if "overview" in views:
        bundle["overview"] = overview
    if "signals" in views:
        bundle["signals"] = project(overview)
    return bundle, deadline


def _inventory(root, cfg, now, views, memo, dependencies):
    include_cover = "overview" in views
    window = cfg["seasonal"]["default_window"]
    with catalog_snapshot(root, heavy=True):
        inputs = inventory.Inputs(root, cfg, None)
        for source, sid in inventory_series(cfg, include_cover=include_cover):
            inputs.series(source, sid)
    for_root(root).release()
    try:
        overview = inventory.overview(inputs, window, now, include_cover=include_cover)
    finally:
        inputs.close()
    deadline = min(_inventory_deadline(overview, now), _next_steo(root, now))
    return _views(
        overview,
        lambda data: inventory.project_signals(data, cfg),
        views,
        deadline,
        window=window,
    )


def _supply(root, cfg, now, views, memo, dependencies):
    inputs = supply.Inputs(root, cfg, None, heavy=True)
    for_root(root).release()
    return _views(
        supply.overview(inputs, now),
        lambda data: supply.project_signals(data, cfg),
        views,
        _next_steo(root, now),
    )


def _market(root, cfg, now, views, memo, dependencies):
    inputs = market.Inputs(root, cfg, now)
    with catalog_snapshot(root, heavy=True):
        history = WeeklyHistory(root)
        for _, sid in market_series(cfg):
            history.series(sid)
    for_root(root).release()
    overview = market.overview(
        root,
        cfg,
        now,
        inputs=inputs,
        history=history,
        memo=memo,
        fundamentals=[(item[0], item[1]) for item in dependencies],
    )
    deadline = min(
        [_market_deadline(inputs.dashboard, now), *(item[2] for item in dependencies)]
    )
    return _views(overview, market.project_signals, views, deadline)


def read_bundle(root, name, views, now, *, heartbeat=True):
    try:
        with publication_path(root, name).open("rb") as handle:
            stat = os.fstat(handle.fileno())
            if heartbeat and now.timestamp() - stat.st_mtime > MAX_AGE:
                return None, None
            bundle = json.load(handle)
    except (FileNotFoundError, ValueError):
        return None, None
    if (
        isinstance(bundle, dict)
        and isinstance(bundle.get("deadline"), (int, float))
        and bundle["deadline"] > now.timestamp()
        and all(isinstance(bundle.get(view), dict) for view in views)
    ):
        return bundle, stat.st_ino
    return None, None


def _dependencies(root, serve):
    items = []
    for name, view, label in DEPENDENCIES:
        error = "publication is missing, expired or busy"
        try:
            bundle, inode = read_bundle(root, name, (view,), datetime.now(timezone.utc))
            if bundle is None and serve:
                bundle, inode = refresh_dashboard(root, name, view, blocking=False)
        except Exception as exc:
            bundle, inode = None, None
            error = str(exc)
        if bundle is None:
            if not serve:
                return None
            items.append((None, f"{label} unavailable: {error}", float("inf"), None))
        else:
            items.append((bundle[view], None, bundle["deadline"], inode))
    return items


def _refresh(root, name, view, dependencies, stats, *, publish):
    now = datetime.now(timezone.utc)
    views = (view,) if view else VIEWS
    path = publication_path(root, name)
    files = [root / file for file in STAGE_FILES[name]]
    loaders = {
        INVENTORY: inventory.load_config,
        SUPPLY: supply.load_config,
        MARKET: market.load_config,
    }
    compute = {INVENTORY: _inventory, SUPPLY: _supply, MARKET: _market}[name]
    file_stamps = [_version(file) for file in files]
    if name in (SUPPLY, INVENTORY):
        try:
            editions, digest = steo_index(root, now, all_editions=True)
        except InputError:
            pass  # The live loader reports an unprepared archive.
        else:
            file_stamps.append([digest, steo_edition_stamps(root, editions)])
    cfg = loaders[name](root)
    result = None
    computing = False
    project_only = False

    def build(memo):
        nonlocal result, computing
        computing = True
        if project_only:
            result = retained | {"signals": _project(name, retained["overview"], cfg)}
            computing = False
            return result, retained["deadline"]
        missing = tuple(
            view for view in views if not isinstance(retained.get(view), dict)
        )
        build_started = perf_counter()
        try:
            result, deadline = compute(root, cfg, now, missing, memo, dependencies)
        finally:
            stats["build_ms"] = round((perf_counter() - build_started) * 1000, 1)
        computing = False
        if retained:
            deadline = min(deadline, retained["deadline"])
            result = retained | result | dict(deadline=deadline)
        return result, deadline

    retained = {}
    if not publish or any(item[3] is None for item in dependencies):
        stats["outcome"] = "live"
        return build(None)[0], None
    previous = read_manifest(path)
    probe_started = perf_counter()
    probe, probed = scoped_inputs(root, name, cfg, (files[0], file_stamps[0]), previous)
    stats["probe_ms"] = round((perf_counter() - probe_started) * 1000, 1)
    stats["database_probe"] = probed
    inputs = [
        file_stamps,
        probe["database"],
        [item[3] for item in dependencies],
    ]
    bundle, inode = read_bundle(root, name, (), now, heartbeat=False)
    if (
        inode is not None
        and inode == previous.get("inode")
        and inputs == previous.get("inputs")
    ):
        retained = bundle
    force = any(not isinstance(retained.get(item), dict) for item in views)
    project_only = force and isinstance(retained.get("overview"), dict)
    stats["invalidation"] = (
        "missing_or_expired"
        if bundle is None
        else "uncommitted"
        if inode != previous.get("inode")
        else "inputs"
        if inputs != previous.get("inputs")
        else "missing_view"
        if force
        else "none"
    )
    try:
        changed = refresh_response(
            root,
            name,
            inputs,
            now,
            build,
            force=force,
            previous=previous,
            probe=probe,
            retain_memo=project_only,
        )
    except OSError as error:
        if view is None or computing or error.errno not in READ_ONLY_ERRORS:
            raise
        stats["outcome"] = "live"
        return (result if result is not None else retained), None
    stats["outcome"] = "published" if changed else "revalidated"
    if changed:
        return result, path.stat().st_ino
    return retained, inode


def refresh_dashboard(root, name, view=None, *, blocking=True):
    """Refresh a single stage. Scheduled Market Structure consumes ready dependencies."""
    root = Path(root)
    started = perf_counter()
    stats = dict(
        stage=name,
        mode="fallback" if view else "scheduled",
        view=view,
        outcome="error",
        lock_ms=0,
    )
    try:
        # A concurrent request or scheduler may already have published our view.
        if view:
            bundle, inode = read_bundle(root, name, (view,), datetime.now(timezone.utc))
            if bundle is not None:
                stats["outcome"] = "hit"
                return bundle, inode
        with ExitStack() as stack:
            lock_started = perf_counter()
            publish = True
            try:
                acquired = stack.enter_context(
                    state_lock(
                        f"dashboard_publish_{name}",
                        root=root,
                        blocking=bool(view and blocking),
                    )
                )
            except OSError as error:
                if view is None or error.errno not in READ_ONLY_ERRORS:
                    raise
                publish, acquired = False, True
            finally:
                stats["lock_ms"] = round((perf_counter() - lock_started) * 1000, 1)
            if not acquired:
                stats["outcome"] = "busy"
                if view:
                    return read_bundle(root, name, (view,), datetime.now(timezone.utc))
                return None, None
            if view:
                bundle, inode = read_bundle(
                    root, name, (view,), datetime.now(timezone.utc)
                )
                if bundle is not None:
                    stats["outcome"] = "hit_after_lock"
                    return bundle, inode
            dependencies = []
            if name == MARKET:
                dependency_started = perf_counter()
                dependencies = _dependencies(root, view is not None)
                stats["dependency_ms"] = round(
                    (perf_counter() - dependency_started) * 1000, 1
                )
            if dependencies is None:
                stats["outcome"] = "deferred_dependency"
                return None, None
            return _refresh(root, name, view, dependencies, stats, publish=publish)
    finally:
        for_root(root).release()
        obs.event(
            "dashboard.stage",
            **stats,
            elapsed_ms=round((perf_counter() - started) * 1000, 1),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dashboard", choices=DASHBOARDS)
    parser.add_argument("view", choices=VIEWS)
    parser.add_argument("window", nargs="?", type=int)
    args = parser.parse_args(argv)
    try:
        bundle, _ = refresh_dashboard(ROOT, args.dashboard, args.view)
        data = (
            bundle[args.view]
            if args.window is None or bundle.get("window") == args.window
            else None
        )
        result = dict(ok=True, data=data)
    except Exception as error:
        result = dict(ok=False, error=str(error), status=getattr(error, "status", 503))
    json.dump(result, sys.stdout, allow_nan=False, default=str)


if __name__ == "__main__":
    main()
