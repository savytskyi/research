from datetime import datetime, timezone

from backend.markets.macro_market import calendar_sources as sources
from backend.markets.macro_market.sync_calendar import (
    attach_forecasts,
    identity,
    merge_schedules,
    record_forecasts,
    retain,
)


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def test_publisher_timezone_changes_with_dst_and_date_only_stays_date_only():
    winter = sources.row(
        "us-unemployment",
        "2026-03-06",
        "BLS",
        sources.BLS,
        clock="08:30",
        zone="America/New_York",
    )
    summer = sources.row(
        "us-unemployment",
        "2026-03-13",
        "BLS",
        sources.BLS,
        clock="08:30",
        zone="America/New_York",
    )
    assert winter["scheduled_at"] == "2026-03-06T13:30:00+00:00"
    assert summer["scheduled_at"] == "2026-03-13T12:30:00+00:00"
    euro = list(
        sources.eurostat([{"title": "Unemployment", "start": "2026-03-13T11:00Z"}])
    )[0]
    assert euro["date"] == "2026-03-13"
    assert euro["scheduled_at"] is None


def test_rescheduled_future_occurrence_replaced_while_historical_decisions_stay():
    history = sources.row(
        "ca-boc", "2026-03-01", "Bank of Canada", sources.BANKS["ca-boc"], actual=0
    )
    old = sources.row("ca-boc", "2026-03-18", "Bank of Canada", sources.BANKS["ca-boc"])
    replacement = sources.row(
        "ca-boc", "2026-03-19", "Bank of Canada", sources.BANKS["ca-boc"]
    )
    assert retain([history, old], [replacement], utc("2026-03-08")) == [
        history,
        replacement,
    ]


def test_surprise_uses_only_an_exact_pre_release_forecast_with_matching_units():
    release = sources.row(
        "us-unemployment",
        "2026-03-13",
        "BLS",
        sources.BLS,
        clock="08:30",
        zone="America/New_York",
        actual=4.2,
    )
    release.update(value_unit="Percent", reference="2026-02-01")
    forecasts = {}
    item = {
        "country": "US",
        "unit": "%",
        "event": "Unemployment Rate (Feb)",
        "estimate": 4,
        "date": "2026-03-13 12:30:00",
    }
    record_forecasts(
        [release], forecasts, [item], utc("2026-03-13T12:29"), utc("2026-03-13T12:30")
    )
    assert not forecasts
    record_forecasts(
        [release],
        forecasts,
        [dict(item, unit="Index")],
        utc("2026-03-13T12:20"),
        utc("2026-03-13T12:29"),
    )
    assert not forecasts
    record_forecasts(
        [release], forecasts, [item], utc("2026-03-13T12:20"), utc("2026-03-13T12:29")
    )
    assert forecasts[identity(release)]["captured_at"] == "2026-03-13T12:29:00+00:00"
    attach_forecasts([release], forecasts)
    assert release["surprise"] == 0.2


def test_explicit_release_embargo_requires_the_printed_date():
    from datetime import date

    text = "<p>Transmission of material in this release is embargoed until 8:30 a.m. (EDT) Friday, March 13, 2026</p>"
    assert sources.embargo_time(text, date(2026, 3, 13)) == "2026-03-13T12:30:00+00:00"
    assert sources.embargo_time(text, date(2026, 3, 12)) is None
    assert sources.embargo_time("<p>March 13, 2026</p>", date(2026, 3, 13)) is None


def test_fed_uses_statement_time_instead_of_calendar_rule():
    row = sources.row(
        "us-fed",
        "2026-12-09",
        "Federal Reserve",
        sources.BANKS["us-fed"],
        clock="14:00",
        zone="America/New_York",
    )
    statement = "<p>For release at 10:00 a.m.</p><p>target range for the federal funds rate at 3.5 to 3.75 percent.</p>"
    verified = sources.fed_statement(statement, row)
    assert verified["released_at"] == "2026-12-09T15:00:00+00:00"
    assert verified["actual"] == 3.75
    assert "released_at" not in sources.fed_statement(
        "<p>Statement without a time.</p>", row
    )


