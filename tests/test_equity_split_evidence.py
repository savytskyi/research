from datetime import UTC, date, datetime
from fractions import Fraction
import json

import pytest

from backend.common.paths import CHECKOUT
from backend.markets.equities.split_evidence import split_factor, split_intervals
from backend.markets.equities.valuation_basis import factors_between, splits_by_date

SEEN = date(2024, 12, 10)


def quarter(period, traded, archived, session=None):
    return (
        date.fromisoformat(period),
        date.fromisoformat(session or period),
        traded,
        archived,
    )


def factors(quarters, start, end, gaps=()):
    splits = splits_by_date(split_intervals(quarters, gaps, SEEN))
    return factors_between(splits, date.fromisoformat(start), date.fromisoformat(end))


@pytest.mark.parametrize(
    ("traded", "archived", "factor"),
    [
        (171.21, 171.21, 1),
        (903.56, 90.36, 10),  # archived closes are rounded to the cent
        (157.65, 52.55, 3),
        (30.0, 20.0, Fraction(3, 2)),
        (2.5, 20.0, Fraction(1, 8)),
        (127.63, 101.78, None),  # adjusted for a spin-off, not a split
        (171.21, 171.60, None),
    ],
)
def test_only_an_exact_split_ratio_explains_two_prices(traded, archived, factor):
    assert split_factor(traded, archived) == factor


def test_equal_prices_prove_no_split_only_inside_the_evidence():
    quarters = [
        quarter("2024-03-31", 50, 50, "2024-03-28"),
        quarter("2024-06-30", 60, 60),
    ]
    assert factors(quarters, "2024-03-31", "2024-12-10") == []
    assert factors(quarters, "2024-03-28", "2024-06-30") is None
    assert factors(quarters, "2024-06-30", "2024-12-11") is None


def test_a_split_is_known_across_its_quarter_but_not_within_it():
    quarters = [
        quarter("2023-12-31", 495.22, 49.52, "2023-12-29"),
        quarter("2024-03-31", 903.56, 90.36, "2024-03-28"),
        quarter("2024-06-30", 123.54, 123.54, "2024-06-28"),
    ]
    assert factors(quarters, "2024-01-28", "2024-03-28") == []
    assert factors(quarters, "2024-03-28", "2024-06-28") == [10]
    assert factors(quarters, "2024-01-28", "2024-12-10") == [10]
    assert factors(quarters, "2024-06-28", "2024-12-10") == []
    assert factors(quarters, "2024-04-28", "2024-12-10") is None
    assert factors(quarters, "2024-01-28", "2024-05-01") is None


def test_an_unexplained_ratio_ends_the_evidence():
    quarters = [
        quarter("2023-12-31", 50, 50),
        quarter("2024-03-31", 175.53, 139.99),
        quarter("2024-06-30", 60, 60),
    ]
    assert factors(quarters, "2023-12-31", "2024-06-30") is None
    assert factors(quarters, "2024-06-30", "2024-12-10") == []
    assert split_intervals(quarters[:2], [], SEEN) is None


def test_a_price_gap_the_archive_never_adjusted_is_not_proof_of_no_split():
    quarters = [quarter("2024-03-31", 100, 100), quarter("2024-06-30", 50, 50)]
    gap = [(date(2024, 5, 1), date(2024, 5, 2))]
    assert factors(quarters, "2024-03-31", "2024-06-30", gap) is None
    assert factors(quarters, "2024-05-02", "2024-06-30", gap) == []


