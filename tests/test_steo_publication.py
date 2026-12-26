import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.analytics.assessment.gas_fundamentals import forecasts
from backend.analytics.assessment.oil_components import steo_components, steo_editions
from backend.analytics.inventory_intel.data import steo_series
from backend.analytics.supply_demand.data import (
    steo_index,
    steo_release,
    steo_world_history,
)
from backend.analytics.trading_signals.reconstruct import steo_releases
from backend.collectors.steo.collector import discover
from backend.collectors.steo.publication import (
    available_at,
    current_issue_date,
    publication_evidence,
    select_editions,
)
from backend.collectors.steo.sync import sync
from tests.synthetic_documents import steo_release as workbook


@pytest.mark.parametrize(
    ("edition", "listed", "published"),
    [
        ("2008-11", "2008-11-15", "2008-11-12"),
        ("2012-01", "2012-01-11", "2012-01-10"),
        ("2016-10", "2016-10-12", "2016-10-13"),
        ("2020-05", "2020-05-11", "2020-05-12"),
        ("2025-11", "2025-11-12", "2025-11-12"),
        ("2026-09", "2026-09-09", "2026-09-09"),
        ("2026-12", "2026-12-07", "2026-12-08"),
    ],
)
def test_audited_publication_evidence(edition, listed, published):
    evidence = publication_evidence(edition, listed, None, None)
    assert evidence["archive_listed_date"] == listed
    assert evidence["published_date"] == published
    assert evidence["published_at"] is None
    assert evidence["availability_basis"].startswith("eia_")
    assert evidence["publication_source"].startswith("https://www.eia.gov/")


def test_date_only_availability_accounts_for_dst_and_documented_reposts():
    winter = publication_evidence("2026-12", "2026-12-07", None, None)
    assert winter["available_at"] == "2026-12-09T05:00:00+00:00"
    assert winter["scheduled_date"] == "2026-12-08"

    summer = publication_evidence("2026-09", "2026-09-09", None, None)
    assert summer["available_at"] == "2026-09-10T04:00:00+00:00"

    corrected = publication_evidence("2023-11", "2023-11-07", None, None)
    assert corrected["published_date"] == "2023-11-07"
    assert corrected["workbook_correction_date"] == "2023-11-09"
    assert corrected["available_at"] == "2023-11-10T05:00:00+00:00"


def test_unknown_dates_and_revised_bytes_use_only_their_own_timed_receipt():
    for receipt in (None, "2024-06-11T19:00:00"):
        evidence = publication_evidence("2099-01", "2099-01-10", None, receipt)
        assert evidence["published_date"] is None
        assert evidence["available_at"] is None
    receipt = "2026-12-12T19:00:00.123456+00:00"
    evidence = publication_evidence(
        "2026-12", "2026-12-07", None, receipt, revised=True
    )
    assert evidence["published_date"] == "2026-12-08"
    assert evidence["available_at"] == receipt
    assert evidence["availability_basis"] == "workbook_retrieval"
    changed_archive = publication_evidence("2015-01", "2015-01-06", None, receipt)
    assert changed_archive["published_date"] is None
    assert changed_archive["available_at"] == receipt


def test_discovery_uses_the_edition_label_for_a_cross_month_posting():
    html = (
        "<strong>Release Date:</strong> January 2, 2027"
        "<table><tr><td>December 2026</td><td>01/02/2027</td>"
        '<td><a href="archives/dec26_base.xlsx">data</a></td></tr></table>'
    )
    [entry] = discover(html, date(2027, 1, 2))
    assert entry["vintage"] == "2026-12"
    assert entry["archive_listed_date"] == current_issue_date(html) == "2027-01-02"


