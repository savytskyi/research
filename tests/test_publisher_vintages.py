from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest

from backend.analytics.events.reactions.macro import release_metric
from backend.analytics.quantlab.data import macro_changes
from backend.markets.energy.db import Database
from backend.markets.energy.pit import as_of, HistoricalAvailabilityError
from backend.markets.energy.store import Store
from backend.markets.macro_market import publisher_editions as parsers
from backend.markets.macro_market import publisher_vintages as archive
from backend.markets.macro_market import (
    release_vintages,
    sync_publisher_vintages,
    vintages,
)
from tests.synthetic_documents import text_pdf

URL = "https://www.bls.gov/news.release/archives/empsit_03132026.htm"


def stamp(text):
    return datetime.fromisoformat(text + "+00:00")


def reading(code, period, value, first=False):
    return archive.Reading(
        code, period, str(value), "Percent", "Reviewed definition, SA", first
    )


def edition(label, day, readings, released_at=None, precision="date"):
    return archive.Edition(
        label,
        date.fromisoformat(day),
        tuple(readings),
        "timestamp" if released_at else precision,
        released_at,
    )


@pytest.mark.integration
def test_delay_revision_absent_period_and_conflicting_edition(tmp_path):
    period = "2026-02-01"
    original = edition(
        "February",
        "2026-03-13",
        [reading("UNRATE", period, 4.1, True)],
        "2026-03-13T12:30:00Z",
    )
    revised = edition(
        "March",
        "2026-04-03",
        [
            reading("UNRATE", period, 4.2),
            reading("UNRATE", "2026-03-01", 4.4, True),
        ],
        "2026-04-03T12:30:00Z",
    )
    assert archive.retain(tmp_path, "BLS-empsit", URL, b"initial", [original]) == 1
    assert archive.retain(tmp_path, "BLS-empsit", URL, b"initial", [original]) == 0
    assert (
        archive.retain(tmp_path, "BLS-empsit", URL + "?revision", b"second", [revised])
        == 2
    )

    store = Store(tmp_path)
    sid = archive.series_id("UNRATE")
    with pytest.raises(HistoricalAvailabilityError):
        as_of(store, sid, [period], "2026-03-13T12:29:59Z")
    [result] = as_of(store, sid, [period], "2026-04-03T12:29:59Z")
    assert result["value"] == 4.1
    assert result["retrieved_at"] != result["available_at"]
    assert archive.receipt(tmp_path, result)["source_url"] == URL
    assert as_of(store, sid, [period], "2026-04-03T12:30:00Z")[0]["value"] == 4.2
    with pytest.raises(HistoricalAvailabilityError):
        as_of(store, sid, ["2026-01-01"], "2026-04-03T12:31:00Z")

    calendar = []
    release_vintages.enrich(tmp_path, calendar, now=stamp("2026-04-03T13:00:00"))
    first = calendar[0]
    assert first["released_at"] == "2026-03-13T12:30:00+00:00"
    assert first["reference"] == period and first["actual"] == 4.1
    assert first["revisions"] == [
        {"date": "2026-04-03", "value": 4.2, "unit": "Percent"}
    ]
    assert release_metric(first, stamp("2026-03-13T12:29:00"))["actual"] is None
    assert release_metric(first, stamp("2026-03-13T12:30:00"))["actual"] == 4.1

    # An overwritten PDF with a removed cell cannot silently replace the prior edition.
    shortened = edition(
        "March", "2026-04-03", [reading("UNRATE", period, 4.2)], "2026-04-03T12:30:00Z"
    )
    archive.retain(tmp_path, "BLS-empsit", URL + "?revision", b"shortened", [shortened])
    with pytest.raises(HistoricalAvailabilityError):
        as_of(store, sid, [period], "2026-04-03T12:31:00Z")


