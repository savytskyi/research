from datetime import date

from backend.markets.equities.etf_sync import flow_rows, portfolio_rows
from backend.markets.equities import etfs
from backend.markets.equities.etfs import changes, compare


def test_nport_uses_month_ends_and_preserves_zero_net_flows():
    row = {
        "SALES_FLOW_MON1": "12",
        "REDEMPTION_FLOW_MON1": "20",
        "SALES_FLOW_MON2": "5",
        "REDEMPTION_FLOW_MON2": "5",
        "SALES_FLOW_MON3": "",
        "REDEMPTION_FLOW_MON3": "10",
    }
    result = list(flow_rows("SPY", date(2024, 4, 30), date(2024, 6, 20), "test", row))
    assert [(r["date"], r["net_flow"]) for r in result] == [
        (date(2024, 2, 29), -8),
        (date(2024, 3, 31), 0),
    ]


def test_compare_uses_security_identity_and_positive_weights():
    left = [
        dict(cusip="037833100", isin=None, weight=8, name="Apple"),
        dict(cusip="000000001", isin=None, weight=-1, name="Short"),
    ]
    right = [
        dict(cusip=None, isin="US0378331005", weight=4, name="Apple Inc."),
        dict(cusip="000000001", isin=None, weight=2, name="Short"),
    ]
    assert compare(left, right)["weight"] == 4
    assert compare(left, right)["count"] == 1
    assert changes(left, right)[0]["change"] == 4


def test_inline_commodities_are_dated_and_keep_reported_units():
    html = """<xbrli:context id="current"><xbrli:instant>2026-09-30</xbrli:instant></xbrli:context>
       <xbrli:context id="old"><xbrli:instant>2025-12-31</xbrli:instant></xbrli:context>
       <table><tr><td>ICE Brent Crude Futures December contracts *</td><td>
       <ix:nonfraction name="us-gaap:InvestmentOwnedBalanceContracts" contextref="current">6,557</ix:nonfraction>
       </td></tr><tr><td>ICE Brent Crude Futures January contracts</td><td>
       <ix:nonfraction name="us-gaap:InvestmentOwnedBalanceContracts" contextref="old">1,651</ix:nonfraction>
       </td></tr></table>"""
    [holding] = portfolio_rows(
        html, "BNO", {"kind": "Commodity futures"}, date(2026, 9, 30)
    )
    assert holding["quantity"] == 6557
    assert holding["unit"] == "contracts"
    assert holding["name"] == "ICE Brent Crude Futures December contracts"
    assert holding["weight"] is None


def test_fund_profile_and_history_skip_holdings_queries(monkeypatch):
    queries = []
    observations = [{"date": date(2026, 9, 30), "nav": 100}]
    fund = {"symbol": "SPY"}

    def observations_only(con, sql, params):
        assert "FROM etf_observations" in sql
        queries.append(params)
        return observations

    monkeypatch.setattr(etfs, "rows", observations_only)
    assert etfs.detail(None, None, {}, fund, None, "", "history") == {
        "fund": fund,
        "history": observations,
    }
    assert etfs.detail(None, None, {}, fund, None, "", "profile") == {
        "fund": fund,
        "history": observations,
        "price": None,
        "premium": None,
    }
    assert queries == [["SPY"], ["SPY"]]