@pytest.mark.integration
def test_rebuild_corrects_legacy_manifest_and_shares_cutoff_with_research(tmp_path):
    html = (
        "<strong>Release Date:</strong> December 8, 2026"
        "<table><tr><td>December 2026</td><td>12/07/2026</td>"
        '<td><a href="archives/dec26_base.xlsx">data</a></td></tr></table>'
    )
    workbook_bytes = workbook(edition="December 2026")
    with patch(
        "backend.collectors.steo.sync.get",
        return_value=SimpleNamespace(text=html, content=workbook_bytes),
    ):
        assert sync(tmp_path, include_market=False) == 0

    # Simulate the legacy collector's metadata carried by retained manifests.
    manifest_path = tmp_path / "data/clean/steo/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    row = manifest["releases"]["2026-12"]
    row["released"] = row.pop("archive_listed_date")
    manifest.pop("published_issues")
    manifest_bytes = json.dumps(manifest).encode()
    manifest_path.write_bytes(manifest_bytes)
    assert sync(tmp_path, rebuild=True, include_market=False) == 0
    assert manifest_path.read_bytes() == manifest_bytes
    assert (tmp_path / "data/raw/steo" / row["raw_file"]).read_bytes() == workbook_bytes
    assert row["sha256"] == hashlib.sha256(workbook_bytes).hexdigest()

    instant = datetime(2026, 12, 9, 5, tzinfo=timezone.utc)
    for cutoff in (
        datetime(2026, 12, 8, 22, tzinfo=timezone.utc),
        instant - timedelta(microseconds=1),
    ):
        entries, digest = steo_index(tmp_path, cutoff)
        assert entries == []
        assert steo_world_history(tmp_path, entries, digest)[0] == []
        assert steo_series(tmp_path, "pasc_oecd_t3", cutoff)[0] is None
    [entry], digest = steo_index(tmp_path, instant)
    assert entry["released"] == "2026-12-08"
    assert available_at(entry) == instant
    assert steo_release(tmp_path, entry)["curves"]["wtipuus"][0]["value"] == 51
    [world], _ = steo_world_history(tmp_path, [entry], digest)
    assert world["vintage"] == "2026-12"
    assert steo_releases([entry], "2026-12-01", "2026-12-08") == []
    assert steo_releases([entry], "2026-12-01", "2026-12-09") == [
        (entry, instant.isoformat())
    ]
    assert not list(steo_editions(tmp_path, "2026-12-08", ("wtipuus",)))
    assert not steo_components(tmp_path, "2026-12-08")[0]["history"]
    assert not forecasts(tmp_path, date(2026, 12, 8))[0]["history"]
    [(score_day, selected, previous)] = steo_editions(
        tmp_path, "2026-12-09", ("wtipuus",)
    )
    assert score_day == "2026-12-09"
    assert selected["vintage"] == "2026-12"
    assert previous is None


