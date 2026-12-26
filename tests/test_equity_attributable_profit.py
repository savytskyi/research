"""Net income is the shareholders' part, even where a filing tags only total profit."""

import json

import pytest

from backend.markets.equities.fundamentals import period_at
from backend.markets.equities.research_sync import require_statement_history
from backend.markets.equities.sec_facts import TAX_INCLUSIVE_REVENUE_CIKS, normalize
from backend.markets.equities.valuation_history import daily_valuations

START, END = "2024-01-01", "2024-12-31"
INSTANT = {
    "StockholdersEquity",
    "Liabilities",
    "LiabilitiesAndStockholdersEquity",
    "MinorityInterest",
    "CommonStockSharesOutstanding",
}


def annual(*filings, revenue=("Revenues",), cik=""):
    """Normalize one fiscal year from filings given as (date, accession, tagged amounts)."""
    gaap = {}
    for filed, accession, amounts in filings:
        for tag, value in dict(amounts, **dict.fromkeys(revenue, 1000)).items():
            unit = (
                "USD/shares"
                if tag.startswith("EarningsPer")
                else "shares"
                if "Shares" in tag
                else "USD"
            )
            row = dict(end=END, val=value, filed=filed, accn=accession, form="10-K")
            if tag not in INSTANT:
                row["start"] = START
            gaap.setdefault(tag, {}).setdefault("units", {}).setdefault(
                unit, []
            ).append(row)
    filed, accession, _ = filings[0]
    recent = dict(
        form=["10-K"],
        reportDate=[END],
        filingDate=[filed],
        accessionNumber=[accession],
        items=[""],
    )
    [row] = normalize(
        dict(cik=cik, facts={"us-gaap": gaap}),
        dict(filings=dict(recent=recent)),
        [],
        "USD",
    )
    return row


def original(**amounts):
    return annual(("2025-02-03", "a", amounts))["metrics"]


BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
MINORITY = "NetIncomeLossAttributableToNoncontrollingInterest"
AVAILABLE = "NetIncomeLossAvailableToCommonStockholdersBasic"


@pytest.mark.parametrize(
    ("amounts", "expected"),
    [
        (dict(NetIncomeLoss=80, ProfitLoss=100), 80),
        # A tagged minority amount is subtracted.
        ({"ProfitLoss": 100, MINORITY: 20}, 80),
        ({"ProfitLoss": 100, MINORITY: 20, AVAILABLE: 80}, 80),
        # The filer tags the minority part with the opposite sign.
        ({"ProfitLoss": 100, MINORITY: -20, AVAILABLE: 80}, 80),
        # Common earnings contradict the tagged minority amount.
        ({"ProfitLoss": 100, MINORITY: 20, AVAILABLE: 50}, None),
        # Earnings per share prove there is no minority part, or that there is one.
        ({"ProfitLoss": 100, "EarningsPerShareBasic": 2.0, BASIC: 50}, 100),
        ({"ProfitLoss": 100, "EarningsPerShareBasic": 1.6, BASIC: 50}, None),
        # Staff awards take a small share of earnings. With minority owners on the
        # balance sheet, the same gap could be theirs.
        ({"ProfitLoss": 1000, AVAILABLE: 993}, 1000),
        ({"ProfitLoss": 1000, AVAILABLE: 993, "MinorityInterest": 5}, None),
        # A few cents per share are too coarse to tell.
        ({"ProfitLoss": 100, "EarningsPerShareBasic": 0.02, BASIC: 5000}, None),
        # Preferred dividends explain the difference from common earnings.
        (
            {
                "ProfitLoss": 100,
                AVAILABLE: 90,
                "PreferredStockDividendsIncomeStatementImpact": 10,
            },
            100,
        ),
        (
            {
                "ProfitLoss": 100,
                MINORITY: 20,
                AVAILABLE: 50,
                "PreferredStockDividendsAndOtherAdjustments": 30,
            },
            80,
        ),
        # Without a minority amount those adjustments may be payments to minority owners.
        (
            {
                "ProfitLoss": 100,
                AVAILABLE: 90,
                "PreferredStockDividendsAndOtherAdjustments": 10,
            },
            None,
        ),
        # The balance sheet leaves no room for minority owners.
        (
            dict(
                ProfitLoss=100,
                StockholdersEquity=300,
                Liabilities=200,
                LiabilitiesAndStockholdersEquity=500,
            ),
            100,
        ),
        (dict(ProfitLoss=100, StockholdersEquity=300, MinorityInterest=40), None),
        (dict(ProfitLoss=100), None),
    ],
)
def test_total_profit_counts_only_with_proof(amounts, expected):
    metrics = original(**amounts)
    assert metrics.get("net_income") == expected
    total = amounts["ProfitLoss"]
    corrected = expected != total and "NetIncomeLoss" not in amounts
    assert metrics.get("profit_including_minorities") == (total if corrected else None)


