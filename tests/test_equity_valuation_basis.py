from datetime import UTC, date, datetime
from pathlib import Path
import json

import pytest

from backend.markets.equities.actions import microsoft_splits
from backend.markets.equities.fundamentals import add_metrics, period_at


def filing(shares=1_000_000, **fields):
    return dict(
        dict(
            frequency="annual",
            end="2024-12-31",
            start="2024-01-01",
            fiscal_year=2024,
            quarter=None,
            filed="2025-01-10",
            form="10-K",
            accession="original",
            metrics=dict(shares=shares, net_income=10_000_000),
        ),
        **fields,
    )


def split(effective, terms, **fields):
    return dict(
        kind="split", date=effective, effective_date=effective, ratio=terms, **fields
    )


def dividend(paid, amount, ex_date):
    return dict(
        kind="dividend",
        date=paid,
        amount=amount,
        ex_date=ex_date,
        amount_basis="unadjusted",
    )


@pytest.fixture
def four_for_one():
    return [
        split("2025-07-01", "4:1"),
        dividend("2024-06-20", 2, "2024-06-18"),
        # Entitlement is before the split, even though the cash arrives after it.
        dividend("2025-07-03", 2, "2025-06-27"),
        dividend("2025-09-10", 0.5, "2025-09-08"),
    ]


def current(period, actions, *, price=25, when="2025-12-01", **quote_basis):
    quote = dict(date=when, close=price, provider="fixture")
    quote.update(quote_basis or dict(basis="unadjusted"))
    return add_metrics([period], actions, quote=quote)


@pytest.mark.parametrize(
    ("terms", "multiplier"),
    [("4:1", 4), ("1:4", 0.25), (None, 1)],
)
def test_split_and_dividend_reproduction(terms, multiplier, four_for_one):
    actions = [dict(action) for action in four_for_one if action["kind"] == "dividend"]
    actions[-1]["amount"] = 2 / multiplier
    if terms:
        actions.append(split("2025-07-01", terms))
    result = current(filing(), actions, price=100 / multiplier)
    assert result["market_cap"] == 100_000_000
    assert result["pe"] == 10
    assert result["dividend_yield"] == 4


def test_multiple_splits_and_provider_adjusted_amounts(four_for_one):
    four_for_one.append(split("2025-10-01", "1:2"))
    four_for_one.append(split("2025-10-01", "2:4"))  # Equivalent duplicate.
    result = current(filing(), four_for_one, price=50)
    assert result["market_cap"] == 100_000_000
    assert result["dividend_yield"] == 4

    for action in four_for_one:
        if action["kind"] == "dividend" and action["date"] > "2025-01-01":
            action.update(
                amount=1, amount_basis="split_adjusted", amount_basis_date="2025-10-01"
            )
    result = current(
        filing(2_000_000, shares_basis_date="2025-10-01"),
        four_for_one,
        price=50,
        basis="split_adjusted",
        basis_date="2025-12-01",
    )
    assert result["market_cap"] == 100_000_000 and result["pe"] == 10
    assert result["dividend_yield"] == 4
    adjusted_quote = current(
        filing(),
        four_for_one,
        price=100,
        basis="split_adjusted",
        basis_date="2025-06-30",
    )
    assert adjusted_quote["market_cap"] == 100_000_000
    assert adjusted_quote["dividend_yield"] == 4


@pytest.mark.parametrize("restated_shares", [4_000_000, 3_900_000])
def test_sec_vintage_requires_evidence_for_restatement(four_for_one, restated_shares):
    statement = filing(restated_shares, available_on="2025-07-10")
    common = {key: statement[key] for key in ("start", "fiscal_year", "quarter")}
    statement["vintages"] = [
        dict(common, available_on="2025-01-10", metrics=filing()["metrics"]),
        dict(common, available_on="2025-07-10", metrics=statement["metrics"]),
    ]
    details = json.dumps(statement)
    historical = period_at(details, "2025-07-01")
    before = current(historical, four_for_one, when="2025-06-30", price=100)
    on_split = current(historical, four_for_one, when="2025-07-01")
    assert before["market_cap"] == on_split["market_cap"] == 100_000_000
    latest = current(period_at(details), four_for_one)
    assert latest["market_cap"] == (
        100_000_000 if restated_shares == 4_000_000 else None
    )
    if restated_shares == 3_900_000:
        assert latest["pe"] is None and latest["dividend_yield"] == 4


def test_unverified_bases_withhold_only_dependent_metrics(four_for_one):
    no_history = current(filing(), None)
    assert no_history["market_cap"] is None and no_history["dividend_yield"] is None

    no_quote_basis = current(filing(), four_for_one, basis="total_return")
    assert no_quote_basis["pe"] is None and no_quote_basis["dividend_yield"] is None

    record = four_for_one[2]
    record["amount_basis"] = "split_adjusted"
    unknown_dividend = current(filing(), four_for_one)
    assert unknown_dividend["dividend_yield"] is None
    assert unknown_dividend["pe"] == 10

    record["amount_basis"] = "unadjusted"
    four_for_one[0]["ratio"] = "unknown"
    unknown_ratio = current(filing(), four_for_one)
    assert (
        unknown_ratio["market_cap"] is None and unknown_ratio["dividend_yield"] is None
    )


