from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from backend.markets.equities.ownership import (
    compare_dates,
    holder_positions,
    portfolio,
    short_interest,
)
from backend.markets.equities import ownership_sync
from backend.markets.equities.ownership_sync import parse_beneficial

ROOT = Path(__file__).resolve().parents[1]
PERIOD = date(2026, 6, 30)
PRIOR = date(2026, 3, 31)
AAPL = "037833100"


def test_13f_amendments_and_share_comparisons():
    with duckdb.connect() as con:
        con.execute(
            (
                ROOT / "backend/storage/schema/equities/ownership/0001_ownership.sql"
            ).read_text()
        )
        con.executemany(
            "INSERT INTO ownership_13f_reports VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("prior", 1, "Manager", PRIOR, "2026-05-01", 0, "original"),
                ("original", 1, "Manager", PERIOD, "2026-07-20", 0, "original"),
                ("restated", 1, "Manager", PERIOD, "2026-07-21", 1, "restatement"),
                ("additional", 1, "Manager", PERIOD, "2026-07-25", 2, "new holdings"),
                (
                    "first_report",
                    2,
                    "First-time manager",
                    PERIOD,
                    "2026-07-24",
                    0,
                    "original",
                ),
            ],
        )
        con.executemany(
            "INSERT INTO ownership_13f_positions VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("prior", AAPL, "Apple", "COM", "SH", 20, 200),
                ("prior", "02079K107", "Alphabet", "COM", "SH", 5, 500),
                ("original", AAPL, "Apple", "COM", "SH", 50, 500),
                ("restated", AAPL, "Apple", "COM", "SH", 10, 100),
                ("additional", AAPL, "Apple", "COM", "SH", 2, 20),
                ("additional", AAPL, "Apple", "COM", "CALL", 90, 900),
                ("first_report", AAPL, "Apple", "COM", "SH", 5, 50),
            ],
        )
        positions = holder_positions(con, AAPL, PERIOD, PRIOR, 1, None)
        assert [
            (row["shares"], row["prior_shares"], row["change"]) for row in positions
        ] == [
            (12, 20, "Reduced"),
            (5, None, None),
        ]
        assert positions[0]["filed"] == date(2026, 7, 25)
        left = holder_positions(con, "02079K107", PERIOD, PRIOR, 1, "Exited")
        assert len(left) == 1 and left[0]["prior_shares"] == 5
        holdings = portfolio(con, 1, PERIOD, PRIOR, 1, None, {AAPL: "Technology"})
        assert holdings["long_share_value"] == 120
        assert holdings["sectors"] == [
            {"sector": "Technology", "value_usd": 120, "percent": 100}
        ]
    assert compare_dates([PERIOD], None, None, [PERIOD, PRIOR]) == (PERIOD, None)


def test_short_interest_filters_listing_and_retains_settlement_history():
    with duckdb.connect() as con:
        con.execute(
            (
                ROOT / "backend/storage/schema/equities/ownership/0001_ownership.sql"
            ).read_text()
        )
        con.executemany(
            "INSERT INTO ownership_short_interest VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("2026-11-30", "BRK/B", "NYSE", "Berkshire", 120, 100, 2.4),
                ("2026-11-13", "BRK.B", "NYSE", "Berkshire", 100, None, 2),
                ("2026-11-30", "BRKB", "OTC", "Another listing", 900, 0, 9.5),
            ],
        )
        history = short_interest(con, "BRKB", ["NYSE"], None, "", 1)
        assert [(row["short_shares"], row["change_percent"]) for row in history] == [
            (120, 20),
            (100, None),
        ]


