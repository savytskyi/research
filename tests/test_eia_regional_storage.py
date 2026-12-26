"""Existing regional observations keep their original availability during relabeling."""

import json
from pathlib import Path

import pandas as pd
import pytest

from backend.orchestration.run_status import DEFER_HEALTH_ENV
from backend.collectors.eia.gas_weekly import repair_regional_storage
from backend.storage import datasets, for_root


@pytest.mark.integration
def test_repair_uses_publisher_codes_and_keeps_first_seen(tmp_path):
    cfg = json.loads((Path(__file__).parents[1] / "config/eia_series.json").read_text())
    suffixes = ("south_central", "mountain", "pacific")
    keys = [f"clean.eia.us_working_gas_storage_{name}_weekly" for name in suffixes]
    storage = for_root(tmp_path)
    for position, (key, wrong_code) in enumerate(
        zip(keys, ("R35", "R33", "R34"), strict=True)
    ):
        datasets.write(
            storage,
            key,
            pd.DataFrame(
                [
                    {
                        "period": "2026-07-10",
                        "series": f"NW2_EPG0_SWO_{wrong_code}_BCF",
                        "value": 100 + position,
                        "first_seen_at": "2026-07-19T15:50:23+00:00",
                    }
                ]
            ),
        )

    repair_regional_storage(tmp_path, cfg)
    repair_regional_storage(tmp_path, cfg)
    for key, code, value in zip(
        keys, ("R33", "R34", "R35"), (101, 102, 100), strict=True
    ):
        row = datasets.read(storage, key).iloc[0]
        assert row["series"] == f"NW2_EPG0_SWO_{code}_BCF"
        assert row["value"] == value
        assert row["first_seen_at"] == "2026-07-19T15:50:23+00:00"