def test_a_restated_total_without_proof_withdraws_the_shareholders_part():
    row = annual(
        ("2025-02-03", "a", {"ProfitLoss": 100, MINORITY: 20}),
        ("2026-02-03", "b", {"ProfitLoss": 100}),
        ("2027-02-03", "c", {"ProfitLoss": 90}),
    )

    def profit(day):
        return period_at(json.dumps(row), day)["metrics"].get("net_income")

    assert [profit(day) for day in ("2025-02-03", "2026-02-03")] == [80, 80]
    assert profit("2027-02-03") is None


def test_unproven_profit_leaves_the_price_earnings_ratio_blank_with_a_reason():
    row = annual(
        (
            "2025-02-03",
            "a",
            dict(
                ProfitLoss=100, CommonStockSharesOutstanding=10, StockholdersEquity=50
            ),
        )
    )
    bar = dict(
        date="2025-02-04", close=10, basis="split_adjusted", basis_date="2025-02-04"
    )
    [point] = daily_valuations(
        dict(currency="USD"), [row], [], dict(provider="ibkr"), [bar]
    )["points"]
    assert point["pe"] is None and point["pb"] == 2
    assert point["reasons"]["pe"] == "minority_interest_unresolved"


class Stored:
    """The stored rows of one company, as require_statement_history reads them."""

    def __init__(self, *rows):
        self.rows = [(json.dumps(row),) for row in rows]

    def execute(self, *_):
        return self

    def fetchall(self):
        return self.rows


def relabelled(row, **metrics):
    """The row as an earlier version stored it, with total profit as net income."""
    old = json.loads(json.dumps(row))
    for version in (old, *old["vintages"]):
        version["metrics"].pop("profit_including_minorities", None)
        version["metrics"].update(metrics)
    return old


def test_history_accepts_the_correction_and_still_rejects_a_lost_amount():
    row = annual(("2025-02-03", "a", dict(ProfitLoss=100)))
    require_statement_history(Stored(relabelled(row, net_income=100)), "x", [row])
    with pytest.raises(ValueError, match="history loss"):
        require_statement_history(Stored(relabelled(row, net_income=70)), "x", [row])


def test_history_accepts_a_value_that_an_earlier_filing_now_supplies():
    row = annual(
        ("2025-02-03", "a", {"ProfitLoss": 100, MINORITY: 20}),
        ("2026-02-03", "b", dict(NetIncomeLoss=80)),
    )
    # Total profit was stored first, and the correction arrived with the later filing.
    old = relabelled(row, net_income=100)
    later = json.loads(json.dumps(old["vintages"][0]))
    later.update(available_on="2026-02-03")
    later["metrics"]["net_income"] = 80
    old["vintages"] = [old["vintages"][0], later]
    require_statement_history(Stored(old), "x", [row])
    later["metrics"]["net_income"] = 75
    with pytest.raises(ValueError, match="2026-02-03"):
        require_statement_history(Stored(old), "x", [row])


def test_parser_upgrade_can_restore_a_period_and_correct_only_its_revenue():
    row = annual(("2025-02-03", "a", dict(NetIncomeLoss=80)))
    lost = json.loads(json.dumps(row))
    lost["vintages"][0]["metrics"]["revenue"] = 900
    lost["vintages"].append(dict(available_on="2026-02-03", metrics=None))
    require_statement_history(Stored(lost), "x", [row], upgrade=True)
    with pytest.raises(ValueError, match="history loss"):
        require_statement_history(Stored(lost), "x", [row])
    lost["vintages"][0]["metrics"]["net_income"] = 70
    with pytest.raises(ValueError, match="history loss"):
        require_statement_history(Stored(lost), "x", [row], upgrade=True)


TAX_INCLUSIVE = "RevenueFromContractWithCustomerIncludingAssessedTax"


@pytest.mark.parametrize(
    ("tag", "cik", "revenue"),
    [
        ("RevenuesNetOfInterestExpense", "", 1000),
        ("RegulatedAndUnregulatedOperatingRevenue", "", 1000),
        # Some filers use this tag for a small part of their revenue.
        (TAX_INCLUSIVE, "", None),
        (TAX_INCLUSIVE, next(iter(TAX_INCLUSIVE_REVENUE_CIKS)), 1000),
    ],
)
def test_statement_survives_an_unreviewed_revenue_tag(tag, cik, revenue):
    row = annual(("2025-02-03", "a", dict(NetIncomeLoss=80)), revenue=(tag,), cik=cik)
    assert row["metrics"]["net_income"] == 80
    assert row["metrics"].get("revenue") == revenue
