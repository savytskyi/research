from datetime import UTC, date, datetime
import json
from types import SimpleNamespace

import pytest

from backend.markets.equities.actions import apple_actions
from backend.markets.equities.fundamentals import (
    add_metrics,
    next_earnings,
    period_at,
)
from backend.markets.equities.sec_facts import normalize


@pytest.fixture
def sec_retention(tmp_path, monkeypatch):
    from backend.markets.equities import research_sync as sync
    from backend.markets.equities.research import company_statements_as_of
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root

    store = EquityStore(for_root(tmp_path))
    item = SimpleNamespace(id="301", symbol="AAPL", currency="USD")
    original = ("2025-02-01", "a", 100_000_000)
    amendment = ("2025-02-11", "b", 110_000_000)
    later = ("2025-02-21", "c", 130_000_000)

    def snapshot():
        with store.db.read() as con:
            return (
                con.execute("SELECT * FROM equity_company_profiles").fetchall(),
                con.execute("SELECT * FROM equity_company_periods").fetchall(),
            )

    def ingest(facts, *, filings=None, other_fact=None, force=False):
        def fact(day, key, value):
            return dict(
                start="2024-01-01",
                end="2024-12-31",
                filed=day,
                accn=key,
                form="10-K" if key == "a" else "10-K/A",
                val=value,
            )

        rows = [fact(*entry) for entry in facts]
        reports = [fact(*entry) for entry in reversed(filings or facts)]
        recent = {
            key: [row[field] for row in reports]
            for key, field in zip(
                ("reportDate", "form", "filingDate", "accessionNumber"),
                ("end", "form", "filed", "accn"),
            )
        }
        recent["items"] = [""] * len(reports)
        submissions = dict(
            cik=1,
            name="Example",
            tickers=[item.symbol],
            filings=dict(recent=recent, files=[]),
        )
        gaap = {
            "Revenues": {"units": {"USD": rows}},
            "NetIncomeLoss": {"units": {"USD": [dict(rows[0], val=10_000_000)]}},
        }
        if other_fact:
            gaap["NetIncomeLoss"]["units"]["USD"].append(fact(*other_fact))
        payload = dict(cik=1, facts={"us-gaap": gaap})
        responses = []

        def fetch(url):
            responses.append(url)
            return SimpleNamespace(
                json=lambda: payload if "companyfacts" in url else submissions
            )

        monkeypatch.setattr(sync, "fetch", fetch)
        previous = json.loads(snapshot()[0][0][2]) if store.db.path.exists() else None
        profile, periods = sync.collect_financials(
            item, {"cik": "1"}, None if force else previous
        )
        if periods:
            now = datetime(2025, 2, 22, tzinfo=UTC)
            sync.save_financials(store, item.id, profile, periods, now)
        return len(responses)

    def history():
        values = []
        for day, _, _ in (original, amendment, later):
            annual = company_statements_as_of(store, item.id, day)["annual"]
            values.append(annual[0]["metrics"]["revenue"] if annual else None)
        return values

    return original, amendment, later, ingest, snapshot, history


@pytest.mark.integration
@pytest.mark.parametrize("keep_amendment_date", [False, True])
def test_sec_refresh_retains_amendment_history(sec_retention, keep_amendment_date):
    # Finding #2 reproduction: Submissions still lists all three accessions.
    original, amendment, later, ingest, snapshot, history = sec_retention
    complete = [original, amendment, later]
    other_fact = (*amendment[:2], 12_000_000) if keep_amendment_date else None
    ingest(complete[:2], other_fact=other_fact)
    before = snapshot()
    assert history() == [100_000_000, 110_000_000, 110_000_000]

    with pytest.raises(ValueError, match="SEC statement history loss.*2025-02-11"):
        ingest([original, later], filings=complete, other_fact=other_fact)
    assert snapshot() == before
    assert history() == [100_000_000, 110_000_000, 110_000_000]
    assert json.loads(snapshot()[0][0][2])["filing"] == amendment[1]
    # The rejected candidate must leave the later accession eligible for a full retry.

    assert ingest(complete, other_fact=other_fact) == 2
    assert history() == [100_000_000, 110_000_000, 130_000_000]
    after = snapshot()
    assert json.loads(after[0][0][2])["filing"] == later[1]
    assert ingest(complete, other_fact=other_fact) == 1
    assert ingest(complete, other_fact=other_fact, force=True) == 2
    assert snapshot() == after