@pytest.mark.integration
def test_periodic_snapshot_cannot_anchor_events_or_fill_missing_edition(tmp_path):
    period = "2025-11-01"
    first = edition(
        "RUC25Q4", "2025-12-31", [reading("UNRATE", period, 4)], precision="quarter"
    )
    newer = edition(
        "RUC26Q1",
        "2026-03-31",
        [reading("UNRATE", "2026-02-01", 4.2)],
        precision="quarter",
    )
    archive.retain(
        tmp_path,
        "PhiladelphiaFed-RUC",
        "https://www.philadelphiafed.org/workbook",
        b"input",
        [first, newer],
    )
    rows = archive.records(Database(tmp_path), "UNRATE")
    assert vintages.as_of(rows, stamp("2026-01-01T11:59:59")) == {}
    assert (
        vintages.as_of(rows, stamp("2026-01-01T12:00:00"))[period]["time_precision"]
        == "quarter"
    )
    assert period not in vintages.as_of(rows, stamp("2026-04-01T12:00:00"))
    assert vintages.as_of(rows, stamp("2026-08-01T12:00:00")) == {}
    calendar = []
    release_vintages.enrich(tmp_path, calendar)
    assert calendar == []


@pytest.mark.integration
def test_quantlab_delayed_board_release_uses_same_edition_and_ignores_revisions(
    tmp_path,
):
    first = edition(
        "H10 Monday",
        "2026-02-09",
        [
            reading("DTWEXBGS", "2026-02-05", 100),
            reading("DTWEXBGS", "2026-02-06", 101),
        ],
    )
    corrected = edition(
        "H10 Tuesday",
        "2026-02-10",
        [
            reading("DTWEXBGS", "2026-02-05", 100),
            reading("DTWEXBGS", "2026-02-06", 140),
        ],
    )
    archive.retain(
        tmp_path,
        "Board-H10",
        "https://www.federalreserve.gov/releases/h10/",
        b"h10",
        [first, corrected],
    )
    from backend.markets.energy.sync import publish_macro_vintages

    assert macro_changes(tmp_path, "usd") == []
    publish_macro_vintages(tmp_path, archive.watermark(tmp_path))
    inputs = {}
    [(day, change)] = macro_changes(tmp_path, "usd", source_inputs=inputs)
    assert day == "2026-02-10"
    assert change == pytest.approx(1)
    assert inputs["publisher_vintages/DTWEXBGS"][0]["prior_in_edition"]["value"] == 100


def test_bls_reads_reference_period_and_embargo_from_original_release():
    release = b"""<pre>Transmission of material in this release is embargoed until
    8:30 a.m. (ET) Friday, March 13, 2026
    THE EMPLOYMENT SITUATION -- JANUARY 2026
    Total nonfarm payroll employment declined by 25,000 in January, and the unemployment rate
    changed little at 4.1 percent, the U.S. Bureau of Labor Statistics reported today.</pre>"""
    result = parsers.bls(release, "empsit", date(2026, 3, 13))
    assert result.released_at == "2026-03-13T12:30:00+00:00"
    assert [(row.period, row.value) for row in result.readings] == [
        ("2026-01-01", "-25.0"),
        ("2026-01-01", "4.1"),
    ]
    with pytest.raises(ValueError, match="embargo"):
        parsers.bls(release, "empsit", date(2026, 3, 6))
    reissue = b"<p>NOTE: BLS reissued this news release on March 20, 2026.</p>"
    with pytest.raises(ValueError, match="replacement edition"):
        parsers.bls(reissue + release, "empsit", date(2026, 3, 13))


CLAIMS_NOTICE = "EMBARGOED UNTIL 8:30 A.M. (Eastern) Thursday, April 14, 2022"
CLAIMS_HEADER = "In the week ending April 9, the advance figure for seasonally adjusted"
CLAIMS_AVERAGE = "The 4 -week moving av erage was 172,250."
CONTINUED_CLAIMS = (
    "The advance seasonally adjusted insured unemployment rate was 1.1 percent.",
    "The previous week's level was revised down by 1,000 from 1,491,000 to 1,490,000.",
)


def test_claims_reads_split_numbers_from_second_pdf_page():
    content = text_pdf(
        [CLAIMS_NOTICE, "REVISION TO SEASONAL ADJUSTMENT FACTORS"],
        following_pages=[
            [
                CLAIMS_HEADER.replace("advance", "a dvance"),
                "initial claims was 185,0",
                "00, an increase of 18,000 from the previous week's revised level.",
                "The pre vious week's level was revised up by 1 , 0 00 from 1 66,000 to 167,0 00.",
                CLAIMS_AVERAGE,
                *CONTINUED_CLAIMS,
            ]
        ],
    )

    result = parsers.claims(content, date(2022, 4, 14))
    assert result.released_at == "2022-04-14T12:30:00+00:00"
    assert [(row.period, row.value, row.first_release) for row in result.readings] == [
        ("2022-04-09", "185,000", True),
        ("2022-04-02", "167,000", False),
    ]
    assert all("with revised factors" in row.methodology for row in result.readings)
    with pytest.raises(ValueError, match="archive listing"):
        parsers.claims(content, date(2022, 4, 21))


