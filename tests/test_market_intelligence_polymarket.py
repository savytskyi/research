"""Tests for the Market Intelligence Polymarket collector (no network)."""

from datetime import datetime, timedelta, timezone
import io
import json
import urllib.error

import pytest

from backend.analytics.market_intelligence.api import ApiError, handle
from backend.analytics.market_intelligence.polymarket import rules, views
from backend.analytics.market_intelligence.polymarket.client import (
    Client,
    PolymarketError,
)
from backend.analytics.market_intelligence.polymarket.collector import run
from backend.analytics.market_intelligence.store import Store

NOW = datetime.now(timezone.utc)
RULES = (
    'This market will resolve to "Yes" if commercial traffic through the Strait of Hormuz returns to '
    "normal levels, defined as a 7-day average of at least 100 transits per day as reported by the "
    'IMF PortWatch dataset, by the listed date (ET). Otherwise, this market will resolve to "No".'
)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def market(
    mid, question, item, deadline, tokens, closed=False, prices=("0.4", "0.6"), **extra
):
    return {
        "id": mid,
        "question": question,
        "groupItemTitle": item,
        "slug": f"m-{mid}",
        "conditionId": f"0x{mid}",
        "questionID": f"q{mid}",
        "description": RULES,
        "outcomes": '["Yes", "No"]',
        "outcomePrices": json.dumps(list(prices)),
        "clobTokenIds": json.dumps(list(tokens)),
        "endDate": iso(deadline),
        "active": True,
        "closed": closed,
        "acceptingOrders": not closed,
        "volumeNum": 250_000,
        "volume24hr": 5_000,
        "volume1wk": 40_000,
        "liquidityNum": 30_000,
        "bestBid": 0.39,
        "bestAsk": 0.41,
        "spread": 0.02,
        "lastTradePrice": 0.4,
        "closedTime": iso(NOW - timedelta(days=2)) if closed else None,
        **extra,
    }


HORMUZ = {
    "id": "100",
    "slug": "hormuz-normal",
    "title": "Strait of Hormuz traffic returns to normal by...?",
    "description": RULES,
    "negRisk": False,
    "active": True,
    "closed": False,
    "endDate": iso(NOW + timedelta(days=60)),
    "volume": 500_000,
    "liquidity": 60_000,
    "tags": [{"slug": "hormuz"}, {"slug": "oil"}],
    "markets": [
        market(
            "1",
            "Strait of Hormuz traffic returns to normal by November 30?",
            "November 30",
            NOW + timedelta(days=18),
            ["t1y", "t1n"],
        ),
        market(
            "2",
            "Strait of Hormuz traffic returns to normal by December 31?",
            "December 31",
            NOW + timedelta(days=49),
            ["t2y", "t2n"],
        ),
        market(
            "3",
            "Strait of Hormuz traffic returns to normal by November 8?",
            "November 8",
            NOW - timedelta(days=4),
            ["t3y", "t3n"],
            closed=True,
            prices=("0", "1"),
        ),
    ],
}
SPORTS = {
    "id": "200",
    "slug": "norris",
    "title": "NHL James Norris Memorial Trophy Winner",
    "description": "",
    "active": True,
    "closed": False,
    "tags": [{"slug": "sports"}],
    "markets": [
        market(
            "9",
            "Will Brent Burns win the 2026-27 James Norris Memorial Trophy?",
            "Brent Burns",
            NOW + timedelta(days=200),
            ["t9y", "t9n"],
        )
    ],
}


def book(token, bid, ask, size=5_000):
    return {
        "asset_id": token,
        "bids": [{"price": str(bid), "size": str(size)}],
        "asks": [{"price": str(ask), "size": str(size)}],
    }


