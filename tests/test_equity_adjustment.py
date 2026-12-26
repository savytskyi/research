"""Regression coverage for split-adjusted equity publication and recovery."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from shutil import copyfile
from threading import Event
from unittest.mock import Mock

import pytest

from backend.markets.equities.api import response
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.earnings_reactions import price_series
from backend.markets.equities.market import market_response
from backend.markets.equities.providers import Bar, Ibkr, Unavailable, Window, midnight
from backend.markets.equities.research_sync import save_financials
from backend.markets.equities.sessions import regular_hours, session_dates
from backend.markets.equities.store import EquityStore, daily_bars
from backend.markets.equities.sync import synchronize
from backend.markets.macro_market.cross_asset import market_returns
from backend.markets.options.volatility.service import equity_closes, equity_closes_many
from backend.storage import for_root

pytestmark = pytest.mark.integration
START = date(2026, 1, 5)
SPLIT = date(2026, 2, 2)
SPY = load_catalog()["ibkr-756733"]


def archive(root, first=START):
    (root / "config").mkdir(parents=True)
    copyfile("config/equities.json", root / "config/equities.json")
    store = EquityStore(for_root(root))
    item = SPY
    if first != START:
        ref = replace(item.references["ibkr"], valid_from=first)
        item = replace(item, references={**item.references, "ibkr": ref})
    store.register([item])
    return store, item, Ibkr(Mock())


def clock(day):
    return datetime.fromisoformat(f"{day}T16:00:00+00:00")


def update(store, item, feed, day, price, *, start=None, **options):
    def fetch(item, ref, series, window, now):
        return [
            Bar(midnight(d), value, value, value, value, 100, raw={"close": value})
            for d in session_dates(window)
            if regular_hours(item, d) and (value := price(d, window)) is not None
        ]

    feed.fetch = Mock(side_effect=fetch)
    return synchronize(
        store,
        item,
        "1d",
        {"ibkr": feed},
        start=start,
        clock=lambda: clock(day),
        **options,
    )


def flat(value):
    return lambda day, window: value


def split_actions(store, item, *actions):
    with store.db.write() as con:
        con.executemany(
            """
            INSERT INTO equity_company_actions VALUES (?, 'split', ?, 'split',
                json_object('date_basis', 'Split-adjusted trading', 'ratio', ?))
            """,
            [(item.id, day, ratio) for day, ratio in actions],
        )


def returns(root):
    return market_returns(root, "spy")["points"]


def test_incremental(tmp_path):
    # Original SPY probe dates and public Cross-Asset read.
    full, item, feed = archive(tmp_path / "full")
    assert (
        update(full, item, feed, "2026-02-04", flat(25), start=START)["status"] == "ok"
    )

    partial, item, feed = archive(tmp_path / "partial")
    assert (
        update(partial, item, feed, "2026-02-02", flat(100), start=START)["status"]
        == "ok"
    )
    result = update(partial, item, feed, "2026-02-04", flat(25))
    assert result["status"] == "ok"
    assert result["windows"][0]["start"] == "2026-01-16"
    assert result["windows"][0]["adjustment_refreshed"]
    actual = returns(tmp_path / "partial")
    assert actual and actual == returns(tmp_path / "full")
    assert dict(actual)["2026-01-16"] == 0
    assert all(value in (0, None) for _, value in actual)
    assert partial.read_rows(
        "SELECT close, raw->>'close' FROM equity_bar_observations "
        "WHERE session_date = '2026-01-15' ORDER BY observed_at",
        [],
    ) == [(100, "100"), (25, "25")]


@pytest.mark.parametrize("retry_mixed", [False, True])
def test_partial_split_refresh_stays_held_until_full_history_agrees(
    tmp_path, retry_mixed
):
    full, item, feed = archive(tmp_path / "full")
    split_actions(full, item, (SPLIT, "4:1"))
    assert (
        update(full, item, feed, "2026-02-04", flat(25), start=START)["status"] == "ok"
    )

    root = tmp_path / "incremental"
    store, item, feed = archive(root)
    assert (
        update(store, item, feed, "2026-01-31", flat(100), start=START)["status"]
        == "ok"
    )
    split_actions(store, item, (SPLIT, "4:1"))
    seam = date(2026, 1, 15)

    def mixed(day, _):
        return 100 if day < seam else 25

    attempts = ["2026-02-04"]
    if retry_mixed:
        attempts.append("2026-02-05")
    for day in attempts:
        result = update(store, item, feed, day, mixed)
        window = result["windows"][0]
        assert window["start"] > str(seam)
        assert feed.fetch.call_count == 2
        assert result["status"] == "unavailable"
        assert result["adjustment_pending"]
        assert window["attempts"][-1]["reason"] == (
            "provider history has incompatible split basis on 2026-01-05"
        )
        assert not window.get("adjustment_refreshed")
        assert returns(root) == []

    status, chart = response(root, "instrument", {"id": item.id})
    assert status == 200 and chart["bars"] == []
    assert chart["price_status"] == "adjustment reconciliation pending"
    with store.db.read() as con:
        assert not price_series(con, [item.id])
        assert not daily_bars(con, ids=[item.id], archive=True)
    assert not equity_closes(store, item, START, SPLIT, clock("2026-02-05"))["closes"]

    repair_day = "2026-02-06" if retry_mixed else "2026-02-05"
    assert update(full, item, feed, repair_day, flat(25))["status"] == "ok"
    repaired = update(store, item, feed, repair_day, flat(25))
    assert repaired["status"] == "ok"
    assert repaired["windows"][0]["adjustment_refreshed"]
    actual = returns(root)
    assert actual and actual == returns(tmp_path / "full")
    assert dict(actual)[str(seam)] == 0
    for target in (full, store):
        incremental = update(target, item, feed, "2026-02-10", flat(25))
        assert incremental["status"] == "ok"
        assert not incremental["windows"][0].get("adjustment_refreshed")
        assert feed.fetch.call_count == 1
    assert returns(root) == returns(tmp_path / "full")
    assert dict(returns(root))[str(seam)] == 0
    assert all(value in (0, None) for _, value in actual)
    assert store.read_rows(
        "SELECT close, raw->>'close' FROM equity_bar_observations "
        "WHERE session_date = ? ORDER BY observed_at",
        [START],
    ) == [(100, "100"), (25, "25")]
    assert store.read_rows(
        "SELECT action_date, details->>'ratio' FROM equity_company_actions "
        "WHERE instrument_id = ? AND kind = 'split'",
        [item.id],
    ) == [(SPLIT, "4:1")]


@pytest.mark.parametrize(
    ("actions", "adjusted"),
    [
        ([(SPLIT, "1:5")], 500),
        ([(SPLIT, "4:1"), (SPLIT + timedelta(days=1), "1:8")], 200),
    ],
)
def test_verified_actions_with_fewer_than_three_common_sessions(
    tmp_path, actions, adjusted
):
    first = date(2026, 1, 29)
    store, item, feed = archive(tmp_path, first)
    assert (
        update(store, item, feed, "2026-01-31", flat(100), start=first)["status"]
        == "ok"
    )
    split_actions(store, item, *actions)
    stale = update(store, item, feed, "2026-02-04", flat(100))
    assert stale["status"] == "unavailable"
    assert stale["adjustment_pending"]
    assert returns(tmp_path) == []

    result = update(store, item, feed, "2026-02-04", flat(adjusted))
    assert result["status"] == "ok"
    assert result["windows"][0]["adjustment_refreshed"]
    assert dict(returns(tmp_path))["2026-02-02"] == 0
    assert dict(returns(tmp_path))["2026-02-03"] == 0
    assert update(store, item, feed, "2026-02-05", flat(adjusted))["status"] == "ok"
    assert feed.fetch.call_count == 1


@pytest.mark.parametrize("stale_day", [START, SPLIT])
def test_cumulative_split_basis_is_checked_in_each_segment(tmp_path, stale_day):
    second = date(2026, 2, 23)
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-01-31", flat(100), start=START)["status"]
        == "ok"
    )

    # The first action is discovered late. The archive has a newer edition
    # already adjusted for it, alongside the original pre-action observations.
    assert (
        update(store, item, feed, "2026-02-20", flat(25), start=START)["status"] == "ok"
    )
    split_actions(store, item, (SPLIT, "4:1"), (second, "1:8"))

    def partial(day, _):
        return 25 if day == stale_day else 200

    result = update(store, item, feed, "2026-02-25", partial)
    assert result.get("adjustment_pending") is True
    assert result["windows"][0]["attempts"][-1]["reason"] == (
        f"provider history has incompatible split basis on {stale_day}"
    )
    assert returns(tmp_path) == []

    repaired = update(store, item, feed, "2026-02-26", flat(200))
    assert repaired["windows"][0]["adjustment_refreshed"]
    actual = dict(returns(tmp_path))
    assert actual[str(SPLIT)] == actual[str(second)] == 0
    assert all(value in (0, None) for value in actual.values())


def test_complete_refresh_with_missing_pre_action_comparison_stays_held(tmp_path):
    store, item, feed = archive(tmp_path)
    missing = date(2026, 1, 15)
    assert (
        update(
            store,
            item,
            feed,
            "2026-01-31",
            lambda day, _: None if day == missing else 100,
            start=START,
        )["windows"][0]["bars"]
        > 0
    )
    split_actions(store, item, (SPLIT, "4:1"))

    result = update(store, item, feed, "2026-02-04", flat(25))
    assert result["adjustment_pending"]
    assert result["windows"][0]["attempts"][-1]["reason"] == (
        f"provider history lacks split comparison evidence on {missing}"
    )
    assert returns(tmp_path) == []


def test_reconciled_split_preserves_large_market_moves(tmp_path):
    store, item, feed = archive(tmp_path)
    move = date(2026, 1, 15)
    assert (
        update(
            store,
            item,
            feed,
            "2026-01-31",
            lambda day, _: 100 if day < move else 25,
            start=START,
        )["status"]
        == "ok"
    )
    split_actions(store, item, (SPLIT, "4:1"))

    result = update(
        store,
        item,
        feed,
        "2026-02-04",
        lambda day, _: 25 if day < move else 6.25 if day < SPLIT else 12.5,
    )
    assert result["windows"][0]["adjustment_refreshed"]
    actual = dict(returns(tmp_path))
    assert actual[str(move)] == -0.75
    assert actual[str(SPLIT)] == 1


def test_large_market_move_and_isolated_revision_do_not_trigger_refresh(tmp_path):
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-02-02", flat(100), start=START)["status"]
        == "ok"
    )
    result = update(
        store, item, feed, "2026-02-04", lambda day, _: 100 if day < SPLIT else 25
    )
    assert result["status"] == "ok"
    assert feed.fetch.call_count == 1
    assert dict(returns(tmp_path))["2026-02-02"] == -0.75
    revised = date(2026, 1, 22)
    result = update(
        store,
        item,
        feed,
        "2026-02-05",
        lambda day, _: 70 if day == revised else 100 if day < SPLIT else 25,
    )
    assert result["status"] == "ok"
    assert feed.fetch.call_count == 1


@pytest.mark.parametrize("failure", ["error", "missing", "stale"])
def test_failed_prefix_withholds_all_consumers_and_retries(tmp_path, failure):
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-02-02", flat(100), start=START)["status"]
        == "ok"
    )

    def broken(day, window):
        if window.start == START:
            if failure == "error":
                raise Unavailable("historical window unavailable")
            if failure == "missing" and day == START:
                return None
            if failure == "stale":
                return 100
        return 25

    result = update(store, item, feed, "2026-02-04", broken)
    assert result["status"] == "unavailable"
    assert result["adjustment_pending"]
    assert returns(tmp_path) == []
    status, chart = response(tmp_path, "instrument", {"id": item.id})
    assert status == 200 and chart["bars"] == []
    assert chart["price_status"] == "adjustment reconciliation pending"
    with store.db.read() as con:
        assert not price_series(con, [item.id])
        assert not daily_bars(con, ids=[item.id], archive=True)
        assert con.execute(
            "SELECT DISTINCT close FROM equity_bar_observations"
        ).fetchall() == [(100,)]
    assert not equity_closes(store, item, START, SPLIT, clock("2026-02-04"))["closes"]
    # A subsequent response reverting to the old basis cannot clear the hold.
    assert update(store, item, feed, "2026-02-05", flat(100))["adjustment_pending"]
    assert update(store, item, feed, "2026-02-05", flat(25))["status"] == "ok"
    assert not equity_closes(store, item, START, SPLIT, clock("2026-02-04"))["closes"]
    published = equity_closes(store, item, START, SPLIT, clock("2026-02-05"))["closes"]
    assert set(published.values()) == {25}
    # Windows of one read stay separate, even for the same listing.
    late, unknown = clock("2026-02-05"), replace(item, id="unknown")
    windows = [(item, SPLIT, SPLIT), (unknown, START, SPLIT), (item, START, SPLIT)]
    assert equity_closes_many(store, windows, late) == [
        equity_closes(store, *window, late) for window in windows
    ]


def test_manual_repair_of_previously_mixed_archive(tmp_path):
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-02-02", flat(100), start=START)["status"]
        == "ok"
    )
    mixed = date(2026, 1, 16)
    store.append(
        item,
        item.references["ibkr"],
        next(feed.series(item, "1d")),
        [
            Bar(midnight(d), 25, 25, 25, 25)
            for d in session_dates(
                # Simulate the former collector's already-published overlap.
                Window(mixed, date(2026, 2, 4))
            )
            if regular_hours(item, d)
        ],
        clock("2026-02-04"),
    )
    assert dict(returns(tmp_path))[str(mixed)] == -0.75
    result = update(store, item, feed, "2026-02-05", flat(25), refresh_adjustment=True)
    assert result["status"] == "ok"
    assert dict(returns(tmp_path))[str(mixed)] == 0


def test_multi_window_refresh_publishes_only_after_confirming_common_sessions(tmp_path):
    store, item, feed = archive(tmp_path)
    first = date(2025, 6, 2)
    assert (
        update(store, item, feed, "2026-02-02", flat(100), start=first)["status"]
        == "ok"
    )

    # The first archive request succeeds on a stale basis. The overlap with
    # the next archive request exposes the provider inconsistency.
    result = update(
        store,
        item,
        feed,
        "2026-02-04",
        lambda day, window: 100 if window.start == first else 25,
        max_windows=1,
    )
    assert result["adjustment_pending"]
    assert feed.fetch.call_count == 3
    assert "changed during" in result["windows"][0]["attempts"][-1]["reason"]
    assert store.read_rows(
        "SELECT DISTINCT close FROM equity_bar_observations", []
    ) == [(100,)]

    result = update(store, item, feed, "2026-02-04", flat(25), max_windows=1)
    assert result["status"] == "ok" and result["windows"][0]["adjustment_refreshed"]
    assert feed.fetch.call_count == 3
    assert all(value in (0, None) for _, value in returns(tmp_path))


def test_valuation_waits_for_reconciled_archive(tmp_path):
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-01-31", flat(100), start=START)["status"]
        == "ok"
    )
    split_actions(store, item, (SPLIT, "4:1"))
    save_financials(
        store,
        item.id,
        {},
        [
            dict(
                frequency="annual",
                end="2025-12-31",
                start="2025-01-01",
                fiscal_year=2025,
                quarter=None,
                filed="2026-01-20",
                available_on="2026-01-20",
                form="10-K",
                accession="original",
                metrics=dict(shares=1_000_000, net_income=10_000_000),
            )
        ],
        clock("2026-01-31"),
    )

    def market(day):
        return market_response(store, {item.id: item}, {}, now=clock(day))[
            "instruments"
        ][0]

    before = market("2026-01-31")
    assert before["fundamentals"]["market_cap"] == 100_000_000
    assert before["fundamentals"]["pe"] == 10
    pending = update(
        store,
        item,
        feed,
        "2026-02-04",
        lambda day, window: 100 if window.start == START else 25,
    )
    assert pending["adjustment_pending"]
    assert returns(tmp_path) == []
    assert market("2026-02-04")["fundamentals"].get("market_cap") is None

    assert update(store, item, feed, "2026-02-05", flat(25))["status"] == "ok"
    after = market("2026-02-05")
    assert after["price"] == 25
    assert after["fundamentals"]["market_cap"] == 25 * 4_000_000
    assert after["fundamentals"]["pe"] == 10
    assert dict(returns(tmp_path))[str(SPLIT)] == 0


def test_unannounced_revision_requires_the_entire_prefix_and_survives_late_action(
    tmp_path,
):
    store, item, feed = archive(tmp_path)
    update(store, item, feed, "2026-01-31", flat(100), start=START)
    # The overlap agrees throughout, but an older retained session did not rebase.
    partial = update(
        store, item, feed, "2026-02-04", lambda day, _: 100 if day == START else 25
    )
    assert partial["adjustment_pending"] and not returns(tmp_path)
    # New action evidence cannot silently replace the observed 4:1 revision.
    split_actions(store, item, (SPLIT, "2:1"))
    assert update(store, item, feed, "2026-02-05", flat(50))["adjustment_pending"]
    assert not returns(tmp_path)
    with store.db.write() as con:
        con.execute("DELETE FROM equity_company_actions")
    split_actions(store, item, (SPLIT, "4:1"))
    assert update(store, item, feed, "2026-02-06", flat(25))["status"] == "ok"
    assert dict(returns(tmp_path))[str(SPLIT)] == 0


def test_interrupted_action_refresh_rejects_loss_and_recovers_on_ordinary_retry(
    tmp_path,
):
    store, item, feed = archive(tmp_path)
    update(store, item, feed, "2026-01-31", flat(100), start=START)
    split_actions(store, item, (SPLIT, "4:1"))

    def interrupted(*args):
        raise Unavailable("interrupted")

    assert update(store, item, feed, "2026-02-04", interrupted)["adjustment_pending"]
    assert returns(tmp_path) == []
    with store.db.write() as con:
        con.execute("DELETE FROM equity_company_actions")
    assert update(store, item, feed, "2026-02-05", flat(100))["adjustment_pending"]
    split_actions(store, item, (SPLIT, "8:2"))
    assert update(store, item, feed, "2026-02-06", flat(25))["status"] == "ok"
    # A single pre-split observation cannot be silently reverted on the next poll.
    stale = update(
        store,
        item,
        feed,
        "2026-02-07",
        lambda day, _: 100 if day == date(2026, 1, 29) else 25,
    )
    assert stale["adjustment_pending"]
    assert update(store, item, feed, "2026-02-09", flat(25))["status"] == "ok"
    assert all(value in (0, None) for _, value in returns(tmp_path))


def test_superseded_split_refresh_cannot_overwrite_reconciled_returns(tmp_path):
    store, item, feed = archive(tmp_path)
    assert (
        update(store, item, feed, "2026-01-31", flat(100), start=START)["status"]
        == "ok"
    )
    split_actions(store, item, (SPLIT, "4:1"))
    refreshing, resume = Event(), Event()

    def stale_price(day, window):
        if window.start == START and day == START:
            refreshing.set()
            assert resume.wait(10)
        return 25

    with ThreadPoolExecutor(1) as pool:
        stale = pool.submit(
            update, store, item, Ibkr(Mock()), "2026-02-06", stale_price
        )
        try:
            assert refreshing.wait(10)
            assert returns(tmp_path) == []
            result = update(
                store,
                item,
                feed,
                "2026-02-05",
                lambda day, _: 25 if day < SPLIT else 30,
            )
            assert result["status"] == "ok"
            assert dict(returns(tmp_path))[str(SPLIT)] == pytest.approx(0.20)
        finally:
            resume.set()
        assert stale.result()["status"] == "unavailable"

    assert dict(returns(tmp_path))[str(SPLIT)] == pytest.approx(0.20)
    assert store.read_rows(
        "SELECT close FROM equity_bar_observations WHERE session_date = ? ORDER BY observed_at",
        [SPLIT],
    ) == [(30,)]


def test_duplicate_actions_and_sequential_reverse_split_match_complete_history(
    tmp_path,
):
    store, item, feed = archive(tmp_path / "partial")
    update(store, item, feed, "2026-01-31", flat(100), start=START)
    split_actions(store, item, (SPLIT, "4:1"))
    with store.db.write() as con:
        con.execute(
            """INSERT INTO equity_company_actions VALUES (?, 'split', ?, 'other',
          json_object('date_basis', 'Split-adjusted trading', 'ratio', '8:2'))""",
            [item.id, SPLIT],
        )
    assert update(store, item, feed, "2026-02-20", flat(25))["status"] == "ok"
    second = date(2026, 2, 23)
    split_actions(store, item, (second, "1:8"))
    assert update(store, item, feed, "2026-02-25", flat(200))["status"] == "ok"
    assert update(store, item, feed, "2026-02-26", flat(200))["status"] == "ok"
    assert feed.fetch.call_count == 1
    full, item, feed = archive(tmp_path / "full")
    update(full, item, feed, "2026-02-26", flat(200), start=START)
    assert returns(tmp_path / "partial") == returns(tmp_path / "full")
    assert dict(returns(tmp_path / "partial"))[str(second)] == 0


def test_unknown_split_cannot_be_cleared_by_omission(tmp_path):
    store, item, feed = archive(tmp_path)
    update(store, item, feed, "2026-01-31", flat(100), start=START)
    split_actions(store, item, (SPLIT, "unknown"))
    assert update(store, item, feed, "2026-02-04", flat(100))["adjustment_pending"]
    with store.db.write() as con:
        con.execute("DELETE FROM equity_company_actions")
    assert update(store, item, feed, "2026-02-05", flat(100))["adjustment_pending"]
    split_actions(store, item, (SPLIT, "4:1"))
    assert update(store, item, feed, "2026-02-06", flat(25))["status"] == "ok"
    assert dict(returns(tmp_path))[str(SPLIT)] == 0