def claims_pdf(headline, *revision, day=date(2022, 4, 14)):
    week = day - timedelta(days=5)
    notice = f"EMBARGOED UNTIL 8:30 A.M. (Eastern) {day:%A, %B} {day.day}, {day.year}"
    header = CLAIMS_HEADER.replace("April 9", f"{week:%B} {week.day}")
    return text_pdf(
        [notice, header, f"initial claims was {headline}.", *revision],
        following_pages=[(CLAIMS_AVERAGE, *CONTINUED_CLAIMS)],
    )


def test_claims_keeps_continued_claims_out_of_initial_claims():
    result = parsers.claims(claims_pdf("185,0 00"))
    [reading] = result.readings
    assert (reading.period, reading.value, reading.first_release) == (
        "2022-04-09",
        "185,000",
        True,
    )


@pytest.mark.parametrize(
    "value",
    [
        "185,00",
        "185,,000",
        "185,000,2",
        "185 000",
        "185. 000",
        "185,000.5",
        "-185,000",
        "+185,000",
        "185,000e0",
        "185,000 2",
        "185,000x",
    ],
)
def test_claims_rejects_malformed_or_ambiguous_headline(value):
    with pytest.raises(ValueError, match="claims count"):
        parsers.claims(claims_pdf(value))


@pytest.mark.parametrize(
    "revision",
    [
        "up by 1,00 from 166,000 to 167,000",
        "up by 1,000 from 166,00 to 167,000",
        "up by 1,000 from 166,000 to 167,00",
        "down by 1,000 from 166,000 to 167,000",
        "up by 2,000 from 166,000 to 167,000",
    ],
)
def test_claims_rejects_invalid_revision_without_returning_headline(revision):
    with pytest.raises(ValueError, match="claims (count|revision)"):
        parsers.claims(
            claims_pdf("185,000", f"The previous week's level was revised {revision}.")
        )


@pytest.mark.integration
@pytest.mark.parametrize("bad_revision", [False, True])
def test_invalid_claims_pdf_cannot_reach_historical_storage(tmp_path, bad_revision):
    url = "https://www.dol.gov/ui/data.pdf"
    day = datetime.now(timezone.utc).date()
    if bad_revision:
        content = claims_pdf(
            "185,000",
            "The previous week's level was revised up by 1,000 from 166,000 to 167,00.",
            day=day,
        )
    else:
        content = claims_pdf("185,00", day=day)
    path = f"/press/{day.year}/{day:%m%d%y}.pdf"
    listing = f'<a href="{path}">edition</a>'.encode()

    def get(request_url, **kwargs):
        return SimpleNamespace(content=content, url=request_url)

    def form_request(method, request_url, **kwargs):
        return SimpleNamespace(content=listing, url=request_url)

    assert (
        sync_publisher_vintages.sync(
            tmp_path, request=get, form_request=form_request, datasets=("DOL-claims",)
        )
        == 1
    )
    assert archive.records(Database(tmp_path), "ICSA") == []
    assert not (tmp_path / "data/raw/macro_vintages/snapshots/DOL-claims").exists()
    report = json.loads((tmp_path / "reports/publisher_vintages.json").read_text())
    errors = report["errors"]["DOL-claims"]
    assert {error["url"] for error in errors} == {
        url,
        f"https://oui.doleta.gov{path}",
    }
    assert all("Invalid claims count" in error["detail"] for error in errors)


