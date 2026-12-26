from datetime import date, datetime, timedelta

import pytest

from backend.analytics.asof import wngsr_archive as archive
from backend.analytics.events.store import EventStore
from backend.analytics.quantlab import analog_features, api, data
from backend.markets.energy.db import Database

TABLE = """
<table><tr><th>Stocks billion cubic feet (Bcf)</th></tr>
<tr><td>Region</td><td>{current}</td><td>2025-12-05</td><td>change</td></tr>
<tr><td>East</td><td>797</td><td>845 <span>R</span></td><td>-48</td></tr>
<tr><td>Total</td><td>3,579</td><td>3,746</td><td>-167</td></tr>
</table>
"""


def update(current="2025-12-12", prose=""):
    return f"""
    <strong>Release date:</strong> December 18, 2025
    <h4><a id="jm-storage"></a>Storage</h4>{prose}
    <div id="tabs-storage-2">{TABLE.format(current=current)}</div>
    """


def test_index_handles_publisher_whitespace_in_archive_link():
    issues = archive.update_issues(
        '<a href="/naturalgas/weekly/archivenew_ngwu/2019/12_19\n  ">Issue</a>'
    )
    assert issues["2019-12-19"] == archive.WEEKLY + "archivenew_ngwu/2019/12_19/"


def test_update_preserves_numeric_tokens_and_published_changes():
    period, values = archive.update_edition(update(), "2025-12-18")
    assert period == "2025-12-12"
    assert ("lower48", "level", "3,579", 3579) in values
    assert ("east", "prior", "845", 845) in values
    assert ("east", "change", "-48", -48) in values


def test_updated_table_rejected_and_contemporaneous_prose_still_usable():
    stale = "2026-01-09"
    with pytest.raises(ValueError, match="No matching"):
        archive.update_edition(update(stale), "2025-12-18")
    prose = (
        "<p>Net withdrawals from storage totaled 167 Bcf for the week ending December 12. "
        "Working natural gas stocks totaled 3,579 Bcf, which is 32 Bcf more than the five-year average.</p>"
    )
    _, values = archive.update_edition(update(stale, prose), "2025-12-18")
    assert {row[:2] for row in values} == {
        ("lower48", field) for field in ("level", "change", "deviation")
    }
    with pytest.raises(ValueError, match="conflicts"):
        archive.update_edition(update(prose=prose.replace("167", "168")), "2025-12-18")


def test_supplement_verifies_dates_and_seasonal_deviation():
    prose = """<ul><li>Net withdrawals from storage totaled 24 Bcf for the week ending November 27.</li>
    <li>Working natural gas stocks totaled 3,834 Bcf as of Friday, November 27, 2026, according
    to EIA estimates. Stocks were 96 Bcf (3%) more than the five-year average.</li></ul>"""
    period, values = archive.supplement_edition(
        prose, "2026-12-03", {"release-date": "December 3, 2026"}
    )
    assert period == "2026-11-27"
    assert ("lower48", "deviation", "96", 96) in values
    assert ("lower48", "change", "-24", -24) in values
    with pytest.raises(ValueError, match="observation date"):
        archive.supplement_edition(
            prose.replace("27, 2026", "27, 2025"),
            "2026-12-03",
            {"release-date": "December 3, 2026"},
        )


def test_holiday_friday_reports_previous_week():
    assert archive.storage_period(date(2026, 11, 13)) == date(2026, 11, 6)


@pytest.mark.integration
def test_archived_gas_reaches_strict_release_and_analog_studies(tmp_path, monkeypatch):
    db = Database(tmp_path)
    day = "2025-12-18"
    period, values = archive.update_edition(update(), day)
    values.append(("lower48", "deviation", "32", 32))
    evidence = dict(
        first_seen_at="2026-12-13T00:00:00+00:00", raw_path="raw.bin", raw_sha256="hash"
    )
    staged = list(archive.vintage_rows(day, period, values, evidence, "weekly_update"))
    late = list(
        archive.vintage_rows(
            "2025-12-24",
            "2025-12-19",
            [("lower48", "prior", "3572", 3572)],
            evidence,
            "weekly_update",
        )
    )
    assert archive._insert_vintages(db, staged + late) == len(staged) + 1
    assert archive._insert_vintages(db, staged) == 0
    monkeypatch.setattr(data, "eia_rows", lambda *_: [])
    releases = data.eia_releases(tmp_path, "gas", False)
    assert [(row["date"], row["actual"], row["verified"]) for row in releases] == [
        (day, -167, True)
    ]
    assert releases[0]["edition"]["fields"]["level"]["value"] == 3579
    assert releases[0]["edition"]["retrieved_at"] == evidence["first_seen_at"]
    assert archive.changed_comparators(archive.editions(tmp_path))[0]["value"] == 3572
    features = analog_features.inventory_features(
        releases, "NG", ["inventory", "seasonal"], day, day
    )
    assert features["seasonal"][period]["value"] == 32


