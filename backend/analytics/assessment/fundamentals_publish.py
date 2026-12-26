"""Refresh the dashboard's derived Oil and Gas Fundamentals responses."""

import argparse
from time import perf_counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.common import obs
from backend.common.file_lock import state_lock
from backend.common.paths import ROOT
from backend.common.release_schedule import NEW_YORK, release_status
from backend.storage import for_root

from backend.analytics.assessment.response_publication import (
    BASE as BASE,
    DASHBOARDS,
    VERSIONS as VERSIONS,
    _version,
    publication_path as publication_path,
    read_manifest as read_manifest,
    refresh_response,
)

SCORES = ("oil", "gas")
STAGES = SCORES + DASHBOARDS


def _inputs(root, storage, market, previous):
    from backend.analytics.assessment.score_inputs import scoped_score_inputs

    shared = ["data/derived/steo/index.json", "config/data_sources.json"]
    if market == "oil":
        shared.append("data/derived/pricing/index.json")
    else:
        shared.extend(
            (
                "data/clean/weather/gfs",
                "config/eia_series.json",
                "config/eia_gas_monthly.json",
                "config/events.json",
                "config/contract_prices.json",
            )
        )
    files = [(path, _version(root / path)) for path in shared]
    # Editing a retained file in place does not update the directory or index timestamp.
    from backend.analytics.supply_demand.data import (
        steo_edition_stamps,
        steo_replay_index,
        InputError,
    )

    try:
        entries, _, _ = steo_replay_index(root)
    except (InputError, OSError, ValueError, KeyError):
        entries = []
    files.append(("steo", steo_edition_stamps(root, entries)))
    if market == "gas":
        from backend.collectors.weather.gfs_features import edition_paths

        files.extend((str(path), _version(path)) for path in edition_paths(root))
    scoped, probe = scoped_score_inputs(storage, market, files, previous)
    return ["verified-inputs-v2", *[stamp for _, stamp in files], *scoped], probe


def _clock_deadline(market, result, now):
    """Refresh at a release/forecast transition even when no collector wrote."""
    deadlines = []
    zones = (NEW_YORK,) if market == "oil" else (NEW_YORK, timezone.utc)
    for zone in zones:
        local = now.astimezone(zone)
        deadlines.append(
            (local + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
        )
    if market == "oil":
        releases = [("eia_wpsr", result["current"]["week"])]
    else:
        releases = [
            (indicator["release_schedule"], indicator["current"]["date"])
            for indicator in result["indicators"]
            if indicator.get("release_schedule") and indicator["current"]
        ]
        deadlines.extend(
            datetime.fromisoformat(indicator["current"]["date"])
            + timedelta(days=indicator["stale_days"])
            for indicator in result["indicators"]
            if indicator.get("forecast_cycle") and indicator["current"]
        )
    for schedule, period in releases:
        if period:
            status = release_status(schedule, period, now)
            deadlines.extend(
                datetime.fromisoformat(status[key])
                for key in ("expected_at", "overdue_at")
            )
    return min(deadline for deadline in deadlines if deadline > now).timestamp()


def refresh(root, market, now=None):
    """Publish one complete response after reading committed inputs, or revalidate it."""
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    storage = for_root(root)
    previous = read_manifest(publication_path(root, market))
    inputs, probe = _inputs(root, storage, market, previous)
    generation = probe.get("energy.catalog", {}).get("generation")
    return refresh_response(
        root,
        market,
        inputs,
        now,
        lambda memo: _score(root, market, now, memo, generation),
        previous=previous,
        probe=probe,
    )


def _score(root, market, now, memo, generation):
    from backend.markets.energy.db import catalog_snapshot

    if market == "oil":
        from backend.analytics.assessment.oil_fundamentals import (
            build_response,
            load_inputs,
        )
        from backend.markets.energy.catalog import Catalog

        with catalog_snapshot(root, heavy=True):
            with Catalog(root).at(generation) as view:
                inputs = load_inputs(view, now)
        for_root(root).release()
        result = build_response(*inputs, now, memo=memo)
    else:
        from backend.analytics.assessment.gas_fundamentals import load

        result = load(root, now, memo=memo, catalog_generation=generation)
    return result, _clock_deadline(market, result, now)


def refresh_stage(root, name):
    if name in DASHBOARDS:
        from backend.analytics.assessment.dashboard_publish import refresh_dashboard

        refresh_dashboard(root, name)
        return
    started = perf_counter()
    storage = for_root(root)
    outcome = "error"
    try:
        with state_lock(
            f"fundamentals_publish_{name}", root=root, blocking=False
        ) as acquired:
            if not acquired:
                outcome = "busy"
            else:
                outcome = "published" if refresh(root, name) else "revalidated"
    finally:
        storage.release()
        obs.event(
            "dashboard.stage",
            stage=name,
            mode="scheduled",
            outcome=outcome,
            elapsed_ms=round((perf_counter() - started) * 1000, 1),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", nargs="?", choices=STAGES)
    args = parser.parse_args(argv)
    failed = False
    for name in (args.stage,) if args.stage else STAGES:
        try:
            refresh_stage(ROOT, name)
        except Exception as error:
            print(f"{name}: {type(error).__name__}: {error}", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
