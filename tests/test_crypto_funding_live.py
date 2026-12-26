"""Settlement collection keeps funding-specific work off the live quote path."""

from types import SimpleNamespace

from backend.markets.crypto import funding_live
from backend.markets.crypto.model import DAY, HOUR
from backend.markets.crypto.streams import subscriptions, updates


def test_incremental_funding_reuses_archive_and_fills_initial_prefix(monkeypatch):
    end = 100 * DAY
    first = end - 7 * DAY
    last = end - 2 * HOUR
    requests = []
    writes = []
    instrument = SimpleNamespace(id="binance:perp:BTCUSDT", listed_at=0)

    def pages(item, feed, start, stop):
        requests.append((item.id, feed, start, stop))
        yield [start]

    monkeypatch.setattr(funding_live, "coverage", lambda db, item: (first, last))
    monkeypatch.setattr(
        funding_live, "append", lambda db, rows, priority: writes.extend(rows)
    )
    provider = SimpleNamespace(pages=pages)
    funding_live.refresh(None, provider, instrument, end, backfilled=False)
    assert requests == [
        (instrument.id, "funding", end - 91 * DAY, first - 1),
        (instrument.id, "funding", last + 1, end),
    ]
    assert [row[2] for row in writes] == [end - 91 * DAY, last + 1]
    requests.clear()
    funding_live.refresh(None, provider, instrument, end, backfilled=True)
    assert requests == [(instrument.id, "funding", last + 1, end)]


def test_hyperliquid_marks_use_live_context_without_turning_it_into_settlement_evidence():
    requests = list(subscriptions("hyperliquid", ["BTC"], mark_symbols=["BTC"]))
    assert requests[0]["subscription"] == {"type": "activeAssetCtx", "coin": "BTC"}
    assert list(
        updates(
            "hyperliquid",
            {
                "channel": "activeAssetCtx",
                "data": {
                    "coin": "BTC",
                    "ctx": {"funding": "0.0001", "markPx": "105", "oraclePx": "104"},
                },
            },
            12345,
        )
    ) == [("BTC", "mark", 12345, ("105", "0.0001"))]