@pytest.mark.integration
def test_reported_prices_value_a_company_without_issuer_actions(tmp_path):
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.research import (
        company_response,
        valuation_history_response,
    )
    from backend.markets.equities.research_sync import save_financials
    from backend.markets.equities.split_evidence import save_filing_prices
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root
    from tests.test_equity_valuation_history import PROFILE, metrics, statement

    store = EquityStore(for_root(tmp_path))
    item = load_catalog(CHECKOUT / "config/equities.json")["301"]
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config/equity_ownership.json").write_text(
        json.dumps(dict(cusips={item.symbol: "TEST"}))
    )
    store.register([item])
    annual = [
        statement("2023-12-31", ("2024-02-01", metrics(shares=10)), year=2023),
        statement("2024-06-30", ("2024-08-01", metrics(shares=40)), year=2024),
    ]
    now = datetime(2024, 12, 10, 21, tzinfo=UTC)
    save_financials(store, item.id, PROFILE, annual, now)
    closes = {
        "2023-12-29": 20,
        "2024-03-01": 22,
        "2024-03-28": 25,
        "2024-05-01": 26,
        "2024-06-28": 27,
        "2024-08-02": 28,
    }
    traded = {"2023-12-31": 80, "2024-03-31": 100, "2024-06-30": 27}
    with store.db.write() as con:
        for day, close in closes.items():
            con.execute(
                """
                INSERT INTO equity_bar_observations (
                    instrument_id, provider, reference, interval, basis, session, start_at,
                    session_date, open, high, low, close, observed_at, origin
                ) VALUES (?, 'ibkr', ?, '1d', 'split_adjusted', 'regular', ?, ?, ?, ?, ?, ?, ?, 'historical')
                """,
                [
                    item.id,
                    item.references["ibkr"].value,
                    f"{day}T00:00:00Z",
                    day,
                    *[close] * 4,
                    now,
                ],
            )
        for period, price in traded.items():
            for manager in range(4):
                accession = f"{period}-{manager}"
                con.execute(
                    "INSERT INTO ownership_13f_reports VALUES (?, ?, 'm', ?, ?, 0, 'original')",
                    [accession, manager, period, period],
                )
                # One manager misreports, and the others still agree.
                value = price * 1e5 * (2 if manager == 0 else 1)
                con.execute(
                    "INSERT INTO ownership_13f_positions VALUES (?, 'TEST', 'i', 'c', 'SH', 1e5, ?)",
                    [accession, value],
                )

    assert valuation_history_response(store, item)["reason"] == (
        "split_history_unavailable"
    )
    assert save_filing_prices(tmp_path, {item.id: item}, store) == 3
    points = {
        point["date"]: point
        for point in valuation_history_response(store, item)["points"]
    }
    # 4:1 between April and June: closes return to the units that traded.
    assert (points["2024-03-01"]["price"], points["2024-03-01"]["market_cap"]) == (
        88,
        880,
    )
    assert points["2024-05-01"]["price"] is None
    assert points["2024-05-01"]["reasons"]["pe"] == "split_basis_unverified"
    assert points["2024-08-02"]["market_cap"] == 28 * 40
    assert company_response(store, item)["actions"] == []


@pytest.mark.parametrize(
    ("counted", "average", "shares"),
    [
        (102, 100, 102),
        (0.102, 100, None),  # reported in millions
        (60, 100, None),  # one of two share classes
        (102, None, None),  # nothing to check it against
    ],
)
def test_cover_page_count_fills_a_missing_balance_sheet_count(counted, average, shares):
    from backend.markets.equities.fundamentals import period_at
    from backend.markets.equities.sec_facts import normalize

    start, end = "2024-01-01", "2024-12-31"
    original = dict(end=end, filed="2025-02-03", accn="a", form="10-K")
    later = dict(original, filed="2026-02-03", accn="b")

    def tag(unit, *rows):
        return {"units": {unit: list(rows)}}

    gaap = {
        "Revenues": tag("USD", dict(original, start=start, val=50)),
        "CommonStockSharesOutstanding": tag("shares", dict(later, val=99)),
    }
    if average:
        gaap["WeightedAverageNumberOfDilutedSharesOutstanding"] = tag(
            "shares", dict(original, start=start, val=average)
        )
    cover = tag("shares", dict(original, end="2025-01-24", val=counted))
    recent = dict(
        form=["10-K"],
        reportDate=[end],
        filingDate=["2025-02-03"],
        accessionNumber=["a"],
        items=[""],
    )
    [annual] = normalize(
        dict(
            facts={
                "us-gaap": gaap,
                "dei": {"EntityCommonStockSharesOutstanding": cover},
            }
        ),
        dict(filings=dict(recent=recent)),
        [],
        "USD",
    )
    filed = period_at(json.dumps(annual), "2025-02-03")
    assert filed["metrics"].get("shares") == shares
    assert filed.get("shares_basis_date") == ("2025-01-24" if shares else None)
    # A balance-sheet count published later replaces it from its own filing.
    revised = period_at(json.dumps(annual), "2026-02-03")
    assert revised["metrics"]["shares"] == 99
    assert "shares_basis_date" not in revised
