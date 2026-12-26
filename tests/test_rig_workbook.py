from datetime import datetime
import hashlib
from io import BytesIO
from pathlib import Path
import shutil

from openpyxl import Workbook
import pytest

from backend.collectors.rigs.recovery import BREAKDOWNS, DATASET, parse_workbook
from backend.storage.path_io import atomic_write_csv, read_dataset_csv
from backend.recovery import api
from backend.recovery.process import run
from backend.recovery.store import Store
import pandas as pd


def workbook(rows, *, detail=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "NAM Weekly" if detail else "US Oil & Gas Split"
    if detail:
        sheet.append(
            [
                "US_PublishDate",
                "Country",
                "DrillFor",
                "County",
                "Basin",
                "Rig Count Value",
            ]
        )
    else:
        sheet.append(["Report date", "Total", "Oil", "Gas", "Miscellaneous"])
    for row in rows:
        sheet.append(row)
    result = BytesIO()
    book.save(result)
    return result.getvalue()


def test_detail_preserves_holiday_date_and_publisher_dimensions():
    content = workbook(
        [
            (datetime(2025, 12, 30), "United States", "Oil", "Reeves", "Permian", 50),
            ("2025-12-30", "United States", "Gas", "", "", 10),
            ("2025-12-30", "United States", "Miscellaneous", "", "", 2),
            ("2025-12-30", "Canada", "Oil", "", "", 20),
        ],
        detail=True,
    )
    counts, cells = parse_workbook(content)
    assert counts == {"2025-12-30": (62, 50, 10, 2)}
    assert cells[("2025-12-30", "US", "oil", "", "Reeves", "Permian", "", "")] == 50
    assert sum(value for key, value in cells.items() if key[1] == "CA") == 20


def test_detail_keeps_distinct_weeks_from_multiple_tabs():
    book = Workbook()
    for i, day in enumerate(("2025-12-30", "2026-01-09")):
        sheet = book.active if i == 0 else book.create_sheet()
        sheet.title = f"Weekly Detail {i}"
        sheet.append(["Report date", "Country", "DrillFor", "Basin", "Rig Count Value"])
        sheet.append([day, "US", "Oil", "Permian", 50])
        sheet.append([day, "US", "Gas", "Haynesville", 10])
    output = BytesIO()
    book.save(output)
    counts, cells = parse_workbook(output.getvalue())
    assert set(counts) == {"2025-12-30", "2026-01-09"}
    assert {key[0] for key in cells} == set(counts)
    assert len(cells) == 4


def test_summary_rejects_unreconciled_counts_and_conflicting_rows():
    with pytest.raises(ValueError, match="do not reconcile"):
        parse_workbook(workbook([("2025-12-30", 63, 50, 10, 2)]))
    with pytest.raises(ValueError, match="Conflicting"):
        parse_workbook(
            workbook([("2025-12-30", 62, 50, 10, 2), ("2025-12-30", 63, 51, 10, 2)])
        )


@pytest.mark.integration
def test_recovery_workbook_preserves_history_and_publishes_new_week(
    tmp_path, monkeypatch
):
    (tmp_path / "config").mkdir()
    repo = Path(__file__).resolve().parents[1]
    for name in ("recovery.json", "data_sources.json"):
        shutil.copyfile(repo / "config" / name, tmp_path / "config" / name)
    monkeypatch.setattr(api, "spawn_processor", lambda *_: None)
    old = pd.DataFrame(
        [
            {
                "source": "Baker Hughes via AOGR",
                "series": "us_rig_count_weekly",
                "observation_date": day,
                "total_rigs": value,
                "oil_rigs": 50,
                "gas_rigs": 10,
                "misc_rigs": 2,
                "component_residual_rigs": value - 62,
                "release_date": day,
                "available_date": day,
                "availability_quality": "source_report_date",
                "downloaded_at": "2026-01-03T00:00:00+00:00",
            }
            for day, value in [
                ("2025-12-12", 62),
                ("2025-12-19", 65),
                ("2025-12-26", 62),
            ]
        ]
    )
    atomic_write_csv(old, tmp_path / DATASET)
    content = workbook(
        [
            (day, "United States", "Oil", "Reeves", "Permian", 50)
            for day in ("2025-12-12", "2025-12-19", "2025-12-30")
        ]
        + [
            (day, "United States", target, "", "", value)
            for day in ("2025-12-12", "2025-12-19", "2025-12-30")
            for target, value in (("Gas", 10), ("Misc", 2))
        ],
        detail=True,
    )
    staged = tmp_path / "data/recovery/incoming/workbook.part"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(content)
    registered = api.handle(
        tmp_path,
        "register-upload",
        {
            "direct": True,
            "source": "baker_hughes",
            "report": "north_america",
            "incoming": staged.name,
            "filename": "official.xlsx",
        },
    )
    upload_id = registered["data"]["upload"]["id"]
    assert run(tmp_path, upload_id) == 0
    actual = read_dataset_csv(tmp_path / DATASET)
    pd.testing.assert_frame_equal(
        actual.iloc[:3].reset_index(drop=True), old, check_dtype=False
    )
    assert actual.iloc[3]["observation_date"] == "2025-12-30"
    assert actual.iloc[3]["availability_quality"] == "manual_upload"
    assert set(read_dataset_csv(tmp_path / BREAKDOWNS)["workbook_sha256"]) == {
        hashlib.sha256(content).hexdigest(),
    }
    with Store(tmp_path) as store:
        report = store.upload(upload_id)["result"]["comparison"]
    assert report["matching_weeks"] == 1
    assert report["added_weeks"] == 1
    assert report["missing_workbook_dates"] == ["2025-12-26"]
    assert list(report["conflicts"]) == ["2025-12-19"]
    from backend.storage import for_root

    with for_root(tmp_path).read("fundamentals") as db:
        assert (
            db.execute("""
            SELECT count(*) FROM observations o JOIN series s ON o.series_id = s.id
            WHERE s.source='BakerHughes' AND o.period='2025-12-30'
        """).fetchone()[0]
            == 3
        )
