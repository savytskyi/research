from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from zlib import crc32

import pytest

from backend.markets.book_analytics import BookAnalytics, Top, Update, microprice
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.flow_decode import decode
from backend.markets.crypto.model import INSTRUMENTS
from backend.markets.crypto.order_book import BookGap

T = 1_790_000_000_000


@pytest.mark.parametrize(
    ("top", "tick", "price", "ticks"),
    [
        (Top(-2, 3, 0, 1), 0.25, -0.5, 2),
        (Top(100, 1, 100.02, 3), 0.01, 100.005, -0.5),
        (Top(100, 3, 102, 1), None, 101.5, None),
        (Top(100, 3, 100, 1), 1, None, None),
        (Top(101, 3, 100, 1), 1, None, None),
        (Top(100, 3, 101, 0), 1, None, None),
        (Top(Decimal("NaN"), 3, 101, 1), 1, None, None),
    ],
)
def test_microprice_uses_display_size_and_instrument_tick(top, tick, price, ticks):
    assert microprice(top, tick) == (pytest.approx(price), pytest.approx(ticks))


def test_atomic_ofi_and_continuity_are_independent_of_asset_class():
    book = BookAnalytics()
    book.observe(Top(99, 2, 101, 2), Update.SNAPSHOT)
    assert book.ofi is None
    book.observe(Top(100, 4, 101, 3), Update.EVENT)
    assert book.ofi == 3  # Better bid plus four, ask adds one.
    book.observe(Top(99, 9, 102, 1), Update.EVENT)
    assert book.ofi == -1  # Worse bid removes four, worse ask removes three.
    assert book.reading(1)["cumulative_ofi"] == 2

    book.observe(Top(102, 9, 102, 1), Update.EVENT)
    assert book.reading() is None
    book.observe(Top(100, 6, 102, 4), Update.EVENT)
    assert book.ofi is None
    book.observe(Top(100, 10, 102, 40), Update.SNAPSHOT)
    book.observe(Top(100, 7, 102, 4), Update.SNAPSHOT)
    assert book.reading(1)["ofi"] is None
    book.reset()
    book.observe(Top(1, 4, 2, 2), Update.EVENT)
    assert book.reading(1)["cumulative_ofi"] is None


def test_binance_packet_ofi_keeps_events_between_publications_and_resets_after_gap():
    cap = Capture()
    item = replace(INSTRUMENTS[0], specs={"tickSize": "0.5"})
    items = {item.symbol: (item, False, True)}
    api = SimpleNamespace(
        query=lambda *_args, **_kwargs: dict(
            lastUpdateId=100, bids=[["99", "2"], ["98", "7"]], asks=[["101", "1"]]
        )
    )
    books = {}

    def send(first, last, bids, elapsed):
        decode(
            "binance-spot",
            dict(e="depthUpdate", s=item.symbol, U=first, u=last, b=bids, a=[]),
            items,
            books,
            api,
            cap,
            T + elapsed,
        )

    send(100, 102, [["99", "3"]], 0)
    assert cap.snapshot()[item.id]["book_metrics"]["ofi"] is None
    send(103, 105, [["99", "5"]], 100)
    send(106, 106, [["99", "0"]], 200)
    archived = [row["status"] for _, _, row in cap.pending["binance"].queue]
    assert archived == ["collector_started", "sample"]
    send(107, 108, [["98", "8"]], 1000)
    reading = cap.snapshot()[item.id]["book_metrics"]
    assert reading["ofi_kind"] == "packet"
    assert reading["ofi"] == 1
    assert reading["cumulative_ofi"] == -2
    assert reading["microprice"] == pytest.approx(98 + 3 * 8 / 9)
    with pytest.raises(BookGap, match="sequence"):
        send(110, 110, [], 1100)
    cap.invalidate(items)  # The socket handler does this before re-bootstrapping.
    assert not cap.snapshot()
    books.clear()
    send(100, 102, [["99", "6"]], 1500)
    assert cap.snapshot()[item.id]["book_metrics"]["cumulative_ofi"] is None

    with pytest.raises(BookGap, match="crossed"):
        send(103, 103, [["102", "1"]], 1600)


def test_kraken_checksum_validates_packet_while_hyperliquid_only_seeds_snapshots():
    kraken = replace(INSTRUMENTS[2], specs={"tickSize": "1"})
    hyper = replace(INSTRUMENTS[4], specs={"quantityDecimals": 4})
    cap, books = Capture(), {}
    item = {kraken.stream_symbol: (kraken, False, True)}

    def packet(kind, bids, asks, checksum, elapsed):
        decode(
            "kraken-spot",
            dict(
                channel="book",
                type=kind,
                data=[
                    dict(
                        symbol=kraken.stream_symbol,
                        bids=bids,
                        asks=asks,
                        checksum=checksum,
                    )
                ],
            ),
            item,
            books,
            None,
            cap,
            T + elapsed,
        )

    packet(
        "snapshot",
        [dict(price="99", qty="2")],
        [dict(price="101", qty="1")],
        crc32(b"1011992"),
        0,
    )
    packet("update", [dict(price="99", qty="4")], [], crc32(b"1011994"), 1000)
    reading = cap.snapshot()[kraken.id]["book_metrics"]
    assert (reading["ofi_kind"], reading["ofi"]) == ("packet", 2)
    with pytest.raises(BookGap, match="checksum"):
        packet("update", [dict(price="99", qty="5")], [], 0, 2000)

    for offset, size in enumerate(("2", "5")):
        decode(
            "hyperliquid",
            dict(
                channel="l2Book",
                data=dict(
                    coin=hyper.symbol,
                    levels=[[dict(px="9.99", sz=size)], [dict(px="10.01", sz="1")]],
                ),
            ),
            {hyper.symbol: (hyper, False, True)},
            books,
            None,
            cap,
            T + offset * 1000,
        )
    reading = cap.snapshot()[hyper.id]["book_metrics"]
    assert reading["ofi_kind"] == "snapshot"
    assert reading["ofi"] is None and reading["cumulative_ofi"] is None
    assert reading["displacement_ticks"] == pytest.approx(2 / 3)