def test_growth_uses_the_denominator_in_the_same_edition():
    def row(period, value, label, available):
        return dict(
            period=period,
            value=value,
            edition=label,
            available_at=available,
            source_dataset="PhiladelphiaFed-PCPI/CPIAUCSL",
            edition_hash=label,
            time_precision="month",
            methodology="CPI-U SA",
            unit="Index",
            first_release=False,
            availability_date=available[:10],
        )

    older = "2024-03-01T12:00:00+00:00"
    current = "2025-03-01T12:00:00+00:00"
    points = vintages.growth_points(
        [
            row("2024-01-01", 200, "old base", older),
            row("2024-01-01", 100, "new base", current),
            row("2025-01-01", 110, "new base", current),
            row("2024-02-01", 100, "archival backfill", "2026-01-12T12:00:00Z"),
            row("2025-02-01", 115, "archival backfill", "2026-01-12T12:00:00Z"),
        ],
        "monthly",
    )
    assert len(points) == 1 and points[0]["value"] == pytest.approx(10)
    assert points[0]["available_at"] == current

    delayed_quarter = "2026-12-01T12:00:00+00:00"
    quarterly = [
        row("2025-07-01", 100, "ROUTPUT26M11", delayed_quarter),
        row("2026-07-01", 110, "ROUTPUT26M11", delayed_quarter),
    ]
    for reading in quarterly:
        reading.update(
            source_dataset="PhiladelphiaFed-ROUTPUT/GDPC1",
            methodology="Real GDP, seasonal adjustment and base per vintage",
            unit="Billions of real dollars",
        )
    [gdp] = vintages.growth_points(quarterly, "quarterly")
    assert gdp["date"] == "2026-07-01"
    assert gdp["value"] == pytest.approx(10)
    assert gdp["available_at"] == delayed_quarter


@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("difference", [None, "denominator", "basis", "fingerprint"])
def test_same_boundary_snapshot_and_growth(renamed, reverse, difference):
    period = "2025-01-01"
    prior = "2024-01-01"
    boundary = "2025-03-01T12:00:00+00:00"
    older = "2025-02-01T12:00:00+00:00"
    revised = "2025-04-01T12:00:00+00:00"

    def rows(label, available, receipt, values, basis="Index"):
        return [
            dict(
                period=p,
                value=value,
                edition=label,
                available_at=available,
                availability_date=available[:10],
                source_dataset="PhiladelphiaFed-PCPI/CPIAUCSL",
                edition_hash=str((values, basis)),
                time_precision="month",
                methodology="CPI-U SA",
                unit=basis,
                first_release=False,
                receipt_path=receipt,
            )
            for p, value in values.items()
        ]

    left, right = ("z", "a") if renamed else ("a", "z")
    earlier = rows("earlier", older, "earlier", {prior: 200})
    first = rows(left, boundary, "capture-1", {prior: 100, period: 110})
    second = rows(
        right,
        boundary,
        "capture-2",
        {prior: 105 if difference == "denominator" else 100, period: 110},
        basis="Index rebased" if difference == "basis" else "Index",
    )
    correction = (
        rows(left, boundary, "replacement", {prior: 100, period: 115})
        if difference == "fingerprint"
        else []
    )
    later = rows("revision", revised, "revision", {prior: 100, period: 120})
    all_rows = earlier + first + second + correction + later
    if reverse:
        all_rows.reverse()

    cutoff = datetime.fromisoformat(boundary)
    assert vintages.as_of(all_rows, cutoff - timedelta(microseconds=1)) == {
        prior: earlier[0]
    }
    assert vintages.as_of(all_rows, datetime.fromisoformat(revised))[period] == later[1]
    if difference is None:
        assert vintages.as_of(all_rows, cutoff)[period] == first[1]
        [growth] = vintages.growth_points(all_rows, "monthly")
        assert growth["value"] == pytest.approx(10)
        assert growth["available_at"] == boundary
        assert growth["edition"] == left
    else:
        assert vintages.as_of(all_rows, cutoff) == {}
        assert vintages.growth_points(all_rows, "monthly") == []


