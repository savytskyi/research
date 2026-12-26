"""Document parser tests with fabricated values and source-specific layouts."""

import pytest

from backend.collectors.asian_oil.parsers import pdf_text, ppac_demand_text
from backend.collectors.petroleum_trade.epdk import report
from tests.synthetic_documents import epdk_word, text_pdf


def test_ppac_pdf_distinguishes_monthly_total_and_growth_only():
    lines = [
        "June 2024",
        "Table 1 Petroleum Products Consumption (Quantity in TMT)",
        "June-      June-",
        "2023       2024",
        "Sensitive   50   20   25   25",
        "Other       30   12   15   25",
        "Exempt      20    8   10   25",
        "Total           40   50",
    ]
    rows = ppac_demand_text(pdf_text(text_pdf(lines)))
    assert [(r["period"], r["value"], r["previous_year_total_TMT"]) for r in rows] == [
        ("2024-06", 50, 40)
    ]
    growth_only = text_pdf(
        ["June 2024", "Consumption grew by 25% compared to June 2023."]
    )
    with pytest.raises(ValueError, match="absolute monthly consumption"):
        ppac_demand_text(pdf_text(growth_only))


def test_epdk_word_keeps_blank_crude_separate_from_refined_quantity():
    task = {"period": "2024-07", "url": "https://example.test/fixture.docx"}
    content = epdk_word()
    rows = report(content, task)
    assert len(rows) == 4  # Two products for one partner and the published total.
    assert {r["flow"] for r in rows} == {"imports"}
    partner = {
        r["product"]: r["measures"]["quantity"]
        for r in rows
        if r["partner_kind"] == "country"
    }
    assert partner == {"crude": None, "diesel_regulatory_blends": 7.5}
    with pytest.raises(ValueError, match="reporting month mismatch"):
        report(content, {**task, "period": "2024-06"})


def test_japan_customs_excludes_unreleased_months_and_preserves_blank_quantity():
    from backend.collectors.petroleum_trade.national import japan
    from tests.synthetic_documents import japan_trade_csv

    config = {
        "start": "2024-01",
        "japan": {
            "countries": {"901": {"iso2": "NO", "name": "Norway"}},
            "imports_detail_valid_from": "2025-01",
        },
    }
    task = {
        "year": 2024,
        "last_month": 2,
        "flow": "imports",
        "published_at": "2024-03-20",
        "release_status": "fixture",
        "url": "https://example.test/japan.csv",
    }
    rows = japan(japan_trade_csv(), task, config)
    assert [(r["period"], r["measures"]) for r in rows] == [
        ("2024-01", {"trade_value": 2, "quantity1": 0}),
        ("2024-02", {"trade_value": 7, "quantity1": None}),
    ]
    denominator = japan(
        japan_trade_csv(total=True), {**task, "scope": "totals"}, config
    )
    assert {r["partner_kind"] for r in denominator} == {"total"}
    with pytest.raises(ValueError, match="year/direction"):
        japan(japan_trade_csv(), {**task, "flow": "exports"}, config)


def test_india_trade_uses_monthly_column_and_requires_units():
    from backend.collectors.petroleum_trade.national import india
    from tests.synthetic_documents import india_trade_html

    config = {
        "india": {
            "countries": {},
            "codes": {
                "27090000": {
                    "valid_from": "2024-01",
                    "unit": "KGS",
                    "product": "crude",
                }
            },
        }
    }
    task = {
        "period": "2024-01",
        "code": "27090000",
        "flow": "imports",
        "measure": "quantity",
        "url": "https://example.test/india",
    }
    rows = india(india_trade_html(), task, config)
    assert [(r["partner"], r["measures"]["quantity"]) for r in rows] == [
        ("NO", 1200),
        ("WORLD", 1500),
    ]
    with pytest.raises(ValueError, match="physical unit"):
        india(india_trade_html("Liters"), task, config)
    with pytest.raises(ValueError, match="monthly columns"):
        india(india_trade_html(), {**task, "period": "2024-02"}, config)


def test_epdk_annex_ignores_company_rows_after_published_total():
    from backend.collectors.petroleum_trade.epdk import annex
    from tests.synthetic_documents import epdk_export_annex

    task = {"period": "2024-07", "url": "https://example.test/annex.xlsx"}
    rows = annex(epdk_export_annex(), task)
    assert {(r["partner_kind"], r["flow"]) for r in rows} == {
        ("country", "exports"),
        ("total", "exports"),
    }
    assert [r["measures"]["quantity"] for r in rows] == [7, None, 7, None]
    with pytest.raises(ValueError, match="monthly title mismatch"):
        annex(epdk_export_annex(), {**task, "period": "2024-06"})