@pytest.mark.integration
def test_sec_refresh_accepts_evidenced_invalidation(sec_retention):
    original, amendment, later, ingest, snapshot, history = sec_retention
    ingest([original, amendment])
    # Two conflicting amendments with no verified same-day order invalidate
    # this date's statement. The original and later restoration stay readable.
    conflict = (amendment[0], "conflicting-amendment", 120_000_000)
    complete = [original, amendment, conflict, later]
    ingest(complete)
    assert history() == [100_000_000, None, 130_000_000]
    before = snapshot()
    with pytest.raises(ValueError, match="SEC statement history loss.*2025-02-11"):
        ingest([original, later], filings=complete, force=True)
    assert snapshot() == before


@pytest.mark.integration
def test_sec_refresh_accepts_corrected_amount_for_retained_filing_date(sec_retention):
    original, amendment, later, ingest, _, history = sec_retention
    ingest([original, amendment])
    ingest([original, (*amendment[:2], 115_000_000), later])
    assert history() == [100_000_000, 115_000_000, 130_000_000]


def test_fiscal_q4_uses_ytd_cash_difference_and_links_results_filing():
    start, q3, end = "2025-07-01", "2026-03-31", "2026-06-30"

    def tag(*observations, unit="USD"):
        return {
            "units": {
                unit: [
                    dict(
                        start=start,
                        end=day,
                        val=value,
                        form=form,
                        filed="2026-07-29" if form == "10-K" else "2026-04-29",
                        accn="annual" if form == "10-K" else "quarter",
                    )
                    for day, value, form in observations
                ]
            }
        }

    facts = {
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": tag(
                    (q3, 300, "10-Q"), (end, 430, "10-K")
                ),
                "NetIncomeLoss": tag((q3, 25, "10-Q"), (end, 45, "10-K")),
                "NetCashProvidedByUsedInOperatingActivities": tag(
                    (q3, 40, "10-Q"), (end, 100, "10-K")
                ),
                "PaymentsToAcquirePropertyPlantAndEquipment": tag(
                    (q3, 10, "10-Q"), (end, 20, "10-K")
                ),
                "EarningsPerShareDiluted": tag(
                    (q3, 3, "10-Q"), (end, 4.5, "10-K"), unit="USD/shares"
                ),
                "WeightedAverageNumberOfDilutedSharesOutstanding": tag(
                    (q3, 10, "10-Q"), (end, 10, "10-K"), unit="shares"
                ),
            }
        }
    }
    recent = dict(
        form=["10-K", "8-K", "10-Q"],
        reportDate=[end, "2026-07-28", q3],
        filingDate=["2026-07-29", "2026-07-29", "2026-04-29"],
        accessionNumber=["annual", "results", "quarter"],
        items=["", "2.02,9.01", ""],
    )
    annual, fourth = normalize(facts, {"filings": {"recent": recent}}, [], "USD")
    assert annual["metrics"]["free_cash_flow"] == 80
    assert fourth["quarter"] == 4 and fourth["start"] == "2026-04-01"
    assert fourth["metrics"]["free_cash_flow"] == 50
    assert fourth["metrics"]["eps"] == 2 and fourth["estimated_eps"]
    assert fourth["announced"] == "2026-07-28"
    assert (
        fourth["earnings_filed"] == "2026-07-29"
        and fourth["earnings_accession"] == "results"
    )


