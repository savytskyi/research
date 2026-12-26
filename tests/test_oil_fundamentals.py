from datetime import date, datetime, timedelta, timezone

import pytest

from backend.analytics.assessment.oil_fundamentals import COMPONENTS, build
from backend.common.seasonal_dates import shift_year

WEEK = date(2026, 12, 4)
RELEASE = "2026-12-09"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
CRUDE, GASOLINE, DISTILLATE = (row[0] for row in COMPONENTS)


def archive(values):
    rows = {}
    for code, last in values.items():
        sample = []
        for year in range(1, 6):
            anchor = shift_year(WEEK, year)
            friday = anchor + timedelta(days=((4 - anchor.weekday() + 3) % 7) - 3)
            for week in range(-2, 3):
                period = friday + timedelta(weeks=week)
                sample.append(
                    (period.isoformat(), (period + timedelta(days=5)).isoformat(), 100)
                )
        if last is not None:
            sample.append((WEEK.isoformat(), RELEASE, last))
        rows[code] = sorted(sample)
    return rows


def test_score_normalizes_stock_levels_and_reconciles_contributions():
    output = build(archive({CRUDE: 80, GASOLINE: 100, DISTILLATE: 120}), {}, NOW)
    snapshot = output["current"]
    assert snapshot["score"] == 62.5
    assert snapshot["coverage"] == 1
    assert snapshot["edition"] == RELEASE
    rows = snapshot["components"]
    assert [r["seasonal_average"] for r in rows] == [100] * 3
    assert [r["seasonal_percentile"] for r in rows] == [0, 50, 100]
    assert [r["sample_size"] for r in rows] == [25] * 3
    assert [r["normalized"] for r in rows] == [100, 50, 0]
    assert [r["contribution"] for r in rows] == [25, 0, -12.5]
    assert output["history"][-1] == {
        "date": WEEK.isoformat(),
        "edition": RELEASE,
        "score": 62.5,
        "coverage": 1,
        "contributions": {CRUDE: 25, GASOLINE: 0, DISTILLATE: -12.5},
    }


@pytest.mark.parametrize(
    "values, coverage, score",
    [
        ({CRUDE: 80, GASOLINE: 120, DISTILLATE: None}, 0.75, 200 / 3),
        ({CRUDE: None, GASOLINE: 80, DISTILLATE: 120}, 0.50, None),
    ],
)
def test_missing_components(values, coverage, score):
    snapshot = build(archive(values), {}, NOW)["current"]
    assert snapshot["coverage"] == coverage
    if score is None:
        assert snapshot["score"] is None
        assert all(r["contribution"] is None for r in snapshot["components"])
    else:
        assert snapshot["score"] == pytest.approx(score)
        assert [r["effective_weight"] for r in snapshot["components"]] == [
            2 / 3,
            1 / 3,
            None,
        ]


def test_publication_day_and_late_baseline_values_do_not_leak():
    rows = archive({CRUDE: 80, GASOLINE: 80, DISTILLATE: 80})
    before_close = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
    assert build(rows, {}, before_close)["current"]["week"] < WEEK.isoformat()
    rows[CRUDE] = [
        (period, "2026-12-10" if i < 6 else published, value)
        for i, (period, published, value) in enumerate(rows[CRUDE])
    ]
    snapshot = build(rows, {}, NOW)["current"]
    assert snapshot["score"] is None
    assert snapshot["components"][0]["sample_size"] == 19


def test_api_can_advance_snapshot_without_rewriting_history():
    rows = archive({CRUDE: 80, GASOLINE: 100, DISTILLATE: 120})
    published = build(rows, {}, NOW)
    new_week = "2026-12-11"
    current = {
        CRUDE: {new_week: 100},
        GASOLINE: {new_week: 100},
        DISTILLATE: {WEEK.isoformat(): 90},
    }
    output = build(rows, current, NOW + timedelta(days=7))
    assert output["history"] == published["history"]
    snapshot = output["current"]
    assert snapshot["week"] == new_week
    assert snapshot["edition"] is None
    assert snapshot["basis"] == "Published EIA API snapshot"
    assert snapshot["coverage"] == 0.75
    assert snapshot["components"][-1]["value"] is None


def test_empty_archive_returns_unavailable():
    output = build({}, {}, NOW)
    assert output["history"] == []
    assert output["current"]["score"] is None
    assert output["current"]["coverage"] == 0
