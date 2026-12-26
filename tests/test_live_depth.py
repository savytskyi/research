from math import log, sqrt

import pytest

from backend.markets.book_analytics import BookAnalytics, Top, Update
from backend.markets.crypto import flow_capture, flow_decode
from backend.markets.crypto.model import INSTRUMENTS
from backend.markets.crypto.order_book import OrderBook, level
from backend.markets.live_depth import LiquidityWalls, LiveDepth


def test_rolling_ofi_and_midprice_volatility_use_complete_seconds():
    metrics = LiveDepth()
    book = BookAnalytics()
    for second in range(32):
        mid = 100 + second
        top = Top(mid - 1, 3, mid + 1, 1)
        book.observe(top, Update.SNAPSHOT if second == 0 else Update.PACKET)
        metrics.observe_book(second * 1000, top, book.ofi, ([], []))

    assert metrics.reading(30_000)["normalized_ofi"] is None
    reading = metrics.reading(31_500)
    assert reading["normalized_ofi"] == 1.0
    assert reading["realized_volatility_bps"] == pytest.approx(
        10_000 * sqrt(sum(log((mid + 1) / mid) ** 2 for mid in range(101, 130)))
    )
    assert metrics.reading(51_000)["realized_volatility_bps"] is None


def test_trade_pace_uses_fill_counts_and_event_time_with_independent_expiration():
    metrics = LiveDepth()
    metrics.observe_trade(0, 0, 1, "buy", 1, "seed")
    metrics.observe_trade(1000, 1000, 90, "buy", 6, "agg")
    metrics.observe_trade(1000, 2000, 90, "buy", 6, "agg")
    metrics.observe_trade_feed(20_000)
    metrics.observe_trade(20_000, 30_000, 30, "sell", 3, "late")
    metrics.observe_trade(30_000, 30_000, 30, None, 1, "unknown")
    metrics.observe_trade(31_000, 31_000, 100, "sell", 12, "current")

    reading = metrics.reading(31_250)
    assert reading["trades_per_second"] == pytest.approx(10 / 30)
    assert reading["volume_per_second"] == 5
    assert (reading["buy_volume"], reading["sell_volume"]) == (90, 30)
    assert reading["normalized_ofi"] is None

    metrics.observe_trade_feed(49_000)
    quiet = metrics.reading(62_000)
    assert (quiet["trades_per_second"], quiet["sell_volume"]) == (0, 0)
    metrics.reset_trades()
    assert metrics.reading(63_000)["volume_per_second"] is None


def test_wall_withdrawal_and_reappearance_require_still_visible_price():
    walls = LiquidityWalls()
    ordinary = [(100, 1), (99, 1), (97, 1), (96, 1), (95, 1)]

    def sample(second, size):
        levels = sorted([*ordinary, *(([(98, size)]) if size else [])], reverse=True)
        return walls.observe(second, "bid", levels)

    assert sample(1, 12) == (0, 0)
    assert sample(8, 10) == (0, 0)
    assert walls.active(8) == [dict(side="bid", price=98, size=10, age_seconds=7)]
    assert sample(9, 4) == (1, 0)
    assert sample(10, 4) == (0, 0)
    assert sample(11, 0) == (0, 0)
    assert sample(12, 9) == (0, 1)
    assert walls.active(12)[0]["age_seconds"] == 0
    assert [
        (change["kind"], change["price"], change["size"]) for change in walls.changes
    ] == [("reappearance", 98, 9), ("withdrawal", 98, 4)]

    moved = [(p, 1) for p in (106, 105, 104, 103, 102)]
    assert walls.observe(13, "bid", moved) == (0, 0)
    assert walls.active(13) == []
    assert sample(14, 9) == (0, 0)
    assert sample(15, 0) == (1, 0)
    assert sample(76, 9) == (0, 0)


