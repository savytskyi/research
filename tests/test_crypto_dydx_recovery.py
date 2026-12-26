from collections import Counter
from datetime import date, timedelta
from functools import partial
import json

import pytest
import requests

from backend import storage
from backend.markets.crypto import research_providers as feeds
from backend.markets.crypto import research_sync as sync
from backend.markets.crypto import sync_research
from backend.markets.crypto.research_store import Batch, DB, DYDX_MARKETS, dydx_coverage

pytestmark = pytest.mark.integration
FIRST = date(2025, 1, 1)
DAY = timedelta(days=1)
TODAY = FIRST + 125 * DAY


class Indexer:
    def __init__(self, monkeypatch, count=125):
        self.rows = {
            market: {FIRST + i * DAY: index * 10000 + i for i in range(count)}
            for index, market in enumerate(DYDX_MARKETS)
        }
        self.failures = set()
        self.requests = []
        monkeypatch.setattr(sync.Client, "get", lambda _, *args: self.get(*args))

    def get(self, host, path, params):
        assert host == "https://indexer.dydx.trade"
        market = path.rsplit("/", 1)[-1]
        lower = (
            date.fromisoformat(params["fromISO"][:10]) - DAY
            if "fromISO" in params
            else date.min
        )
        upper = date.fromisoformat(params["toISO"][:10]) - DAY
        self.requests.append((market, lower, upper))
        if (
            market,
            sum(request[0] == market for request in self.requests),
        ) in self.failures:
            raise requests.ConnectionError("Interrupted candle pagination")
        days = [
            day
            for day in sorted(self.rows[market], reverse=True)
            if lower < day <= upper
        ]
        return {
            "candles": [
                {
                    "startedAt": f"{day}T00:00:00Z",
                    "usdVolume": str(self.rows[market][day]),
                }
                for day in days[: params["limit"]]
            ]
        }


def retained(root):
    db = storage.for_root(root).database_for(DB)
    if not db.path.is_file():
        return {}, {}
    with db.read() as con:
        points = {
            (entity.removeprefix("dydx:"), day): value
            for entity, day, value in con.execute("""
                SELECT entity, day, value FROM crypto_research_daily
                WHERE section = 'defi' AND metric = 'perps'
            """).fetchall()
        }
        _, verified = dydx_coverage(con)
    return points, verified


def expected(indexer):
    return {
        (market, day): value
        for market, rows in indexer.rows.items()
        for day, value in rows.items()
    }


def health(root):
    return json.loads((root / "state" / "crypto_research_health.json").read_text())


def test_interrupted_audit_fixture_recovers_375_on_ordinary_restart(
    monkeypatch, tmp_path
):
    indexer = Indexer(monkeypatch)
    indexer.failures = {(market, 2) for market in DYDX_MARKETS}
    first = sync.collect_research(tmp_path, ("perps",), today=TODAY)
    assert retained(tmp_path) == ({}, {})
    assert set(first["errors"]) == {f"dYdX {market}" for market in DYDX_MARKETS}
    assert health(tmp_path)["status"] == "failed"

    # Replace the provider client and invoke the ordinary CLI, sharing only persisted state.
    indexer = Indexer(monkeypatch)
    monkeypatch.setattr(
        sync_research,
        "collect_research",
        partial(sync.collect_research, tmp_path, today=TODAY),
    )
    assert sync_research.main(["--section", "perps"]) == 0
    points, verified = retained(tmp_path)
    assert len(points) == 375
    assert points == expected(indexer)
    assert verified == dict.fromkeys(DYDX_MARKETS, TODAY - DAY)
    assert health(tmp_path)["status"] == "ok"

    indexer.requests.clear()
    assert sync_research.main(["--section", "perps"]) == 0
    assert Counter(request[0] for request in indexer.requests) == dict.fromkeys(
        DYDX_MARKETS, 1
    )
    assert retained(tmp_path) == (points, verified)


def test_markets_retry_independently_and_cli_reports_partial(monkeypatch, tmp_path):
    indexer = Indexer(monkeypatch)
    indexer.failures = {("BTC-USD", 2), ("SOL-USD", 1)}
    monkeypatch.setattr(
        sync_research,
        "collect_research",
        partial(sync.collect_research, tmp_path, today=TODAY),
    )
    assert sync_research.main(["--section", "perps"]) == 1
    points, verified = retained(tmp_path)
    assert len(points) == 125
    assert verified == {"ETH-USD": TODAY - DAY}
    assert set(health(tmp_path)["group_errors"]["perps"]) == {
        "dYdX BTC-USD",
        "dYdX SOL-USD",
    }

    indexer.requests.clear()
    indexer.failures.clear()
    assert sync_research.main(["--market", "BTC-USD"]) == 0
    assert {market for market, _, _ in indexer.requests} == {"BTC-USD"}
    summary = health(tmp_path)
    assert summary["latest_run"]["status"] == "ok"
    assert summary["status"] == "partial"
    assert set(summary["group_errors"]["perps"]) == {"dYdX SOL-USD"}
    assert summary["errors"] == [
        {
            "item": "dYdX SOL-USD",
            "kind": "provider_failure",
            "error": "Interrupted candle pagination",
        }
    ]

    indexer.requests.clear()
    assert sync_research.main(["--section", "perps"]) == 0
    assert Counter(request[0] for request in indexer.requests) == {
        "BTC-USD": 1,
        "ETH-USD": 1,
        "SOL-USD": 2,
    }
    assert retained(tmp_path)[0] == expected(indexer)
    assert health(tmp_path)["status"] == "ok"


