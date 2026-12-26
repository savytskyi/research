import pytest

from backend.collectors.official_macro.sync import history, parse_bea, parse_bls


def test_bls_monthly_history_excludes_annual_average_and_missing_values():
    payload = {
        "status": "REQUEST_SUCCEEDED",
        "Results": {
            "series": [
                {
                    "seriesID": "LNS14000000",
                    "data": [
                        {"year": "1948", "period": "M01", "value": "3.4"},
                        {"year": "1948", "period": "M02", "value": "-"},
                        {"year": "1948", "period": "M13", "value": "3.8"},
                    ],
                }
            ]
        },
    }
    assert list(parse_bls(payload, "LNS14000000")) == [("1948-01-01", 3.4)]


def test_bea_gdp_converts_millions_to_billions_and_validates_basis():
    item = {
        "TableName": "T10106",
        "SeriesCode": "A191RX",
        "LineNumber": "1",
        "CL_UNIT": "Level",
        "METRIC_NAME": "Chained Dollars",
        "UNIT_MULT": "6",
        "DataValue": "10,250,000",
        "TimePeriod": "1990Q2",
    }
    note = {"NoteRef": "T10106", "NoteText": "[Billions of chained (2017) dollars]"}
    payload = {"BEAAPI": {"Results": {"Data": [item], "Notes": [note]}}}
    assert list(parse_bea(payload, "T10106", "Q", "A191RX", "1")) == [
        ("1990-04-01", 10250)
    ]
    note["NoteText"] = "[Billions of chained (2012) dollars]"
    with pytest.raises(ValueError, match="definition changed"):
        list(parse_bea(payload, "T10106", "Q", "A191RX", "1"))


def test_history_rejects_duplicate_observations():
    points = [("1948-01-01", 3.4), ("1948-01-01", 3.5)]
    with pytest.raises(ValueError, match="invalid publisher history"):
        history("UNRATE", points, "1948-01-01")


def test_bls_bulk_matches_native_series_and_skips_annual_rows():
    from backend.collectors.official_macro.sync import parse_bls_bulk

    flat = (
        b"series_id \tyear\tperiod\tvalue\tfootnote_codes\n"
        b"CUSR0000SA0     \t2026\tM01\t325.1\t\n"
        b"CUUR0000SA0     \t2026\tM01\t324.9\t\n"
        b"CUSR0000SA0     \t2026\tM13\t326.0\t\n"
    )
    assert list(parse_bls_bulk(flat, "CUSR0000SA0")) == [("2026-01-01", 325.1)]


def test_bls_http_200_quota_is_unavailable():
    from backend.collectors.official_macro.sync import Unavailable

    payload = {
        "status": "REQUEST_NOT_PROCESSED",
        "message": ["Daily threshold for total number of requests has been reached"],
        "Results": {},
    }
    with pytest.raises(Unavailable, match="quota exhausted"):
        list(parse_bls(payload, "LNS14000000"))


def test_census_rejects_noncomparable_data():
    from backend.collectors.official_macro.sync import parse_census

    header = [
        "cell_value",
        "category_code",
        "data_type_code",
        "seasonally_adj",
        "geo_level_code",
        "error_data",
        "time",
    ]
    values = ["720,500", "44X72", "SM", "yes", "US", "no", "2026-04"]
    assert list(
        parse_census([header, values], category="44X72", item="SM", frequency="M")
    ) == [("2026-04-01", 720500)]
    values[3] = "no"
    with pytest.raises(ValueError, match="series definition"):
        list(parse_census([header, values], category="44X72", item="SM", frequency="M"))


def test_claims_current_history_uses_vintage_store_dataset_ids(monkeypatch, tmp_path):
    from datetime import date

    from backend.collectors.official_macro.sync import collect_claims
    from backend.markets.energy import db
    from backend.markets.macro_market import publisher_vintages

    def reading(day, period, number, dataset="DOL-claims/ICSA"):
        return dict(
            source_dataset=dataset,
            publication_date=day,
            available_at=f"{day}T13:30:00+00:00",
            period=period,
            value=number,
            edition=day,
            edition_hash=day,
            receipt_path=f"{day}.json",
        )

    records = [
        reading("2026-01-08", "2026-01-03", 200_000),
        reading("2026-01-15", "2026-01-03", 201_000),
        reading("2026-01-15", "2026-01-10", 202_000),
        reading("2026-01-15", "2026-01-10", 100, "other"),
        reading("2026-01-22", "2026-01-10", 205_000),
    ]
    monkeypatch.setattr(db, "Database", lambda root: root)
    monkeypatch.setattr(publisher_vintages, "records", lambda *args, **kw: records)
    values, receipts = collect_claims(tmp_path, date(2026, 1, 15))
    assert list(values["ICSA"]) == [201_000, 202_000]
    assert receipts == ["2026-01-15.json"]


@pytest.mark.parametrize(
    ("code", "first", "period", "category"),
    [
        ("HOUST", "1959", "1959-01", "ASTARTS"),
        ("PERMIT", "1960", "1960-01", "APERMITS"),
    ],
)
def test_census_housing_requests_seasonally_adjusted_annual_rates(
    tmp_path, code, first, period, category
):
    from datetime import date

    from requests import Response

    from backend.collectors.official_macro.sync import collect_census

    def request(url, *, params, allow_redirects, **kwargs):
        assert url == "https://api.census.gov/data/timeseries/eits/resconst"
        assert not allow_redirects
        assert params["category_code"] == category
        assert params["data_type_code"] == "TOTAL"
        assert params["seasonally_adj"] == "yes"
        assert params["time"] == f"from {first} to 2026"
        response = Response()
        response.status_code = 200
        response.json = lambda: [
            [
                "cell_value",
                "category_code",
                "data_type_code",
                "seasonally_adj",
                "geo_level_code",
                "error_data",
                "time",
            ],
            ["1,267", category, "TOTAL", "yes", "US", "no", period],
        ]
        return response

    frame, _ = collect_census(
        tmp_path, code, date(2026, 12, 14), "fixture-key", request=request
    )
    assert list(frame[code]) == [1267]


def test_census_denial_and_missing_key_are_safe_unavailable_states(tmp_path):
    from datetime import date

    from requests import Response

    from backend.collectors.official_macro.sync import Unavailable, collect_census

    def request(url, *, params, **kwargs):
        response = Response()
        response.status_code = 403
        response.url = f"{url}?key={params['key']}"
        response.headers["CF-RAY"] = "mock-ray"
        response._content = b"Sorry, you have been blocked: fixture-key"
        response.raise_for_status()

    today = date(2026, 12, 14)
    with pytest.raises(Unavailable, match="Cloudflare access block") as failure:
        collect_census(tmp_path, "RSAFS", today, "fixture-key", request=request)
    assert "fixture-key" not in str(failure.value)
    assert not list(tmp_path.iterdir())
    with pytest.raises(Unavailable, match="CENSUS_API_KEY required"):
        collect_census(tmp_path, "BUSINV", today, " ", request=request)


def test_census_uses_the_published_inventories_dictionary(tmp_path):
    from datetime import date

    from requests import Response

    from backend.collectors.official_macro.sync import Unavailable, collect_census

    def request(url, **kwargs):
        assert url == "https://www.census.gov/econ/currentdata/datasets/mti-s-api.xml"
        assert "params" not in kwargs
        response = Response()
        response.status_code = 403
        response.url = url
        response.raise_for_status()

    with pytest.raises(Unavailable, match="HTTP 403"):
        collect_census(
            tmp_path, "BUSINV", date(2026, 12, 14), "fixture-key", request=request
        )
