from datetime import date, datetime, timedelta
import json
from pathlib import Path

import pandas as pd
import pytest

from backend.common import cot
from backend.common.release_schedule import release_status
from backend.orchestration.schedule import next_release
from backend.analytics.positioning_model.features import projected_dates
from backend.analytics.positioning_research.features import cross_market, window_starts
from backend.analytics.trading_signals.metrics import positioning_changes


@pytest.mark.parametrize(
    "source,position,following,publication",
    [
        ("cftc_cot", "2026-12-01", "2026-12-08", "2026-12-11T20:30Z"),
        ("cftc_cot", "2026-12-08", "2026-12-14", "2026-12-16T20:30Z"),
        ("cftc_cot", "2026-12-14", "2026-12-16", "2026-12-18T20:30Z"),
        ("cftc_cot", "2026-12-21", "2026-12-28", "2026-12-30T20:30Z"),
        ("cftc_cot", "2026-12-28", "2026-12-30", "2027-01-04T20:30Z"),
        ("cftc_cot", "2027-06-14", "2027-06-16", "2027-06-21T19:30Z"),
        ("cftc_cot", "2027-12-27", "2027-12-29", "2028-01-03T20:30Z"),
        ("ice_cot", "2026-12-08", "2026-12-15", "2026-12-18T18:30Z"),
        ("ice_cot", "2026-12-15", "2026-12-22", "2026-12-28T12:00Z"),
        ("ice_cot", "2026-12-22", "2026-12-29", "2027-01-04T12:00Z"),
    ],
)
def test_calendar(source, position, following, publication):
    sources = json.loads(
        (Path(__file__).parents[1] / "config/data_sources.json").read_text()
    )["sources"]
    at = datetime.fromisoformat(publication)
    status = release_status(source, position, at)
    assert status["next_observation"] == following
    assert datetime.fromisoformat(status["expected_at"]) == at
    for s in sources:
        if (
            s["id"] == source
            or source == "cftc_cot"
            and s["id"] in {"cftc_cot_combined", "cftc_fx"}
        ):
            assert next_release(s["schedule"], at - timedelta(seconds=1)) == at
            if following == "2027-12-29":
                assert next_release(s["schedule"], at - timedelta(days=4)) == at


def test_final_is_not_last_visible():
    dates = [
        "2026-12-08",
        "2026-12-14",
        "2026-12-16",
        "2026-12-21",
        "2026-12-28",
        "2027-01-06",
    ]
    rows = [dict(date=d, net=i) for i, d in enumerate(dates)]
    assert cot.weekly_rows(rows[:2]) == rows[:1]
    assert cot.weekly_rows(rows[:2], live=True) == rows[:2]
    assert cot.weekly_rows(rows) == [rows[i] for i in [0, 2, 3, 5]]
    assert cot.missing_positions(dates) == ["2026-12-30", "2027-01-04"]
    assert projected_dates(dates[0], dates[-1]) == [
        "2026-12-16",
        "2026-12-21",
        "2026-12-30",
        "2027-01-06",
    ]
    assert positioning_changes(cot.weekly_rows(rows))["w1"] is None
    assert positioning_changes(cot.weekly_rows(rows[:3]))["w1"] == 2
    assert positioning_changes(rows[:2])["w1"] is None


def test_calendar_rolling_and_historical_equivalence():
    dates = (
        pd.date_range(end="2026-12-08", periods=160, freq="W-TUE")
        .strftime("%Y-%m-%d")
        .tolist()
    )
    values = pd.Series(range(160), dtype=float)
    window = values.rolling(156, min_periods=52)
    old = (values - window.mean()) / window.std()
    out = pd.DataFrame(
        dict(
            observation_date=dates + ["2026-12-14", "2026-12-16", "2026-12-30"],
            managed_money_net=list(values) + [99999, 160, 162],
        )
    )
    cot.weekly_stats(out, False)
    pd.testing.assert_series_equal(
        out.managed_money_net_z3y[:160], old, check_names=False
    )
    assert out.managed_money_net_z3y.iloc[-2] == pytest.approx(old.iloc[-1])
    assert pd.isna(out.managed_money_net_wow_change.iloc[-3])
    assert out.managed_money_net_wow_change.iloc[-2] == 1
    assert pd.isna(out.managed_money_net_wow_change.iloc[-1])
    assert list(window_starts(dates + ["2026-12-16", "2026-12-30"]))[-1] == 7


def test_different_market_dates():
    w, b = "2026-12-16", "2026-12-15"
    assert cross_market(
        {w: {"mm.z": 2}}, {b: {"mm.z": 1}}, [dict(date=w)], [dict(date=b)]
    )[w] == (1, None)
    assert cot.scheduled(date.fromisoformat(w)) > cot.scheduled(
        date.fromisoformat(b), True
    )


@pytest.mark.parametrize(
    "sid,due,previous,expected",
    [
        ("cftc_cot", "2026-12-18T21:00Z", "2026-12-14", "2026-12-16"),
        ("cftc_cot_combined", "2026-12-18T21:00Z", "2026-12-14", "2026-12-16"),
        ("cftc_fx", "2027-01-06T21:00Z", "2026-12-30", "2027-01-04"),
        ("ice_cot", "2027-01-04T13:00Z", "2026-12-22", "2026-12-29"),
    ],
)
def test_scheduler_retries_stale_download(sid, due, previous, expected):
    from backend.orchestration.source_status import load_sources, evaluate

    source = next(s for s in load_sources(Path(__file__).parents[1]) if s["id"] == sid)
    now = datetime.fromisoformat(due)

    def status(latest):
        return evaluate(source, now, latest=latest, last_success=now)

    assert status(previous)["expected_from"] == expected
    assert not status(previous)["received"]
    assert status(expected)["received"]


def test_energy_summary_uses_reporting_weeks():
    from backend.markets.energy.analytics import summary

    points = [
        {"date": d, "value": v}
        for d, v in [
            ("2026-12-08", 12),
            ("2026-12-14", 17),
            ("2026-12-16", 21),
            ("2026-12-21", 23),
            ("2027-01-06", 33),
        ]
    ]
    assert summary(points[:2], "weekly", cot=True)["previous_change"] is None
    assert summary(points[:3], "weekly", cot=True)["previous_change"] == 9
    assert summary(points[:4], "weekly", cot=True)["previous_change"] == 2
    assert summary(points, "weekly", cot=True)["previous_change"] is None
