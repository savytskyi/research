from datetime import UTC, datetime
import json

import pytest

from backend.common.paths import CHECKOUT
from backend.markets.equities.sec_facts import filings
from backend.markets.equities.valuation_basis import usable_on
from backend.markets.equities.valuation_history import (
    daily_valuations,
    filing_valuations,
)
from tests.test_equity_valuation_basis import split

PROFILE = dict(share_class_count=1, currency="USD")
SERIES = dict(provider="ibkr")


def statement(end, *vintages, frequency="annual", quarter=None, year=2024, filed=None):
    """A stored period whose vintages are (filing date, metrics[, acceptance])."""
    rows = []
    for day, metrics, *accepted in vintages:
        row = dict(
            available_on=day,
            start="2024-01-01",
            fiscal_year=year,
            quarter=quarter,
            metrics=metrics,
        )
        if accepted:
            row["accepted_at"] = accepted[0]
        rows.append(row)
    return dict(
        rows[-1],
        frequency=frequency,
        end=end,
        filed=filed or rows[0]["available_on"],
        form="10-K",
        accession="a",
        vintages=rows,
    )


def metrics(net_income=10, shares=10, **values):
    return dict(shares=shares, net_income=net_income, revenue=50, equity=20, **values)


def bars(*rows, basis_date="2025-12-01"):
    return [
        dict(date=day, close=close, basis="split_adjusted", basis_date=basis_date)
        for day, close in rows
    ]


def daily(statements, prices, actions=(), profile=PROFILE):
    return daily_valuations(profile, statements, list(actions), SERIES, prices)


def by_date(result):
    return {point["date"]: point for point in result["points"]}


@pytest.mark.parametrize(
    ("accepted", "usable"),
    [
        (None, "2024-11-02"),
        ("2024-11-01T10:01:36.000Z", "2024-11-01"),  # 06:01 in New York
        ("2024-11-01T20:00:00.000Z", "2024-11-02"),  # exactly at the close
        ("2024-10-31T22:01:00.000Z", "2024-11-01"),  # accepted the evening before
    ],
)
def test_a_filing_reaches_the_first_close_after_its_acceptance(accepted, usable):
    assert str(usable_on("2024-11-01", accepted)) == usable


def test_a_filing_after_an_early_close_waits_for_the_next_session():
    assert str(usable_on("2024-11-29", "2024-11-29T17:59:00Z")) == "2024-11-29"
    assert str(usable_on("2024-11-29", "2024-11-29T18:30:00Z")) == "2024-11-30"


def test_acceptance_of_a_filing_day_needs_every_statement_timestamp():
    def submissions(times):
        return dict(
            filings=dict(
                recent=dict(
                    form=["10-K", "10-K/A"],
                    reportDate=["2024-12-31"] * 2,
                    filingDate=["2025-02-03"] * 2,
                    accessionNumber=["a", "b"],
                    items=["", ""],
                    acceptanceDateTime=times,
                )
            )
        )

    early, late = "2025-02-03T12:00:00.000Z", "2025-02-03T22:00:00.000Z"
    assert filings(submissions([early, late]), [])[3] == {"2025-02-03": late}
    assert filings(submissions([early, None]), [])[3] == {}


def test_amended_figures_apply_only_from_their_own_availability():
    annual = statement(
        "2024-12-31",
        ("2025-02-03", metrics(net_income=10)),
        ("2025-03-03", metrics(net_income=5), "2025-03-03T21:30:00Z"),
    )
    prices = bars(
        ("2025-02-03", 10), ("2025-02-04", 10), ("2025-03-03", 10), ("2025-03-04", 10)
    )
    points = by_date(daily([annual], prices))
    assert points["2025-02-03"]["pe"] is None
    assert points["2025-02-03"]["reasons"]["pe"] == "no_public_statement"
    assert [points[day]["pe"] for day in ("2025-02-04", "2025-03-03")] == [10, 10]
    assert points["2025-03-04"]["pe"] == 20
    assert points["2025-03-04"]["statement_available_on"] == "2025-03-03"

    filed = filing_valuations(PROFILE, [annual], [], SERIES, prices)
    assert filed["annual", "2024-12-31"] == points["2025-02-04"]


def test_splits_restore_the_traded_price_and_match_the_share_count():
    annual = statement("2024-12-31", ("2025-02-03", metrics(shares=10)))
    prices = bars(("2025-06-06", 25), ("2025-06-09", 25))
    points = by_date(daily([annual], prices, [split("2025-06-09", "4:1")]))
    before, after = points["2025-06-06"], points["2025-06-09"]
    assert (before["price"], after["price"]) == (100, 25)
    assert before["market_cap"] == after["market_cap"] == 1000
    assert before["pe"] == after["pe"] == 100


def test_a_split_with_unknown_terms_withholds_values_on_both_sides():
    annual = statement("2024-12-31", ("2025-02-03", metrics()))
    prices = bars(("2025-06-06", 25), ("2025-06-09", 25))
    before, after = daily([annual], prices, [split("2025-06-09", "")])["points"]
    assert before["pe"] is after["pe"] is None
    assert before["reasons"]["pe"] == "split_basis_unverified"
    assert after["reasons"]["pe"] == "split_basis_unverified"


