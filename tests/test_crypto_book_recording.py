import json

import pytest

from backend.markets.crypto.book_recording import publish, record_row, replay


@pytest.mark.integration
def test_book_recording_replays_removals_and_starts_again_after_gap(tmp_path):
    key = "binance:spot:BTCUSDT"

    def update(revision, bids):
        return [
            "book",
            revision,
            key,
            [
                bids,
                [["110", "2"]],
                revision,
                revision,
                revision,
                revision,
                1,
                [],
                [],
                "session",
            ],
        ]

    first, state = record_row(update(1, [["100", "3"], ["99", "1"]]), None)
    second, state = record_row(update(2, [["100", "4"], ["98", "1"]]), state)
    gap, state = record_row(["disconnect", 3, key, None], state)
    fourth, _ = record_row(update(4, [["101", "1"]]), state)
    assert json.loads(second["changes"]) == [
        [["100", "4"], ["98", "1"], ["99", None]],
        [],
    ]
    rows = [first, second, gap, fourth]
    assert publish(tmp_path, rows, 0, 10_000) > 0
    assert replay(tmp_path)["rows"] == {"snapshot": 2, "update": 1, "gap": 1}
    assert publish(tmp_path, rows, 1, 1) == 0
    assert len(list(tmp_path.glob("*/*/*.parquet"))) == 1


@pytest.mark.integration
def test_native_book_archive_recovers_after_overflow(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from backend.markets.crypto.continuous_books import Recorder, Replay, archived_rows
    from backend.markets.crypto.market_history import sampled_books
    from backend.markets.crypto.order_book import OrderBook

    key = "binance:spot:BTCUSDT"
    store = SimpleNamespace(
        directory=lambda _exchange: tmp_path / "crypto-flow" / "binance",
        check_available=lambda _exchange: None,
        storage=SimpleNamespace(settings=SimpleNamespace(readonly=False)),
    )
    monkeypatch.setattr(
        "backend.markets.crypto.market_history.FlowStorage", lambda _: store
    )
    recorder = Recorder(store, queue_size=1)
    book = OrderBook(record_changes=True)
    book.binance_snapshot(
        dict(bids=[["100", "3"], ["99", "2"]], asks=[["110", "1"]], lastUpdateId=1),
        1000,
    )
    rows = []

    def update(sequence, stamp, bids):
        assert book.binance_update(dict(U=sequence, u=sequence, b=bids, a=[]), False)
        recorder.accept(key, book, stamp, stamp, False, sequence, None)

    update(2, 1_000, [])
    rows.extend(recorder.queue.get_nowait())
    update(3, 5_000, [["100", "4"], ["99", "0"]])
    update(4, 6_000, [["100", "5"]])
    rows.extend(recorder.queue.get_nowait())
    update(5, 10_000, [["101", "1"]])
    rows.extend(recorder.queue.get_nowait())
    assert recorder.dropped == 1
    assert [row["kind"] for row in rows] == ["snapshot", "update", "gap", "snapshot"]
    assert rows[2]["reason"] == "queue_overflow"
    logical, allocated = recorder.publish(rows)
    assert logical > 0 and allocated > 0

    replay = Replay()
    archived = list(archived_rows(store, (key,), 0, 20_000))
    for row in archived:
        sides = replay.apply(row)
    assert sides == (book.bids, book.asks)
    with pytest.raises(ValueError, match="exchange sequence"):
        broken = Replay()
        broken.apply(archived[0])
        broken.apply({**archived[1], "first_sequence": 4})

    history = sampled_books(
        None, {}, dict(instruments=[key], start=0, stop=20_000, source="recorded")
    )
    assert [row[0] for row in history["books"][key]] == [1_000, 10_000]
    assert history["books"][key][-1][1] == [
        {"price": "101", "quantity": "1"},
        {"price": "100", "quantity": "5"},
    ]


def test_kraken_reinsertion_with_new_price_precision_replays():
    from zlib import crc32

    from backend.markets.crypto.continuous_books import Recorder, Replay, encode_changes
    from backend.markets.crypto.order_book import OrderBook

    recorder = Recorder(None)
    replay = Replay()
    book = OrderBook(record_changes=True)
    key = "kraken:spot:XXBTZUSD"
    initial = crc32(b"101019901")
    book.kraken_update(
        dict(
            asks=[dict(price="101.0", qty="1")],
            bids=[dict(price="99.0", qty="1")],
            checksum=initial,
        ),
        True,
    )
    recorder.accept(key, book, 1_000, 1_000, True, None, initial)
    expected = crc32(b"1010199002")
    book.kraken_update(
        dict(
            bids=[dict(price="99.0", qty="0"), dict(price="99.00", qty="2")],
            checksum=expected,
        ),
        False,
    )
    recorder.accept(key, book, 1_001, 1_001, False, None, expected)
    (first,) = recorder.queue.get_nowait()
    (second,) = recorder.queue.get_nowait()
    assert second["kind"] == "snapshot"
    assert (second["generation"], second["base"]) == (
        first["generation"],
        first["revision"],
    )
    for row in (first, second):
        sides = replay.apply({**row, "changes": encode_changes(row["changes"])})
    assert str(next(iter(sides[0]))) == "99.00"


def test_native_recorder_starts_new_chain_for_a_different_book_source():
    from zlib import crc32

    from backend.markets.crypto.continuous_books import Recorder, Replay, encode_changes
    from backend.markets.crypto.order_book import OrderBook

    recorder = Recorder(None)
    key = "kraken:spot:XXBTZUSD"
    first, second = (OrderBook(record_changes=True) for _ in range(2))
    for book, price in ((first, "99"), (second, "98")):
        book.kraken_update(
            dict(
                asks=[dict(price="101", qty="1")],
                bids=[dict(price=price, qty="1")],
                checksum=crc32(f"1011{price}1".encode()),
            ),
            True,
        )
    recorder.accept(key, first, 1_000, 1_000, True, None, crc32(b"1011991"))
    checksum = crc32(b"1011982")
    second.kraken_update(
        dict(bids=[dict(price="98", qty="2")], checksum=checksum), False
    )
    assert second.changes is not None
    recorder.accept(key, second, 1_001, 1_001, False, None, checksum)
    replay = Replay()
    (original,) = recorder.queue.get_nowait()
    gap, resumed = (recorder.queue.get_nowait()[0] for _ in range(2))
    assert gap["reason"] == "book_source_changed"
    assert resumed["kind"] == "snapshot"
    assert resumed["generation"] != original["generation"]
    for row in (original, gap, resumed):
        if "changes" in row:
            row = {**row, "changes": encode_changes(row["changes"])}
        sides = replay.apply(row)
    assert sides == (second.bids, second.asks)
