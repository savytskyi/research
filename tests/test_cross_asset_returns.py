from contextlib import nullcontext
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

import backend.storage as storage
from backend.markets.crypto.model import DAY, INSTRUMENTS, MINUTE, bar
from backend.markets.crypto.store import append
from backend.markets.macro_market import cross_asset


class February(datetime):
    @classmethod
    def now(cls, tz):
        return cls(2026, 2, 1, 5, tzinfo=timezone.utc).astimezone(tz)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("market", "closes"),
    [
        ("btc_usd", (44238.6, 43980.8, 45551.2)),
        ("eth_usd", (3000.0, 3030.0, 3060.0)),
    ],
)
def test_cross_asset_uses_completed_kraken_spot_marks(
    tmp_path, monkeypatch, market, closes
):
    monkeypatch.setattr(cross_asset, "datetime", February)
    st = storage.for_root(tmp_path)
    kraken = st.database_for("kraken")
    instrument_id = cross_asset.MARKETS[market][1]
    instrument = next(item for item in INSTRUMENTS if item.id == instrument_id)
    first = int(datetime(2026, 1, 25, tzinfo=timezone.utc).timestamp()) * 1000
    before, after, later = closes
    marks = [
        (first + DAY - MINUTE, before),
        (first + 2 * DAY - MINUTE, after),
        (first + 3 * DAY - 2 * MINUTE, 90),  # Stale final observation on Jan 27.
        (first + 4 * DAY - MINUTE, later),
        (first + 5 * DAY - MINUTE, later * 2),
        (first + 7 * DAY, 100),  # Feb 1 starts exactly at the exclusive UTC bound.
    ]
    append(
        kraken,
        [
            (instrument, "bars", bar(ts, close, close, close, close, 1))
            for ts, close in marks
        ],
    )

    result = cross_asset.market_returns(tmp_path, market)
    assert result["through"] == "2026-01-31"
    assert result["points"] == [
        ("2026-01-25", None),
        ("2026-01-26", after / before - 1),
        ("2026-01-27", None),
        ("2026-01-28", None),
        ("2026-01-29", 1.0),
        ("2026-01-30", None),
        ("2026-01-31", None),
    ]
    assert "2026-01-25 to 2026-01-29" in result["basis"]
    assert "3 since 2026-01-25" in result["basis"]
    assert not st.database("deribit").path.exists()


def test_cross_asset_reports_missing_kraken_source(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_asset, "datetime", February)
    result = cross_asset.market_returns(tmp_path, "eth_usd")
    assert result["points"] == []
    assert "Kraken ETH/USD" in result["basis"]
    assert "No eligible closes through 2026-01-31" in result["basis"]


@pytest.mark.parametrize("h10", [False, True])
def test_published_quotes_distinguish_missing_sessions_from_holidays(
    h10,
):
    view = SimpleNamespace(
        provider_series=lambda *_: [{"id": "test"}],
        history=lambda _: (
            {
                "points": [
                    {"date": "2024-03-27", "value": 100},
                    {"date": "2024-03-28", "value": 110},
                    {"date": "2024-04-02", "value": 120},
                    {"date": "2024-04-03", "value": 125},
                ]
            },
            None,
        ),
    )
    points = cross_asset.published_quotes(view, "provider", "code", h10=h10)
    assert points[: 7 if h10 else 6] == [
        ("2024-03-27", None),
        ("2024-03-28", 110 / 100 - 1),
        *([("2024-03-29", None)] if h10 else []),  # Good Friday
        ("2024-04-01", None),
        ("2024-04-02", None),
        ("2024-04-03", 125 / 120 - 1),
        ("2024-04-04", None),
    ]
    assert points[-1] == ("2024-04-30", None)


def test_equity_returns_mark_missing_regular_sessions(tmp_path, monkeypatch):
    from backend.markets.equities import catalog, earnings_reactions

    item = SimpleNamespace(id="test", kind="etf", symbol="SPY")
    prices = {
        date(2024, 3, 26): 100,
        date(2024, 3, 28): 110,
        date(2024, 4, 1): 120,
    }
    db = SimpleNamespace(read=lambda: nullcontext(), table_exists=lambda *_: True)
    monkeypatch.setattr(catalog, "load_catalog", lambda _: {item.id: item})
    monkeypatch.setattr(
        earnings_reactions,
        "price_series",
        lambda *_: {item.id: {("ibkr", "close", "regular"): prices}},
    )

    points, provider = cross_asset.equity(db, tmp_path, "SPY")
    assert provider == "ibkr"
    assert points[:4] == [
        ("2024-03-26", None),
        ("2024-03-27", None),
        ("2024-03-28", None),
        ("2024-04-01", 120 / 110 - 1),
    ]
    assert points[-1] == ("2024-04-30", None)