def test_cutoff_refuses_later_archive_basis_and_same_day_filing(four_for_one):
    stale = current(
        filing(),
        four_for_one,
        when="2025-06-30",
        basis="split_adjusted",
        basis_date="2025-07-01",
    )
    assert stale["market_cap"] is None
    assert stale["dividend_yield"] is None
    assert "market_cap" not in current(filing(), four_for_one, when="2025-01-10")
    four_for_one[0]["available_on"] = "2025-07-02"
    result = current(filing(), four_for_one, when="2025-07-01")
    assert result["market_cap"] is None
    assert (
        current(filing(), four_for_one, when="2025-07-02")["market_cap"] == 100_000_000
    )


def test_microsoft_split_uses_trading_date_from_issuer_table():
    html = """<table><tr><th>Payable Date</th><th>Type of Split*</th></tr>
      <tr><td>February 14, 2003</td><td>2 for 1</td><td>$48.30 (Feb 14)</td>
      <td>$24.96 (Feb 18)</td></tr></table>"""
    (action,) = microsoft_splits(html)
    assert action["date"] == "2003-02-14"
    assert action["effective_date"] == "2003-02-18"


@pytest.mark.integration
def test_split_valuations_reach_research_market_peers_and_earnings(
    tmp_path, four_for_one, monkeypatch
):
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.equities.earnings import calendar_data
    from backend.markets.equities.market import market_response
    from backend.markets.equities.peers import peer_response, stored_data
    from backend.markets.equities.quotes import PATH
    from backend.markets.equities.research import company_response
    from backend.markets.equities.research_sync import save_actions, save_financials
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root

    now = datetime(2025, 12, 1, 21, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("backend.markets.equities.peers.datetime", Clock)
    store = EquityStore(for_root(tmp_path))
    catalog = load_catalog(Path("config/equities.json"))
    item = catalog["301"]
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "equity_research.json").write_text(json.dumps({item.id: {"cik": "1"}}))
    peek = dict(
        date=str(now.date()),
        close=25,
        provider="fmp",
        at=now.isoformat(),
        basis="unadjusted",
    )
    quote_file = tmp_path / PATH
    quote_file.parent.mkdir(exist_ok=True)
    quote_file.write_text(json.dumps(dict(quotes={item.id: peek})))
    profile = dict(cik="1", next_earnings=dict(date=str(now.date())))
    report = filing(available_on="2025-01-10")
    quarter = dict(report, frequency="quarterly", quarter=4)
    save_financials(store, item.id, profile, [report, quarter], now)
    save_actions(store, item.id, four_for_one)

    assert company_response(store, item, quote=peek)["current"]["pe"] == 10
    results = market_response(store, {item.id: item}, {}, root=tmp_path, now=now)
    assert results["instruments"][0]["fundamentals"]["market_cap"] == 100_000_000
    snapshot = stored_data(store, now)
    assert (
        peer_response(tmp_path, catalog, item, snapshot)["target"]["valuation"]["pe"]
        == 10
    )
    day = date.fromisoformat(peek["date"])
    calendar = calendar_data(tmp_path, {item.id: item}, store, day, day, now)
    assert calendar["upcoming"][0]["market_cap"] == 100_000_000


def test_cutoff_order_and_duplicate_distributions(four_for_one):
    later = split("2025-07-01", "1:3", available_on="2025-12-10")
    for actions in ([later, *four_for_one], [*four_for_one, later]):
        result = current(filing(), [*actions, dict(four_for_one[2])])
        assert result["shares"] == 4_000_000
        assert result["market_cap"] == 100_000_000
        assert result["dividend_yield"] == 4
        assert current(filing(), actions, when="2025-12-11")["market_cap"] is None
    four_for_one[1]["available_on"] = "2026-01-10"
    assert current(filing(), four_for_one)["dividend_yield"] is None


@pytest.mark.parametrize("restated", [False, True])
def test_eps_growth_matches_earnings_across_two_splits(restated):
    from backend.markets.equities.earnings import result_rows

    actions = [split("2025-03-03", "4:1"), split("2025-08-11", "1:2")]
    prior = filing(frequency="quarterly", quarter=4)
    prior["metrics"]["eps"] = 10
    if restated:
        prior["vintages"] = [
            dict(available_on="2025-01-10", metrics=dict(eps=10)),
            dict(available_on="2025-04-04", metrics=dict(eps=2.5)),
        ]
        prior.update(available_on="2025-04-04", metrics=dict(eps=2.5))
        prior = period_at(json.dumps(prior))
    latest = filing(
        frequency="quarterly",
        quarter=4,
        fiscal_year=2025,
        end="2025-12-31",
        filed="2026-01-10",
        metrics=dict(eps=6),
    )
    periods = [prior, latest]
    # $10 per old share is $5 in final units, so $6 represents 20% growth.
    assert add_metrics(periods, actions)["eps_growth"] == pytest.approx(20)
    assert result_rows(None, {}, periods, {}, actions)[-1]["eps_yoy"] == pytest.approx(
        20
    )
    assert add_metrics(periods, None)["eps_growth"] is None
    actions[-1]["available_on"] = "2026-01-11"
    assert result_rows(None, {}, periods, {}, actions)[-1]["eps_yoy"] is None