@pytest.mark.e2e
def test_weekly_storage_repairs_and_republishes_all_regions(tmp_path, monkeypatch):
    from datetime import date, datetime, timedelta, timezone
    from types import SimpleNamespace

    from backend.analytics.assessment import gas_fundamentals
    from backend.collectors.eia import _sync, gas_weekly, sync_all_eia
    from backend.storage import system
    from backend.common.seasonal_dates import shift_year
    from backend.markets.energy.catalog import Catalog
    from backend.markets.energy.sync import publish_weekly_gas_storage

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    cfg = json.loads((Path(__file__).parents[1] / "config/eia_series.json").read_text())
    weekly = {
        name: definition
        for name, definition in cfg.items()
        if definition.get("release_schedule") == "eia_wngsr"
    }
    (config_dir / "eia_series.json").write_text(json.dumps(weekly))
    for module in (sync_all_eia, _sync):
        monkeypatch.setattr(module, "CONFIG", config_dir)
    monkeypatch.setattr(gas_weekly, "ROOT", tmp_path)
    monkeypatch.setattr(system, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(_sync, "DATA", tmp_path / "data")
    monkeypatch.setattr(
        _sync,
        "settings",
        lambda: {"eia_revision_days": 400, "request_timeout_seconds": 10},
    )
    monkeypatch.setenv("EIA_API_KEY", "fixture-key")

    expected = {
        "east": (31, 915, 904),
        "midwest": (32, 1104, 1085),
        "mountain": (34, 259, 256),
        "pacific": (35, 299, 297),
        "south_central": (33, 1257, 1269),
        "lower_48": (48, 3834, 3811),
    }
    legacy = {
        "mountain": "south_central",
        "pacific": "mountain",
        "south_central": "pacific",
    }
    latest = date(2026, 12, 4)
    previous = latest - timedelta(weeks=1)
    first_seen = "2026-12-10T16:00:02+00:00"

    def name(region):
        return (
            "us_working_gas_storage_"
            + ("" if region == "lower_48" else region + "_")
            + "weekly"
        )

    rows_by_code = {}
    old_config = {}
    for region, (code, before, current) in expected.items():
        series = f"NW2_EPG0_SWO_R{code}_BCF"
        # Include five seasonally aligned peer observations as well as an old week.
        values = {date(2010, 1, 1): before}
        for year in range(1, 6):
            target = shift_year(latest, year)
            friday = target + timedelta(days=(4 - target.weekday() + 3) % 7 - 3)
            values[friday] = before
        values.update({previous: before, latest: current})
        rows_by_code[series] = [
            {
                "period": str(day),
                "series": series,
                "series-description": region,
                "units": "BCF",
                "value": value,
                "first_seen_at": first_seen,
            }
            for day, value in values.items()
        ]

    storage = for_root(tmp_path)
    with storage.write("fundamentals"):
        for region in expected:
            dataset = name(region)
            code = expected[legacy.get(region, region)][0]
            series = f"NW2_EPG0_SWO_R{code}_BCF"
            old_config[dataset] = {**weekly[dataset], "series_id": series}
            rows = rows_by_code[series]
            if region in ("east", "midwest"):
                rows = rows[:-1]
            datasets.write(storage, "clean.eia." + dataset, pd.DataFrame(rows))
    old_generation = publish_weekly_gas_storage(tmp_path, old_config)["generation"]

    # East and Midwest stayed current in clean storage after the last catalog run.
    with storage.write("fundamentals"):
        for region in ("east", "midwest"):
            dataset = name(region)
            datasets.write(
                storage,
                "clean.eia." + dataset,
                pd.DataFrame(rows_by_code[weekly[dataset]["series_id"]]),
            )
    receipt = (
        tmp_path / "data/raw/eia/us_working_gas_storage_mountain_weekly_latest.json"
    )
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"publisher":"fixture receipt"}')

    calls = []

    def fetch(url, params, api_key, timeout):
        series = params["facets[series][]"]
        calls.append(series)
        assert url.endswith("natural-gas/stor/wkly/data/")
        assert params["start"] == str(latest - timedelta(days=400))
        rows = rows_by_code[series][-2:]
        return SimpleNamespace(url=url), {"response": {"data": rows, "total": "2"}}

    monkeypatch.setattr(_sync, "_fetch_all_pages", fetch)
    assert gas_weekly.main(["--repair-only"]) == 0
    assert calls == []
    assert receipt.read_text() == '{"publisher":"fixture receipt"}'
    assert gas_weekly.main([]) == 0
    assert set(calls) == set(rows_by_code)

    catalog = Catalog(tmp_path)
    with catalog.at(old_generation) as old:
        old_items = {item["dataset"]: item for item in old.items()}
        assert old_items[name("mountain")]["source_series_id"] == "NW2_EPG0_SWO_R33_BCF"
        assert old_items[name("east")]["last_period"] == str(previous)
        assert (
            old.history(old_items[name("mountain")]["id"])[0]["points"][-1]["value"]
            == 1269
        )

    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    score = {
        row["key"]: row for row in gas_fundamentals.load(tmp_path, now)["indicators"]
    }
    with catalog.at() as view:
        items = {item["source_series_id"]: item for item in view.items()}
        assert len(view.series_ids()) == len(items) == 6
        for region, (code, before, current) in expected.items():
            series = f"NW2_EPG0_SWO_R{code}_BCF"
            item = items[series]
            assert item["scope"] == region
            assert item["title"] == weekly[name(region)]["description"]
            assert item["first_date"] == "2010-01-01"
            assert item["last_period"] == str(latest)
            assert item["observations"] == 8
            points = view.history(item["id"])[0]["points"]
            assert points[-1]["value"] == current
            assert points[-1]["value"] - points[-2]["value"] == current - before
            frame = datasets.read(storage, "clean.eia." + name(region))
            assert frame["first_seen_at"].tolist() == [first_seen] * 8
            if region != "lower_48":
                assert score[region]["current"]["value"] == current
                assert score[region]["current"]["baseline"] == before
    assert score["pace"]["current"]["value"] == -23 / 7
    assert (
        sum(value for region, (_, _, value) in expected.items() if region != "lower_48")
        == 3811
    )


