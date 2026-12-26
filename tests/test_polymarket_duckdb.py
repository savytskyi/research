"""Polymarket captures in polymarket.duckdb (storage layer): history is kept, re-captures are no-ops, NULL is not 0,
Polymarket and research data live in different files, and driver mappings join drivers only through an explicit
cross-database read. Synthetic data; the collector never touches the network (FakeClient)."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter
from datetime import datetime, timedelta, timezone
import json

import pytest

import backend.storage as storage
from backend.storage import ingest
from backend.analytics.market_intelligence.polymarket import collector
from backend.analytics.market_intelligence.polymarket.collector import (
    HISTORY_DATASET,
    run,
    store_history,
)
from backend.analytics.market_intelligence.store import Store

from test_market_intelligence_polymarket import HORMUZ, FakeClient

T0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def root(tmp_path):
    Store(tmp_path).close()
    return tmp_path


def capture(root, monkeypatch, at, client=None):
    """One collector run whose capture time is ``at``."""
    monkeypatch.setattr(collector, "_now", lambda: at)
    return run(
        Store(root),
        client or FakeClient(),
        recent_days=30,
        log=lambda *_: None,
        tags=("oil",),
        searches=("hormuz",),
    )


def rows(root, sql, params=()):
    with storage.for_root(root).read("polymarket") as con:
        return con.execute(sql, list(params)).fetchall()


def everything(root):
    """Every row of every Polymarket table except the run log (which records each run by design)."""
    tables = (
        "pm_events",
        "pm_markets",
        "pm_market_states",
        "pm_quotes",
        "pm_price_history",
        "pm_price_history_revisions",
        "pm_driver_mappings",
    )
    out = {t: sorted(map(repr, rows(root, f"SELECT * FROM {t}"))) for t in tables}
    out["checkpoints"] = sorted(
        map(repr, rows(root, "SELECT * FROM _ingest_checkpoints"))
    )
    return out


class TestCapturesOverTime:
    def test_repeated_captures_of_one_market_are_all_kept(self, root, monkeypatch):
        capture(root, monkeypatch, T0)
        later = json.loads(json.dumps(HORMUZ))
        later["markets"][0]["outcomePrices"] = json.dumps(["0.55", "0.45"])
        later["markets"][0]["bestBid"] = 0.54
        capture(root, monkeypatch, T0 + timedelta(hours=1), FakeClient(events=(later,)))
        states = rows(
            root,
            "SELECT observed_at, outcome_prices, best_bid FROM pm_market_states WHERE market_id = '1' "
            "ORDER BY observed_at",
        )
        assert states == [
            ("2026-11-20T12:00:00Z", '["0.4", "0.6"]', 0.39),
            ("2026-11-20T13:00:00Z", '["0.55", "0.45"]', 0.54),
        ]
        quotes = rows(
            root,
            "SELECT observed_at, bid, ask FROM pm_quotes WHERE token_id = 't1y' ORDER BY observed_at",
        )
        assert [q[0] for q in quotes] == [
            "2026-11-20T12:00:00Z",
            "2026-11-20T13:00:00Z",
        ]
        # Source identifiers are stored exactly as given.
        assert rows(
            root, "SELECT id, condition_id, token_ids FROM pm_markets WHERE id = '1'"
        ) == [("1", "0x1", '["t1y", "t1n"]')]

    def test_identical_recapture_is_a_no_op(self, root, monkeypatch):
        capture(root, monkeypatch, T0)
        before = everything(root)
        capture(root, monkeypatch, T0)  # same capture time, same responses
        assert everything(root) == before
        assert rows(root, "SELECT COUNT(*) FROM pm_runs") == [(2,)]

    def test_price_history_revision_keeps_the_superseded_value(self, root):
        st = storage.for_root(root)
        with st.write("polymarket", priority="urgent") as con:
            store_history(
                con, "tok", [(100, 0.5), (200, 0.6)], "2026-11-20T12:00:00Z", 60
            )
        with st.write("polymarket", priority="urgent") as con:
            store_history(
                con, "tok", [(100, 0.5), (200, 0.6)], "2026-11-20T13:00:00Z", 60
            )  # identical
            checkpoint = ingest.get_checkpoint(con, HISTORY_DATASET, scope="tok")
        assert checkpoint.cursor == {
            "t": 200,
            "fidelity": 60,
            "captured_at": "2026-11-20T12:00:00Z",
        }
        with st.write("polymarket", priority="urgent") as con:
            store_history(
                con, "tok", [(200, 0.65), (300, 0.7)], "2026-11-20T14:00:00Z", 60
            )
            checkpoint = ingest.get_checkpoint(con, HISTORY_DATASET, scope="tok")
        assert rows(
            root,
            "SELECT t, p, captured_at FROM pm_price_history WHERE token_id = 'tok' ORDER BY t",
        ) == [
            (100, 0.5, "2026-11-20T12:00:00Z"),
            (200, 0.65, "2026-11-20T14:00:00Z"),
            (300, 0.7, "2026-11-20T14:00:00Z"),
        ]
        assert rows(
            root,
            "SELECT token_id, t, p, captured_at, superseded_at FROM pm_price_history_revisions",
        ) == [("tok", 200, 0.6, "2026-11-20T12:00:00Z", "2026-11-20T14:00:00Z")]
        assert checkpoint.cursor == {
            "t": 300,
            "fidelity": 60,
            "captured_at": "2026-11-20T14:00:00Z",
        }


class TestNullIsNotZero:
    def test_null_and_zero_survive_capture(self, root, monkeypatch):
        event = json.loads(json.dumps(HORMUZ))
        m = event["markets"][0]
        m["bestBid"] = None  # not quoted
        m["bestAsk"] = 0  # quoted at zero
        m["volume24hr"] = 0
        m.pop("volume1wk")  # not reported
        capture(root, monkeypatch, T0, FakeClient(events=(event,)))
        assert rows(
            root,
            "SELECT best_bid, best_ask, volume_24h, volume_1wk FROM pm_market_states WHERE market_id = '1'",
        ) == [(None, 0.0, 0.0, None)]
        assert rows(
            root,
            "SELECT best_bid, best_ask, volume_24h, volume_1wk FROM pm_markets WHERE id = '1'",
        ) == [(None, 0.0, 0.0, None)]

    def test_quote_null_and_zero(self, root):
        with storage.for_root(root).write("polymarket", priority="urgent") as con:
            ingest.upsert(
                con,
                "pm_quotes",
                [
                    {
                        "token_id": "a",
                        "observed_at": "x",
                        "market_id": "1",
                        "bid": None,
                        "ask": 0.0,
                        "mid": None,
                        "spread": None,
                        "bid_depth_usd": 0.0,
                        "ask_depth_usd": None,
                    }
                ],
                keys=["token_id", "observed_at"],
            )
        assert rows(
            root, "SELECT bid, ask, mid, bid_depth_usd, ask_depth_usd FROM pm_quotes"
        ) == [(None, 0.0, None, 0.0, None)]


class TestSeparateFiles:
    def test_polymarket_and_research_writes_go_to_different_files(
        self, root, monkeypatch
    ):
        capture(root, monkeypatch, T0)
        st = storage.for_root(root)
        assert st.database("polymarket").path != st.database("research").path
        with st.read("polymarket") as con:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
        assert {
            "pm_markets",
            "pm_quotes",
            "pm_market_states",
            "pm_price_history",
            "pm_driver_mappings",
        } <= tables
        assert "drivers" not in tables
        with st.read("research") as con:
            research = {
                (r[0], r[1])
                for r in con.execute(
                    "SELECT table_schema, table_name FROM information_schema.tables"
                ).fetchall()
            }
        assert ("market_intelligence", "drivers") in research
        assert not any(t.startswith("pm_") for _, t in research)

    def test_cross_database_read_of_mappings_and_drivers(self, root, monkeypatch):
        capture(root, monkeypatch, T0)
        st = storage.for_root(root)
        assert (
            rows(root, "SELECT COUNT(*) FROM pm_driver_mappings")[0][0] > 0
        )  # rule suggestions were stored
        with st.analytics(["polymarket", "research"]) as con:
            joined = con.execute("""SELECT m.market_id, d.slug FROM polymarket.main.pm_driver_mappings m
                JOIN research.market_intelligence.drivers d ON d.id = m.driver_id ORDER BY m.market_id, d.slug""").fetchall()
            orphans = con.execute("""SELECT COUNT(*) FROM polymarket.main.pm_driver_mappings m
                WHERE NOT EXISTS (SELECT 1 FROM research.market_intelligence.drivers d WHERE d.id = m.driver_id)""").fetchall()
        assert ("1", "hormuz_normalization") in joined
        assert orphans == [
            (0,)
        ]  # no cross-file foreign key, but every stored driver id resolves


def test_invalid_price_history_leaves_points_and_checkpoint_empty(root):
    st = storage.for_root(root)
    with st.write("polymarket") as con:
        with pytest.raises(ValueError, match="timestamp or probability"):
            store_history(
                con, "tok", [(100, 0.5), (200, 1.01)], "2026-11-20T12:00:00Z", 60
            )
        assert not con.execute("SELECT * FROM pm_price_history").fetchall()
        assert ingest.get_checkpoint(con, HISTORY_DATASET, scope="tok") is None


def test_quality_refresh_releases_storage_before_grading(root, monkeypatch):
    capture(root, monkeypatch, T0)
    st = storage.for_root(root)
    with st.write("polymarket") as con:
        con.execute("""
            INSERT INTO pm_markets
            SELECT m.* REPLACE ('sample-' || n AS id, NULL AS quality)
            FROM pm_markets AS m CROSS JOIN range(1150) AS r(n) WHERE id = '1'
        """)
        con.execute("""
            INSERT INTO pm_quotes (token_id, observed_at, market_id, ask)
            VALUES ('t1y', '2026-11-20T13:00:00Z', '1', 0.6)
        """)
    with st.write("options") as con:
        con.execute("CREATE TABLE fixture_captures (id INTEGER)")
    st.release()
    ids = ["1", *(f"sample-{n}" for n in range(1150))]
    started = Event()
    proceed = Event()
    grade = collector.rules.quality

    def pause_grading(*args):
        if not started.is_set():
            started.set()
            assert proceed.wait(10)
        return grade(*args)

    monkeypatch.setattr(collector.rules, "quality", pause_grading)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with st.write("options") as con:
            con.execute("INSERT INTO fixture_captures VALUES (1)")
            start = perf_counter()
            result = pool.submit(collector.refresh_quality, Store(root).db, ids, T0)
            try:
                assert started.wait(5)
                with st.light_slots.acquire(0.5):
                    print(
                        f"quality inputs and research admission: {perf_counter() - start:.3f}s"
                    )
            finally:
                proceed.set()
        result.result(10)

    flags = rows(
        root,
        "SELECT DISTINCT quality_flags FROM pm_markets WHERE id = ANY(?::VARCHAR[])",
        [ids],
    )
    assert len(flags) == 1
    assert "no_book" in json.loads(flags[0][0])