@pytest.mark.integration
def test_gdp_publishers_can_share_an_availability_boundary(tmp_path):
    from io import BytesIO

    from openpyxl import Workbook

    def workbook(title, rows):
        book = Workbook()
        book.active.title = title
        for row in rows:
            book.active.append(row)
        buf = BytesIO()
        book.save(buf)
        return buf.getvalue()

    bea_bytes = workbook(
        "T10106-Q",
        [
            ("Table 1.1.6. Real Gross Domestic Product, Chained Dollars",),
            (
                "[Billions of chained (2017) dollars] Seasonally adjusted at annual rates",
            ),
            ("Quarterly data from 2024Q1 to 2025Q1",),
            ("Bureau of Economic Analysis",),
            ("Data published April 30, 2025",),
            ("File created April 29, 2025",),
            (),
            ("Line", None, None, "2024Q1", "2025Q1"),
            ("1", "Gross domestic product", "A191RX", 100, 110),
        ],
    )
    release = edition(
        "Gross Domestic Product, 1st Quarter 2025 (Advance Estimate)",
        "2025-04-30",
        [],
        "2025-04-30T12:30:00Z",
    )
    philly_bytes = workbook(
        "ROUTPUT",
        [("DATE", "ROUTPUT25M4"), ("2024:Q1", 100), ("2025:Q1", 105)],
    )
    bea = parsers.bea_nipa_gdp(bea_bytes, release)
    [philly] = parsers.rtdsm(philly_bytes, "GDPC1")
    assert bea.available_at == philly.available_at == stamp("2025-05-01T12:00:00")

    for dataset, url, content, parsed in (
        ("BEA-GDP-nipa", "https://apps.bea.gov/workbook.xlsx", bea_bytes, bea),
        (
            "PhiladelphiaFed-ROUTPUT",
            "https://www.philadelphiafed.org/workbook.xlsx",
            philly_bytes,
            philly,
        ),
    ):
        assert archive.retain(tmp_path, dataset, url, content, [parsed]) == 2

    db = Database(tmp_path)
    rows = archive.records(db, "GDPC1")
    assert len(list(archive.editions(rows))) == 2
    assert len({archive.receipt(tmp_path, row)["raw_sha256"] for row in rows}) == 2
    pinned = archive.records(db, "GDPC1", max_id=2)
    assert vintages.as_of(pinned, bea.available_at)["2025-01-01"]["value"] == 110
    [growth] = vintages.growth_points(pinned, "quarterly")
    assert growth["value"] == pytest.approx(10)
    stored = archive.records(db, "GDPC1", end=bea.available_at)
    assert vintages.as_of(stored, bea.available_at) == {}
    assert vintages.growth_points(rows, "quarterly") == []


def test_level_revision_view_excludes_a_workbook_without_common_base(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        archive,
        "records",
        lambda *args, **kwargs: [
            {"source_dataset": "PhiladelphiaFed-IPT/INDPRO"},
        ],
    )
    view = SimpleNamespace(db=None, vintage_cutoff=lambda source: 1)
    item = {"source_series_id": "INDPRO", "source": "FRED", "frequency": "monthly"}
    result = vintages.read(view, item, "revisions")
    assert result["observations"] == []
    assert result["definition"] is None


def test_g17_december_header_combines_year_and_month():
    content = b"""
      <div class="dates">Release Date: June 15, 2026</div>
      <section>Seasonally adjusted
        <table title="Industrial Production and Capacity Utilization: Summary">
          <thead><tr>
            <th id="level">2017=100</th><th id="pct">Percent change</th>
            <th id="dec">2025 Dec. [r]</th><th id="year">2026</th>
            <th id="may">May [p]</th><th id="mar">March [r]</th>
          </tr></thead>
          <tbody><tr>
            <th id="total">Total index</th>
            <td headers="level dec total">101.5</td>
            <td headers="level year may total">102.6</td>
            <td headers="level year mar total">102.8</td>
            <td headers="pct year may total">.1</td>
          </tr></tbody>
        </table>
      </section>
    """
    day = date(2026, 6, 15)
    result = parsers.industrial_production(content, day)
    assert result.day == day
    assert [(r.period, r.value, r.first_release) for r in result.readings] == [
        ("2025-12-01", "101.5", False),
        ("2026-05-01", "102.6", True),
        ("2026-03-01", "102.8", False),
    ]


def test_bea_discovers_current_release_as_well_as_archived_editions():
    current = sync_publisher_vintages.BEA_CURRENT

    def fetch(dataset, url):
        assert dataset == "BEA-archive"
        if url == current:
            month, release = "October", "November 25"
        else:
            assert url.endswith("&page=0")
            month, release = "September", "October 29"
        return f"""
          <table><tr><td>
            <a href="/news/2026/personal-income-and-outlays-{month.lower()}-2026">
              Personal Income and Outlays, {month} 2026
            </a>
          </td><td>{release}, 2026</td></tr></table>
        """.encode()

    rows = list(
        sync_publisher_vintages.bea_links(fetch, "Personal+Income+and+Outlays", 1)
    )
    assert [day for day, _ in rows] == [date(2026, 11, 25), date(2026, 10, 29)]


