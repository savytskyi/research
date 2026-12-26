from datetime import date, datetime, timezone
from io import BytesIO
from zipfile import ZipFile

import pytest

from backend.markets.macro_market import us_data
from backend.markets.options.rates import rate_at, rate_provider


def test_board_discount_rate_and_weekly_levels_keep_native_periods():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(
            "h15_data.xml",
            """<DataSet>
            <Series SERIES_NAME="RIFSGFSM03_N.B" UNIT="Percent:_Per_Year" UNIT_MULT="1" FREQ="9">
                <Obs TIME_PERIOD="2026-12-10" OBS_STATUS="A" OBS_VALUE="4.25"/>
                <Obs TIME_PERIOD="2026-12-11" OBS_STATUS="ND"/>
            </Series>
            <Series SERIES_NAME="B1020NCBA" UNIT="Currency" UNIT_MULT="1000000" FREQ="19">
                <Obs TIME_PERIOD="2026-12-09" OBS_STATUS="A" OBS_VALUE="1403500"/>
            </Series></DataSet>""",
        )
    wanted = {
        "RIFSGFSM03_N.B": {
            "frequency": "daily",
            "expected_unit": "%",
            "publisher": {
                "unit": "Percent:_Per_Year",
                "multiplier": 1,
                "frequency": "9",
            },
        },
        "B1020NCBA": {
            "frequency": "weekly",
            "expected_unit": "billion USD",
            "publisher": {"unit": "Currency", "multiplier": 1000000, "frequency": "19"},
        },
    }
    evidence = {}
    assert us_data.parse_board(stream.getvalue(), wanted, evidence=evidence) == {
        "RIFSGFSM03_N.B": {"2026-12-10": 4.25, "2026-12-11": None},
        "B1020NCBA": {"2026-12-09": 1403.5},
    }
    assert set(evidence) == set(wanted)
    assert 'OBS_VALUE="4.25"' in evidence["RIFSGFSM03_N.B"]
    wanted["B1020NCBA"]["publisher"]["multiplier"] = 1
    with pytest.raises(ValueError, match="Unexpected Board definition"):
        us_data.parse_board(stream.getvalue(), wanted)


def test_treasury_derivations_use_matching_dates_and_compounding():
    basis = {
        "nominal_10y": {"2026-11-02": 4.5, "2026-11-03": 4.6, "2026-11-04": 4.7},
        "real_10y": {"2026-11-02": 2.0, "2026-11-04": None},
        "nominal_5y": {"2026-11-02": 4.1},
        "real_5y": {"2026-11-02": 2.1, "2026-11-03": 2.1},
        "nominal_30y": {"2026-10-29": 5.0, "2026-10-30": 5.2, "2026-11-02": 6.0},
        "real_30y": {"2026-10-30": 2.5, "2026-11-02": 2.8},
    }
    today = date(2026, 11, 5)
    assert us_data.derive("T5YIFR", basis, today) == {"2026-11-02": 3.0}
    assert us_data.derive("T10YIE", basis, today) == {"2026-11-02": 2.5}
    assert us_data.derive("T30YIEM", basis, today) == {"2026-10-01": 2.7}


def test_options_bank_discount_needs_capture_by_the_valuation_date(
    monkeypatch, tmp_path
):
    from backend.markets.options import rates

    monkeypatch.setattr(
        rates,
        "read_data_rows",
        lambda _: iter(
            [
                {
                    "observation_date": "2026-12-09",
                    "DTB3": "4.00",
                    "first_seen_at": "2026-12-09T22:00:00Z",
                },
                {
                    "observation_date": "2026-12-10",
                    "DTB3": "4.25",
                    "first_seen_at": "2026-12-11T00:00:00Z",
                },
            ]
        ),
    )
    chain = rate_provider(
        {
            "providers": [
                {
                    "type": "publisher_csv",
                    "dataset": "treasury_bill_3m_daily",
                    "column": "DTB3",
                    "basis": "bank_discount",
                    "maturity_days": 91,
                },
                {"type": "fixed", "rate": 0.04},
            ]
        },
        tmp_path,
    )
    quote = chain.rate(date(2026, 12, 10), 0.5)
    assert quote.source == "fed:h15:treasury_bill_3m_daily"
    assert quote.as_of == "2026-12-09"
    assert rates.growth_factor(
        "premium_paid_upfront", quote.rate, 91 / 365
    ) == pytest.approx(1 / (1 - 0.04 * 91 / 360))
    assert rates.growth_factor("futures_style_margin", quote.rate, 91 / 365) == 1
    assert rate_at(chain, datetime(2026, 12, 9, 21, tzinfo=timezone.utc), 0.5).fallback
    assert (
        rate_at(chain, datetime(2026, 12, 9, 22, tzinfo=timezone.utc), 0.5).as_of
        == "2026-12-09"
    )
    assert chain.rate(date(2026, 12, 8), 0.5).fallback


@pytest.mark.integration
def test_board_release_commits_as_a_unit(tmp_path):
    import json
    from types import SimpleNamespace

    from backend.storage.path_io import data_exists
    from backend.markets.macro_market.sync_us import sync

    definitions = {}
    for stock in ("M1", "M2"):
        definitions[stock.lower()] = {
            "series_id": stock + "SL",
            "expected_unit": "billion USD",
            "frequency": "monthly",
            "publisher": {
                "release": "h6",
                "key": stock + ".M",
                "unit": "Currency",
                "multiplier": 1000000000,
                "frequency": "129",
            },
        }
    config = tmp_path / "config"
    config.mkdir()
    (config / "fred_series.json").write_text(json.dumps(definitions))

    def payload(value):
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            series = (
                f'<Series SERIES_NAME="{stock}.M" UNIT="Currency" UNIT_MULT="1e+09" FREQ="129">'
                f'<Obs TIME_PERIOD="2026-10-31" OBS_STATUS="A" OBS_VALUE="{number}"/></Series>'
                for stock, number in (("M1", "45"), ("M2", value))
            )
            archive.writestr(
                "H6_data.xml", "<DataSet>" + "".join(series) + "</DataSet>"
            )
        return stream.getvalue()

    value = ""

    def request(url, **_):
        return SimpleNamespace(content=payload(value), url=url)

    when = datetime(2026, 12, 12, tzinfo=timezone.utc)
    assert sync(tmp_path, ["h6"], request=request, now=when) == ["h6"]
    path = us_data.clean_path(tmp_path, "m1", definitions["m1"])
    assert not data_exists(path)

    value = "54"
    assert sync(tmp_path, ["h6"], request=request, now=when) == []
    assert data_exists(path)
