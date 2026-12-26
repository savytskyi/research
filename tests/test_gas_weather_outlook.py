from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.analytics.assessment import gas_weather
from backend.collectors.weather.gfs_features import DIRECTORY, cycle_id

INIT = datetime(2026, 12, 12, tzinfo=timezone.utc)
BASELINE = dict(temperature=55, hdd=10, cdd=1)


def write_edition(root, offset, hdd, cdd, *, first_day=1, **overrides):
    initialized = INIT + timedelta(hours=offset)
    available = initialized + timedelta(hours=5)
    edition = dict(
        initialized_at=initialized.isoformat(),
        available_at=available.isoformat(),
        availability_quality="nodd_cycle_objects",
        weights_known_at="2026-06-27T00:00:00+00:00",
        normal_known_at="2021-06-01T00:00:00+00:00",
        methodology={"version": 1},
        regions={
            "us": [
                dict(
                    date=str(INIT.date() + timedelta(days=day)),
                    values=dict(temperature=55, hdd=hdd, cdd=cdd),
                    normal=BASELINE,
                )
                for day in range(first_day, first_day + 14)
            ]
        },
    )
    directory = root / DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{cycle_id(initialized)}.json").write_text(
        json.dumps(edition | overrides)
    )


def readings(root, offset):
    return {
        row["key"]: row
        for row in gas_weather.readings(root, INIT + timedelta(hours=offset))
    }


def test_only_seven_day_anomaly_scores_and_revision_uses_same_valid_dates(tmp_path):
    write_edition(tmp_path, 0, 10, 1)
    write_edition(tmp_path, 6, 11, 2, first_day=2)
    result = readings(tmp_path, 11)

    seven = result["gfs_7d"]["current"]
    assert (seven["value"], seven["baseline"], seven["deviation"]) == (91, 77, 14)
    assert (seven["score"], seven["contribution"]) == (70, 20)
    assert seven["targets"] == ["2026-12-14 to 2026-12-20"]
    assert result["gfs_14d"]["current"]["deviation"] == 28
    assert result["gfs_7d_revision"]["current"]["value"] == 14
    assert result["gfs_14d_revision"]["current"]["value"] is None
    assert all(
        row["current"]["contribution"] is None
        for key, row in result.items()
        if key != "gfs_7d"
    )
    assert [row["score"] for row in result["gfs_7d"]["history"]] == [50, 70]


@pytest.mark.parametrize(
    "overrides",
    [
        {"availability_quality": "archive_copy_only"},
        {"available_at": "2026-12-12T12:00:00+00:00"},
        {"weights_known_at": "2026-12-14T00:00:00+00:00"},
        {"normal_known_at": "2026-12-14T00:00:00+00:00"},
    ],
)
def test_ineligible_editions_cannot_replace_current(tmp_path, overrides):
    write_edition(tmp_path, 0, 5, 0)
    write_edition(tmp_path, 6, 25, 0, **overrides)
    result = readings(tmp_path, 11)
    assert result["gfs_7d"]["current"]["score"] == 0
    assert len(result["gfs_7d"]["history"]) == 1


def test_cycle_gap_and_expired_current_leave_history_available(tmp_path):
    write_edition(tmp_path, 0, 10, 1)
    write_edition(tmp_path, 12, 16, 1)
    result = readings(tmp_path, 36)
    assert result["gfs_7d"]["stale"]
    assert result["gfs_7d"]["current"]["score"] is None
    assert result["gfs_7d"]["history"][-1]["score"] == 100
    assert result["gfs_7d_revision"]["current"]["value"] is None


def test_no_forecast_editions_report_unavailable(tmp_path):
    assert all(
        row["current"] is None and not row["history"] and row["reason"]
        for row in readings(tmp_path, 0).values()
    )
