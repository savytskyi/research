from decimal import Decimal
from io import StringIO

import pytest

import backend.storage as storage
from backend.markets.crypto.api import response
from backend.markets.crypto.archive import archive_rows, import_file
from backend.markets.crypto.binance import Binance
from backend.markets.crypto.hyperliquid import Hyperliquid
from backend.markets.crypto.kraken import Kraken
from backend.markets.crypto.model import (
    DAY,
    MINUTE,
    INSTRUMENTS,
    bar,
    context,
    dec,
    funding,
    interest,
)
from backend.markets.crypto.store import append, watermarks
from backend.markets.crypto.sync import collect

BTC = [instrument for instrument in INSTRUMENTS if instrument.base == "BTC"]
BINANCE_SPOT, BINANCE_PERP, KRAKEN_SPOT, KRAKEN_PERP, HYPERLIQUID_PERP = BTC


def test_orphaned_live_feed_does_not_open_storage(monkeypatch):
    from backend.markets.crypto import collector

    def unexpected_storage(*args, **kwargs):
        pytest.fail("A collector without a dashboard parent tried to open storage")

    monkeypatch.setenv("SR_CRYPTO_SOCKET", "/tmp/sr-crypto-orphan/feed")
    monkeypatch.setattr(collector, "getppid", lambda: 1)
    monkeypatch.setattr(collector.storage, "for_root", unexpected_storage)
    assert collector.main() == 0


def test_market_chart_uses_available_venues_when_one_exchange_is_locked(monkeypatch):
    from contextlib import contextmanager
    from backend.markets.crypto import api

    @contextmanager
    def open_exchange(exchange):
        if exchange == "kraken":
            raise storage.LockTimeout("Kraken writer active")
        yield None

    class Storage:
        def database_for(self, exchange):
            return exchange

    monkeypatch.setattr(api, "existing", open_exchange)
    data = response(Storage(), "BTC", "1d", DAY)
    assert data["unavailable"] == ["kraken"]
    assert {market["exchange"] for market in data["markets"]} == {
        "binance",
        "hyperliquid",
    }
    with pytest.raises(storage.LockTimeout, match="Kraken writer active"):
        response(Storage(), KRAKEN_SPOT.id, "1d", DAY)


def test_binance_paginates_bounded_closed_minutes(monkeypatch):
    client = Binance(None)
    seen = []

    def query(url, *, params):
        seen.append((url, params))
        t = params["startTime"]
        return [[t, "1", "3", "1", "2", "0.123456789012345678"]]

    monkeypatch.setattr(client, "query", query)
    pages = list(client.pages(BINANCE_SPOT, "bars", 0, 1002 * MINUTE))
    assert len(pages) == 2
    assert seen[0][0].endswith("/api/v3/klines")
    assert seen[0][1]["endTime"] == 1000 * MINUTE - 1
    assert pages[1][0].time_ms == 1000 * MINUTE
    assert pages[0][0].values[-1] == Decimal("0.123456789012345678")


def test_kraken_uses_native_identity_and_drops_open_candle(monkeypatch):
    client = Kraken(None)
    monkeypatch.setattr(
        client,
        "get",
        lambda url, **params: {
            "result": {
                KRAKEN_SPOT.symbol: [
                    [60, 1, 2, 1, 2, 1, "8", 3],
                    [120, 1, 2, 1, 2, 1, "9", 3],
                ],
                "last": 120,
            },
        },
    )
    assert list(client.pages(KRAKEN_SPOT, "bars", MINUTE, 3 * MINUTE)) == [
        [bar(MINUTE, 1, 2, 1, 2, 8)]
    ]


def test_kraken_analytics_continuation_and_null_data(monkeypatch):
    client = Kraken(None)
    data = iter(
        [
            {
                "result": {
                    "timestamp": [60, 120],
                    "data": [["1", "9", "1", "8"], None],
                    "more": True,
                }
            },
            {"result": {"timestamp": [180], "data": ["4"], "more": False}},
        ]
    )
    requests = []

    def get(url, **params):
        requests.append(params)
        return next(data)

    monkeypatch.setattr(client, "get", get)
    pages = list(client.pages(KRAKEN_PERP, "oi", MINUTE, 4 * MINUTE))
    assert [query["since"] for query in requests] == [60, 180]
    assert pages == [[interest(MINUTE, 8)], [interest(3 * MINUTE, 4)]]