@pytest.fixture
def sec_vintages():
    start, q3, end = "2024-01-01", "2024-09-30", "2024-12-31"
    original, amendment, comparison = "2025-02-14", "2025-03-10", "2026-02-13"
    forms = [
        ("10-Q", q3, "2024-11-07", "quarter"),
        ("10-K", end, original, "original"),
        ("10-K/A", end, amendment, "amendment"),
        ("10-K", "2025-12-31", comparison, "comparison"),
    ]

    def fact(day, val, filing, *, start=start):
        form, _, filed, accn = forms[filing]
        return dict(start=start, end=day, val=val, form=form, filed=filed, accn=accn)

    gaap = {
        tag: {"units": {"USD": rows}}
        for tag, rows in {
            "Revenues": [
                fact(end, 120, 3),
                fact(end, 100, 1),
                fact(end, 110, 2),
                fact(q3, 70, 0),
                fact(q3, 80, 3),
            ],
            "NetIncomeLoss": [fact(end, 10, 1)],
            # Earlier capex was lost. This comparative fact has no prior vintage.
            "PaymentsToAcquirePropertyPlantAndEquipment": [fact(end, 8, 3)],
            "NetCashProvidedByUsedInOperatingActivities": [
                fact(q3, 25, 0),
                fact(end, 50, 1),
                fact(q3, 30, 2),
            ],
            "Assets": [
                fact(end, 200, 1, start=None),
                dict(fact(end, 999, 3, start=None), filed=None),
            ],
        }.items()
    }
    recent = dict(
        zip(("form", "reportDate", "filingDate", "accessionNumber"), zip(*forms))
    )
    recent["items"] = [""] * len(forms)
    return normalize(
        {"facts": {"us-gaap": gaap}}, {"filings": {"recent": recent}}, [], "USD"
    )


def test_original_amended_and_comparative_filing_cutoffs(sec_vintages):
    annual, fourth = [row for row in sec_vintages if row["end"] == "2024-12-31"]
    details = json.dumps(annual)

    assert period_at(details, "2025-02-13") is None
    original = period_at(details, "2025-02-14")
    assert original["filed"] == "2025-02-14"
    assert original["accession"] == "original"
    assert original["available_on"] == "2025-02-14"
    assert original["metrics"] == dict(
        revenue=100, net_income=10, operating_cash_flow=50, assets=200
    )
    assert period_at(details, "2025-03-09") == original

    amended = period_at(details, "2025-03-10")
    assert amended["metrics"]["revenue"] == 110
    assert amended["metrics"]["net_income"] == 10
    assert amended["available_on"] == "2025-03-10"
    assert period_at(details, "2026-02-12") == amended
    current = period_at(details)
    assert current == period_at(details, "2026-02-13")
    assert current["available_on"] == "2026-02-13"
    assert current["filed"] == original["filed"]
    assert current["metrics"]["revenue"] == 120
    assert current["metrics"]["assets"] == 200
    assert current["metrics"]["capex"] == 8
    assert current["metrics"]["free_cash_flow"] == 42

    quarter = json.dumps(fourth)
    assert period_at(quarter, "2025-02-14")["metrics"]["operating_cash_flow"] == 25
    assert period_at(quarter, "2025-03-10")["metrics"]["operating_cash_flow"] == 20
    assert period_at(quarter, "2026-02-13")["metrics"]["revenue"] == 40


def test_period_waits_for_dated_comparative_when_original_facts_are_missing():
    start, end = "2024-01-01", "2024-12-31"
    original, restated = "2025-02-14", "2026-02-13"
    recent = dict(
        form=["10-K", "10-K"],
        reportDate=[end, "2025-12-31"],
        filingDate=[original, restated],
        accessionNumber=["original", "comparison"],
        items=["", ""],
    )
    facts = {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            dict(
                                start=start,
                                end=end,
                                val=120,
                                form="10-K",
                                accn="comparison",
                                filed=restated,
                            ),
                        ]
                    }
                }
            }
        }
    }
    [annual] = normalize(facts, {"filings": {"recent": recent}}, [], "USD")
    assert annual["filed"] == original
    assert annual["available_on"] == restated
    assert period_at(json.dumps(annual), "2026-02-12") is None