def test_snapshot_book_volatility_and_walls_survive_updates_but_clear_on_disconnect(
    monkeypatch,
):
    item = next(item for item in INSTRUMENTS if item.exchange == "hyperliquid")
    capture = flow_capture.Capture()
    capture.set_items([item], {item.id: {"trades": False, "book": True}})
    book = OrderBook()
    for second in range(32):
        book.apply(
            [level(100 - i, 20 if i == 1 else 1) for i in range(5)],
            [level(101 + i + second, 1) for i in range(5)],
            snapshot=True,
        )
        flow_decode.observe_book(item, book, capture, second * 1000, Update.SNAPSHOT)
    monkeypatch.setattr(flow_capture, "now_ms", lambda: 31_000)
    live = capture.snapshot()[item.id]
    reading = live["diagnostics"]
    assert reading["normalized_ofi"] is None
    assert reading["realized_volatility_bps"] > 0
    assert reading["oldest_wall_seconds"] == 31
    assert reading["active_walls"] == 1

    capture.invalidate({item.stream_symbol: (item, False, True)})
    reading = capture.snapshot()[item.id]["diagnostics"]
    assert reading["active_walls"] is None
    assert reading["realized_volatility_bps"] is None


def test_kraken_subscription_trade_snapshot_does_not_count_as_live(monkeypatch):
    item = next(item for item in INSTRUMENTS if item.exchange == "kraken")
    capture = flow_capture.Capture()
    capture.set_items([item], {item.id: {"trades": True, "book": False}})
    items = capture.routes(f"kraken-{item.market}")
    start = 1_790_000_000_000
    monkeypatch.setattr(flow_capture, "now_ms", lambda: start + 31_000)

    def decode(kind, serial, offset):
        payload = dict(
            channel="trade",
            type=kind,
            data=[
                dict(
                    symbol=item.stream_symbol,
                    trade_id=serial,
                    timestamp=start + offset,
                    side="buy",
                    price="20",
                    qty="30",
                )
            ],
        )
        flow_decode.decode(
            f"kraken-{item.market}", payload, items, {}, None, capture, start + offset
        )

    decode("update", 1, 0)
    decode("snapshot", 2, 1000)
    decode("update", 3, 1000)
    capture.observe_trade_transport(items, start + 20_000)
    reading = capture.snapshot()[item.id]["diagnostics"]
    assert reading["buy_volume"] == 30
    assert reading["volume_per_second"] == 1


def test_gapped_book_reports_missing_coverage_and_recovers_to_verified_quiet():
    metrics = LiveDepth()
    top = Top(99, 3, 101, 1)
    for second in (0, 19, 30, 31):
        metrics.observe_book(second * 1000, top, 0, ([], []))
    sparse = metrics.reading(31_000)
    assert sparse["book_observed_seconds"] == 2
    assert sparse["book_longest_gap_seconds"] == 18
    assert not sparse["book_window_complete"]
    for field in (
        "normalized_ofi",
        "realized_volatility_bps",
        "withdrawals",
        "reappearances",
    ):
        assert sparse[field] is None

    for second in range(32, 61):
        metrics.observe_book(second * 1000, top, 0, ([], []))
    quiet = metrics.reading(61_000)
    assert quiet["book_observed_seconds"] == 30
    assert quiet["book_longest_gap_seconds"] == 0
    assert quiet["book_window_complete"]
    assert (
        quiet["normalized_ofi"]
        == quiet["realized_volatility_bps"]
        == quiet["withdrawals"]
        == 0
    )
    assert metrics.reading(63_000)["normalized_ofi"] is None


def test_trade_transport_cannot_claim_zero_after_an_interruption():
    metrics = LiveDepth()
    metrics.observe_trade_feed(0)
    metrics.observe_trade_feed(20_000)
    assert not metrics.reading(31_000)["trade_window_complete"]

    metrics.observe_trade(31_000, 31_000, 1, "buy", 1, "first")
    metrics.observe_trade_feed(51_000)
    assert metrics.reading(62_000)["trades_per_second"] == 0
    metrics.observe_trade_feed(77_000)
    resumed = metrics.reading(78_000)
    assert not resumed["trade_window_complete"]
    assert resumed["trades_per_second"] is None