class FakeClient:
    def __init__(self, events=(HORMUZ, SPORTS)):
        self.events_data = list(events)
        self.requests = 0
        self.history_calls = []

    def events(self, **params):
        self.requests += 1
        if params.get("offset", 0) or params.get("tag_slug") != "oil":
            return []
        closed = params["closed"] == "true"
        return [e for e in self.events_data if bool(e["closed"]) == closed]

    def events_by_id(self, ids):
        return [e for e in self.events_data if e["id"] in ids]

    def search(self, query, page=1, **_):
        self.requests += 1
        return {"events": [], "pagination": {"hasMore": False}}

    def books(self, tokens):
        self.requests += 1
        quotes = {
            "t1y": (0.2, 0.23),
            "t1n": (0.77, 0.8),
            "t2y": (0.1, 0.3),
            "t2n": (0.7, 0.9),
        }
        return [book(t, *quotes[t]) for t in tokens if t in quotes]

    def price_history(self, token, fidelity=60):
        self.requests += 1
        self.history_calls.append(token)
        self.fidelities = getattr(self, "fidelities", []) + [(token, fidelity)]
        start = int((NOW - timedelta(days=40)).timestamp())
        return [{"t": start + i * 86_400, "p": 0.1 + i * 0.005} for i in range(41)]


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path)
    yield s
    s.close()


def collect(store, client=None):
    return run(
        store,
        client or FakeClient(),
        recent_days=30,
        log=lambda *_: None,
        tags=("oil",),
        searches=("hormuz",),
    )


# ------------------------------------------------------------------ relevance
class TestRelevance:
    @pytest.mark.parametrize(
        "title, category",
        [
            ("What will WTI Crude Oil (WTI) hit in November 2026?", "oil_price"),
            (
                "Strait of Hormuz traffic returns to normal by December 31?",
                "shipping_chokepoints",
            ),
            (
                "US x Iran Effective Ceasefire begins by...? (2 week pause)",
                "ceasefire_peace",
            ),
            ("Will the Iranian regime fall before 2027?", "regime_change"),
            ("Iran invades Kuwait by...?", "military_escalation"),
            ("US announces end of Iranian blockade by...?", "sanctions_exports"),
            (
                "Military action against Saudi Oil Pipeline (East-West) by...?",
                "oil_infrastructure",
            ),
            ("Will another country leave OPEC in 2026?", "opec_supply"),
        ],
    )
    def test_relevant(self, title, category):
        score, got, _ = rules.relevance(title)
        assert score >= rules.RELEVANCE_THRESHOLD
        assert got == category

    @pytest.mark.parametrize(
        "title",
        [
            "Will Brent Burns win the 2026-27 James Norris Memorial Trophy?",
            "Israel Election: Shas # of seats?",
            "Next Israeli Minister of Finance?",
            "Who will win the 2026 World Series?",
        ],
    )
    def test_not_relevant(self, title):
        assert rules.relevance(title)[0] == 0

    def test_brent_with_price_context_is_relevant(self):
        assert (
            rules.relevance("Will Brent crude hit $90 by December?")[1] == "oil_price"
        )

    def test_driver_suggestions(self):
        assert rules.suggest_drivers(
            "US x Iran ceasefire by...?", "ceasefire_peace"
        ) == ["us_iran_ceasefire"]
        assert rules.suggest_drivers(
            "Houthis seize an oil tanker by...?", "shipping_chokepoints"
        ) == ["tanker_attacks"]
        assert rules.suggest_drivers("What will WTI hit?", "oil_price") == []


# ------------------------------------------------------------------ grouping
class TestGrouping:
    def test_same_question_different_deadline(self):
        a = rules.group_key(
            "Strait of Hormuz traffic returns to normal by December 31?"
        )
        b = rules.group_key(
            "Strait of Hormuz traffic returns to normal by November 30?"
        )
        assert a == b == "strait of hormuz traffic returns to normal"

    def test_ellipsis_titles(self):
        assert (
            rules.group_key("Will the US officially declare war on Iran by...?")
            == "will the us officially declare war on iran"
        )

    def test_kinds(self):
        assert (
            rules.group_kind(
                False, ["November 30", "December 31"], "Hormuz traffic normal by...?"
            )
            == "deadline_ladder"
        )
        assert (
            rules.group_kind(
                False,
                ["November 30", "December 31"],
                "Israel x Iran ceasefire continues through...?",
            )
            == "date_series"
        )
        assert (
            rules.group_kind(
                False,
                ["November 13", "November 14"],
                "Saudi coalition strike in Yemen on...?",
            )
            == "date_series"
        )
        assert rules.group_kind(True, ["November", "December"]) == "exclusive"
        assert rules.group_kind(False, ["$80", "$90"]) == "thresholds"
        assert rules.group_kind(False, ["x"]) == "single"


