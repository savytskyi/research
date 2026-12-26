from datetime import date, datetime, timedelta, timezone

from types import SimpleNamespace

import pytest

from backend.analytics.assessment import gas_fundamentals as gas
from backend.collectors.eia import _sync as eia_sync
from backend.storage.path_io import read_dataset_csv
from backend.markets.energy import eia930


def test_storage_score_and_weekly_pace_use_seasonal_peers():
    last = date(2026, 12, 4)
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    values = {last - timedelta(weeks=n): 3500 for n in range(1, 320)}
    values[last] = 3430

    row = gas.storage_reading("storage", "National", values, now, headline=True)
    actual = row["current"]
    assert row["release_state"] == "current"
    assert (actual["score"], actual["contribution"]) == (100, 50)
    assert (actual["baseline"], actual["deviation"], actual["sample"]) == (
        3500,
        -70,
        25,
    )

    context = gas.storage_reading("pace", "Pace", values, now, pace=True)
    assert context["current"]["value"] == -10
    assert context["current"]["deviation"] == -10
    assert context["current"]["contribution"] is None
    del values[last - timedelta(weeks=1)]
    assert (
        gas.storage_reading("pace", "Pace", values, now, pace=True)["current"]["value"]
        is None
    )


def test_trade_calculation_requires_all_same_month_inputs():
    this, before, today = date(2026, 9, 1), date(2025, 9, 1), date(2026, 12, 1)
    monthly = {
        "gas_lng_exports": {this: 15, before: 12},
        "gas_pipeline_exports": {this: 10, before: 9},
        "gas_pipeline_imports": {this: 5, before: 4},
    }
    reading = gas.monthly_reading(
        "trade", "Trade", gas.TRADE, monthly, today, direction=1
    )
    assert reading["current"]["level"] == 20
    assert reading["current"]["value"] == 3
    assert reading["current"]["score"] is None
    del monthly["gas_pipeline_imports"][this]
    reading = gas.monthly_reading(
        "trade", "Trade", gas.TRADE, monthly, today, direction=1
    )
    assert reading["current"]["date"] == str(this)
    assert reading["current"]["value"] is None
    assert (
        reading["current"]["reason"] == "Incomplete month: 1 of 3 input series missing"
    )


def test_monthly_scores_rank_previous_changes_and_reverse_production():
    today = date(2026, 12, 5)
    days = [
        date(year, month, 1)
        for year in range(2020, 2027)
        for month in range(1, 13)
        if date(year, month, 1) < today.replace(day=1)
    ]
    levels = dict.fromkeys(days, 10)
    levels[days[-1]] = 5
    output = gas.monthly_reading(
        "production", "Production", {"dry": 1}, {"dry": levels}, today, direction=-1
    )
    assert output["current"]["sample"] == 36
    assert output["current"]["score"] == 100
    assert output["current"]["contribution"] == 50


def generation_row(hour, value):
    return {
        "hour_ending_utc": hour.strftime("%Y-%m-%dT%H"),
        "value": value,
        "series": eia930.SERIES,
        "units": eia930.UNIT,
    }


def test_generation_requires_a_complete_utc_day_with_distinct_hours():
    start = datetime(2026, 12, 4, tzinfo=timezone.utc)
    rows = [generation_row(start + timedelta(hours=hour), 2) for hour in range(1, 25)]
    now = start + timedelta(days=1, hours=2)
    assert gas.generation_history(eia930.observations(rows, now), now)[0]["value"] == 48
    incomplete = gas.generation_history(
        eia930.observations([*rows[1:], rows[-1]], now), now
    )[0]
    assert (incomplete["sample"], incomplete["value"]) == (23, None)

    bad_unit = dict(rows[0], units="Bcf/d")
    bad_series = dict(rows[0], series="EIA930.PJM.NG.H")
    bad_hour = dict(rows[0], hour_ending_utc="2026-12-04T24")
    revised = [
        *rows,
        dict(rows[1], value=5),
        dict(rows[1], value=""),
        bad_unit,
        bad_series,
        bad_hour,
    ]
    later = [
        generation_row(start + timedelta(days=2, hours=hour), 0) for hour in (1, 2, 3)
    ]
    cutoff = start + timedelta(days=2, hours=2)
    result = eia930.summarize([*revised, *later], cutoff)
    assert result["daily"] == [
        dict(date="2026-12-04", value=51, observedHours=24, priorYear=None),
        dict(date="2026-12-05", value=None, observedHours=0, priorYear=None),
        dict(date="2026-12-06", value=None, observedHours=2, priorYear=None),
    ]
    assert result["latest"]["date"] == "2026-12-06T02:00:00+00:00"
    assert result["latest"]["value"] == 0
    assert result["hourly"][-3]["value"] is None
    assert [
        point["value"]
        for point in gas.generation_history(
            eia930.observations([*revised, *later], cutoff), cutoff
        )
    ] == [51, None]


