from datetime import datetime, timezone
import json

import pytest

from backend.markets.energy.store import Store
from backend.common.common import CONFIG


def test_cycle_eurostat_confidence_retains_signed_percentage_point_balance():
    from backend.collectors.eurostat.adapter import load

    axes = {
        "freq": ["M"],
        "indic": ["BS-CSMCI"],
        "s_adj": ["SA"],
        "unit": ["BAL"],
        "geo": ["DE"],
        "time": ["2026-10"],
    }
    payload = {
        "class": "dataset",
        "version": "2.0",
        "id": list(axes),
        "size": [1] * len(axes),
        "dimension": {
            dim: {"category": {"index": codes}} for dim, codes in axes.items()
        },
        "value": {"0": -10.5},
    }
    [(series, points)] = list(
        load(
            json.dumps({"dataset": "consumer_confidence", "payload": payload}).encode()
        )
    )
    Store._prepare("Eurostat", [(series, points)])
    assert (series.country, series.unit, points[0].value) == ("DE", "pp", -10.5)


def test_h10_admin_freshness_follows_age_between_weekly_releases():
    from backend.markets.energy.health_report import freshness

    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    assert freshness("2026-11-30", 12, now, "FRED", "daily", "DEXUSEU") == "fresh"
    assert freshness("2026-11-30", 12, now, "FRED", "daily", "DGS10") == "stale"


def test_admin_keeps_pending_and_failed_fred_series_with_retained_coverage():
    from backend.markets.energy.health_report import macro_dataset_health

    details = [
        {
            "dataset": "sp500_daily",
            "first_observation": "2016-12-01",
            "latest_non_null_observation": "2026-10-01",
            "value_coverage": {"non_null_records": 900},
            "published": True,
            "freshness": "fresh",
        }
    ]
    checks = [
        {"dataset": "sp500_daily", "status": "error", "detail": "Provider unavailable"}
    ]
    rows = {
        row["series_code"]: row
        for row in macro_dataset_health(CONFIG.parent, "FRED", details, checks, [])
    }
    assert rows["SP500"]["status"] == "error"
    assert rows["SP500"]["error"] == "Provider unavailable"
    assert rows["SP500"]["published_series"] == 1
    assert rows["SP500"]["numeric_observations"] == 900
    assert rows["USREC"]["status"] == "pending"
    assert rows["USREC"]["freshness"] == "missing"
    assert "DCOILWTICO" not in rows
    assert "DGS10" not in rows


def test_admin_keeps_alfred_coverage_after_failed_vintage_check():
    from backend.markets.energy.health_report import vintage_dataset_health

    state = {
        "components": [
            {
                "source_series_id": "USREC",
                "first_verified_observation": "2016-12-01",
                "latest_verified_observation": "2026-12-01",
                "vintage_records": 4427,
                "last_successful_upstream_fetch": "2026-12-01T00:00:00Z",
            }
        ],
        "errors": [{"series": "USREC", "detail": "Provider unavailable"}],
    }
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    rows = {
        row["series_code"]: row
        for row in vintage_dataset_health(CONFIG.parent, state, now)
    }
    assert rows["USREC"]["vintage_records"] == 4427
    assert rows["USREC"]["status"] == "error"
    assert rows["USREC"]["freshness"] == "stale"
    assert rows["USREC"]["error"] == "Provider unavailable"
    assert rows["CFNAIMA3"]["status"] == "pending"
    assert "DCOILWTICO" not in rows
    assert "DGS10" not in rows


def test_admin_keeps_retired_fred_vintages_and_reports_unavailable_publisher():
    from backend.markets.energy.health_report import (
        macro_dataset_health,
        vintage_dataset_health,
    )
    from backend.markets.macro_market.us_data import BEA

    state = {"components": [{"source_series_id": "GDPC1", "vintage_records": 50}]}
    rows = vintage_dataset_health(
        CONFIG.parent, state, datetime(2026, 12, 10, tzinfo=timezone.utc)
    )
    item = next(row for row in rows if row["series_code"] == "GDPC1")
    assert item["vintage_records"] == 50
    assert item["status"] == "retained"

    rows = macro_dataset_health(
        CONFIG.parent,
        BEA,
        [],
        [
            {
                "dataset": "real_gdp_quarterly",
                "status": "unavailable",
                "detail": "HTTP 403",
            }
        ],
        [],
    )
    item = next(row for row in rows if row["series_code"] == "GDPC1")
    assert item["status"] == "unavailable"
    assert item["freshness"] == "missing"
    assert item["error"] == "HTTP 403"