@pytest.mark.integration
@pytest.mark.parametrize(
    ("day", "label", "reference", "previous", "instant", "total", "prior"),
    [
        (
            "2025-12-29",
            "December 29, 2025",
            "2025-12-19",
            "2025-12-12",
            "2025-12-29T17:00:00+00:00",
            3413,
            3579,
        ),
        (
            "2025-12-31",
            "December 31, 2025",
            "2025-12-26",
            "2025-12-19",
            "2025-12-31T17:00:00+00:00",
            3375,
            3413,
        ),
        (
            "2026-11-25",
            "November 25, 2026",
            "2026-11-20",
            "2026-11-13",
            "2026-11-25T17:00:00+00:00",
            3858,
            3874,
        ),
    ],
)
def test_holiday_publication_reaches_strict_studies_and_freshness(
    tmp_path, monkeypatch, day, label, reference, previous, instant, total, prior
):
    from types import SimpleNamespace
    from backend.analytics.assessment.gas_fundamentals import storage_reading
    from backend.analytics.events.eia_wpsr import schedule
    from backend.common.publisher_calendar import wngsr_calendar
    from backend.common.release_schedule import release_status
    from backend.orchestration.schedule import next_release
    from backend.orchestration.source_status import load_sources

    current_day = date.fromisoformat(reference)
    ref_label = current_day.strftime("%B %d, %Y")
    table = TABLE.format(current=reference).replace("2025-12-05", previous)
    table = table.replace("3,579", f"{total:,}").replace("3,746", f"{prior:,}")
    # Replacing the two cells independently also covers the prior of 3,579.
    table = table.replace("-167", str(total - prior))
    report_table = table.replace("<table>", '<table class="simpletablengs">')
    report = f"<h2>for week ending {ref_label} | Released: {label}</h2>{report_table}"
    companion = f'<h2>Release date: {label}</h2><div id="tabs-storage-2">{table}</div>'
    supplement = (
        f"<ul><li>Net withdrawals from storage totaled {prior - total} Bcf for "
        f"the week ending {ref_label}.</li><li>Working natural gas stocks totaled "
        f"{total:,} Bcf as of Friday, {ref_label}, according to EIA estimates.</li></ul>"
    )
    assert archive.update_edition(companion, day)[0] == reference
    assert (
        archive.supplement_edition(supplement, day, {"release-date": label})[0]
        == reference
    )
    monkeypatch.setattr(
        archive, "get", lambda *_args, **_kw: SimpleNamespace(content=report.encode())
    )
    monkeypatch.setattr(archive, "utc_now", lambda: "2026-12-13T21:00:00+00:00")
    archive.sync(tmp_path, None, None, apply=True, current=True)
    monkeypatch.setattr(data, "eia_rows", lambda *_: [])
    [release] = data.eia_releases(tmp_path, "gas", False)
    assert (release["period"], release["date"], release["actual"]) == (
        reference,
        day,
        total - prior,
    )
    evidence = release["edition"]
    assert evidence["retrieved_at"] == "2026-12-13T21:00:00+00:00"
    assert (tmp_path / evidence["raw_path"]).read_bytes() == report.encode()
    before = str(date.fromisoformat(day) - timedelta(days=1))
    assert (
        analog_features.inventory_features(
            [release], "NG", ["inventory"], before, before
        )["inventory"]
        == {}
    )
    assert (
        reference
        in analog_features.inventory_features([release], "NG", ["inventory"], day, day)[
            "inventory"
        ]
    )

    expected = datetime.fromisoformat(instant)
    assert schedule(wngsr_calendar(), current_day) == (expected, "override")
    source = next(s for s in load_sources() if s["id"] == "eia_gas_weekly")
    assert next_release(source["schedule"], expected - timedelta(seconds=1)) == expected
    assert release_status("eia_wngsr", previous, expected)["expected_at"] == instant
    levels = {date.fromisoformat(previous): prior}
    for clock, state in (
        (expected - timedelta(seconds=1), "current"),
        (expected, "awaiting"),
    ):
        result = storage_reading("storage", "Storage", levels, clock, headline=True)
        assert result["release_state"] == state