def test_bea_published_pce_extracts_first_month_over_month_value():
    row = sources.row(
        "us-pce", "2026-10-29", "BEA", sources.BEA, zone="America/New_York"
    )
    page = """<p>EMBARGOED UNTIL RELEASE AT 8:30 a.m. EDT, Thursday, October 29, 2026</p>
    <table><caption>Percent change from preceding month</caption>
    <tr><th>PCE price index</th><td>0.3</td><td>0.5</td></tr></table>"""
    published = sources.bea_published(page, row)
    assert published["released_at"] == "2026-10-29T12:30:00+00:00"
    assert published["actual"] == 0.5
    assert published["actual_basis"] == "Publisher first release"


def test_ecb_archive_uses_policy_announcement_clock_from_2022_transition():
    doc = """<a href="/press/pr/date/2022/html/ecb.mp220609~abc.en.html">Monetary policy decisions</a>
    <a href="/press/pr/date/2022/html/ecb.mp220721~def.en.html">Monetary policy decisions</a>"""
    [row] = sources.ecb_decisions(doc)
    assert row["date"] == "2022-07-21"
    assert row["released_at"] == "2022-07-21T12:15:00+00:00"


def test_calendar_refresh_discards_legacy_actuals_and_uses_verified_editions(
    tmp_path, monkeypatch
):
    import json
    from backend.markets.macro_market import sync_calendar

    base = tmp_path / "data/clean/macro_calendar"
    base.mkdir(parents=True)
    release = sources.row(
        "us-unemployment",
        "2020-03-13",
        "BLS",
        sources.BLS,
        clock="08:30",
        zone="America/New_York",
    )
    first = dict(
        release,
        actual=4.2,
        actual_basis="ALFRED first vintage",
        previous=4.0,
        reference="2020-02-01",
        value_date="2020-02-01",
        value_unit="Percent",
        revisions=[{"date": "2020-04-01", "value": 4.3}],
    )
    (base / "sources.json").write_text(json.dumps({"feeds": {"bls": [release]}}))
    (base / "current.json").write_text(json.dumps({"releases": [first]}))

    def unavailable(*args, **kwargs):
        raise OSError("publisher unavailable")

    def enrich(root, rows, *, now, max_id):
        assert root == tmp_path
        assert "feeds" in json.loads((base / "sources.json").read_text())
        fresh = next(row for row in rows if identity(row) == identity(release))
        fresh.update(
            actual=4.4,
            previous=4.1,
            actual_basis="Publisher first release",
            revisions=[{"date": "2020-05-01", "value": 4.4}],
        )

        archive_only = sources.row(
            "us-gdp",
            "2019-12-20",
            "BEA",
            sources.BEA,
            clock="08:30",
            zone="America/New_York",
        )
        rows.append(
            dict(archive_only, actual=2.1, actual_basis="Publisher first release")
        )

    monkeypatch.setattr(sync_calendar.release_vintages, "enrich", enrich)
    assert sync_calendar.sync(tmp_path, request=unavailable)
    published = json.loads((base / "current.json").read_text())
    row = next(
        row for row in published["releases"] if identity(row) == identity(release)
    )
    assert row["actual"] == 4.4
    assert row["previous"] == 4.1
    assert row["actual_basis"] == "Publisher first release"
    assert row["revisions"] == [{"date": "2020-05-01", "value": 4.4}]
    assert published["sources"]["bls"]["status"] == "error"
    assert published["sources"]["publisher_vintages"]["status"] == "ok"
    gdp = next(
        item
        for item in published["releases"]
        if item["event"] == "us-gdp" and item["date"] == "2019-12-20"
    )
    assert gdp["actual"] == 2.1


def test_attach_forecasts_handles_missing_or_invalid_reference_without_crashing():
    release = sources.row(
        "us-cpi",
        "2026-03-13",
        "BLS",
        sources.BLS,
        clock="08:30",
        zone="America/New_York",
    )
    release.update(actual=3.2, value_unit="Percent", reference="")
    forecasts = {
        identity(release): dict(
            value=3.0,
            captured_at="2026-03-13T12:20:00+00:00",
            scheduled_at=release["scheduled_at"],
            source="FMP",
            reference_month="Feb",
        )
    }
    attach_forecasts([release], forecasts)
    assert release["forecast"] == forecasts[identity(release)]
    assert "surprise" not in release

    release["reference"] = "2026-02-01"
    attach_forecasts([release], forecasts)
    assert release["surprise"] == 0.2


