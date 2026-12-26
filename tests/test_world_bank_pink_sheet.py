"""Offline Pink Sheet fixtures. Production and provider data are untouched."""

from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from backend.storage.path_io import read_dataset_csv
from backend.collectors.world_bank import pink_sheet


NOW = datetime(1960, 3, 5, tzinfo=timezone.utc)
URL = "https://thedocs.worldbank.org/en/doc/fixture/related/CMO-Historical-Data-Monthly.xlsx"


def workbook(value=34.9, unit="($/troy oz)", last_month="1960M02"):
    book = Workbook()
    sheet = book.active
    sheet.title = "Monthly Prices"
    for row in (
        ["Pink Sheet"],
        ["monthly prices in nominal US dollars"],
        [],
        [],
        ["", "Silver", "Gold"],
        ["", "($/troy oz)", unit],
        ["1960M01", 0.91, value],
        [last_month, "…", 35.1],
    ):
        sheet.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def test_pink_sheet_matches_publisher_workbook_and_preserves_a_missing_month():
    assert (
        pink_sheet.workbook_url(
            f'<a href="{URL}">Monthly</a><a href="{URL}">Same workbook</a>'
        )
        == URL
    )
    with pytest.raises(ValueError, match="one World Bank"):
        pink_sheet.workbook_url(
            f'<a href="{URL.replace("thedocs.worldbank.org", "example.test")}">Monthly</a>'
        )
    parsed = pink_sheet.parse_workbook(workbook(), date(1960, 3, 1))
    assert parsed["gold"].tolist() == [34.9, 35.1]
    assert parsed["silver"].isna().tolist() == [False, True]
    with pytest.raises(ValueError, match="unit"):
        pink_sheet.parse_workbook(workbook(unit="USD/kg"), NOW.date())
    with pytest.raises(ValueError, match="observation month"):
        pink_sheet.parse_workbook(workbook(last_month="1960M03"), NOW.date())


@pytest.mark.integration
def test_pink_sheet_revision_is_durable_and_failed_workbook_preserves_history(tmp_path):
    requests = []
    payload = workbook()

    def request(url, **kwargs):
        requests.append(url)
        return SimpleNamespace(text=f'<a href="{URL}">Monthly</a>', content=payload)

    initial = pink_sheet.sync(tmp_path, request=request, now=NOW)
    assert initial["added"] == 2
    assert (
        pink_sheet.sync(tmp_path, request=request, now=NOW + timedelta(days=2))
        == initial
    )
    assert len(requests) == 2

    payload = workbook(value=34.95)
    revised = pink_sheet.sync(tmp_path, request=request, now=NOW + timedelta(days=8))
    assert revised["revised"] == 1
    assert revised["receipt"] != initial["receipt"]
    assert (tmp_path / initial["receipt"]).is_file()
    assert (tmp_path / revised["receipt"]).is_file()
    assert not (tmp_path / pink_sheet.DATASET).exists()
    assert read_dataset_csv(tmp_path / pink_sheet.DATASET)["gold"].tolist() == [
        34.95,
        35.1,
    ]

    payload = workbook(unit="invalid")
    with pytest.raises(ValueError, match="unit"):
        pink_sheet.sync(tmp_path, request=request, now=NOW + timedelta(days=16))
    assert read_dataset_csv(tmp_path / pink_sheet.DATASET)["gold"].tolist() == [
        34.95,
        35.1,
    ]