def test_same_day_amendments_need_filing_order():
    start, end = "2024-01-01", "2024-12-31"
    original, amended = "2025-02-14", "2025-03-10"
    recent = dict(
        form=["10-K", "10-K/A", "10-K/A"],
        reportDate=[end] * 3,
        filingDate=[original, amended, amended],
        accessionNumber=["original", "earlier-amendment", "later-amendment"],
        items=[""] * 3,
        acceptanceDateTime=[
            "2025-02-14T20:00:00Z",
            "2025-03-10T19:00:00Z",
            "2025-03-10T21:00:00Z",
        ],
    )
    facts = {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            dict(
                                start=start,
                                end=end,
                                val=val,
                                form=form,
                                accn=accn,
                                filed=filed,
                            )
                            for val, form, accn, filed in zip(
                                (100, 120, 110),
                                recent["form"],
                                recent["accessionNumber"],
                                recent["filingDate"],
                            )
                        ]
                    }
                }
            }
        }
    }
    submissions = {"filings": {"recent": recent}}
    [annual] = normalize(facts, submissions, [], "USD")
    assert period_at(json.dumps(annual), amended)["metrics"]["revenue"] == 110

    del recent["acceptanceDateTime"]
    [ambiguous] = normalize(facts, submissions, [], "USD")
    assert period_at(json.dumps(ambiguous), "2025-03-09")["metrics"]["revenue"] == 100
    assert period_at(json.dumps(ambiguous), amended) is None


@pytest.mark.integration
def test_research_api_excludes_legacy_rows_until_sec_reconstruction(
    tmp_path, sec_vintages
):
    from backend.markets.equities.api import response
    from backend.markets.equities.research_sync import save_financials
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root

    store = EquityStore(for_root(tmp_path))
    now = datetime(2026, 2, 14, tzinfo=UTC)
    [annual] = [row for row in sec_vintages if row["frequency"] == "annual"]
    legacy = {
        key: value
        for key, value in annual.items()
        if key not in ("vintages", "available_on")
    }
    save_financials(store, "301", {"cik": "0000320193"}, [legacy], now)

    status, historical = response(
        tmp_path, "research", {"id": "301", "asOf": "2025-02-14"}
    )
    assert status == 200
    assert historical == dict(as_of="2025-02-14", annual=[], quarterly=[])
    status, current = response(tmp_path, "research", {"id": "301"})
    assert status == 200
    assert current["annual"][0]["metrics"]["revenue"] == 120
    assert current["annual"][0]["available_on"] is None

    save_financials(store, "301", {"cik": "0000320193"}, sec_vintages, now)
    status, historical = response(
        tmp_path, "research", {"id": "301", "asOf": "2025-02-14"}
    )
    assert status == 200
    assert historical["annual"][0]["metrics"]["revenue"] == 100
    assert "announced" not in historical["quarterly"][-1]
    status, current = response(tmp_path, "research", {"id": "301"})
    assert status == 200
    assert current["annual"][0]["metrics"]["revenue"] == 120
    assert "vintages" not in current["annual"][0]
    assert response(tmp_path, "research", {"id": "301", "asOf": "20250214"})[0] == 400


@pytest.mark.integration
def test_sec_refresh_accepts_comparatives_and_rejects_incompatible_quarters(
    tmp_path, sec_vintages
):
    from backend.markets.equities.research_sync import save_financials
    from backend.markets.equities.store import EquityStore
    from backend.storage import for_root

    store = EquityStore(for_root(tmp_path))
    now = datetime(2026, 2, 14, tzinfo=UTC)
    profile = {"cik": "0000320193"}
    cutoff = "2025-03-10"
    before_comparison = [
        dict(
            period_at(json.dumps(row), cutoff),
            vintages=[v for v in row["vintages"] if v["available_on"] <= cutoff],
        )
        for row in sec_vintages
    ]
    save_financials(store, "301", profile, before_comparison, now)
    save_financials(store, "301", profile, sec_vintages, now)
    annual, fourth = sec_vintages
    with pytest.raises(ValueError, match="SEC statement history loss.*quarterly"):
        save_financials(store, "301", profile, [annual], now)

    # Equal row counts and vintage dates cannot make a different quarter comparable.
    shifted = dict(
        fourth,
        start="2024-10-02",
        vintages=[dict(vintage, start="2024-10-02") for vintage in fourth["vintages"]],
    )
    with pytest.raises(ValueError, match="SEC statement history loss.*quarterly"):
        save_financials(store, "301", profile, [annual, shifted], now)