def test_generation_windows_and_seasonality_match_reference_values():
    end = datetime(2026, 8, 12, 6, tzinfo=timezone.utc)
    now = end + timedelta(hours=31)
    # 22/24 and 152/168 qualify. At 151/168 the 7-day average and YoY are suppressed.
    current = [
        generation_row(end - timedelta(hours=i), 120)
        for i in range(168)
        if i not in (1, 2) and i < 154
    ]
    prior_end = end - timedelta(days=364)
    prior = [generation_row(prior_end - timedelta(hours=i), 100) for i in range(168)]
    history = [
        generation_row(end - timedelta(weeks=52 * year - week), 100 + week)
        for year in range(1, 6)
        for week in range(-3, 4)
    ]
    result = eia930.summarize([*history, *prior, *current], now)["latest"]
    assert result["ageHours"] == 31
    assert result["windows"] == {
        "24h": dict(average=120, observedHours=22, expectedHours=24),
        "7d": dict(average=120, observedHours=152, expectedHours=168),
        "30d": dict(average=None, observedHours=152, expectedHours=720),
    }
    assert result["priorYearWindow"]["observedHours"] == 168
    assert result["yoy"] == pytest.approx(20)
    assert result["seasonal"]["baseline"] == 100
    assert result["seasonal"]["anomaly"] == pytest.approx(20 / 1.4826)
    hours = eia930.observations(history, now)
    assert eia930.seasonal_comparison(hours, end)["baseline"] == 100
    assert eia930.seasonal_comparison(hours, end)["anomaly"] is None
    undercovered = eia930.summarize([*history, *prior, *current[:-1]], now)["latest"]
    assert undercovered["windows"]["7d"]["average"] is None
    assert undercovered["yoy"] is None


@pytest.mark.integration
def test_eia930_collector_retains_observed_hour_when_overlap_is_missing(
    tmp_path, monkeypatch
):
    from backend.common.paths import CHECKOUT

    config = CHECKOUT / "config/eia_series.json"
    monkeypatch.setattr(eia_sync, "DATA", tmp_path / "data")
    monkeypatch.setattr(eia_sync, "append_run_log", lambda *args: None)
    monkeypatch.setenv("EIA_API_KEY", "fixture")
    name = eia930.DATASET

    def sync(values):
        rows = [
            {
                "period": f"2026-08-12T{index:02}",
                "value": value,
                "respondent": "US48",
                "fueltype": "NG",
                "value-units": eia930.UNIT,
            }
            for index, value in enumerate(values)
        ]
        response = SimpleNamespace(
            url="https://api.eia.gov/v2/electricity/rto/fuel-type-data/data/"
        )
        monkeypatch.setattr(
            eia_sync,
            "_fetch_all_pages",
            lambda *args: (response, {"response": {"data": rows}}),
        )
        eia_sync.sync_eia(name, config_path=config)
        return read_dataset_csv(tmp_path / f"data/clean/eia/{name}.csv")

    clock = iter(f"2026-08-12T0{hour}:00:00+00:00" for hour in range(3, 6))
    monkeypatch.setattr("backend.common.common.utc_now", lambda: next(clock))
    first = sync([20, 30])
    revised = sync([None, 0, None])
    assert revised["value"].tolist() == [20, 0]
    assert first["first_seen_at"].tolist() == revised["first_seen_at"].tolist()
    # Hour 00 is unchanged; hour 01 was revised to 0 after it was first collected.
    assert revised["revision_first_seen_at"].tolist() == [
        "2026-08-12T03:00:00+00:00",
        "2026-08-12T04:00:00+00:00",
    ]
    assert sync([None, 30])["value"].tolist() == [20, 30]


def edition(issue, production):
    return {
        "vintage": issue,
        "series": {
            code: {"unit": "Bcf/d", "table": "5atab", "definition": code}
            for code in gas.STEO_LEGS
        },
        "curves": {
            code: [
                {
                    "period": f"2027-{month:02d}",
                    "status": "estimate_forecast",
                    "value": (production + month if code == "ngprpus" else 10),
                }
                for month in range(1, 4)
            ]
            for code in gas.STEO_LEGS
        },
    }