def test_page_limit_never_verifies_a_full_final_page(monkeypatch, tmp_path):
    indexer = Indexer(monkeypatch, count=200)
    monkeypatch.setattr(feeds, "DYDX_PAGE_LIMIT", 2)
    result = sync.collect_research(tmp_path, ("perps",), today=FIRST + 200 * DAY)
    assert len(indexer.requests) == 6
    assert all("page limit" in error for error in result["errors"].values())
    assert result["status"] == health(tmp_path)["status"] == "incomplete"
    assert set(result["error_kinds"].values()) == {"incomplete"}
    assert retained(tmp_path) == ({}, {})

    monkeypatch.setattr(feeds, "DYDX_PAGE_LIMIT", 3)
    result = sync.collect_research(tmp_path, ("perps",), today=FIRST + 200 * DAY)
    assert result["errors"] == {}
    assert retained(tmp_path)[0] == expected(indexer)


def test_outage_pages_to_previous_committed_boundary(monkeypatch, tmp_path):
    indexer = Indexer(monkeypatch, count=365)
    monkeypatch.setattr(
        sync_research,
        "collect_research",
        partial(sync.collect_research, tmp_path, today=TODAY),
    )
    assert sync_research.main(["--section", "perps"]) == 0
    prior = retained(tmp_path)
    later = FIRST + 365 * DAY
    monkeypatch.setattr(
        sync_research,
        "collect_research",
        partial(sync.collect_research, tmp_path, today=later),
    )
    indexer.requests.clear()
    indexer.failures = {(market, 2) for market in DYDX_MARKETS}
    assert sync_research.main(["--section", "perps"]) == 1
    assert retained(tmp_path) == prior

    # A short response that ends before the verified boundary is also incomplete.
    original = indexer.rows["BTC-USD"]
    indexer.rows["BTC-USD"] = {
        day: value for day, value in original.items() if day >= TODAY
    }
    indexer.requests.clear()
    indexer.failures.clear()
    assert sync_research.main(["--market", "BTC-USD"]) == 1
    assert (
        "did not reach verified day"
        in health(tmp_path)["group_errors"]["perps"]["dYdX BTC-USD"]
    )
    assert retained(tmp_path) == prior

    indexer.rows["BTC-USD"] = original
    indexer.requests.clear()
    assert sync_research.main(["--section", "perps"]) == 0
    assert Counter(request[0] for request in indexer.requests) == dict.fromkeys(
        DYDX_MARKETS, 3
    )
    assert retained(tmp_path) == (
        expected(indexer),
        dict.fromkeys(DYDX_MARKETS, later - DAY),
    )


def test_legacy_repair_fetches_only_uncovered_ranges(monkeypatch, tmp_path):
    indexer = Indexer(monkeypatch)
    batch = Batch()
    for market in DYDX_MARKETS:
        for i in range(125):
            if market == "BTC-USD" and (i < 25 or i in (50, 124)):
                continue
            batch.point("defi", f"dydx:{market}", "perps", FIRST + i * DAY, -1)
    batch.commit(tmp_path)
    original, verified = retained(tmp_path)
    assert verified == {}

    result = sync.collect_research(tmp_path, ("perps",), today=TODAY)
    assert result["errors"] == {}
    assert indexer.requests == [
        ("BTC-USD", date.min, FIRST + 24 * DAY),
        ("BTC-USD", FIRST + 49 * DAY, FIRST + 50 * DAY),
        ("BTC-USD", FIRST + 123 * DAY, FIRST + 124 * DAY),
        ("ETH-USD", date.min, FIRST - DAY),
        ("SOL-USD", date.min, FIRST - DAY),
    ]
    assert retained(tmp_path) == (
        expected(indexer) | original,
        dict.fromkeys(DYDX_MARKETS, TODAY - DAY),
    )


def test_targeted_verification_preserves_other_unverified_legacy_markets(
    monkeypatch, tmp_path
):
    indexer = Indexer(monkeypatch)
    batch = Batch()
    for market in ("BTC-USD", "ETH-USD"):
        for day, value in indexer.rows[market].items():
            batch.point("defi", f"dydx:{market}", "perps", day, value)
    batch.commit(tmp_path)
    original, _ = retained(tmp_path)

    monkeypatch.setattr(
        sync_research,
        "collect_research",
        partial(sync.collect_research, tmp_path, today=TODAY),
    )
    assert sync_research.main(["--market", "BTC-USD"]) == 0
    assert indexer.requests == [("BTC-USD", date.min, FIRST - DAY)]
    assert retained(tmp_path) == (original, {"BTC-USD": TODAY - DAY})
    assert health(tmp_path)["status"] == "partial"
    assert set(health(tmp_path)["group_errors"]["perps"]) == {"dYdX ETH-USD"}
