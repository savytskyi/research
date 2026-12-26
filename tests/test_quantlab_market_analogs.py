from datetime import date, timedelta

import pytest

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.quantlab import analog_features, api, data, market_analogs, saved


def dates(n):
    return [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(n)]


def fixture_inputs(days, releases):
    observations = []
    inventory = {}
    curve = []
    for i, index in enumerate(releases):
        day = days[index]
        observations.append(dict(date=day, period=day))
        inventory[day] = analog_features.point(day, day, i, "EIA")
        curve.append(analog_features.point(days[index - 1], days[index - 1], i, "IBKR"))
    return dict(
        releases=observations,
        inventory={"inventory": inventory},
        market={"curve": curve},
    )


def test_feature_ranks_use_earlier_distinct_observations_and_verify_availability():
    days = dates(100)
    inputs = fixture_inputs(days, range(1, 99, 7))
    keys = ["inventory", "curve"]
    day = days[57]
    rows = list(market_analogs.feature_rows(inputs, keys, day, day))
    assert rows[0]["features"]["curve"]["history"] == 8
    assert rows[0]["features"]["curve"]["percentile"] == 100

    # A revision fetched on the target day cannot enter the target market state.
    inputs["market"]["curve"][8]["available"] = day
    inputs["market"]["curve"][9]["value"] = -1000
    target = list(market_analogs.feature_rows(inputs, keys, day, day))[0]
    assert "curve" not in target["features"]
    assert target["features"]["inventory"]["percentile"] == 100


def test_feature_rank_includes_the_1095_day_boundary():
    target = date(2023, 2, 28)
    recent = [str(target - timedelta(days=7 * i)) for i in range(7, 0, -1)]
    days = ["2020-02-27", "2020-02-28", "2020-02-29", *recent, str(target)]
    inputs = fixture_inputs(days, range(1, len(days)))
    day = str(target)

    row = next(market_analogs.feature_rows(inputs, ["inventory"], day, day))
    assert row["features"]["inventory"]["history"] == 8
    assert row["features"]["inventory"]["percentile"] == 100

    del inputs["inventory"]["inventory"]["2020-02-29"]
    row = next(market_analogs.feature_rows(inputs, ["inventory"], day, day))
    assert row["features"]["inventory"]["history"] == 7
    assert row["features"]["inventory"]["percentile"] is None


@pytest.mark.integration
def test_positioning_correction_respects_each_release_cutoff(tmp_path):
    from backend.analytics.trading_signals.store import Store

    store = Store(tmp_path)
    period = "2026-11-03"
    for day, value in (("2026-11-06", 200), ("2026-11-12", 250)):
        captured_at = day + "T21:00:00Z"
        snapshot = dict(
            mode="live",
            captured_at=captured_at,
            metrics={
                "pos.mm_net": dict(period=period, value=value, source_status="current")
            },
            providers={},
        )
        evaluation = dict(
            mode="live",
            evaluated_at=captured_at,
            engine_version="test",
            result_digest="fixture",
            summary={},
            results=[],
        )
        store.record({}, "fixture", snapshot, {}, evaluation)

    releases = ["2026-11-06", "2026-11-12", "2026-11-13"]
    inputs = dict(
        releases=[dict(date=day, period=day) for day in releases],
        market={
            "positioning": analog_features.positioning_points(
                tmp_path, period, releases[-1]
            )
        },
    )
    rows = list(
        market_analogs.feature_rows(inputs, ["positioning"], releases[0], releases[-1])
    )
    assert "positioning" not in rows[0]["features"]
    before = rows[1]["features"]["positioning"]
    assert (before["value"], before["available"]) == (200, "2026-11-06")
    after = rows[2]["features"]["positioning"]
    assert (after["value"], after["available"]) == (250, "2026-11-12")


def test_market_analogs_only_use_completed_then_known_paths_and_replay(
    monkeypatch, tmp_path
):
    days = dates(120)
    inputs = fixture_inputs(days, range(1, 113, 7))
    from backend.markets.energy.pit import timestamp

    target = days[99]
    marks = list(days)
    marks[65] = target  # Later vintage inside an otherwise completed path.
    closes = {day: 100 + i for i, day in enumerate(days)}
    prices = data.DatedPrices(
        data.level_series(days, closes),
        [1] * len(days),
        {
            (1, day): [(timestamp(at + "T18:00:00Z"), None, None, None, closes[day])]
            for day, at in zip(days, marks, strict=True)
        },
    )
    monkeypatch.setattr(data, "listed_futures", lambda *_args, **_kwargs: prices)
    monkeypatch.setattr(analog_features, "load", lambda *_: inputs)
    params = dict(
        study="analogs",
        market="NG",
        start=days[50],
        end=days[-1],
        horizon="10",
        features="inventory,curve",
        target_date=target,
        limit="5",
    )
    capture = {}
    result = api.request(tmp_path, params, capture=capture)

    assert result["target"]["date"] == target
    assert result["outcome_cutoff"] == days[98]
    assert [row["date"] for row in result["rows"]] == [days[85], days[78], days[71]]
    assert result["rows"][0]["similarity"] == 100
    assert result["rows"][0]["differences"]["inventory"] == {"raw": -2, "percentile": 0}
    assert result["rows"][0]["path"][-1] == result["rows"][0]["result"]
    assert result["overlap"] == dict(windows=3, episodes=1, nonoverlap=2)
    assert result["eligible_nonoverlap"] == 2
    assert result["distribution"] == [result["summary"]["mean"]]
    assert result["feature_coverage"]["curve"]["last"] == target

    # Replay through canonical JSON ordering, as used in saved artifacts.
    import json

    persisted = json.loads(json.dumps(capture, sort_keys=True))
    assert saved.digest(
        api.request(tmp_path, params, replay=persisted)
    ) == saved.digest(result)


@pytest.mark.parametrize(
    "features", ["", "curve", "curve,curve", "curve,positioning", "curve,unknown"]
)
def test_market_analogs_validate_features(tmp_path, features):
    with pytest.raises(StudyError, match="2 to 4 distinct features"):
        api.request(tmp_path, dict(study="analogs", market="NG", features=features))