def test_eurostat_macro_preserves_fixed_membership_and_observation_flags():
    from backend.collectors.eurostat.adapter import load

    axes = {
        "freq": ["Q"],
        "unit": ["CLV_PCH_SM"],
        "s_adj": ["SCA"],
        "na_item": ["B1GQ"],
        "geo": ["DE", "EA20", "EA21"],
        "time": ["2026-Q2"],
    }
    payload = {
        "class": "dataset",
        "version": "2.0",
        "id": list(axes),
        "size": [len(codes) for codes in axes.values()],
        "dimension": {
            dim: {"category": {"index": codes}} for dim, codes in axes.items()
        },
        "value": {"0": 0.3, "1": 0.6, "2": 0.7},
        "status": {"2": "p"},
    }
    batches = list(
        load(json.dumps({"dataset": "real_gdp", "payload": payload}).encode())
    )
    Store._prepare("Eurostat", batches)
    assert [(series.country, series.region) for series, _ in batches][1:] == [
        (None, "Euro area (20)"),
        (None, "Euro area (21)"),
    ]
    assert batches[2][1][0].metadata["status"] == "p"
    assert batches[2][0].metadata["native"]["unit"] == "CLV_PCH_SM"


def test_bis_rates_preserve_instrument_definitions_and_validate_units():
    from backend.markets.macro_market.data import load, parse

    header = (
        "FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,COMPILATION,SOURCE_REF,TIME_PERIOD,"
        "OBS_VALUE,OBS_STATUS,OBS_PRE_BREAK\n"
    )
    body = "M,CN,368,0,One-year loan prime rate,People's Bank of China,2026-01,3,A,\n"
    batches = list(
        load(
            json.dumps(
                {
                    "dataset": "policy_rates",
                    "series": parse("policy_rates", (header + body).encode()),
                }
            ).encode()
        )
    )
    Store._prepare("BIS", batches)
    [(series, points)] = batches
    assert (series.country, series.source_series_id, series.metadata["definition"]) == (
        "CN",
        "WS_CBPOL",
        "One-year loan prime rate",
    )
    assert (points[0].period, points[0].value) == ("2026-01-01", 3)
    with pytest.raises(ValueError, match="key or unit"):
        parse("policy_rates", (header + body.replace(",368,", ",882,")).encode())


def test_cftc_fx_keeps_signed_net_contracts_and_retains_native_fields():
    from backend.collectors.cftc.fx import CODE, FIELDS, SOURCE, load
    import csv
    from io import StringIO

    buffer = StringIO()
    writer = csv.DictWriter(
        buffer,
        fieldnames=[
            CODE,
            "observation_date",
            "FutOnly_or_Combined",
            "Market_and_Exchange_Names",
            "Contract_Units",
            *FIELDS,
        ],
    )
    writer.writeheader()
    row = {
        **dict.fromkeys(FIELDS, "200.0"),
        "Lev_Money_Positions_Long_All": "25.0",
        CODE: "099741",
        "FutOnly_or_Combined": "FutOnly",
        "Market_and_Exchange_Names": "EURO FX",
        "Contract_Units": "EUR 125,000",
    }
    for date in ("2006-06-27", "2006-07-03"):
        writer.writerow({**row, "observation_date": date})
    batches = list(load(buffer.getvalue().encode()))
    Store._prepare(SOURCE, batches)
    series, points = next(
        batch
        for batch in batches
        if batch[0].source_series_id == "tff_fx/leveraged_net"
    )
    assert (series.region, series.frequency, points[0].value) == (
        "Euro area",
        "weekly",
        -175,
    )
    assert points[0].metadata["native"] == {
        "Lev_Money_Positions_Long_All": 25,
        "Lev_Money_Positions_Short_All": 200,
    }


def test_focused_macro_sources_do_not_scan_unrelated_storage(tmp_path, monkeypatch):
    from backend.markets.energy import adapters

    def unexpected_scan(*_args):
        pytest.fail("A focused Macro refresh scanned unrelated stored CSVs")

    monkeypatch.setattr(adapters, "stored_csv", unexpected_scan)
    jobs = adapters.datasets(tmp_path, sources=("BIS", "ECB", "CFTC TFF"))
    assert {job.source for job in jobs} == {"BIS", "ECB", "CFTC TFF"}


