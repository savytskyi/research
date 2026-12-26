from datetime import date, datetime

import pytest

from backend.analytics.asof import wpsr_archive
from backend.analytics.events.store import EventStore
from backend.analytics.quantlab import analogs, data


def observation(day, value):
    return dict(
        period=day,
        date=day,
        actual=value,
        value=value,
        basis="Captured first release",
    )


def test_analogs_use_signed_similarity_and_group_overlapping_windows():
    days = [f"2025-01-{i:02}" for i in range(1, 21)]
    prices = data.level_series(days, {day: 100 + i for i, day in enumerate(days)})
    releases = [
        observation(days[0], -11),
        observation(days[2], -10),
        observation(days[6], 10),
        observation(days[11], -10),
        observation(days[15], -10),
        observation(days[16], -9),
    ]

    result = analogs.study(
        prices,
        releases,
        "gas",
        days[0],
        days[-1],
        5,
        target_date=days[15],
    )

    assert result["target"]["date"] == days[15]
    assert result["outcome_cutoff"] == days[14]
    assert result["candidates"] == 3
    assert [row["date"] for row in result["rows"]] == [days[2], days[0], days[6]]
    assert [row["difference"] for row in result["rows"]] == [0, -1, 20]
    assert [row["episode"] for row in result["rows"]] == [1, 1, 1]
    assert result["overlap"] == {"windows": 3, "episodes": 1, "nonoverlap": 2}
    assert result["summary"]["mean"] == pytest.approx(
        (5 / 103 + 5 / 101 + 5 / 107) * 100 / 3
    )
    assert result["rows"][0]["entry"] == days[3]
    assert result["rows"][0]["exit"] == days[8]


def test_analogs_exclude_target_day_settlement_and_missing_marks():
    days = [f"2025-01-{i:02}" for i in range(1, 13)]
    prices = data.level_series(
        days, {day: 100 + i for i, day in enumerate(days) if i != 3}
    )
    releases = [observation(days[i], 10) for i in [0, 4, 5, 6, 9]]
    result = analogs.study(prices, releases, "gas", days[0], days[-1], 3)
    assert result["target"]["date"] == days[9]
    # The first window crosses a missing mark. The releases at indices 5 and 6
    # would end on or after the target day.
    assert result["candidates"] == 1
    assert [row["date"] for row in result["rows"]] == [days[4]]
    assert (
        analogs.study(
            prices, releases, "gas", days[0], days[-1], 3, target_date=days[8]
        )["target"]
        is None
    )


def test_a_delayed_petroleum_report_is_dated_by_its_edition_not_by_the_rule(
    monkeypatch, tmp_path
):
    def event(period, scheduled):
        return dict(
            reference_period=period, scheduled_at=scheduled, released_at=None,
            schedule_basis="rule", released_basis="collected_late",
        )  # fmt: skip

    # The report for the week ending 2023-11-03 came a week late with the next one.
    rows = [
        event("2023-10-27", "2023-11-01T14:30:00+00:00"),
        event("2023-11-03", "2023-11-08T15:30:00+00:00"),
        event("2023-11-10", "2023-11-15T15:30:00+00:00"),
    ]
    editions = [
        dict(period="2023-10-27", publication_date="2023-11-01", value=420.0),
        dict(period="2023-11-03", publication_date="2023-11-15", value=421.0),
        dict(period="2023-11-10", publication_date="2023-11-15", value=425.0),
    ]
    monkeypatch.setattr(data, "eia_rows", lambda *_: rows)
    monkeypatch.setattr(data.Database, "exists", lambda *_: True)
    monkeypatch.setattr(wpsr_archive, "levels", lambda *_, **kw: editions)
    evidence = {}

    days = [day for day, _ in data.event_dates(tmp_path, "eia_wpsr", source_inputs=evidence)]  # fmt: skip

    assert days == ["2023-11-01", "2023-11-15"]
    assert [row["date"] for row in evidence["eia_wpsr"]] == ["2023-11-01", "2023-11-15"]


def test_crude_observation_keeps_edition_evidence_and_then_known_seasonal_inputs(
    monkeypatch, tmp_path
):
    edition_day = {}
    for year in range(2020, 2027):
        period = date(year, 1, 10).isoformat()
        edition_day[period] = {
            "period": period,
            "publication_date": f"{year}-01-17",
            "value": 410.0 if year == 2025 else 400.0,
            "raw_sha256": str(year) * 16,
        }
    # This prior period wasn't known on the 2025 release day.
    edition_day["2021-01-10"]["publication_date"] = "2025-01-18"
    monkeypatch.setattr(data, "eia_rows", lambda *_: [])
    monkeypatch.setattr(data.Database, "exists", lambda *_: True)
    monkeypatch.setattr(
        wpsr_archive, "levels", lambda *_, **kw: list(edition_day.values())
    )
    evidence = {}

    rows = data.eia_observations(tmp_path, "crude", False, source_inputs=evidence)

    assert [row["period"] for row in rows] == ["2026-01-10"]
    assert rows[0]["seasonal_periods"] == [
        f"{year}-01-10" for year in range(2025, 2020, -1)
    ]
    assert rows[0]["seasonal_average"] == 402
    assert rows[0]["value"] == -2
    assert rows[0]["edition"]["raw_sha256"] == "2026" * 16
    assert [row["actual"] for row in evidence["eia_wpsr"]][-2:] == [410, 400]


@pytest.mark.integration
def test_gas_analogs_use_metric_attachment_cutoff_and_preserve_first_release(
    tmp_path, monkeypatch
):
    from backend.analytics.asof import wngsr_archive

    monkeypatch.setattr(
        wngsr_archive,
        "national_releases",
        lambda _: {
            "2025-01-03": {
                "change": {
                    "publication_date": "2025-01-13",
                    "edition": "companion",
                    "value": -42,
                }
            }
        },
    )
    store = EventStore(tmp_path / "events.sqlite3")
    scheduled = datetime.fromisoformat("2025-01-08T15:30:00+00:00")
    first_seen = "2025-01-09T15:30:00+00:00"
    attached = datetime.fromisoformat("2025-01-10T15:30:00+00:00")
    corrected = datetime.fromisoformat("2025-01-13T15:30:00+00:00")
    event = store.ensure_event("eia_wngsr", "2025-01-03", scheduled, "rule", scheduled)
    store.attach_release(
        event,
        {"gas_storage_change": {"actual": -37}},
        attached,
        first_seen_at=first_seen,
    )
    store.attach_release(event, {"gas_storage_change": {"actual": -42}}, corrected)

    evidence = {}
    observations = data.eia_observations(tmp_path, "gas", False, source_inputs=evidence)

    assert observations[0]["value"] == -37
    assert observations[0]["date"] == "2025-01-10"
    assert evidence["eia_wngsr"][0]["edition"]["event_id"] == event
    assert (
        evidence["eia_wngsr"][0]["edition"]["actual_attached_at"]
        == "2025-01-10T15:30:00Z"
    )
    assert data.eia_signals(tmp_path, "gas", False) == [("2025-01-10", 37)]


def test_crude_levels_before_october_2016_are_not_seasonal_comparators():
    def row(year):
        return dict(period=f"{year}-11-04", date=f"{year}-11-09", actual=float(year))

    rows = [row(year) for year in range(2012, 2022)]
    seasonal = data.seasonal_level(row(2021), rows)
    assert seasonal["periods"] == [f"{year}-11-04" for year in range(2020, 2015, -1)]
    # 2015 and earlier include lease stocks, so four years are not enough.
    assert not data.seasonal_level(row(2020), rows)["available"]
