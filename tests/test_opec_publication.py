"""Historical MOMR inputs are tied to the exact report bytes."""

from datetime import datetime, timedelta
import json
from unittest.mock import patch

import pytest

from backend.analytics.supply_demand.data import opec_report
from backend.collectors.opec import sync as momr
from test_opec import report


def import_report(
    root, content, value, receipt, *, month="08", reinstated=False, **publication
):
    release = dict(report(), vintage=f"2026-{month}", released=f"2026-{month}-12")
    release["forecasts"][0].update(value=value, unit="mb/d")
    with patch.object(momr, "parse_pdf", return_value=release):
        momr.sync(
            root,
            now=datetime.fromisoformat(receipt or "2026-08-25T18:00:00Z"),
            local_reports=[
                dict(
                    vintage=release["vintage"],
                    content=content,
                    url=momr.INDEX,
                    extra=dict(
                        fetched_at=receipt,
                        publication=publication,
                        reinstated=reinstated,
                    ),
                )
            ],
        )


def historical(root, timestamp):
    bundle, error = opec_report(root, datetime.fromisoformat(timestamp))
    assert error is None
    return bundle["report"]


def test_replay_correction_and_prior_month_correction(tmp_path):
    import_report(tmp_path, b"July", 107, "2026-07-12T14:00:00Z", month="07")
    import_report(tmp_path, b"August", 107.9, "2026-08-12T14:00:00Z")
    cutoff = "2026-08-15T00:00:00Z"
    original = historical(tmp_path, cutoff)
    assert original["forecasts"][0]["value"] == 107.9
    assert original["forecasts"][0]["previous"] == 107

    import_report(tmp_path, b"August correction", 109, "2026-08-25T14:00:00Z")
    import_report(tmp_path, b"July correction", 108, "2026-08-26T14:00:00Z", month="07")
    import_report(tmp_path, b"August", 107.9, "2026-08-27T14:00:00Z")
    assert historical(tmp_path, cutoff) == original
    assert historical(tmp_path, "2026-08-25T13:59:59.999999Z") == original
    corrected = historical(tmp_path, "2026-08-25T14:00:00Z")
    assert corrected["forecasts"][0]["value"] == 109
    assert corrected["forecasts"][0]["revision"] == 2
    assert corrected["previous_sha256"] == original["previous_sha256"]
    later = historical(tmp_path, "2026-08-26T14:00:00Z")
    assert later["forecasts"][0]["revision"] == 1
    assert later["previous_sha256"] != original["previous_sha256"]
    live, error = opec_report(tmp_path)
    assert error is None
    assert live["report"]["forecasts"][0]["revision"] == 1


@pytest.mark.parametrize(
    ("month", "boundary", "evidence"),
    [
        ("08", "2026-08-12T15:00:00Z", {"published_at": "2026-08-12T11:00:00-04:00"}),
        ("08", "2026-08-13T04:00:00Z", {"published_date": "2026-08-12"}),
        ("01", "2026-01-13T05:00:00Z", {"published_date": "2026-01-12"}),
    ],
)
def test_hash_bound_publication_evidence(tmp_path, month, boundary, evidence):
    content = b"official edition"
    import_report(
        tmp_path,
        content,
        107.9,
        "2026-08-25T18:00:00Z",
        month=month,
        source_sha256=momr.digest(content),
        publication_source=momr.INDEX,
        **evidence,
    )
    instant = datetime.fromisoformat(boundary)
    bundle, error = opec_report(tmp_path, instant - timedelta(microseconds=1))
    assert bundle is None
    assert "no edition with verified availability" in error
    assert historical(tmp_path, boundary)["sha256"] == momr.digest(content)


def test_unproven_and_tied_editions_are_explicitly_excluded(tmp_path):
    cutoff = datetime.fromisoformat("2026-08-27T18:00:00Z")
    import_report(
        tmp_path,
        b"undated edition",
        106,
        None,
        published_date="2026-08-12",
        publication_source=momr.INDEX,
        source_sha256=momr.digest(b"different edition"),
    )
    bundle, error = opec_report(tmp_path, cutoff)
    assert bundle is None
    assert "no edition with verified availability" in error
    import_report(tmp_path, b"one", 107, "2026-08-25T14:00:00Z")
    import_report(tmp_path, b"two", 108, "2026-08-25T14:00:00Z")
    bundle, error = opec_report(tmp_path, cutoff)
    assert bundle is None
    assert "ambiguous editions" in error
    assert "ambiguous" in opec_report(tmp_path)[1]


def test_ambiguous_prior_month_excludes_only_revision(tmp_path):
    import_report(tmp_path, b"June", 106, "2026-06-12T14:00:00Z", month="06")
    import_report(tmp_path, b"July A", 107, "2026-07-12T14:00:00Z", month="07")
    import_report(tmp_path, b"July B", 108, "2026-07-12T14:00:00Z", month="07")
    import_report(tmp_path, b"August", 109, "2026-08-12T14:00:00Z")
    selected, error = opec_report(
        tmp_path, datetime.fromisoformat("2026-08-15T00:00:00Z")
    )
    assert error is None
    assert selected["report"]["forecasts"][0]["value"] == 109
    assert selected["report"]["forecasts"][0]["revision"] is None
    assert selected["report"]["previous_vintage"] is None
    assert "ambiguous" in selected["exclusions"]["2026-07"]


def test_legacy_download_batch_start_does_not_prove_retrieval(tmp_path):
    content = b"legacy download"
    import_report(tmp_path, content, 107.9, "2026-08-12T14:00:00Z")
    manifest_path = tmp_path / "data/clean/opec/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["releases"][0]["raw"] = "legacy.pdf"
    momr.immutable(tmp_path / "data/raw/opec/legacy.pdf", content)
    manifest_path.write_text(json.dumps(manifest))
    momr.sync(tmp_path)
    bundle, error = opec_report(
        tmp_path, datetime.fromisoformat("2026-08-15T00:00:00Z")
    )
    assert bundle is None
    assert "no edition with verified availability" in error
    assert opec_report(tmp_path)[0]["report"]["forecasts"][0]["value"] == 107.9


@pytest.mark.parametrize("reverse", [True, False])
def test_reinstated_pdf_retains_its_own_receipt(tmp_path, reverse):
    import_report(tmp_path, b"A", 101, "2026-08-12T12:00:00Z")
    import_report(tmp_path, b"B", 104, "2026-08-13T12:00:00Z")
    restored = "2026-08-14T12:00:00Z"
    import_report(tmp_path, b"A", 101, restored, reinstated=True)
    path = tmp_path / "data/derived/opec/index.json"
    index = json.loads(path.read_text())
    assert len(index["editions"]) == 3
    if reverse:
        index["editions"].reverse()
        path.write_text(json.dumps(index))
    for day, expected in [(12, 101), (13, 104), (14, 101)]:
        at = f"2026-08-{day}T12:00:00Z"
        row = historical(tmp_path, at)
        assert row["forecasts"][0]["value"] == expected
        assert row["publication"]["retrieved_at_utc"] == at


def test_reordered_backfill_does_not_replace_current_pdf(tmp_path):
    import_report(tmp_path, b"corrected", 108, "2026-08-15T12:00:00Z")
    import_report(tmp_path, b"original", 106, "2026-08-12T12:00:00Z")
    assert opec_report(tmp_path)[0]["report"]["forecasts"][0]["value"] == 108
    assert historical(tmp_path, "2026-08-13T12:00:00Z")["forecasts"][0]["value"] == 106