def test_hyperliquid_crosses_exact_funding_cap_and_joins_context_by_native_name(
    monkeypatch,
):
    client = Hyperliquid(None)
    requests = []

    def query(url, *, body):
        requests.append(body)
        if body["type"] == "metaAndAssetCtxs":
            return [
                {"universe": [{"name": "ETH"}, {"name": "BTC"}]},
                [
                    {"openInterest": 4},
                    {"openInterest": "12.5", "markPx": "100", "oraclePx": "99"},
                ],
            ]
        if body["startTime"] == 0:
            return [
                {"coin": "BTC", "time": t, "fundingRate": "0.00001"} for t in range(500)
            ]
        return [
            {"coin": "BTC", "time": 500, "fundingRate": "-0.00001", "premium": "0.005"}
        ]

    monkeypatch.setattr(client, "query", query)
    pages = list(client.pages(HYPERLIQUID_PERP, "funding", 0, 550))
    assert [request["startTime"] for request in requests] == [0, 500]
    assert pages[-1] == [funding(500, "-0.00001", premium="0.005", interval=1)]
    assert client.snapshot(HYPERLIQUID_PERP, lambda: 551) == context(
        551, 100, 99, None, "12.5"
    )


def test_archive_units_and_exact_funding_interval():
    t = 1_735_689_600_000
    candle = bar(t, 1, 3, 1, 2, 4)
    binance = StringIO(f"{t * 1000},1,3,1,2,4,0,0,1,0,0,0\n")
    kraken = StringIO(f"{t // 1000},1,3,1,2,4,1\n")
    archive = StringIO(
        f"calc_time,funding_interval_hours,last_funding_rate\n{t},8,-0.000123\n"
    )
    assert list(archive_rows(binance, "binance", "bars", "BTCUSDT")) == [candle]
    assert list(archive_rows(kraken, "kraken", "bars", "XXBTZUSD")) == [candle]
    assert list(archive_rows(archive, "binance", "funding", "BTCUSDT")) == [
        funding(t, "-0.000123", interval=8)
    ]


@pytest.mark.integration
def test_exchange_storage_and_chart_data_keep_revisions_and_market_identity(tmp_path):
    st = storage.for_root(tmp_path)
    now = 10 * DAY
    first = now - 2 * MINUTE
    second = first + MINUTE
    empty = response(st, "BTC", "1d", now)
    assert len(empty["markets"]) == 5
    assert all(not market["bars"] for market in empty["markets"])
    db = st.database_for("binance")
    assert not db.path.exists()
    batch = [
        (BINANCE_SPOT, "bars", bar(first, 1, 3, 1, 2, 4)),
        (BINANCE_SPOT, "bars", bar(second, 2, 3, 2, 3, 6)),
        (BINANCE_PERP, "bars", bar(first, 2, 3, 1, 3, 5)),
        (BINANCE_PERP, "funding", funding(first, "-0.0001")),
        (BINANCE_PERP, "oi", interest(first, "12")),
    ]
    assert append(db, batch, advance=True) == 5
    assert append(db, batch, advance=True) == 0
    assert watermarks(db)[BINANCE_SPOT.id, "bars"] == second
    assert (
        append(db, [(BINANCE_SPOT, "bars", bar(first, 1, 3, 1, 1, 4))], advance=True)
        == 1
    )
    assert (
        append(db, [batch[0]], advance=True) == 1
    )  # A provider can correct a value back to its original.
    assert watermarks(db)[BINANCE_SPOT.id, "bars"] == second
    hyper = st.database_for("hyperliquid")
    assert (
        append(
            hyper,
            [(HYPERLIQUID_PERP, "context", context(second + 50, 5, 4, ".003", "3.2"))],
        )
        == 1
    )
    assert db.path.name == "binance.duckdb" and hyper.path.name == "hyperliquid.duckdb"

    markets = {
        market["id"]: market for market in response(st, "BTC", "7d", now)["markets"]
    }
    spot = markets[BINANCE_SPOT.id]
    assert spot["bars"][0][1:] == [1, 3, 1, 3, 10, second, 2]
    assert markets[BINANCE_PERP.id]["funding"] == [[first, -0.0001]]
    assert markets[HYPERLIQUID_PERP.id]["context"] == [second + 50, 5, 4]
    assert markets[HYPERLIQUID_PERP.id]["openInterest"][0][1] == 3.2
    with db.read() as con:
        assert (
            con.execute(
                "SELECT count(*) FROM crypto_observations WHERE time_ms = ? AND instrument = ?",
                [first, BINANCE_SPOT.id],
            ).fetchone()[0]
            == 3
        )