@pytest.mark.integration
def test_retained_correction_selects_by_cutoff_and_preserves_original_scores(
    tmp_path, monkeypatch
):
    from io import BytesIO

    from openpyxl import load_workbook
    from tests.synthetic_documents import workbook_bytes
    from backend.analytics.assessment.gas_fundamentals import STEO_LEGS
    from backend.analytics.supply_demand.analysis import stitched_world
    from backend.collectors.steo import sync as collector

    def gas_workbook(edition, dry, *, omit_january=False):
        book = load_workbook(BytesIO(workbook(edition=edition)))
        book["3btab"]["B2"] = "Table 3b Inventories (million barrels)"
        if omit_january:
            book["3atab"]["C5"] = None
            book["3ctab"]["C6"] = None
            book["3btab"]["C5"] = None
        gas = book.create_sheet("5atab")
        gas.append([edition])
        gas.append([None, "Table 5a (billion cubic feet per day)"])
        gas.append([None, None, 2026, *([None] * 11), 2027])
        gas.append(
            [
                None,
                None,
                "Jan",
                "Feb",
                "Mar",
                "Apr",
                "May",
                "Jun",
                "Jul",
                "Aug",
                "Sep",
                "Oct",
                "Nov",
                "Dec",
                "Jan",
            ]
        )
        for code in STEO_LEGS:
            gas.append([code, code, *([dry if code == "ngprpus" else 10] * 13)])
        return workbook_bytes(book)

    september = gas_workbook("September 2026", 27)
    october = gas_workbook("October 2026", 26, omit_january=True)
    corrected = gas_workbook("September 2026", 38, omit_january=True)
    capture = "2026-09-09T15:00:00+00:00"
    september_url = "https://www.eia.gov/outlooks/steo/archives/sep26_base.xlsx"
    october_url = "https://www.eia.gov/outlooks/steo/archives/oct26_base.xlsx"
    september_row = '<tr><td>September 2026</td><td>9/9/2026</td><td><a href="archives/sep26_base.xlsx">data</a></td></tr>'
    october_row = '<tr><td>October 2026</td><td>10/6/2026</td><td><a href="archives/oct26_base.xlsx">data</a></td></tr>'
    response = {
        september_url: SimpleNamespace(content=september),
        october_url: SimpleNamespace(content=october),
        collector.ARCHIVE: SimpleNamespace(text=f"<table>{september_row}</table>"),
    }
    monkeypatch.setattr(collector, "get", lambda url, **_: response[url])
    monkeypatch.setattr(collector, "now", lambda: capture)
    assert sync(tmp_path, include_market=False) == 0
    original_cutoff = datetime.fromisoformat("2026-09-11T00:00:00+00:00")
    [original], _ = steo_index(tmp_path, original_cutoff)
    assert original["publication"]["retrieved_at_utc"] == capture

    capture = "2026-10-07T17:00:00+00:00"
    response[collector.ARCHIVE].text = f"<table>{october_row}{september_row}</table>"
    assert sync(tmp_path, include_market=False) == 0
    before_scores = forecasts(tmp_path, date(2026, 10, 9))
    assert before_scores[0]["history"][0]["value"] == pytest.approx(7)
    assert before_scores[1]["history"][-1]["value"] == pytest.approx(-1)

    capture = "2026-10-08T19:00:00+00:00"
    response[september_url].content = corrected
    assert sync(tmp_path, refresh=True, include_market=False) == 0
    at = datetime.fromisoformat(capture)
    [old, _], _digest = steo_index(tmp_path, at - timedelta(microseconds=1))
    [new, _], _digest = steo_index(tmp_path, at)
    assert old["publication"] == original["publication"]
    assert new["publication"]["edition_role"] == "corrected"
    assert new["publication"]["retrieved_at_utc"] == capture
    assert steo_release(tmp_path, old)["curves"]["ngprpus"][-1]["value"] == 27
    assert steo_release(tmp_path, new)["curves"]["ngprpus"][-1]["value"] == 38
    assert forecasts(tmp_path, date(2026, 10, 9)) == before_scores
    [only_original], _ = steo_index(tmp_path, original_cutoff)
    assert only_original["publication"] == original["publication"]

    items, digest = steo_index(tmp_path, at, all_editions=True)
    assert len(items) == 3
    world, coverage = steo_world_history(tmp_path, items, digest)
    assert coverage["included_editions"] == 3
    stitched = stitched_world(world, "papr_world")
    assert stitched["2026-01"]["value"] == pytest.approx(102_000)
    inventory, problem = steo_series(tmp_path, "pasc_oecd_t3", at)
    assert problem is None
    assert inventory.points[0].value == 250
    [(replayed, released)] = steo_releases(items, "2026-09-01", "2026-09-11")
    assert replayed["file"] == only_original["file"]
    assert released == original["publication"]["available_at"]
    assert steo_releases(items, "2026-10-08", "2026-10-08") == [(new, at.isoformat())]
    manifest_path = tmp_path / "data/clean/steo/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    # Existing installations may only have the legacy revision filenames.
    for row in manifest["releases"].values():
        row.pop("editions")
    manifest_path.write_text(json.dumps(manifest))
    assert sync(tmp_path, rebuild=True, include_market=False) == 0
    [old, _], _ = steo_index(tmp_path, at - timedelta(microseconds=1))
    assert old["publication"] == original["publication"]
    for content in (september, corrected):
        digest = hashlib.sha256(content).hexdigest()
        assert (
            tmp_path / f"data/raw/steo/2026-09-{digest}.xlsx"
        ).read_bytes() == content