def test_ism_refresh_is_local_and_preserves_schedule_and_report_evidence(
    tmp_path, synthetic_ism_calendar
):
    import json
    from backend.analytics.events.reactions.macro import release_metric, timestamp
    from backend.markets.macro_market import sync_calendar

    operator = synthetic_ism_calendar

    def unavailable(url, **kwargs):
        assert "ismworld.org" not in url and "prnewswire.com" not in url
        raise OSError("Unrelated publisher unavailable")

    # Record requests outside collect(), which catches publisher errors.
    requests = []

    def record(url, **kwargs):
        requests.append(url)
        return unavailable(url, **kwargs)

    def releases():
        path = tmp_path / "data/clean/macro_calendar/current.json"
        return json.loads(path.read_text())

    assert sync_calendar.sync(tmp_path, request=record, schedules_only=True)
    published = releases()
    rows = {
        identity(row): row
        for row in published["releases"]
        if row["event"].startswith("us-ism-")
    }
    assert len(rows) == 48
    assert published["sources"]["ism"]["status"] == "ok"
    assert rows["us-ism-manufacturing/2026-01-05"]["scheduled_at"].endswith(
        "15:00:00+00:00"
    )
    assert rows["us-ism-services/2026-07-06"]["scheduled_at"].endswith("14:00:00+00:00")
    actuals = [row for row in rows.values() if row["actual"] is not None]
    assert len(actuals) == 4
    for row in actuals:
        assert row["release_url"].startswith("https://www.prnewswire.com/")
        metric = release_metric(row, timestamp(row["released_at"]))
        assert metric["actual"] == row["actual"]
        assert metric["expected"] is None

    config = json.loads(operator.read_text())
    config["schedule"]["2027"][0][0] = 6
    operator.write_text(json.dumps(config))
    assert sync_calendar.sync(tmp_path, request=record, schedules_only=True)
    amended = {
        identity(row): row
        for row in releases()["releases"]
        if row["event"].startswith("us-ism-")
    }
    assert "us-ism-manufacturing/2027-01-06" in amended
    assert "us-ism-manufacturing/2027-01-05" not in amended
    assert len(amended) == 48
    assert [row for row in amended.values() if row["actual"] is not None] == actuals
    assert requests and not any(
        "ismworld.org" in url or "prnewswire.com" in url for url in requests
    )


def test_census_release_schedule_replaces_fred_dates():
    from backend.markets.macro_market import calendar_sources as sources, sync_calendar

    url = sources.census_calendar_url(2026)
    html = b"""
    <table><tr><td>Advance Monthly Sales for Retail and Food Services</td>
    <td>December 16, 2026</td><td>8:30 AM</td><td>November 2026</td></tr>
    <tr><td>New Residential Construction (Building Permits, Housing Starts, and Housing Completions)</td>
    <td>Suspended</td><td>8:30 AM</td><td>November 2026</td></tr></table>"""
    rows = list(sources.census_schedule(html, url))
    old = sources.row("us-housing", "2026-12-17", "FRED", "https://example.test")
    assert (
        sync_calendar.merge_schedules({"fred-27": [old], "census-2026": rows}) == rows
    )
    assert len(rows) == 1
    assert rows[0]["scheduled_at"] == "2026-12-16T13:30:00+00:00"
    assert rows[0]["actual"] is None


def test_dol_schedule_uses_publisher_holiday_exception():
    from datetime import datetime, timezone

    from backend.markets.macro_market import calendar_sources as sources

    html = b"""
    <p>The UI Weekly Claims News Release is published each week on Thursday morning at 8:30am EST.</p>
    <table><tr><td>Wednesday, November 25, 2026</td><td>8:30 AM EST</td></tr></table>"""
    rows = list(sources.dol_schedule(html, datetime(2026, 11, 24, tzinfo=timezone.utc)))
    assert rows[0]["scheduled_at"] == "2026-11-25T13:30:00+00:00"
    assert "2026-11-26" not in {row["date"] for row in rows}


def test_calendar_excludes_archived_fred_rows_without_mutating_the_archive():
    archive = [
        sources.row(
            "us-retail", "2026-11-17", "FRED", "archive", zone="America/New_York"
        ),
        sources.row(
            "us-retail", "2026-12-17", "FRED", "archive", zone="America/New_York"
        ),
    ]
    publisher = [
        sources.row("us-cpi", "2026-12-18", "BLS", "calendar", zone="America/New_York")
    ]
    rows = merge_schedules({"fred-9": archive, "bls": publisher})
    assert rows == publisher
    assert len(archive) == 2