def test_forecast_revision_aligns_targets_and_semantics():
    new = edition("2026-12", 25)
    old = edition("2026-11", 29)
    level, revision, targets = gas.gas_forecast(new, old)
    assert targets == ["2027-01", "2027-02", "2027-03"]
    assert level == pytest.approx((6 * 31 + 7 * 28 + 8 * 31) / 90)
    assert revision == pytest.approx(-4)
    old["series"]["ngprpus"]["definition"] = "changed"
    assert gas.gas_forecast(new, old)[1] is None
    new["curves"]["ngexpus_pipe"][0]["status"] = "historical"
    assert gas.gas_forecast(new, old)[:2] == (None, None)


def test_monthly_observation_follows_the_eia_release_window():
    september = date(2026, 9, 1)
    levels = {date(2025, 9, 1): 10, september: 11}
    for clock, expected in (
        ("2026-12-13T15:00:00+00:00", "current"),
        ("2027-01-01T05:00:00+00:00", "awaiting"),
        ("2027-01-03T05:00:00+00:00", "overdue"),
    ):
        now = datetime.fromisoformat(clock)
        reading = gas.monthly_reading(
            "production",
            "Production",
            {"dry": 1},
            {"dry": levels},
            now.date(),
            direction=-1,
            now=now,
        )
        assert reading["current"]["date"] == str(september)
        assert reading["release_state"] == expected


@pytest.mark.integration
def test_monthly_publication_is_shared_and_never_promotes_an_older_score(tmp_path):
    from backend.markets.energy import gas_monthly
    from backend.markets.energy.catalog import Catalog
    from backend.markets.energy.generation import publish
    from backend.markets.energy.store import Store
    from backend.orchestration.publication_status import monthly_gas
    from storage_seed import seed_text

    now = datetime(2026, 6, 15, tzinfo=timezone.utc)
    configured = gas_monthly.core(gas_monthly.definitions(tmp_path))
    registered = {dataset.name: dataset for dataset in gas_monthly.datasets(tmp_path)}
    path = tmp_path / "data/clean/eia"
    missing = "gas_pipeline_imports"
    store = Store(tmp_path)

    def ingest(name, complete):
        dataset = registered[name]
        cfg = configured[name]
        periods = [
            f"{year}-{month:02}"
            for year in range(2021, 2027)
            for month in range(1, 13)
            if (year, month) <= (2026, 4)
        ]
        rows = ["period,series,units,value"]
        for period in periods:
            value = (
                ""
                if name == missing and period == "2026-04" and not complete
                else "29000"
            )
            rows.append(f"{period},{cfg['series_id']},MMCF,{value}")
        seed_text(path / f"{name}.csv", "\n".join(rows) + "\n")
        assert store.ingest("EIA", name, dataset.loader, tmp_path / dataset.path)

    for name in configured:
        ingest(name, complete=False)
    publish(store, log=lambda *_: None)
    with Catalog(tmp_path).at() as view:
        dry = gas_monthly.series(configured["gas_dry_production"])
        history, item = view.history(dry.id)
        leap = next(
            point for point in history["points"] if point["date"] == "2024-02-01"
        )
        assert leap["value"] == pytest.approx(1)
        assert (item["unit"], leap["original_unit"], leap["original_value"]) == (
            "bcf/d",
            "MMCF",
            29000,
        )
        assert item["next_release_expected_at"] == "2026-08-01T04:00:00+00:00"
        assert Catalog(tmp_path).search_charts(["n9070us2"], 3)[0]["id"] == dry.id
        assert len(
            view.provider_series(
                "EIA", [cfg["series_id"] for cfg in configured.values()]
            )
        ) == len(configured)
    status = monthly_gas(tmp_path, now)
    assert (status["latest"], status["complete_through"], status["missing"]) == (
        "2026-04-01",
        "2026-03-01",
        ["Pipeline imports"],
    )
    readings = {
        reading["key"]: reading for reading in gas.load(tmp_path, now)["indicators"]
    }
    trade = readings["trade"]
    assert trade["history"][-2]["score"] is not None
    assert (trade["current"]["date"], trade["current"]["score"]) == ("2026-04-01", None)
    assert trade["current"]["reason"] == "Incomplete month: 1 of 3 input series missing"
    assert readings["production"]["current"]["level"] == pytest.approx(29 / 30)

    ingest(missing, complete=True)
    assert monthly_gas(tmp_path, now)["missing"] == ["Pipeline imports"]
    publish(store, log=lambda *_: None)
    assert monthly_gas(tmp_path, now)["complete_through"] == "2026-04-01"
    trade = next(
        reading
        for reading in gas.load(tmp_path, now)["indicators"]
        if reading["key"] == "trade"
    )
    assert trade["current"]["score"] == 50
    assert trade["current"]["level"] == pytest.approx(29 / 30)
    store.close()