def test_current_valuation_needs_a_price_after_the_statement():
    annual = dict(
        frequency="annual",
        fiscal_year=2025,
        quarter=None,
        start="2025-01-01",
        end="2025-12-31",
        filed="2026-02-01",
        metrics=dict(
            shares=10,
            revenue=100,
            net_income=20,
            equity=60,
            cash=10,
            debt=40,
            operating_income=25,
            depreciation=5,
            free_cash_flow=12,
        ),
    )
    actions = [
        dict(kind="dividend", date="2024-12-20", amount=0.25),
        dict(
            kind="dividend",
            date="2025-06-20",
            amount=0.5,
            amount_basis_date="2025-06-18",
        ),
    ]
    quote = dict(date="2026-02-02", close=12, basis="unadjusted", provider="ibkr")
    current = add_metrics([annual], actions, quote=quote)
    assert current["pe"] == 6 and current["market_cap"] == 120
    assert current["ev_ebitda"] is None
    assert current["dividend_yield"] == 50 / 12
    assert "pe" not in annual["metrics"]
    # The statement came after the period-end close.
    assert "pe" not in add_metrics(
        [annual], actions, quote=dict(quote, date="2025-12-31")
    )


def test_annual_ratios_use_each_statement_when_fiscal_year_labels_repeat():
    periods = [
        dict(
            frequency="annual",
            fiscal_year=2022,
            quarter=None,
            start=start,
            end=end,
            filed=filed,
            metrics=dict(shares=10, equity=60, net_income=income),
        )
        for start, end, filed, income in (
            ("2021-01-03", "2022-01-01", "2022-02-01", 20),
            ("2022-01-02", "2022-12-31", "2023-02-01", 30),
        )
    ]
    quote = dict(date="2023-02-02", close=12, basis="unadjusted", provider="ibkr")

    current = add_metrics(periods, [], quote=quote)
    assert current["period_end"] == "2022-12-31"
    assert current["pe"] == 4
    assert "pe" not in periods[1]["metrics"]


def test_upcoming_window_is_labeled_and_expired_windows_are_hidden():
    periods = [
        dict(fiscal_year=2024, quarter=1, announced="2024-02-01"),
        dict(fiscal_year=2025, quarter=1, announced="2025-01-30"),
        dict(fiscal_year=2025, quarter=4, announced="2025-10-30"),
    ]
    upcoming = next_earnings({}, periods, date(2025, 12, 10))
    assert upcoming["status"] == "projected"
    assert upcoming["start"] <= "2026-01-31" <= upcoming["end"]
    assert next_earnings({}, periods, date(2026, 3, 1)) is None


def test_issuer_dividend_dates_are_parsed_without_inventing_ex_date():
    html = """<table><tr><th>Declared</th><th>Record</th></tr>
      <tr><td>February 1 ,2024</td><td>February 12, 2024</td><td>February 15, 2024</td>
          <td>$0.24</td><td>Regular Cash</td></tr>
      <tr><td>July 30, 2020</td><td>August 24, 2020</td><td>August 31, 2020*</td>
          <td>N/A</td><td>4-for-1 Stock Split</td></tr></table>"""
    dividend, split = apple_actions(html)
    assert dividend["declared"] == "2024-02-01" and dividend["amount"] == 0.24
    assert "ex_date" not in dividend
    assert split["date"] == "2020-08-31" and split["ratio"] == "4:1"


def test_peer_statistics_preserve_zero_and_count_available_values():
    from backend.markets.equities.peers import statistics

    assert statistics(
        [{"margin": 0}, {"margin": 4}, {"margin": None}, {}], ("margin", "debt")
    ) == {
        "margin": {"n": 2, "median": 2, "p25": 1, "p75": 3, "min": 0, "max": 4},
    }