@pytest.mark.integration
def test_partial_storage_refresh_publishes_values_zero_and_only_explicit_withdrawals(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from backend.collectors.eia import _sync
    from backend.storage import system
    from backend.markets.energy.catalog import Catalog
    from backend.markets.energy.sync import publish_weekly_gas_storage

    config = Path(__file__).parents[1] / "config/eia_series.json"
    name = "us_working_gas_storage_east_weekly"
    cfg = json.loads(config.read_text())[name]
    dataset = "clean.eia." + name
    storage = for_root(tmp_path)
    monkeypatch.setattr(_sync, "DATA", tmp_path / "data")
    monkeypatch.setattr(system, "LOGS", tmp_path / "logs")
    monkeypatch.setenv("EIA_API_KEY", "fixture")
    periods = [
        "2025-11-28",
        "2025-12-05",
        "2025-12-12",
        "2025-12-19",
        "2025-12-26",
        "2026-01-02",
        "2026-01-09",
    ]

    def refresh(values):
        rows = [
            {
                "period": period,
                "series": cfg["series_id"],
                "units": "BCF",
                "series-description": cfg["description"],
                "value": value,
            }
            for period, value in values.items()
        ]
        monkeypatch.setattr(
            _sync,
            "_fetch_all_pages",
            lambda url, *_: (SimpleNamespace(url=url), {"response": {"data": rows}}),
        )
        _sync.sync_eia(name, config_path=config)

    def publish():
        return publish_weekly_gas_storage(tmp_path, {name: cfg})["generation"]

    def points(generation):
        with Catalog(tmp_path).at(generation) as view:
            [item] = view.items()
            history, _ = view.history(item["id"])
            return {point["date"]: point["value"] for point in history["points"]}

    refresh(dict(zip(periods, [100, 200, 300, 400, 500])))
    original = datasets.read(storage, dataset).set_index("period")
    before = publish()
    refresh(
        dict(zip(periods, [None, "201", "broken", "withdrawn", "Infinity", 0, "W"]))
    )
    after = publish()
    retained = datasets.read(storage, dataset).set_index("period")
    assert (
        retained.loc[periods[:5], "first_seen_at"].tolist()
        == original["first_seen_at"].tolist()
    )
    assert retained.at[periods[3], "source_status"] == "withdrawn"
    assert periods[-1] not in retained.index
    assert list(points(before).values()) == [100, 200, 300, 400, 500]
    assert points(after) == dict(zip(periods, [100, 201, 300])) | {
        periods[4]: 500,
        periods[5]: 0,
    }
    assert b'"withdrawn"' in next(
        p.read_bytes()
        for p in (tmp_path / "data/raw/eia/snapshots").glob("*.bin")
        if b'"broken"' in p.read_bytes()
    )

    refresh({periods[3]: 401})
    restored = datasets.read(storage, dataset).set_index("period")
    assert (
        restored.at[periods[3], "first_seen_at"]
        == original.at[periods[3], "first_seen_at"]
    )
    assert points(publish())[periods[3]] == 401
    with pytest.raises(RuntimeError, match="no numeric values"):
        refresh({periods[0]: "malformed only"})
    assert any(
        b'"malformed only"' in p.read_bytes()
        for p in (tmp_path / "data/raw/eia/snapshots").glob("*.bin")
    )
    assert (
        datasets.read(storage, dataset).set_index("period").at[periods[0], "value"]
        == 100
    )


@pytest.mark.e2e
@pytest.mark.timeout(600)
@pytest.mark.parametrize(
    "failed_name",
    ["us_working_gas_storage_weekly", "us_working_gas_storage_east_weekly"],
)
def test_weekly_storage_partial_publication_and_retry(
    sync_runtime_root, monkeypatch, failed_name
):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from backend.analytics.assessment import gas_fundamentals
    from backend.collectors.eia import gas_weekly
    from backend.collectors.weather.supplemental import published_gas_comparison
    from backend.markets.energy import gas_storage, generation, sync
    from backend.markets.energy.catalog import Catalog

    from backend.orchestration import runner, tiers
    from backend.common.job_module import job_module
    from backend.orchestration.scheduler import Scheduler

    tmp_path = sync_runtime_root
    national = gas_storage.NATIONAL
    regional = "us_working_gas_storage_east_weekly"
    configured = {
        name: cfg
        for name, cfg in gas_storage.definitions(tmp_path).items()
        if name in {national, regional}
    }
    success_name = next(name for name in configured if name != failed_name)
    previous, current, recovery = "2026-11-27", "2026-12-04", "2026-12-11"
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    catalog = Catalog(tmp_path)
    monkeypatch.setattr(gas_fundamentals, "bar_spread", lambda *_: ([], None))
    monkeypatch.setattr(generation, "_code_version", lambda _: "fixture")

    def update(name, periods):
        cfg = configured[name]
        datasets.write(
            for_root(tmp_path),
            "clean.eia." + name,
            pd.DataFrame(
                [
                    dict(
                        period=day,
                        value=100 + index,
                        series=cfg["series_id"],
                        units="BCF",
                    )
                    for index, day in enumerate(periods)
                ]
            ),
        )

    for name in configured:
        update(name, [previous])
    sync.publish_weekly_gas_storage(tmp_path, configured)
    monkeypatch.setattr(gas_weekly, "ROOT", tmp_path)
    monkeypatch.setattr(gas_weekly, "definitions", lambda root: configured)
    monkeypatch.setattr(
        gas_weekly, "sync_series", lambda selected: {failed_name: "publisher outage"}
    )

    def assert_visible(expected):
        with catalog.at() as view:
            storage = gas_storage.published(view, configured)
            score = gas_fundamentals.load(tmp_path, now)
            indicators = {p["key"]: p for p in score["indicators"]}
            assert score["energy_generation"] == view.generation
            comparison = published_gas_comparison(view)
            assert comparison["generation"] == view.generation
            assert comparison["points"][-1]["date"] == expected[national]
            for name, key in [(national, "storage"), (regional, "east")]:
                assert storage[name]["points"][-1]["date"] == expected[name]
                assert indicators[key]["current"]["date"] == expected[name]
            return (
                view.generation,
                gas_storage.incomplete(storage),
                view.info["revision_cutoff"],
            )

    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    data_sources = json.loads(
        (Path(__file__).parents[1] / "config/data_sources.json").read_text()
    )
    data_sources["sources"] = [
        source for source in data_sources["sources"] if source["id"] == "eia_gas_weekly"
    ]
    (config / "data_sources.json").write_text(json.dumps(data_sources))
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setenv("SR_SYNC_STATUS_PATH", str(tmp_path / "state/sync_status.json"))
    monkeypatch.setenv(DEFER_HEALTH_ENV, "1")
    executed = []

    def execute(command, timeout, env):
        module = command[2]
        executed.append(module)
        if module == job_module("eia/gas_weekly.py"):
            update(success_name, [previous, current])
            return gas_weekly.main(command[3:]), False, []
        return 0, False, []

    def launch(command, _log):
        code = runner.cli(tiers.FAST, argv=command[3:])
        return SimpleNamespace(pid=800001, poll=lambda: code)

    monkeypatch.setattr(runner, "execute", execute)
    scheduler = Scheduler(
        tmp_path, clock=lambda: now, launcher=launch, maintenance=False
    )
    assert [s["id"] for s in scheduler.tick()["fast"]] == ["eia_gas_weekly"]
    scheduler.reap(now)
    assert job_module("eia/gas_weekly.py") in executed
    assert scheduler.state["sources"]["eia_gas_weekly"]["last_result"] == "failed"
    expected = {failed_name: previous, success_name: current}
    _, incomplete, cutoff = assert_visible(expected)
    assert incomplete == [failed_name]
    assert gas_weekly.main([]) == 1
    assert assert_visible(expected)[1:] == (incomplete, cutoff)

    update(success_name, [previous, current, recovery])
    published = catalog.latest()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise RuntimeError("publication interrupted")

        patch.setattr(sync, "publish", fail)
        with pytest.raises(RuntimeError, match="publication interrupted"):
            gas_weekly.main([])
    assert assert_visible(expected)[0] == published

    assert gas_weekly.main([]) == 1
    expected[success_name] = recovery
    assert assert_visible(expected)[1] == [failed_name]
    update(failed_name, [previous, current, recovery])
    monkeypatch.setattr(gas_weekly, "sync_series", lambda selected: {})
    assert gas_weekly.main([]) == 0
    expected[failed_name] = recovery
    assert assert_visible(expected)[1] == []