# ------------------------------------------------------------------ quality
class TestQuality:
    base = {
        "closed": 0,
        "deadline": iso(NOW + timedelta(days=30)),
        "volume_1wk": 10_000,
        "liquidity": 50_000,
        "volume": 100_000,
        "rules": RULES,
    }
    good_quote = {
        "bid": 0.40,
        "ask": 0.42,
        "mid": 0.41,
        "bid_depth_usd": 2_000,
        "ask_depth_usd": 2_000,
    }

    def grade(self, quote=good_quote, last_t=None, **changes):
        return rules.quality(
            {**self.base, **changes}, quote, last_t or NOW.timestamp() - 3600, NOW
        )

    def test_good(self):
        assert self.grade() == ("good", [])

    def test_wide_spread_is_poor(self):
        assert self.grade({**self.good_quote, "ask": 0.55}) == ("poor", ["wide_spread"])

    def test_stale(self):
        grade, flags = self.grade(last_t=NOW.timestamp() - 5 * 86_400)
        assert grade == "poor" and "stale" in flags

    def test_illiquid_and_no_book(self):
        assert "no_book" in self.grade(quote=None)[1]
        assert "illiquid" in self.grade(liquidity=1_000)[1]

    def test_past_deadline_and_ambiguous(self):
        grade, flags = self.grade(
            deadline=iso(NOW - timedelta(days=1)),
            rules="Resolves at the sole discretion of the market.",
        )
        assert grade == "poor" and {"past_deadline", "ambiguous"} <= set(flags)

    def test_missing_weekly_volume_is_unknown(self):
        assert "stale" not in self.grade(volume_1wk=None)[1]
        assert "stale" in self.grade(volume_1wk=0)[1]

    def test_tail_price_skips_depth_test(self):
        thin_tail = {
            "bid": 0.010,
            "ask": 0.012,
            "mid": 0.011,
            "bid_depth_usd": 50,
            "ask_depth_usd": 50,
        }
        flags = self.grade(thin_tail)[1]
        assert "illiquid" not in flags and "tail_price" in flags
        thin_mid = {**self.good_quote, "bid_depth_usd": 100, "ask_depth_usd": 100}
        assert "illiquid" in self.grade(thin_mid)[1]

    def test_resolved(self):
        assert self.grade(closed=1) == ("resolved", ["resolved"])

    def test_book_summary_and_display_rule(self):
        s = rules.book_summary(
            {
                "bids": [
                    {"price": "0.30", "size": "100"},
                    {"price": "0.20", "size": "100"},
                ],
                "asks": [{"price": "0.34", "size": "50"}],
            }
        )
        assert (s["bid"], s["ask"], s["mid"], s["spread"]) == (0.30, 0.34, 0.32, 0.04)
        assert s["bid_depth_usd"] == 30.0  # 0.20 level is outside the 5c band
        assert rules.display_probability(s, 0.5) == (0.32, "midpoint")
        assert rules.display_probability({**s, "spread": 0.2}, 0.5) == (
            0.5,
            "last_trade",
        )