def test_peer_endpoint_uses_published_data_without_opening_duckdb(
    tmp_path, monkeypatch
):
    from backend.markets.equities.api import response

    (tmp_path / "config").mkdir()
    (tmp_path / "config/equity_research.json").write_text(
        json.dumps(
            {
                "301": {"cik": "0000320193", "sector": "Technology"},
            }
        )
    )
    (tmp_path / "state").mkdir()
    (tmp_path / "state/equity_peers.json").write_text(
        json.dumps(
            {
                "profiles": {"301": {"industry": "Electronic computers"}},
                "periods": {},
                "prices": {},
            }
        )
    )

    def refuse_db(*args, **kwargs):
        raise AssertionError("The published peer API should not open DuckDB")

    monkeypatch.setattr("backend.storage.for_root", refuse_db)
    status, data = response(tmp_path, "peers", {"id": "301"})
    assert status == 200
    assert data["target"]["symbol"] == "AAPL"
    assert data["industry"] == "Electronic computers"
    assert data["groups"]["industry"]["companies"] == 0


def test_sec_collection_uses_only_the_operator_contact(tmp_path, monkeypatch):
    from backend.markets.equities import research_sync

    monkeypatch.setattr(research_sync, "ROOT", tmp_path)
    monkeypatch.delenv("EQUITIES_SEC_USER_AGENT", raising=False)
    with pytest.raises(ValueError, match="EQUITIES_SEC_USER_AGENT"):
        research_sync.sec_user_agent()

    (tmp_path / ".env").write_text(
        'EQUITIES_SEC_USER_AGENT="Example Research analyst@example.org"\n'
    )
    assert research_sync.sec_user_agent() == "Example Research analyst@example.org"
    monkeypatch.setenv(
        "EQUITIES_SEC_USER_AGENT", "Override contact operator@example.org"
    )
    assert research_sync.sec_user_agent() == "Override contact operator@example.org"


def test_kraft_heinz_net_sales_tag_is_specific_to_its_filing():
    end = "2025-12-27"
    accession = "0001637459-26-000009"
    fact = dict(
        start="2024-12-29",
        end=end,
        val=24_942_000_000,
        form="10-K",
        filed="2026-02-12",
        accn=accession,
    )
    facts = {
        "cik": 1637459,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerIncludingAssessedTax": {
                    "units": {"USD": [fact]},
                },
            },
        },
    }
    submissions = {
        "filings": {
            "recent": dict(
                form=["10-K"],
                reportDate=[end],
                filingDate=["2026-02-12"],
                accessionNumber=[accession],
                items=[""],
            )
        },
    }
    [annual] = normalize(facts, submissions, [], "USD")
    assert annual["metrics"]["revenue"] == 24_942_000_000
    assert annual["accession"] == accession
    assert annual["vintages"][0]["available_on"] == "2026-02-12"
    assert normalize(dict(facts, cik=1), submissions, [], "USD") == []


@pytest.mark.parametrize(
    ("cik", "start", "end", "filed", "accession", "value"),
    [
        (
            878927,
            "2025-01-01",
            "2025-12-31",
            "2026-02-24",
            "0001193125-26-067161",
            5_496_389_000,
        ),
        (
            91419,
            "2025-05-01",
            "2026-04-30",
            "2026-06-09",
            "0000091419-26-000050",
            9_050_900_000,
        ),
    ],
)
def test_reviewed_operating_revenue_tag_is_normalized_at_filing_cutoff(
    cik, start, end, filed, accession, value
):
    fact = dict(
        start=start, end=end, val=value, form="10-K", filed=filed, accn=accession
    )
    facts = {
        "cik": cik,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerIncludingAssessedTax": {
                    "units": {"USD": [fact]},
                },
            },
        },
    }
    submissions = {
        "filings": {
            "recent": dict(
                form=["10-K"],
                reportDate=[end],
                filingDate=[filed],
                accessionNumber=[accession],
                items=[""],
            )
        },
    }
    [annual] = normalize(facts, submissions, [], "USD")
    assert annual["metrics"]["revenue"] == value
    assert annual["accession"] == accession
    assert annual["vintages"][0]["available_on"] == filed