def test_workbook_captured_before_publisher_correction_remains_original():
    evidence = publication_evidence(
        "2023-11", "2023-11-07", None, "2023-11-08T15:00:00+00:00"
    )
    assert evidence["edition_role"] == "original"
    assert evidence["available_at"] == "2023-11-08T05:00:00+00:00"
    assert evidence["workbook_correction_date"] == "2023-11-09"


@pytest.mark.parametrize(
    "unverified_receipt",
    [
        None,
        "2026-09-09T15:00:00",
        "2026-09-09T17:00:00+02:00",
        "2026-09-10T04:00:00.000001+00:00",
    ],
)
def test_conflicting_tied_editions_require_ordered_receipts(unverified_receipt):
    cutoff = datetime.fromisoformat("2026-09-10T04:00:00+00:00")
    original = dict(
        vintage="2026-09",
        sha256="original",
        publication=dict(
            available_at=cutoff.isoformat(),
            retrieved_at_utc="2026-09-09T15:00:00+00:00",
            edition_role="original",
        ),
    )
    corrected = dict(
        original,
        sha256="corrected",
        publication=dict(
            original["publication"],
            retrieved_at_utc=unverified_receipt,
            edition_role="corrected",
        ),
    )
    later = cutoff + timedelta(microseconds=1)
    restored = dict(
        original,
        publication=dict(
            original["publication"],
            available_at=later.isoformat(),
            retrieved_at_utc=later.isoformat(),
        ),
    )
    entries = [corrected, restored, original, original]
    for first in (True, False):
        ambiguous = set()
        assert select_editions(entries, cutoff, first=first, ambiguous=ambiguous) == []
        assert ambiguous == {"2026-09"}
        assert select_editions([original, original], cutoff, first=first) == [original]
    assert select_editions(entries, later) == [restored]
    assert select_editions(entries, later, first=True) == []


def test_daily_steo_consumers_preserve_resolved_conflict_interval(tmp_path):
    from backend.analytics.assessment.auxiliary import audit_auxiliary
    from backend.analytics.supply_demand.data import AmbiguousSteoEdition
    from backend.collectors.steo.publication import date_cutoff

    directory = tmp_path / "data/derived/steo"
    directory.mkdir(parents=True)
    release = dict(vintage="2026-09", released="2026-09-09", curves={})
    body = json.dumps(release).encode()
    file = "2026-09.json"
    (directory / file).write_bytes(body)
    entry = dict(
        release,
        file=file,
        sha256=hashlib.sha256(body).hexdigest(),
        publication={"available_at": "2026-09-10T04:00:00+00:00"},
    )
    conflict = dict(
        vintage="2026-09",
        edition_conflict_at="2026-09-11T18:00:00+00:00",
        resolved_at="2026-09-12T19:00:00+00:00",
        error="Active STEO edition is ambiguous",
    )
    (directory / "index.json").write_text(
        json.dumps({"editions": [entry], "edition_conflicts": [conflict]})
    )
    for day, expected in ((11, True), (12, False), (13, True)):
        as_of = date(2026, 9, day)
        [latest] = [
            r for r in audit_auxiliary(tmp_path, as_of) if r["source"] == "steo"
        ]
        assert latest["verified"] is expected
        if expected:
            assert steo_index(tmp_path, date_cutoff(as_of))[0] == [entry]
        else:
            assert latest["error"] == conflict["error"]
            with pytest.raises(AmbiguousSteoEdition, match="ambiguous"):
                steo_index(tmp_path, date_cutoff(as_of))
        assert (
            list(steo_editions(tmp_path, as_of.isoformat(), ()))[-1][1] is not None
        ) is expected
