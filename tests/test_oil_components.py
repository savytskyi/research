from datetime import date, datetime, timedelta, timezone

import pytest

from backend.analytics.assessment import oil_components as oil


def test_weekly_trends_use_original_edition_cutoffs_and_keep_live_separate():
    first = date(2024, 1, 5)
    weeks = [first + timedelta(weeks=i) for i in range(66)]
    rows = [(str(day), str(day + timedelta(days=5)), 10) for day in weeks]
    rows[-1] = (*rows[-1][:2], 14)
    now = weeks[-1] + timedelta(days=7)
    components = oil.weekly_components(
        {"WCRFPUS2": rows, "WRPUPUS2": rows}, {}, str(now)
    )
    production, consumption = components[:2]
    assert production["current"]["value"] == 1
    assert production["current"]["score"] == 0
    assert consumption["current"]["score"] == 100
    assert production["history"][-1]["contribution"] == -50

    # A prior week's delayed edition can't enter that report's eight-week window.
    rows[-2] = (rows[-2][0], str(now), 100)
    production = oil.weekly_components({"WCRFPUS2": rows}, {}, str(now))[0]
    assert production["current"]["score"] is None
    live = {str(day): 10 for day in weeks}
    same_week = oil.weekly_components({"WCRFPUS2": rows}, {"WCRFPUS2": live}, str(now))[
        0
    ]
    assert same_week["current"]["score"] == 50
    assert same_week["current"]["edition"] is None
    assert same_week["history"][-1]["score"] is None
    live[str(now)] = 6
    current = oil.weekly_components(
        {"WCRFPUS2": rows}, {"WCRFPUS2": live}, str(now + timedelta(days=6))
    )[0]
    assert current["current"]["score"] == 100
    assert current["current"]["edition"] is None
    assert current["history"][-1]["date"] == str(weeks[-1])


def test_flow_requires_both_legs_from_the_same_edition():
    first = date(2026, 1, 2)
    weeks = [first + timedelta(weeks=i) for i in range(8)]
    exports = [
        (str(d), str(d + timedelta(days=5)), 4 + (i >= 4)) for i, d in enumerate(weeks)
    ]
    imports = [(d, published, 6) for d, published, _ in exports]
    archive = {"WCREXUS2": exports, "WCRIMUS2": imports}
    assert oil.weekly_components(archive, {}, "2026-03-01")[-1]["current"]["value"] == 1
    imports[-1] = (imports[-1][0], str(weeks[-1] + timedelta(days=6)), 6)
    assert (
        oil.weekly_components(archive, {}, "2026-03-01")[-1]["current"]["value"] is None
    )


def forecast(vintage, supply, demand):
    targets = ("2027-01", "2027-02", "2027-03")
    return dict(
        vintage=vintage,
        series={code: {"definition": code, "unit": "mb/d"} for code in oil.WORLD},
        curves={
            code: [
                dict(period=t, value=v, status="estimate_forecast")
                for t, v in zip(targets, values)
            ]
            for code, values in zip(oil.WORLD, (supply, demand))
        },
    )


def test_steo_aligns_target_months_definitions_and_status():
    current = forecast("2026-12", [101, 102, 101], [100, 100, 100])
    previous = forecast("2026-11", [102] * 3, [100] * 3)
    level, revision, targets = oil._steo_values(current, previous)
    assert targets == ["2027-01", "2027-02", "2027-03"]
    assert level == pytest.approx((31 + 56 + 31) / 90)
    assert revision == pytest.approx(-62 / 90)
    previous["series"]["patc_world"]["definition"] = "different"
    assert oil._steo_values(current, previous)[1] is None
    current["curves"]["papr_world"][2]["status"] = "historical"
    assert oil._steo_values(current, previous)[:2] == (None, None)


def test_cftc_history_uses_capture_day_without_backdating_bulk_history():
    captured = "2026-12-10T18:00:00Z"
    first_report = date(2024, 12, 3)
    reports = [str(first_report + timedelta(weeks=i)) for i in range(54)]
    events = [(captured, 0, day, 10) for day in reports]
    events += [(captured, 1, day, 100) for day in reports]
    events += [
        ("2026-12-11T18:00:00Z", 0, "2026-12-08", 25),
        ("2026-12-11T18:00:00Z", 1, "2026-12-08", 100),
    ]
    now = datetime(2026, 12, 11, 23, tzinfo=timezone.utc)
    history = oil.positioning_history(events, now)
    assert [(p["date"], p["report"], p["score"]) for p in history] == [
        ("2026-12-10", reports[-1], 50)
    ]
    later = oil.positioning_history(events, now + timedelta(days=1))
    assert later[-1]["date"] == "2026-12-11"
    assert later[-1]["contribution"] == 50


def test_curve_uses_captured_adjacent_contracts_and_direct_settlements(
    monkeypatch, tmp_path
):
    class Pricing:
        def __init__(self, _):
            pass

        def contracts(self):
            return dict(
                synchronizationSeconds=60,
                snapshots=[
                    {
                        "observed_at": "2026-12-10T19:30:00Z",
                        "trading_date": "2026-12-10",
                        "price_type": "settlement",
                        "provenance": {
                            "products": {
                                "CL": {
                                    "quality": "settlement",
                                    "capturedAt": "2026-12-11T02:00:00Z",
                                }
                            }
                        },
                        "contracts": [
                            dict(
                                product="CL",
                                contract_id=f"CL{i}",
                                delivery_month=month,
                                price=price,
                                price_at="2026-12-10T19:30:00Z",
                            )
                            for i, month, price in [
                                (1, "2026-12", 65),
                                (2, "2027-01", 64),
                            ]
                        ],
                    }
                ],
            )

    monkeypatch.setattr(oil, "Pricing", Pricing)
    before = datetime(2026, 12, 11, 1, tzinfo=timezone.utc)
    assert oil.curve_component(tmp_path, before)["current"] is None
    result = oil.curve_component(tmp_path, before + timedelta(hours=2))
    assert result["current"]["score"] == 75
    assert result["history"][-1]["legs"] == ["CL1", "CL2"]
