from backend.markets.crypto import spot_quotes
from backend.markets.crypto.http import Throttled


def test_binance_quotes_preserve_snapshot_interval_and_sizes(monkeypatch):
    stamps = iter((1_000, 1_250))
    monkeypatch.setattr(spot_quotes, "now_ms", lambda: next(stamps))
    monkeypatch.setattr(
        spot_quotes.Binance,
        "query",
        lambda *args: [
            {
                "symbol": "BTCUSDC",
                "bidPrice": "99",
                "askPrice": "100",
                "bidQty": "2",
                "askQty": "3",
            }
        ],
    )
    assert spot_quotes.top("binance") == {
        "binance:spot:BTCUSDC": {
            "bid": "99",
            "ask": "100",
            "bid_size": "2",
            "ask_size": "3",
            "start": 1_000,
            "end": 1_250,
        }
    }


def test_public_quote_cache_deduplication_and_throttle(monkeypatch):
    monkeypatch.setattr(spot_quotes, "VENUES", ("binance",))
    calls = []

    def limited(venue):
        calls.append(venue)
        raise Throttled("rate limited", "300")

    monkeypatch.setattr(spot_quotes, "top", limited)
    cache = spot_quotes.SpotQuotes()
    cache.due = float("inf")

    cache.refresh()
    assert cache.view(1) == {"revision": 1}
    cache.due = float("inf")

    cache.refresh()
    assert calls == ["binance"]