# ------------------------------------------------------------------ client
class FakeResponse(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestClient:
    def test_retries_429_then_succeeds(self):
        calls, sleeps = [], []

        def opener(req, timeout):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 429, "slow down", {"Retry-After": "3"}, io.BytesIO()
                )
            return FakeResponse(b'[{"id": 1}]')

        c = Client(min_interval=0, sleep=sleeps.append, opener=opener)
        assert c.events(limit=1) == [{"id": 1}]
        assert len(calls) == 2 and 3.0 in sleeps and c.requests == 2

    def test_non_retryable_raises(self):
        def opener(req, timeout):
            raise urllib.error.HTTPError(
                req.full_url, 404, "nope", {}, io.BytesIO(b"missing")
            )

        with pytest.raises(PolymarketError, match="HTTP 404"):
            Client(min_interval=0, sleep=lambda _: None, opener=opener).events()

    def test_gives_up_after_max_attempts(self):
        def opener(req, timeout):
            raise urllib.error.URLError("down")

        c = Client(min_interval=0, max_attempts=3, sleep=lambda _: None, opener=opener)
        with pytest.raises(PolymarketError, match="after 3 attempts"):
            c.events()
        assert c.requests == 3


# ------------------------------------------------------------------ collector
class TestCollector:
    def test_skips_empty_placeholders(self, store):
        placeholder = market(
            "7",
            "Will Strait of Hormuz traffic be normal under option o?",
            "o",
            NOW + timedelta(days=30),
            ["t7y", "t7n"],
            volumeNum=0,
            liquidityNum=0,
        )
        event = {**HORMUZ, "markets": HORMUZ["markets"] + [placeholder]}
        collect(store, FakeClient(events=(event,)))
        assert (
            store.db.execute(
                "SELECT COUNT(*) FROM pm_markets WHERE id = '7'"
            ).fetchone()[0]
            == 0
        )

    def test_stores_relevant_only(self, store):
        summary = collect(store)
        assert summary["status"] == "ok"
        ids = {r[0] for r in store.db.execute("SELECT id FROM pm_markets")}
        assert ids == {"1", "2", "3"}  # Norris trophy filtered out
        m = store.db.execute("SELECT * FROM pm_markets WHERE id = '3'").fetchone()
        assert m["closed"] == 1 and m["resolved_outcome"] == "No"
        assert json.loads(m["token_ids"]) == ["t3y", "t3n"] and m["rules"] == RULES

    def test_idempotent(self, store):
        collect(store)
        counts = [
            store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "pm_events",
                "pm_markets",
                "pm_price_history",
                "pm_driver_mappings",
            )
        ]
        collect(store)
        again = [
            store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "pm_events",
                "pm_markets",
                "pm_price_history",
                "pm_driver_mappings",
            )
        ]
        assert counts == again
        assert store.db.execute("SELECT COUNT(*) FROM pm_runs").fetchone()[0] == 2

    def test_closed_history_fetched_once(self, store):
        first = FakeClient()
        collect(store, first)
        second = FakeClient()
        collect(store, second)
        assert "t3y" in first.history_calls
        assert "t3y" not in second.history_calls  # final history already stored
        assert "t1y" in second.history_calls  # active markets refresh
        assert ("t1y", 720) in first.fidelities and (
            "t1y",
            60,
        ) in first.fidelities  # full life + recent hourly
        assert ("t1y", 720) not in second.fidelities  # refresh is hourly only

    def test_quality_and_mapping_suggestions(self, store):
        collect(store)
        q = dict(store.db.execute("SELECT id, quality FROM pm_markets").fetchall())
        assert q["3"] == "resolved"
        assert q["2"] == "poor"  # 20c spread
        flags = json.loads(
            store.db.execute(
                "SELECT quality_flags FROM pm_markets WHERE id='2'"
            ).fetchone()[0]
        )
        assert "wide_spread" in flags
        rows = store.db.execute(
            """SELECT d.name, m.status FROM pm_driver_mappings m JOIN drivers d ON d.id = m.driver_id"""
        ).fetchall()
        assert {tuple(r) for r in rows} == {("Hormuz normalization", "suggested")}

    def test_run_recorded_on_failure(self, store):
        class Broken(FakeClient):
            def books(self, tokens):
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            collect(store, Broken())
        row = store.db.execute("SELECT status, errors FROM pm_runs").fetchone()
        assert row["status"] == "failed" and "boom" in row["errors"]

    def test_last_success_skips_failed_runs(self, store):
        assert views.last_success_at(store.db) is None
        collect(store)
        ok = store.db.execute(
            "SELECT finished_at FROM pm_runs WHERE status IN ('ok', 'partial')"
        ).fetchone()[0]

        class Broken(FakeClient):
            def books(self, tokens):
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            collect(store, Broken())
        assert views.last_run(store.db)["status"] == "failed"
        assert views.last_success_at(store.db) == ok