@pytest.mark.integration
def test_same_day_replacement_cannot_erase_verified_amendment_accession(sec_retention):
    original, amendment, later, ingest, snapshot, history = sec_retention
    ingest([original, amendment])
    before = snapshot()
    substitute = (amendment[0], "different", amendment[2])
    with pytest.raises(ValueError, match="SEC statement history loss.*2025-02-11"):
        ingest(
            [original, substitute, later],
            filings=[original, amendment, substitute, later],
        )
    assert snapshot() == before
    assert history() == [100_000_000, 110_000_000, 110_000_000]
    ingest([original, amendment, later])
    assert history()[-1] == 130_000_000


def test_research_budget_publishes_and_keeps_interrupted_company_pending(
    tmp_path, monkeypatch
):
    from backend.markets.equities import (
        peers,
        quotes,
        research_sync,
        split_evidence,
    )

    clock = 0
    calls = []
    published = []
    (tmp_path / "config").mkdir()
    (tmp_path / "config/equity_research.json").write_text("{}")
    (tmp_path / "state").mkdir()
    state = tmp_path / "state/equity_research.json"
    state.write_text(json.dumps({"attempts": {"b": "2026-01-01"}}))
    items = {key: SimpleNamespace(symbol=key) for key in ("a", "b", "c")}
    monkeypatch.setattr(research_sync, "load_catalog", lambda _: items)
    monkeypatch.setattr(
        research_sync, "research_config", lambda _: dict.fromkeys(items, {})
    )
    monkeypatch.setattr(research_sync, "time", SimpleNamespace(monotonic=lambda: clock))

    def fetch(url):
        nonlocal clock
        calls.append(url)
        if url == "c":
            clock = research_sync.COLLECTION_SECONDS

    def collect(item, config, previous, *, request):
        request(item.symbol)
        if item.symbol == "c":
            request("c archive")
        return None, []

    monkeypatch.setattr(research_sync, "fetch", fetch)
    monkeypatch.setattr(research_sync, "collect_financials", collect)
    monkeypatch.setattr(split_evidence, "save_filing_prices", lambda *args: None)
    monkeypatch.setattr(quotes, "refresh_quotes", lambda *args: None)
    monkeypatch.setattr(
        peers, "publish_snapshot", lambda root, store: published.append(root)
    )

    assert research_sync.sync(tmp_path) == 0
    saved = json.loads(state.read_text())
    assert calls == ["a", "c"]
    assert published == [tmp_path]
    assert saved["budget_reached"]
    assert set(saved["attempts"]) == {"a", "b"}
    assert saved["attempts"]["b"] == "2026-01-01"


@pytest.mark.integration
@pytest.mark.parametrize("evidence", ["absent", "empty", "malformed", "failing"])
def test_split_evidence_cannot_block_quotes_or_the_peer_snapshot(
    tmp_path, monkeypatch, evidence
):
    from backend.markets.equities import peers, quotes, research_sync, split_evidence
    from backend.markets.equities.catalog import load_catalog
    from backend.common.paths import CHECKOUT

    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (tmp_path / "state").mkdir(exist_ok=True)
    (config / "equity_research.json").write_text("{}")
    if evidence == "empty":
        (config / "equity_ownership.json").write_text(json.dumps({"cusips": {}}))
    elif evidence == "malformed":
        (config / "equity_ownership.json").write_text("{}")
    elif evidence == "failing":

        def fail(*args):
            raise RuntimeError("13F tables are unavailable")

        monkeypatch.setattr(split_evidence, "save_filing_prices", fail)
    item = load_catalog(CHECKOUT / "config/equities.json")["301"]
    monkeypatch.setattr(research_sync, "load_catalog", lambda _: {item.id: item})
    quoted = []
    monkeypatch.setattr(quotes, "refresh_quotes", lambda *args: quoted.append(args[0]))

    failed = evidence in ("malformed", "failing")
    assert research_sync.sync(tmp_path) == int(failed)
    assert quoted == [tmp_path]
    assert peers.read_snapshot(tmp_path) is not None
    saved = json.loads((tmp_path / "state/equity_research.json").read_text())
    assert saved["status"] == ("partial" if failed else "ok")
    assert [problem.split(":")[0] for problem in saved["problems"]] == (
        ["Split evidence"] if failed else []
    )