def test_trailing_year_uses_four_public_quarters():
    quarters = [
        statement(
            end,
            (filed, metrics(net_income=income)),
            frequency="quarterly",
            quarter=number,
        )
        for number, (end, filed, income) in enumerate(
            (
                ("2024-03-31", "2024-05-01", 1),
                ("2024-06-30", "2024-08-01", 2),
                ("2024-09-30", "2024-11-01", 3),
                ("2024-12-31", "2025-02-03", 4),
            ),
            1,
        )
    ]
    points = by_date(daily(quarters, bars(("2025-02-03", 10), ("2025-02-04", 10))))
    early = points["2025-02-03"]
    assert early["period_end"] == "2024-09-30"
    assert early["pe"] is None and early["reasons"]["pe"] == "trailing_year_incomplete"
    assert early["pb"] == 5
    assert points["2025-02-04"]["pe"] == 10


def test_losses_and_missing_inputs_give_reasons_instead_of_numbers():
    prices = bars(("2025-02-04", 10))
    loss = statement("2024-12-31", ("2025-02-03", metrics(net_income=-10)))
    (point,) = daily([loss], prices)["points"]
    assert point["pe"] is None and point["ps"] == 2
    assert point["reasons"]["pe"] == "not_positive"
    assert point["reasons"]["ev_ebitda"] == "input_not_reported"
    assert point["reasons"]["dividend_yield"] == "dividend_history_unverified"

    unshared = statement("2024-12-31", ("2025-02-03", metrics(shares=None)))
    (point,) = daily([unshared], prices)["points"]
    assert point["market_cap"] is None and point["price"] == 10
    assert point["reasons"]["pb"] == "shares_not_reported"


def test_an_outdated_statement_is_not_carried_forward():
    annual = statement("2024-12-31", ("2025-02-03", metrics()))
    (point,) = daily([annual], bars(("2025-09-02", 10)))["points"]
    assert point["pe"] is None
    assert point["reasons"]["pe"] == "statement_outdated"


@pytest.mark.parametrize(
    ("profile", "actions", "prices", "reason"),
    [
        (dict(PROFILE, share_class_count=2), [], [1], "multiple_share_classes"),
        (PROFILE, None, [1], "split_history_unavailable"),
        (PROFILE, [], [], "price_history_unavailable"),
    ],
)
def test_unsupported_companies_state_one_reason(profile, actions, prices, reason):
    annual = statement("2024-12-31", ("2025-02-03", metrics()))
    prices = bars(*(("2025-02-04", close) for close in prices))
    result = daily_valuations(profile, [annual], actions, SERIES, prices)
    assert (result["reason"], result["points"]) == (reason, [])
    filed = filing_valuations(profile, [annual], actions, SERIES, prices)
    assert filed["annual", "2024-12-31"] == dict(reason=reason)


def test_filing_valuation_needs_the_original_report_and_a_nearby_close():
    comparative = statement(
        "2023-12-31", ("2025-02-03", metrics()), year=2023, filed="2024-02-01"
    )
    annual = statement("2024-12-31", ("2025-02-03", metrics()))
    filed = filing_valuations(
        PROFILE, [comparative, annual], [], SERIES, bars(("2025-03-03", 10))
    )
    assert filed["annual", "2023-12-31"] == dict(reason="original_values_unavailable")
    assert filed["annual", "2024-12-31"] == dict(reason="price_history_unavailable")


@pytest.mark.integration
def test_research_api_serves_filing_and_daily_valuations(tmp_path):
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.research import (
        company_response,
        valuation_history_response,
    )
    from backend.markets.equities.research_sync import save_actions, save_financials
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root

    store = EquityStore(for_root(tmp_path))
    item = load_catalog(CHECKOUT / "config/equities.json")["301"]
    assert valuation_history_response(store, item)["reason"] == "company_not_collected"
    annual = statement("2024-12-31", ("2025-02-03", metrics()))
    now = datetime(2025, 12, 1, tzinfo=UTC)
    save_financials(store, item.id, PROFILE, [annual], now)
    save_actions(store, item.id, [split("2020-08-31", "4:1")])
    store.register([item])
    with store.db.write() as con:
        con.execute(
            """
            INSERT INTO equity_bar_observations (
                instrument_id, provider, reference, interval, basis, session, start_at,
                session_date, open, high, low, close, observed_at, revision_id, raw, origin
            ) VALUES ('301', 'ibkr', ?, '1d', 'split_adjusted', 'regular',
                      '2025-02-04T14:30:00Z', '2025-02-04', 10, 10, 10, 10, ?, 1, ?, 'historical')
            """,
            [item.references["ibkr"].value, now, json.dumps({})],
        )

    (row,) = company_response(store, item)["annual"]
    assert "pe" not in row["metrics"]
    assert row["filing_valuation"]["date"] == "2025-02-04"
    assert row["filing_valuation"]["pe"] == 10
    history = valuation_history_response(store, item)
    assert history["reason"] is None and history["price_source"] == "ibkr"
    assert history["points"] == [row["filing_valuation"]]