# ------------------------------------------------------------------ views & API
class TestViews:
    def test_overview_groups_without_combining(self, store, tmp_path):
        collect(store)
        data = handle("polymarket", {"all": "1"}, root=tmp_path)
        assert data["group_count"] == 1
        group = data["groups"][0]
        assert group["kind"] == "deadline_ladder" and len(group["markets"]) == 3
        probs = {
            m["id"]: (m["probability"], m["probability_basis"])
            for m in group["markets"]
        }
        assert probs["1"] == (0.215, "midpoint")
        assert probs["2"] == (
            0.4,
            "last_trade",
        )  # spread > 10c: Polymarket shows last trade
        assert probs["3"] == (0.0, "final")
        assert "probability" not in group  # no combined group probability
        assert data["coverage"]["history_points"] > 0
        active = handle("polymarket", {}, root=tmp_path)
        assert active["market_count"] == 2

    def test_ladder_inconsistency_note(self):
        ms = [
            {
                "closed": False,
                "probability": 0.6,
                "deadline": "2026-11-30",
                "item": "Nov",
            },
            {
                "closed": False,
                "probability": 0.3,
                "deadline": "2026-12-31",
                "item": "Dec",
            },
        ]
        assert views._ladder_notes("deadline_ladder", ms)
        assert not views._ladder_notes("thresholds", ms)

    def test_changes_from_history(self, store, tmp_path):
        collect(store)
        m = handle("polymarket_market", {"id": "1"}, root=tmp_path)["market"]
        assert m["change_1d"] == pytest.approx(0.005) and m[
            "change_30d"
        ] == pytest.approx(0.15)
        assert (
            m["rules"] == RULES
            and m["token_ids"] == ["t1y", "t1n"]
            and len(m["history"]) == 41
        )

    def test_mapping_approve_reject(self, store, tmp_path):
        collect(store)
        mapping_id = store.db.execute("SELECT id FROM pm_driver_mappings").fetchone()[0]
        out = handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "approve"},
            root=tmp_path,
        )
        assert out["mapping"]["status"] == "approved" and out["mapping"]["decided_at"]
        out = handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "reject", "note": "too indirect"},
            root=tmp_path,
        )
        assert (
            out["mapping"]["status"] == "rejected"
            and out["mapping"]["note"] == "too indirect"
        )
        collect(store)  # a later run must not reset a decision
        status = store.db.execute(
            "SELECT status FROM pm_driver_mappings WHERE id = ?", (mapping_id,)
        ).fetchone()[0]
        assert status == "rejected"

    def test_views_approved_all_review(self, store, tmp_path):
        collect(store)
        mappings = store.db.execute(
            "SELECT id, market_id FROM pm_driver_mappings WHERE market_id IN ('1', '2') ORDER BY id"
        ).fetchall()
        assert (
            len(mappings) == 2
        )  # active markets 1 and 2 suggested for Hormuz normalization (3 is resolved)
        assert (
            handle("polymarket", {"view": "review"}, root=tmp_path)["market_count"] == 2
        )
        empty = handle("polymarket", {"view": "approved"}, root=tmp_path)
        assert empty["drivers"] == [] and empty["counts"] == {
            "approved": 0,
            "all": 2,
            "review": 2,
        }
        mapping_id, market_id = mappings[0]
        handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "approve"},
            root=tmp_path,
        )
        watch = handle("polymarket", {"view": "approved"}, root=tmp_path)
        assert watch["view"] == "approved" and watch["counts"] == {
            "approved": 1,
            "all": 2,
            "review": 1,
        }
        [group] = watch["drivers"]
        assert group["driver"] == "Hormuz normalization"
        [m] = group["markets"]
        assert (
            m["id"] == market_id
            and m["probability"] is not None
            and "change_30d" in m
            and m["quality"]
        )
        assert m["mappings"][0]["scenario_reference"] is True
        review = handle("polymarket", {"view": "review"}, root=tmp_path)
        assert [x["id"] for g in review["groups"] for x in g["markets"]] == [
            mappings[1][1]
        ]
        assert handle("polymarket", {"view": "all"}, root=tmp_path)["market_count"] == 2
        with pytest.raises(ApiError):
            handle("polymarket", {"view": "mine"}, root=tmp_path)

    def test_scenario_reference_toggle_keeps_approval(self, store, tmp_path):
        collect(store)
        mapping_id = store.db.execute("SELECT id FROM pm_driver_mappings").fetchone()[0]
        handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "approve"},
            root=tmp_path,
        )
        out = handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "exclude_reference", "note": "proxy"},
            root=tmp_path,
        )
        assert (
            out["mapping"]["status"] == "approved"
            and out["mapping"]["scenario_reference"] == 0
        )
        assert out["mapping"]["note"] == "proxy"
        out = handle(
            "polymarket_mapping",
            {"id": mapping_id, "decision": "include_reference"},
            root=tmp_path,
        )
        assert out["mapping"]["scenario_reference"] == 1

    def test_mapping_validation(self, store, tmp_path):
        with pytest.raises(ApiError):
            handle("polymarket_mapping", {"id": 1, "decision": "delete"}, root=tmp_path)
        with pytest.raises(ApiError) as e:
            handle(
                "polymarket_mapping", {"id": 999, "decision": "approve"}, root=tmp_path
            )
        assert e.value.status == 404

    def test_read_endpoints_stay_readonly(self, store, tmp_path):
        with pytest.raises(ApiError):
            handle("polymarket", {"category": "nonsense"}, root=tmp_path)
        with pytest.raises(ApiError) as e:
            handle("polymarket_market", {"id": "12345"}, root=tmp_path)
        assert e.value.status == 404