def test_structured_13g_parses_reported_class_percentage_and_event_date():
    xml = """
      <XML><edgarSubmission xmlns="http://www.sec.gov/edgar/schedule13G">
        <formData>
          <coverPageHeader>
            <securitiesClassTitle>Common Stock</securitiesClassTitle>
            <eventDateRequiresFilingThisStatement>09/30/2026</eventDateRequiresFilingThisStatement>
            <issuerInfo><issuerCik>320193</issuerCik><issuerName>Apple Inc.</issuerName>
              <issuerCusips><issuerCusipNumber>037833100</issuerCusipNumber></issuerCusips>
            </issuerInfo>
          </coverPageHeader>
          <coverPageHeaderReportingPersonDetails>
            <reportingPersonName>Reporting Manager</reportingPersonName>
            <reportingPersonBeneficiallyOwnedAggregateNumberOfShares>1,100,000</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>
            <classPercent>5.3</classPercent>
          </coverPageHeaderReportingPersonDetails>
        </formData>
      </edgarSubmission></XML>
    """
    filed = date(2026, 11, 12)
    result = parse_beneficial(xml, "accession", "SCHEDULE 13G", filed, "edgar/path")
    assert result == [
        (
            "accession",
            0,
            320193,
            "Apple Inc.",
            None,
            "Reporting Manager",
            "Common Stock",
            AAPL,
            1100000,
            5.3,
            date(2026, 9, 30),
            filed,
            "SCHEDULE 13G",
            "edgar/path",
        )
    ]


def test_a_disabled_provider_skips_only_its_own_datasets(monkeypatch):
    ran = []
    for name in ("collect_archives", "collect_short", "collect_beneficial"):
        monkeypatch.setattr(
            ownership_sync, name, lambda *args, name=name: ran.append(name)
        )
    monkeypatch.setattr(ownership_sync, "enabled", lambda provider: provider == "sec")
    monkeypatch.setattr(ownership_sync, "for_root", lambda root: None)
    monkeypatch.setattr(
        ownership_sync, "EquityStore", lambda storage: SimpleNamespace(db=None)
    )
    monkeypatch.setattr(ownership_sync, "imported", lambda db: set())
    monkeypatch.setattr(
        ownership_sync, "flock", lambda *args, **options: nullcontext(True)
    )
    assert ownership_sync.main([]) == 0
    assert ran == ["collect_archives", "collect_archives", "collect_beneficial"]


class FinraServer:
    """Records FINRA requests and answers the token, partition and data calls."""

    def __init__(self):
        self.calls = []

    def request(self, session, method, url, **options):
        self.calls.append(
            (method, url, options.get("auth"), session.headers.get("Authorization"))
        )
        body = {"access_token": "token-1"} if "oauth2" in url else {}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


@pytest.fixture
def finra(monkeypatch):
    server = FinraServer()
    monkeypatch.setattr(
        ownership_sync.requests.Session,
        "request",
        lambda session, method, url, **options: server.request(
            session, method, url, **options
        ),
    )
    monkeypatch.setattr(ownership_sync, "collection_url", lambda url: url)
    return server


def finra_settings(monkeypatch, **values):
    monkeypatch.setattr(ownership_sync.app_settings, "environment", lambda root: values)


def test_finra_credential_is_exchanged_for_a_bearer_token(monkeypatch, finra, capsys):
    finra_settings(
        monkeypatch, FINRA_API_CLIENT_ID="client", FINRA_API_CLIENT_SECRET="s3cret"
    )
    with ownership_sync.finra_session() as session:
        session.get("https://api.finra.org/partitions")
    assert finra.calls == [
        ("POST", ownership_sync.FINRA_TOKEN, ("client", "s3cret"), None),
        ("GET", "https://api.finra.org/partitions", None, "Bearer token-1"),
    ]
    assert "s3cret" not in capsys.readouterr().out


def test_finra_without_a_credential_keeps_the_public_request(
    monkeypatch, finra, capsys
):
    finra_settings(monkeypatch)
    with ownership_sync.finra_session() as session:
        session.get("https://api.finra.org/partitions")
    assert finra.calls == [("GET", "https://api.finra.org/partitions", None, None)]
    assert "no API credential" in capsys.readouterr().out


def test_finra_needs_both_credential_values(monkeypatch, finra):
    finra_settings(monkeypatch, FINRA_API_CLIENT_ID="client")
    with pytest.raises(ValueError, match="FINRA_API_CLIENT_SECRET"):
        ownership_sync.finra_session()
    assert finra.calls == []