@pytest.mark.integration
def test_analog_keeps_separate_publication_dates_for_change_and_seasonal(
    tmp_path, monkeypatch
):
    db = Database(tmp_path)
    evidence = dict(
        first_seen_at="2025-01-11T00:00:00Z", raw_path="raw.bin", raw_sha256="hash"
    )
    period, anchor, later = "2025-01-03", "2025-01-08", "2025-01-09"
    change = list(
        archive.vintage_rows(
            anchor,
            period,
            [("lower48", "change", "11", 11)],
            evidence,
            "report",
        )
    )
    deviation = list(
        archive.vintage_rows(
            later,
            period,
            [("lower48", "deviation", "222", 222)],
            evidence,
            "weekly_update",
        )
    )
    archive._insert_vintages(db, change + deviation)
    monkeypatch.setattr(data, "eia_rows", lambda *_: [])
    releases = data.eia_releases(tmp_path, "gas", False)
    assert releases[0]["date"] == anchor
    assert releases[0]["edition"]["fields"]["deviation"]["publication_date"] == later
    assert analog_features.inventory_features(
        releases, "NG", ["inventory", "seasonal"], anchor, later
    ) == {
        "inventory": {
            period: analog_features.point(period, anchor, 11, "Archived EIA edition")
        },
        "seasonal": {},
    }
    pair = list(
        archive.vintage_rows(
            anchor,
            period,
            [("lower48", "level", "1200", 1200), ("lower48", "average", "1100", 1100)],
            evidence,
            "report",
        )
    )
    archive._insert_vintages(db, pair)
    releases = data.eia_releases(tmp_path, "gas", False)
    result = analog_features.inventory_features(
        releases, "NG", ["seasonal"], anchor, later
    )["seasonal"][period]
    assert (result["available"], result["value"]) == (anchor, 100)


@pytest.mark.integration
def test_ng_analog_requires_level_evidence_at_each_release_cutoff(tmp_path):
    db = Database(tmp_path)
    anchor = date(2025, 3, 7)

    def add(period, lag, **fields):
        published = str(period + timedelta(days=lag))
        evidence = dict(
            first_seen_at=published + "T22:00:00Z",
            raw_path="fixture.bin",
            raw_sha256=str(period) + published,
        )
        rows = archive.vintage_rows(
            published,
            str(period),
            [("lower48", key, str(value), value) for key, value in fields.items()],
            evidence,
            "report" if lag == 6 else "weekly_update",
        )
        archive._insert_vintages(db, list(rows))

    for year in range(2020, 2025):
        day = anchor.replace(year=year)
        friday = day + timedelta(days=(4 - day.weekday() + 3) % 7 - 3)
        add(friday, 6, level=2000, change=10)
    # The two targets align to different March 2023 Fridays.
    add(date(2023, 3, 3), 6, level=2000, change=10)
    for week in range(8, 0, -1):
        add(
            anchor - timedelta(weeks=week),
            6,
            change=-10 * week,
            level=2000,
            deviation=-week,
        )
    add(anchor, 6, change=100)

    earlier = dict(
        study="analogs",
        market="NG",
        features="inventory,seasonal",
        start="2025-01-01",
        end="2025-03-13",
        target_date="2025-03-13",
    )
    before = api.run(tmp_path, earlier, "study")
    assert before["target"] is None
    assert before["target_feature_gaps"] == {
        "seasonal": "No verified stock level and seasonal comparison"
    }
    assert before["feature_coverage"]["seasonal"]["available"] == 8

    # The next year's verified event capture needs the missing March 2025 level
    # for its five-year comparison.
    store = EventStore(tmp_path / "events.sqlite3")
    captured = datetime.fromisoformat("2026-03-12T14:30:00+00:00")
    event = store.ensure_event("eia_wngsr", "2026-03-06", captured, "rule", captured)
    store.attach_release(
        event,
        {"gas_storage_change": {"actual": 100, "level": 2100}},
        captured,
        first_seen_at="2026-03-12T14:30:00Z",
    )
    later = dict(earlier, end="2026-03-12", target_date="2026-03-12")
    assert api.run(tmp_path, later, "study")["target"] is None

    add(anchor, 7, level=2100, change=100)
    assert api.run(tmp_path, earlier, "study") == before
    for params in (earlier, later):
        artifact = api.run(tmp_path, params, "save")
        assert artifact["result"] == api.run(tmp_path, params, "study")
        assert api.run(tmp_path, {"id": artifact["id"]}, "replay")["replay"]["matches"]

    target = api.run(tmp_path, later, "study")["target"]
    assert target["features"]["seasonal"] == {
        "period": "2026-03-06",
        "available": "2026-03-12",
        "basis": "Captured first release",
        "value": 80,
        "history": 8,
        "percentile": 100,
    }

    add(anchor, 6, level=2100)
    target = api.run(tmp_path, earlier, "study")["target"]
    assert target["features"]["seasonal"] == {
        "period": "2025-03-07",
        "available": "2025-03-13",
        "basis": "Archived EIA edition",
        "value": 100,
        "history": 8,
        "percentile": 100,
    }