class TestClassifyCache:
    def test_uses_cache_and_only_suggests(self, store):
        from backend.analytics.market_intelligence.polymarket.classify import (
            classify_markets,
        )

        collect(store)

        class Block:
            type = "text"
            text = json.dumps(
                {
                    "oil_relevance": "high",
                    "mechanism": "Hormuz flows",
                    "direction_if_yes": "bearish",
                    "suggested_driver": "Hormuz normalization",
                    "suggested_catalyst": "Traffic normal by Nov 30",
                    "ambiguity": None,
                }
            )

        class Messages:
            calls = 0

            def create(self, **kwargs):
                Messages.calls += 1
                assert kwargs["output_config"]["format"]["type"] == "json_schema"
                return type(
                    "R", (), {"stop_reason": "end_turn", "content": [Block()]}
                )()

        fake = type("C", (), {"messages": Messages()})()
        assert classify_markets(store.db, ["1"], log=lambda *_: None, client=fake) == 1
        assert (
            classify_markets(store.db, ["1"], log=lambda *_: None, client=fake) == 0
        )  # cached
        assert Messages.calls == 1
        statuses = {
            r[0]
            for r in store.db.execute(
                "SELECT status FROM pm_driver_mappings WHERE market_id = '1'"
            )
        }
        assert statuses == {"suggested"}


class TestHistoryBudget:
    def test_backlog_drains_across_runs(self, store):
        """With a budget of one market per run (2 requests), each run must reach a market with no history yet."""
        seen = []
        for _ in range(3):
            client = FakeClient()
            run(
                store,
                client,
                recent_days=30,
                max_history=2,
                log=lambda *_: None,
                tags=("oil",),
                searches=(),
            )
            seen += client.history_calls
        assert set(seen) == {"t1y", "t2y", "t3y"}