@pytest.mark.integration
def test_incremental_overlap_and_partial_provider_failure(tmp_path):
    st = storage.for_root(tmp_path)
    now = 10 * DAY

    class Fake:
        def __init__(self):
            self.calls = []

        def pages(self, instrument, feed, start, end):
            self.calls.append((instrument, feed, start, end))
            if feed == "funding":
                raise ValueError("provider unavailable")
            if feed == "oi":
                yield [interest(end - MINUTE, 10)]
            else:
                yield [bar(end - MINUTE, 1, 3, 1, 2, 4)]

        def snapshot(self, instrument, received):
            return context(received(), 2, 1, None)

    initial = Fake()
    count, failures = collect(st, "binance", initial, clock=lambda: now)
    assert count == 8
    assert len(failures) == 2
    assert initial.calls[0][2:] == (now - DAY, now)
    incremental = Fake()
    count, failures = collect(st, "binance", incremental, clock=lambda: now + MINUTE)
    assert count == 8 and len(failures) == 2
    assert incremental.calls[0][2:] == (now - 16 * MINUTE, now + MINUTE)


def test_publisher_zero_padding_is_exact_and_scale_overflow_is_rejected():
    assert bar(0, 1, 2, 1, 2, "0.0058419299999999995").values[-1] == Decimal(
        "0.0058419299999999995"
    )
    assert dec("49371.00000000000000000000") == Decimal("49371")
    with pytest.raises(ValueError, match="Unsupported market-data decimal"):
        dec("0.00000000000000000001")


