import json
import runpy
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from backend.analytics.assessment import gas_fundamentals
from backend.common import common
from backend.storage import path_io
from backend.markets.energy import eia930
from backend.markets.energy import sync as energy_sync
from backend.markets.energy.adapters import eia_loader
from backend.markets.energy.catalog import Catalog
from backend.markets.energy.models import Dataset
from backend.orchestration import run_locks, scheduler, source_status
from backend.orchestration.runner import TierRun
from backend.orchestration.tiers import CURRENT_SNAPSHOT, DAILY, ENERGY, focus


@pytest.mark.e2e
def test_scheduled_generation_publication_and_mixed_frequency_snapshot(
    tmp_path, monkeypatch
):
    cfg = json.loads((common.CONFIG / "eia_series.json").read_text())
    weekly, monthly = "us_working_gas_storage_weekly", "us_crude_production_weekly"
    # Exercise monthly reference labels through the same configured snapshot reader.
    cfg[monthly]["frequency"] = "monthly"
    definitions = {name: cfg[name] for name in (eia930.DATASET, weekly, monthly)}
    config = tmp_path / "config"
    config.mkdir()
    (config / "eia_series.json").write_text(json.dumps(definitions))
    for filename in ("countries.json", "settings.json"):
        (config / filename).write_bytes((common.CONFIG / filename).read_bytes())
    registered = [
        Dataset("EIA", name, f"data/clean/eia/{name}.csv", eia_loader(name, definition))
        for name, definition in definitions.items()
    ]
    monkeypatch.setattr(energy_sync, "datasets", lambda *args, **kwargs: registered)
    monkeypatch.setattr(run_locks, "lock_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(common, "CONFIG", config)
    monkeypatch.setattr(common, "DATA", tmp_path / "data")
    for filename in ("fred_series.json", "cftc_markets.json"):
        (config / filename).write_text("{}")
    source = next(
        item
        for item in source_status.load_sources(common.ROOT)
        if item["id"] == "eia_930_gas_generation"
    )
    command = scheduler.Scheduler.command(
        SimpleNamespace(python="python"), "daily", [source]
    )
    assert command[3:] == [
        "--only=eia/generation.py",
        f"--stage={ENERGY}",
        f"--stage={CURRENT_SNAPSHOT}",
        "--scope=EIA",
    ]
    tier = focus(DAILY, source["jobs"], source["stages"], source["catalog"])
    run = TierRun(tier)
    run.started_at = "2026-02-01T04:00:00Z"
    start = datetime(2026, 1, 31, tzinfo=timezone.utc)

    def write(name, column, values):
        definition = definitions[name]
        path_io.atomic_write_csv(
            pd.DataFrame(
                [
                    {
                        column: period,
                        "value": value,
                        "series": definition["series_id"],
                        "units": definition["expected_unit"],
                        "first_seen_at": run.started_at,
                    }
                    for period, value in values
                ]
            ),
            common.DATA / f"clean/eia/{name}.csv",
        )

    hours = [
        (start + timedelta(hours=i)).isoformat(timespec="hours")[:13]
        for i in range(1, 25)
    ]
    write(weekly, "period", [("2026-01-30", 3000)])
    write(monthly, "period", [("2026-01", 10000)])

    def step(spec, *, args=(), **kwargs):
        if spec.script == "eia/generation.py":
            write(eia930.DATASET, "hour_ending_utc", [(hour, 2) for hour in hours])
        elif spec.script == ENERGY:
            assert "--no-collect" in args
            assert args[args.index("--scope-source") + 1] == "EIA"
            assert not energy_sync.sync(
                tmp_path, only_sources=["EIA"], collect_sources=[]
            )
        elif spec.script == CURRENT_SNAPSHOT:
            # A newer clean capture is invisible until the next publication.
            write(
                eia930.DATASET,
                "hour_ending_utc",
                [(hours[-1], 999), ("2026-02-01T01", 1000)],
            )
            runpy.run_module(
                "backend.analytics.asof.current_trading_snapshot", run_name="__main__"
            )
        else:
            pytest.fail(f"Unexpected scheduled step: {spec.script}")
        completed.append(spec.script)
        return 0

    completed = []
    monkeypatch.setattr(run, "run", step)
    run.run_collection()
    run.run_stages()
    assert completed == ["eia/generation.py", ENERGY, CURRENT_SNAPSHOT]
    with Catalog(tmp_path).at() as view:
        generation_id = view.provider_series("EIA", [eia930.SERIES])[0]["id"]
        payload, item = view.history(generation_id)
        now = start + timedelta(days=1, hours=2)
        assert item["frequency"] == "hourly"
        assert len(payload["points"]) == 24
        latest = payload["points"][-1]
        assert latest["date"] == "2026-02-01T00:00:00+00:00"
        daily = gas_fundamentals.generation_history(
            eia930.published_hours(view, now), now
        )
        assert (daily[-1]["date"], daily[-1]["value"]) == ("2026-01-31", 48)
        assert latest["raw_sha256"]
        result = path_io.read_dataset_csv(
            common.DATA / "asof/oil_current_snapshot.csv"
        ).set_index("series")
        hourly = result.loc[eia930.SERIES]
        assert hourly["value"] == latest["value"] == 2
        assert hourly["observation_hour_ending_utc"] == latest["date"]
        assert hourly["catalog_generation"] == view.generation
        assert hourly["catalog_input_sha256"] == latest["raw_sha256"]
        assert hourly["catalog_available_at"] == latest["recorded_at"]
        assert pd.isna(hourly["release_state"])
        assert result.loc[cfg[weekly]["series_id"], "observation_date"] == "2026-01-30"
        assert result.loc[cfg[monthly]["series_id"], "observation_date"] == "2026-01-01"


@pytest.mark.parametrize(
    ("energy_status", "expected"),
    [("ok", "ok"), ("failed", "failed"), ("skipped", "failed")],
)
def test_scheduler_requires_generation_publication(
    energy_status, expected, tmp_path, monkeypatch
):
    source = next(
        item
        for item in source_status.load_sources(common.ROOT)
        if item["id"] == "eia_930_gas_generation"
    )
    now = datetime(2026, 2, 1, 4, tzinfo=timezone.utc)
    started = now.isoformat()
    steps = dict.fromkeys(["eia/generation.py", CURRENT_SNAPSHOT], "ok")
    steps[ENERGY] = energy_status
    state = {"sources": {}, "runs": []}
    monkeypatch.setattr(source_status, "load_sources", lambda root: [source])
    runs = scheduler.Scheduler(tmp_path, launcher=object(), maintenance=False)
    runs.state.update(state)
    monkeypatch.setattr(scheduler, "record_job_history", lambda *args: None)
    monkeypatch.setattr(
        scheduler,
        "read_json",
        lambda *args: {
            "step_details": {
                step: {"started_at": started, "status": status}
                for step, status in steps.items()
            }
        },
    )
    runs.finish(
        "daily",
        {
            "started_at": started,
            "sources": [source["id"]],
        },
        0,
        now,
    )
    assert runs.state["sources"][source["id"]]["last_result"] == expected