def test_liquidity_sdmx_keeps_currency_scale_and_publisher_period():
    from backend.markets.macro_market.data import load, parse

    fixtures = {
        "central_bank_assets": (
            "FREQ,REF_AREA,COMP_METHOD,UNIT_MEASURE,CURRENCY,TRANSFORMATION,UNIT_MULT,TITLE,"
            "COMPILING_ORG,DATA_COMP,COVERAGE,SUPP_INFO_BREAKS,TIME_PERIOD,OBS_VALUE,OBS_STATUS,OBS_PRE_BREAK\n"
            "M,CN,B,XDC,CNY,B,9,China total assets,PBoC,Source compilation,Coverage,Jan 2002,2025-01,46657.47,A,\n"
            "M,CN,B,USD,_Z,B,9,China total assets USD,BIS,Source compilation,Coverage,,2025-01,6400,A,\n",
            [
                (
                    "WS_CBTA.M.CN.B.USD._Z.B",
                    "billion USD",
                    "monthly",
                    "2025-01-01",
                    "2025-01",
                    6400,
                ),
                (
                    "WS_CBTA.M.CN.B.XDC.CNY.B",
                    "billion CNY",
                    "monthly",
                    "2025-01-01",
                    "2025-01",
                    46657.47,
                ),
            ],
        ),
        "global_liquidity": (
            "FREQ,CURR_DENOM,BORROWERS_CTY,BORROWERS_SECTOR,LENDERS_SECTOR,L_POS_TYPE,L_INSTR,"
            "UNIT_MEASURE,TITLE,UNIT_MULT,TIME_PERIOD,OBS_VALUE,OBS_STATUS,OBS_PRE_BREAK\n"
            "Q,USD,3P,N,A,I,B,771,Credit growth,0,2025-Q1,4.2,A,\n",
            [
                (
                    "WS_GLI.Q.USD.3P.N.A.I.B.771",
                    "%",
                    "quarterly",
                    "2025-01-01",
                    "2025-Q1",
                    4.2,
                )
            ],
        ),
        "euro_asset_purchases": (
            "KEY,FREQ,UNIT,UNIT_MULT,TITLE,TITLE_COMPL,TIME_PERIOD,OBS_VALUE,OBS_STATUS,OBS_PRE_BREAK\n"
            "OMO.M.I9.P.PSPP._Z.MNP._Z.EUR,M,EUR,6,PSPP net purchases,PSPP net purchases,2026-10,-28397,A,\n",
            [
                (
                    "OMO.M.I9.P.PSPP._Z.MNP._Z.EUR",
                    "million EUR",
                    "monthly",
                    "2026-10-01",
                    "2026-10",
                    -28397,
                )
            ],
        ),
        "eurosystem_securities": (
            "KEY,FREQ,UNIT,UNIT_MULT,TITLE,TITLE_COMPL,TIME_PERIOD,OBS_VALUE,OBS_STATUS,OBS_PRE_BREAK\n"
            "ILM.W.U2.C.A070100.U2.EUR,W,EUR,6,Securities held,Securities held for policy,2025-W01,4282057,P,\n",
            [
                (
                    "ILM.W.U2.C.A070100.U2.EUR",
                    "million EUR",
                    "weekly",
                    "2024-12-30",
                    "2025-W01",
                    4282057,
                )
            ],
        ),
    }
    for dataset, (csv_text, expected) in fixtures.items():
        series = parse(dataset, csv_text.encode())
        batches = list(load(json.dumps({"dataset": dataset, "series": series})))
        Store._prepare(batches[0][0].source, batches)
        assert [
            (
                meta.source_series_id,
                meta.unit,
                meta.frequency,
                point.period,
                point.metadata["native_period"],
                point.original_value,
            )
            for meta, (point,) in batches
        ] == expected
        assert all(point.original_unit == meta.unit for meta, (point,) in batches)
    csv_text = fixtures["central_bank_assets"][0].replace("CNY,B,9", "JPY,B,9")
    with pytest.raises(ValueError, match="currency"):
        parse("central_bank_assets", csv_text.encode())