def test_bea_nipa_pce_requires_matching_date_and_reference():
    from io import BytesIO

    from openpyxl import Workbook

    work = Workbook()
    sheet = work.active
    sheet.title = "T20804-M"
    for row in [
        (
            "Table 2.8.4. Price Indexes for Personal Consumption Expenditures by Major Type of Product, Monthly",
        ),
        ("[Index numbers, 2017=100; seasonally adjusted]",),
        ("Monthly data from 2026M09 to 2026M10",),
        ("Bureau of Economic Analysis",),
        ("Data published November 25, 2026",),
        ("File created November 24, 2026",),
        (),
        ("Line", None, None, "2026M09", "2026M10"),
        ("1", "Personal consumption expenditures (PCE)", "DPCERG", 132.283, 132.703),
        ("25", "PCE excluding food and energy", "DPCCRG", 130.929, 131.312),
    ]:
        sheet.append(row)
    buf = BytesIO()
    work.save(buf)
    record = edition(
        "Personal Income and Outlays, October 2026",
        "2026-11-25",
        [reading("PCE_MOM", "2026-10-01", 0.3, True)],
    )
    parsed = parsers.bea_nipa_pce(buf.getvalue(), record)
    assert parsed.precision == "date"
    assert [(r.code, r.value) for r in parsed.readings if r.first_release] == [
        ("PCEPI", "132.703"),
        ("PCEPILFE", "131.312"),
    ]
    with pytest.raises(ValueError, match="matching published edition date"):
        parsers.bea_nipa_pce(
            buf.getvalue(), edition(record.label, "2026-11-26", record.readings)
        )


def test_bea_nipa_gdp_converts_millions_and_validates_edition_date():
    from io import BytesIO

    from openpyxl import Workbook

    work = Workbook()
    sheet = work.active
    sheet.title = "T10106-Q"
    for row in [
        ("Table 1.1.6. Real Gross Domestic Product, Chained Dollars",),
        ("[Millions of chained (2017) dollars] Seasonally adjusted at annual rates",),
        ("Quarterly data from 2026Q2 to 2026Q3",),
        ("Bureau of Economic Analysis",),
        ("Data published November 25, 2026",),
        ("File created Nov 24 2026 10:07AM",),
        (),
        ("Line", None, None, "2026Q2", "2026Q3"),
        ("1", "    Gross domestic product", "A191RX", 24408011, 24665201),
    ]:
        sheet.append(row)
    buf = BytesIO()
    work.save(buf)
    record = edition(
        "Gross Domestic Product (Second Estimate) and Corporate Profits (Preliminary), 3rd Quarter 2026",
        "2026-11-25",
        [reading("GDP_SAAR_GROWTH", "2026-07-01", 4.3, False)],
    )
    parsed = parsers.bea_nipa_gdp(buf.getvalue(), record)
    assert parsed.precision == "date"
    assert [
        (r.code, r.period, r.value, r.unit, r.first_release) for r in parsed.readings
    ] == [
        (
            "GDPC1",
            "2026-04-01",
            "24408.011",
            "Billions of chained (2017) dollars",
            False,
        ),
        (
            "GDPC1",
            "2026-07-01",
            "24665.201",
            "Billions of chained (2017) dollars",
            False,
        ),
    ]
    advance = edition(
        "Gross Domestic Product (Advance Estimate), 3rd Quarter 2026",
        "2026-11-25",
        [reading("GDP_SAAR_GROWTH", "2026-07-01", 4.3, True)],
    )
    assert [
        r.first_release for r in parsers.bea_nipa_gdp(buf.getvalue(), advance).readings
    ] == [
        False,
        True,
    ]
    with pytest.raises(ValueError, match="matching published edition date"):
        parsers.bea_nipa_gdp(
            buf.getvalue(), edition(record.label, "2026-11-26", record.readings)
        )
    archive_index = json.dumps(
        {
            "FileArray": [
                "/bea/HistData/Files/Releases/GDP_and_PI/2026/Q3/Second_November-25-2026"
            ]
        }
    ).encode()
    assert sync_publisher_vintages.bea_nipa_workbooks(
        archive_index, section="Section1all_xls.xlsx"
    ) == {
        date(2026, 11, 25): (
            "https://apps.bea.gov/HistData/Files/Releases/"
            "GDP_and_PI/2026/Q3/Second_November-25-2026/Section1all_xls.xlsx"
        )
    }
