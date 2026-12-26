from datetime import datetime
import json

import pytest

from backend.analytics.events.api import run
from backend.analytics.events.reactions import macro


def utc(value):
    return datetime.fromisoformat(value + "+00:00")


def test_windows_require_completed_post_release_bars():
    anchor = utc("2026-12-09T19:00")
    targets = macro.minute_targets(anchor, utc("2026-12-09T19:30"), minutes=15)
    assert targets == {
        "ref": utc("2026-12-09T18:45"),
        "t+15": anchor,
        "t+30": utc("2026-12-09T19:15"),
    }
    assert (
        macro.minute_targets(
            utc("2026-12-09T19:07"), utc("2026-12-09T20:10"), minutes=15
        )
        == {}
    )


def test_intraday_realized_volatility_requires_every_intervening_bar():
    anchor = utc("2026-12-09T19:00")
    plan = macro.minute_targets(anchor, utc("2026-12-09T19:30"), minutes=15)
    prices = {plan["ref"]: 100.0, plan["t+15"]: 103.0, plan["t+30"]: 99.0}
    assert macro.intraday_volatility(plan, prices.get, 15)["t+30"] == pytest.approx(
        (3**2 + (400 / 103) ** 2) ** 0.5
    )
    for signed in (0.0, -37.63):
        prices[plan["t+15"]] = signed
        assert macro.intraday_volatility(plan, prices.get, 15) == {}
    prices.pop(plan["t+15"])
    assert macro.intraday_volatility(plan, prices.get, 15) == {}


def test_surprise_rejects_revisions_and_forecasts_after_publication():
    row = dict(
        actual=4.2,
        actual_basis="Publisher first release",
        time_precision="timestamp",
        actual_available_at="2026-12-04T13:30:00+00:00",
        surprise=0.2,
        scheduled_at="2026-12-04T13:30:00+00:00",
        forecast=dict(
            value=4.0,
            captured_at="2026-12-04T13:29:00+00:00",
            scheduled_at="2026-12-04T13:30:00+00:00",
        ),
    )
    assert macro.release_metric(row, utc("2026-12-04T13:30"))["surprise_abs"] == 0.2
    assert macro.release_metric(row, utc("2026-12-04T13:29"))["surprise_abs"] is None
    assert (
        macro.release_metric(dict(row, actual_basis="Revised"), None)["actual"] is None
    )


def test_macro_study_reuses_aggregates_and_reports_coverage(tmp_path, monkeypatch):
    folder = tmp_path / "data/clean/macro_calendar"
    folder.mkdir(parents=True)
    rows = [
        dict(
            event="us-cpi",
            date=f"2026-0{month}-15",
            publisher_timezone="America/New_York",
            source_url="https://www.bls.gov",
            scheduled_at=f"2026-0{month}-15T13:30:00+00:00",
        )
        for month in range(1, 7)
    ]
    rows.append(dict(rows[-1], event="us-core-cpi"))
    (folder / "current.json").write_text(json.dumps({"releases": rows}))

    def futures(_, __, events):
        for index, event in enumerate(events.values()):
            macro.record(event, "cl_m1", {"ref": 100, "d0": 101 + index}, "daily", "CL")
            macro.record(event, "ng_m1", {"ref": 100, "d0": 102 + index}, "daily", "NG")

    monkeypatch.setattr(macro.MacroDataset, "load_futures", futures)
    now = utc("2026-12-11T10:00")
    raw = {
        "type": "us-cpi",
        "horizon": "d0",
        "measure": "pct",
        "date_from": "2026-02-01",
    }
    result = run(
        "study", raw, db_path=folder.parent.parent.parent / "events.duckdb", now=now
    )
    assert result["summary"]["n"] == 5
    assert result["summary"]["median"] == 4.0
    assert result["baseline"]["n"] == 6
    comparison = next(
        cell
        for cell in result["grid"]
        if cell["instrument"] == "ng_m1" and cell["horizon"] == "d0"
    )
    assert comparison["paired"]["market"]["median"] == 5.0
    assert result["events"][0]["overlaps"] == ["Core Consumer Price Index"]
    assert result["events"][0]["anchor_basis"] == "release_date"
    assert result["events"][0]["chart"][0]["point"] == "ref"
