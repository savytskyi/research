from contextlib import contextmanager
from types import SimpleNamespace

import duckdb
import pytest

from backend.markets.crypto.market_history import (
    observations,
    replay_query,
    sampled_books,
)


@pytest.mark.integration
def test_observation_pages_keep_ties_and_revisions_at_the_cutoff(tmp_path):
    path = tmp_path / "kraken.duckdb"
    instruments = ["kraken:perp:PF_ETHUSD", "kraken:perp:PF_XBTUSD"]
    with duckdb.connect(str(path)) as con:
        con.execute("""
            CREATE TABLE crypto_observations (
                instrument VARCHAR, feed VARCHAR, time_ms BIGINT, mark DECIMAL(18,6),
                received_ns BIGINT, source VARCHAR, source_time_ms BIGINT
            )
        """)
        con.executemany(
            "INSERT INTO crypto_observations VALUES (?, 'mark', ?, ?, ?, 'archive', ?)",
            [
                (instruments[0], 10, 100, 19_000_000, 10),
                (instruments[0], 10, 120, 21_000_000, 10),
                (instruments[1], 10, 200, 15_000_000, 10),
                (instruments[0], 11, 101, 19_000_000, 11),
            ],
        )

    @contextmanager
    def read():
        with duckdb.connect(str(path), read_only=True) as con:
            yield con

    database = SimpleNamespace(path=path, check_available=lambda: None, read=read)
    storage = SimpleNamespace(database_for=lambda exchange: database)
    request = dict(
        exchange="kraken",
        feed="mark",
        instruments=instruments,
        start=10,
        stop=11,
        cutoff=20,
        limit=1,
        evidence=True,
    )
    (first,) = observations(storage, request)
    assert first == (instruments[0], 10, 100, 19_000_000, "archive", 10)
    (second,) = observations(storage, {**request, "after": [10, first[0]]})
    assert second[:3] == (instruments[1], 10, 200)
    (third,) = observations(storage, {**request, "after": [10, second[0]]})
    assert third[:3] == (instruments[0], 11, 101)
    all_revisions = observations(
        storage, {**request, "limit": None, "cutoff": 21, "revisions": True}
    )
    assert [row[2] for row in all_revisions] == [100, 120, 200, 101]


def test_sampled_book_query_uses_historical_id_without_catalog_metadata(monkeypatch):
    @contextmanager
    def resource(*_args):
        yield object()

    key = "hyperliquid:spot:@999"
    monkeypatch.setattr(
        "backend.markets.crypto.market_history.FlowStorage",
        lambda root: SimpleNamespace(read_lock=resource),
    )
    monkeypatch.setattr(
        "backend.markets.crypto.market_history.analytical_connection", resource
    )
    monkeypatch.setattr(
        "backend.markets.crypto.market_history.fetch_instrument_books",
        lambda con, store, instrument, start, stop, step: [(instrument, start)],
    )
    assert sampled_books(None, {}, dict(instruments=[key], start=1000, stop=6000)) == {
        "listings": [],
        "books": {key: [(key, 1000)]},
    }


@pytest.mark.integration
def test_replay_books_and_coverage_keep_exact_snapshot_clocks(tmp_path, monkeypatch):
    instrument = "coinbase:spot:BTC-USD"
    folder = tmp_path / "books" / "1970-01-01"
    folder.mkdir(parents=True)
    path = folder / "fixture.parquet"
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE snapshots AS SELECT 'coinbase:spot:BTC-USD' AS instrument,
            stamp AS time_ms, [{'price': 100, 'quantity': 1}] bids,
            [{'price': 101, 'quantity': 2}] asks FROM (VALUES (1000), (4000), (5000)) t(stamp)
        """)
        con.execute("COPY snapshots TO ?", [str(path)])

    @contextmanager
    def lock(_exchanges):
        yield

    monkeypatch.setattr(
        "backend.markets.crypto.market_history.FlowStorage",
        lambda root: SimpleNamespace(
            directory=lambda exchange: root,
            read_lock=lock,
            files=lambda *_args: [str(path)],
        ),
    )
    request = dict(exchange="coinbase", instruments=[instrument], start=1000, stop=5000)
    rows = replay_query(tmp_path, "replay-books", request)
    assert [row[1] for row in rows] == [1000, 4000]
    compact = replay_query(tmp_path, "replay-books", request | {"compact": True})
    assert compact == [
        (instrument, stamp, [[100, 1]], [[101, 2]]) for stamp in (1000, 4000)
    ]
    assert replay_query(tmp_path, "replay-coverage", request | {"market": "spot"}) == [
        (instrument, "books", 1000, 4000, 2)
    ]
    assert replay_query(tmp_path, "replay-coverage", request) == [
        (instrument, "books", 1000, 4000, 2)
    ]


@pytest.mark.integration
def test_replay_books_leave_out_undated_kraken_snapshots_that_coverage_counts(
    tmp_path, monkeypatch
):
    path = tmp_path / "fixture.parquet"
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE snapshots AS SELECT 'kraken:perp:PF_XBTUSD' AS instrument, stamp AS time_ms, event AS event_ms,
            [{'price': 100, 'quantity': 1}] bids, [{'price': 101, 'quantity': 2}] asks
            FROM (VALUES (1000, NULL), (2000, 1990), (13000, 2000)) t(stamp, event)
        """)
        con.execute("COPY snapshots TO ?", [str(path)])

    @contextmanager
    def lock(_exchanges):
        yield

    monkeypatch.setattr(
        "backend.markets.crypto.market_history.FlowStorage",
        lambda root: SimpleNamespace(read_lock=lock, files=lambda *_args: [str(path)]),
    )
    request = dict(
        exchange="kraken", instruments=["kraken:perp:PF_XBTUSD"], start=0, stop=20_000
    )
    rows = replay_query(tmp_path, "replay-books", request)
    assert [row[1] for row in rows] == [2000]