@pytest.mark.integration
def test_binance_archive_and_rest_reconcile_one_settlement_and_keep_provenance(
    tmp_path,
):
    import hashlib
    from backend.markets.crypto.health import publish
    from backend.orchestration import source_status

    st = storage.for_root(tmp_path)
    db = st.database_for("binance")
    when = 1_700_000_000_000
    archive = tmp_path / "BTCUSDT-fundingRate.csv"
    archive.write_text(
        f"calc_time,funding_interval_hours,last_funding_rate\n{when},8,0.00012\n"
    )
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert (
        append(
            db,
            [(BINANCE_PERP, "funding", funding(when + 2, "0.00012", mark="50123.4"))],
        )
        == 1
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        import_file(db, BINANCE_PERP, "funding", archive, expected_sha256="0" * 64)
    assert (
        import_file(db, BINANCE_PERP, "funding", archive, expected_sha256=digest) == 1
    )
    assert (
        import_file(db, BINANCE_PERP, "funding", archive, expected_sha256=digest) == 0
    )
    assert (
        append(
            db,
            [(BINANCE_PERP, "funding", funding(when + 5, "0.00012", mark="50123.4"))],
        )
        == 0
    )
    t = when // MINUTE * MINUTE
    assert append(db, [(BINANCE_PERP, "bars", bar(t, 1, 2, 1, 2, 4))]) == 1
    with db.read() as con:
        assert con.execute(
            "SELECT source_time_ms FROM crypto_observations WHERE source = 'rest' AND feed = 'funding'"
        ).fetchall() == [(when + 2,)]
        assert con.execute(
            "SELECT time_ms, mark, funding_interval_hours, source FROM crypto_latest WHERE feed = 'funding'"
        ).fetchall() == [
            (when, Decimal("50123.4"), Decimal(8), "archive:sha256:" + digest)
        ]
        assert con.execute(
            "SELECT sha256, source_rows FROM crypto_archive_imports"
        ).fetchall() == [(digest, 1)]

    publish(tmp_path, st, "binance", recurring=True)
    source = next(
        item
        for item in source_status.load_sources(storage.config.CHECKOUT)
        if item["id"] == "binance"
    )
    latest, _ = source_status.probe(tmp_path, source, {})
    assert latest
    data = source_status.data_summary(source, {})
    details = source_status.source_summary(tmp_path, source, data)
    assert data["records"] == 2 and details["counts"] == {"bars": 1, "funding": 1}
    assert source_status.collector_success(tmp_path, source)[1]
    publish(tmp_path, st, "binance", failures=["Binance: timeout"], refresh=False)
    assert source_status.source_summary(tmp_path, source, data)["errors"] == [
        {"item": "Binance", "error": "timeout"}
    ]


def test_binance_historical_funding_with_missing_mark(monkeypatch):
    client = Binance(None)
    monkeypatch.setattr(
        client,
        "query",
        lambda *args, **kwargs: [
            {"fundingTime": 60_000, "fundingRate": "0.0001", "markPrice": ""},
        ],
    )
    assert list(client.pages(BINANCE_PERP, "funding", 0, 120_000)) == [
        [funding(60_000, "0.0001")]
    ]
    with pytest.raises(ValueError, match="Invalid market-data decimal"):
        funding(60_000, "")


@pytest.mark.integration
def test_kraken_replay_ignores_only_sub_lot_float_noise(tmp_path):
    db = storage.for_root(tmp_path).database_for("kraken")
    t = MINUTE

    def write(volume, close=2):
        return append(db, [(KRAKEN_PERP, "bars", bar(t, 1, 3, 1, close, volume))])

    assert write("53.2522000000003") == 1
    assert write("53.2522") == 0
    assert write("53.2523") == 1
    assert write("53.2523000000005", close=3) == 1
    with db.read() as con:
        assert con.execute(
            "SELECT volume FROM crypto_observations ORDER BY received_ns LIMIT 1"
        ).fetchone()[0] == Decimal("53.2522000000003")
        assert con.execute(
            "SELECT records, revisions FROM crypto_stream_counts"
        ).fetchone() == (1, 2)
    assert append(db, [(KRAKEN_PERP, "oi", interest(t, "32950.194"))]) == 1
    assert append(db, [(KRAKEN_PERP, "oi", interest(t, "32950.19400000001"))]) == 0
    assert append(db, [(KRAKEN_PERP, "oi", interest(t, "32950.195"))]) == 1


def test_discovery_does_not_opt_new_listings_into_collection(tmp_path):
    from dataclasses import asdict

    from backend.markets.crypto.catalog import catalog_path, selected
    from backend.markets.crypto.model import Instrument
    from backend.common.common import atomic_write_json

    item = Instrument("hyperliquid", "spot", "PURR/USDC", "PURR", "USDC", "PURR")
    atomic_write_json(
        {"listings": {item.id: {"instrument": asdict(item)}}},
        catalog_path(tmp_path, "hyperliquid", "spot"),
    )
    assert item not in selected(tmp_path)
    assert item not in selected(tmp_path, backfill=True)
    atomic_write_json(
        {item.id: {"collect": True, "backfill": False}},
        tmp_path / "state" / "crypto_selection.json",
    )
    assert item in selected(tmp_path)
    assert item not in selected(tmp_path, backfill=True)


def test_websocket_candles_keep_provider_time_and_explicit_close():
    from backend.markets.crypto.streams import updates

    key, kind, event, (candle, closed) = next(
        updates(
            "binance-usd",
            {
                "s": "SOLUSDT",
                "E": 120_001,
                "k": {
                    "t": 60_000,
                    "o": "100",
                    "h": "104",
                    "l": "100",
                    "c": "103",
                    "v": "8.5",
                    "x": True,
                },
            },
            121_000,
        )
    )
    assert (key, kind, event, closed) == ("SOLUSDT", "candle", 120_001, True)
    assert candle.time_ms == 60_000


def test_shutdown_drains_liquidations_and_closed_taker_minutes(monkeypatch):
    from decimal import Decimal
    from backend.markets.crypto import live
    from backend.markets.crypto.model import liquidation

    now = 100 * MINUTE
    state = live.LiveState()
    state.set_items((BINANCE_PERP, HYPERLIQUID_PERP))
    event = liquidation("pending", now - 1, "sell", 100, 1)
    state.update(BINANCE_PERP, "liquidation", now - 1, event, now)
    state.update(
        HYPERLIQUID_PERP, "taker_trade", now - 1, (1, "buy", Decimal("2")), now
    )
    state.update(HYPERLIQUID_PERP, "taker_trade", now, (2, "buy", Decimal("3")), now)
    state.close()
    state.update(
        HYPERLIQUID_PERP, "taker_trade", now - 1, (3, "buy", Decimal("4")), now
    )

    liquidations, observations = [], []
    monkeypatch.setattr(live, "now_ms", lambda: now)
    monkeypatch.setattr(
        live, "append_liquidations", lambda db, rows: liquidations.extend(rows)
    )
    monkeypatch.setattr(
        live, "append", lambda db, rows, **kw: observations.extend(rows)
    )
    state.flush(None, "binance", final=True)
    state.flush(None, "hyperliquid", final=True)
    assert liquidations == [(BINANCE_PERP, event)]
    [(item, feed, bar)] = observations
    assert (item, feed, bar.time_ms, bar.values[0]) == (
        HYPERLIQUID_PERP,
        "live_taker",
        now - MINUTE,
        2,
    )
