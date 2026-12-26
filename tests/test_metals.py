from datetime import date
from io import StringIO
import json

import pytest

import backend.storage as storage
from backend.markets.metals import data
from backend.markets.metals.read import PUBLICATION, publish, read
from backend.markets.metals.sync import save


def test_yearbook_separates_mine_and_refinery_and_preserves_editions():
    lines = StringIO(
        "COMMODITY,COMMODITY_FORM,FORM_DETAIL,COUNTRY_OR_REGION,YEAR,QUANTITY,UNITS,UNIT_DETAIL,"
        "STATISTIC_NOTES,DATA_SOURCE\n"
        'Copper,Mine,Grand total,"World, total",2020,20,Metric tons,Copper content,<null>,MYB_2020_Copper_Table20\n'
        'Copper,Mine,Grand total,"World, total",2020,21,Metric tons,Copper content,Revised.,MYB_2021_Copper_Table20\n'
        'Copper,Refinery,Grand total,"World, total",2020,24,Metric tons,Copper content,<null>,MYB_2021_Copper_Table22\n'
        'Copper,Smelter,Grand total,"World, total",2020,60,Metric tons,Copper content,<null>,MYB_2021_Copper_Table21\n'
        'Gold,Mine,Unspecified,"World, total",2020,3000000,Kilograms,Gold content,<null>,MYB_2020_Gold_Table8\n'
    )
    assert [
        (metal, metric, value, edition)
        for metal, metric, _, value, _, edition in data.yearbook(lines)
    ] == [
        ("copper", "mine", 20, 2020),
        ("copper", "mine", 21, 2021),
        ("copper", "refined", 24, 2021),
        ("gold", "mine", 3000, 2020),
    ]


def test_treasury_requires_a_complete_statement():
    rows = [
        dict(record_date="2025-01-31", src_line_nbr=str(i), fine_troy_ounce_qty="1.125")
        for i in range(1, 9)
    ]
    assert list(data.reserves(rows)) == [
        ("gold", "us_reserves", date(2025, 1, 31), 9.0, "")
    ]
    with pytest.raises(ValueError, match="Incomplete"):
        list(data.reserves(rows[:-1]))


def test_comtrade_uses_net_weight_and_preserves_estimate_flags():
    row = dict(
        reporterCode=156,
        partnerCode=0,
        partner2Code=0,
        customsCode="C00",
        motCode=0,
        period=2024,
        cmdCode="260300",
        flowCode="M",
        netWgt=1234,
        isNetWgtEstimated=True,
    )
    [(metal, metric, period, tonnes, note)] = data.trade([row], 2024)
    assert (metal, metric, period, tonnes) == (
        "copper",
        "concentrates_imports",
        date(2024, 1, 1),
        1.234,
    )
    assert "estimated" in note
    assert list(data.trade([dict(row, netWgt=None)], 2024)) == []
    with pytest.raises(ValueError, match="outside"):
        list(data.trade([dict(row, partnerCode=842)], 2024))


@pytest.mark.integration
def test_observation_revisions_and_retries(tmp_path):
    db = storage.for_root(tmp_path).database("fundamentals")
    observed = date(2024, 1, 1)
    first, second = date(2025, 2, 1), date(2026, 2, 1)
    url = "https://example.test/data.csv"
    row = ("copper", "mine", observed, 20, "")
    assert save(db, "usgs_myb", url, first, [(*row, 2024)]) == 1
    assert save(db, "usgs_mcs", url, first, [row]) == 1
    assert save(db, "usgs_mcs", url, first, [row]) == 0
    assert (
        save(
            db, "usgs_mcs", url, second, [("copper", "mine", observed, 21, "Revised.")]
        )
        == 1
    )
    assert read(tmp_path, "copper")["points"][0]["value"] == 21
    revisions = read(tmp_path, "copper", "mine", observed)["revisions"]
    assert len(revisions) == 3
    assert revisions[0]["published"] == "2026-02-01"
    assert revisions[-1]["source"] == "usgs_mcs"

    publish(tmp_path, db)
    publication = json.loads((tmp_path / PUBLICATION).read_text())
    assert publication["points"]["copper"][0]["value"] == 21
    assert len(publication["revisions"]) == 3
