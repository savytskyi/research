import csv
from io import StringIO
import json

import pytest

from backend.markets.macro_market.data import load, parse
from backend.markets.macro_market.publisher_series import BINDINGS


def csv_rows(rows):
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def test_oecd_bond_snapshots_require_every_bound_country_and_retain_break_flags():
    dataset = "oecd_bond_yields"
    rows = []
    for key in BINDINGS[dataset]:
        dimensions = (
            "REF_AREA FREQ MEASURE UNIT_MEASURE ACTIVITY ADJUSTMENT "
            "TRANSFORMATION TIME_HORIZ METHODOLOGY"
        ).split()
        rows.append(
            dict(
                zip(dimensions, key.split(".")),
                DATAFLOW="OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0)",
                UNIT_MULT="0",
                BASE_PER="",
                TIME_PERIOD="2026-01",
                OBS_VALUE="3.5",
                OBS_STATUS="B",
            )
        )
    pairs = list(
        load(json.dumps({"dataset": dataset, "series": parse(dataset, csv_rows(rows))}))
    )
    assert len(pairs) == 16
    series, points = next(pair for pair in pairs if pair[0].country == "CA")
    assert (series.source, series.unit, series.metadata["native_key"]) == (
        "OECD",
        "%",
        "CAN.M.IRLT.PA._Z._Z._Z._Z.N",
    )
    assert points[0].metadata["status"] == "B"
    with pytest.raises(ValueError, match="Missing publisher series"):
        parse(dataset, csv_rows(rows[1:]))
    rows[0]["BASE_PER"] = "2021"
    with pytest.raises(ValueError, match="base period"):
        parse(dataset, csv_rows(rows))


def test_imf_gdp_validates_ifs_reference_period_and_rescales_local_currency():
    dataset = "imf_real_gdp"
    rows = []
    for key, binding in BINDINGS[dataset].items():
        fields = (
            "COUNTRY INDICATOR PRICE_TYPE S_ADJUSTMENT TYPE_OF_TRANSFORMATION FREQUENCY"
        )
        rows.append(
            dict(
                zip(fields.split(), key.split(".")),
                STRUCTURE_ID="IMF.STA:QNEA(7.0.0)",
                SCALE="0",
                IFS_FLAG="true",
                REFERENCE_PERIOD_REPORTED=binding["reference_period"],
                TIME_PERIOD="2026-Q2",
                OBS_VALUE="370000000",
            )
        )
    cases = parse(dataset, csv_rows(rows))
    case = cases["ZAF.B1GQ.Q.SA.XDC.Q"]
    assert case["points"]["2026-04-01"]["value"] == 370
    assert case["meta"]["reference_period"] == "2022"
    rows[-1]["REFERENCE_PERIOD_REPORTED"] = "2020"
    with pytest.raises(ValueError, match="reference period"):
        parse(dataset, csv_rows(rows))
