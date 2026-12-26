from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.markets.crypto.deribit import Deribit, trade_row
from backend.markets.crypto.option_metrics import DAY, atm30, curve, positioning
from backend.markets.crypto.options_api import realized
from backend.markets.crypto.sync_options import collect_trades
import backend.storage as storage


def test_trade_page_does_not_skip_trades_sharing_a_pagination_boundary():
    api = Deribit(Mock())
    api.get = Mock(
        return_value=dict(
            has_more=True,
            trades=[
                {"timestamp": 123},
                {"timestamp": 124},
                {"timestamp": 124},
            ],
        )
    )
    assert api.history_page("BTC", 120, 130) == ([{"timestamp": 123}], 124)
    assert api.get.call_args.kwargs["end_timestamp"] == 129
    api.get.return_value = dict(has_more=True, trades=[{"timestamp": 124}])
    with pytest.raises(ValueError, match="saturated"):
        api.history_page("BTC", 124, 130)


def test_same_coin_units_for_trade_notional_and_open_interest():
    payload = dict(
        instrument_name="ETH_USDC-25DEC26-1500-C",
        trade_id="USDC-1",
        amount=3,
        contracts=1.5,
        price=10,
        direction="sell",
        timestamp=5,
        index_price=1500,
    )
    trade = trade_row(payload, "USDC", 6, ("BTC", "ETH"))
    assert trade["asset"] == "ETH"
    assert trade["amount"] * trade["index_price"] == 4500
    assert trade["contracts"] == 1.5
    assert trade_row(payload, "USDC", 6, ("BTC",)) is None
    chain = [
        dict(strike=1500, expiry=DAY, iv=0.5, oi=3, volume=2, forward=1500, side="C"),
        dict(
            strike=1500, expiry=DAY, iv=0.5, oi=6, volume=None, forward=1500, side="P"
        ),
    ]
    values = positioning(chain, 0, 1500, 0.99)
    assert values["strikes"][0]["oiUsd"] == 13500
    assert values["ratios"] == {"oi": 2, "volume": None}
    assert values["maxPain"] == 1500
    assert values["strikes"][0]["gexP"] == pytest.approx(
        values["strikes"][0]["gexC"] * 2
    )


def test_atm_curve_uses_total_variance_and_requires_both_sides_of_target():
    def expiry(days, vol):
        return [
            dict(strike=strike, forward=100, iv=vol, side=side, expiry=days * DAY)
            for strike in (90, 100, 110)
            for side in ("C", "P")
        ]

    assert atm30(curve(expiry(20, 0.5), 0)) is None
    assert atm30(curve(expiry(20, 0.5) + expiry(40, 0.8), 0)) == pytest.approx(
        (0.5 * (50**2 * 20 + 80**2 * 40) / 30) ** 0.5
    )


def test_realized_volatility_needs_consecutive_calendar_days():
    today = date(2026, 12, 10)
    closes = [
        (today - timedelta(days=i), 100 + i + (-1) ** i) for i in range(31, 0, -1)
    ]
    assert realized(closes, today) > 0
    assert realized(closes[:10] + closes[11:], today) is None


@pytest.mark.integration
def test_archived_option_trade_replay_inserts_each_identity_once(tmp_path):
    db = storage.for_root(tmp_path).database("deribit")
    db.migrate()
    trade = dict(
        instrument_name="BTC-25DEC26-1500-C",
        trade_id="1",
        amount=0.1,
        price=0.02,
        direction="buy",
        timestamp=5,
        index_price=1500,
    )
    client = SimpleNamespace(
        history_page=Mock(side_effect=[([trade], 10), ([trade], 20)])
    )
    assert collect_trades(db, client, "BTC", ("BTC",), "archive", 0, 20, 1) == 10
    assert collect_trades(db, client, "BTC", ("BTC",), "archive", 0, 20, 1) == 20
    assert collect_trades(db, client, "BTC", ("BTC",), "archive", 0, 20, 1) == 20
    assert client.history_page.call_count == 2
    with db.read() as con:
        assert con.execute(
            "SELECT id, amount, price FROM deribit_option_trades"
        ).fetchall() == [("1", 0.1, 0.02)]
        assert con.execute(
            "SELECT started, ended FROM deribit_option_trade_coverage ORDER BY started"
        ).fetchall() == [(0, 10), (10, 20)]


def test_usdc_capture_keeps_available_asset_when_the_other_is_missing(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from backend.markets.crypto import sync_options

    contract = dict(
        instrument_name="BTC_USDC-TEST",
        base_currency="BTC",
        is_active=True,
        settlement_currency="USDC",
        quote_currency="USDC",
        counter_currency="USDC",
        instrument_type="linear",
        expiration_timestamp=1000,
        strike=100,
        option_type="call",
        contract_size=1,
        tick_size=0.1,
        min_trade_amount=1,
        creation_timestamp=1,
    )
    quotes = [
        dict(
            instrument_name=contract["instrument_name"],
            mark_iv=42,
            underlying_price=100,
        )
    ]
    client = SimpleNamespace(
        get=lambda action, **_: [contract] if action == "get_instruments" else quotes,
        index=lambda _: 1,
    )
    written = {}
    monkeypatch.setattr(sync_options, "ms", lambda: 10)
    monkeypatch.setattr(
        sync_options,
        "write_rows",
        lambda con, table, rows, **_: written.update({table: rows}),
    )
    db = SimpleNamespace(write=lambda **_: nullcontext(None))

    with pytest.raises(ValueError, match="ETH/USDC"):
        sync_options.capture(
            db, client, "USDC", ("BTC", "ETH"), 0, lambda _, f, *a: f(*a)
        )
    assert [row["asset"] for row in written["runs"]] == ["BTC"]
    assert [row["symbol"] for row in written["chain"]] == [contract["instrument_name"]]


def test_a_fragment_of_the_chain_is_not_a_complete_run(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from backend.markets.crypto import sync_options

    listed = [
        dict(
            instrument_name=f"BTC-{strike}",
            base_currency="BTC",
            is_active=True,
            expiration_timestamp=1000,
            strike=strike,
            option_type="call",
            contract_size=1,
        )
        for strike in range(100, 110)
    ]
    quotes = [dict(instrument_name="BTC-100", mark_iv=42, underlying_price=100)]
    client = SimpleNamespace(
        get=lambda action, **_: listed if action == "get_instruments" else quotes,
        index=lambda _: 1,
    )
    monkeypatch.setattr(sync_options, "ms", lambda: 10)
    monkeypatch.setattr(sync_options, "instrument", lambda row: dict(asset="BTC", strike=row["strike"], expiry=1000))  # fmt: skip
    db = SimpleNamespace(write=lambda **_: nullcontext(None))
    with pytest.raises(ValueError, match="1 of 10 quoted"):
        sync_options.capture(db, client, "BTC", ("BTC",), 0, lambda _, f, *a: f(*a))


def test_gex_converts_the_forward_currency_once_and_uses_base_coin_oi():
    from math import exp, pi, sqrt

    row = dict(
        strike=100,
        expiry=365 * DAY,
        iv=0.5,
        oi=3,
        volume=2,
        forward=100,
        side="C",
        contract_size=10,
    )
    expected = exp(-(0.25**2) / 2) / sqrt(2 * pi) / (100 * 0.5) * 3 * 100**2 * 0.01
    inverse = dict(row, style="reversed")
    linear = dict(row, style="linear")
    assert positioning([inverse], 0, 100, None)["strikes"][0]["gexC"] == pytest.approx(
        expected
    )
    assert positioning([linear], 0, 100, 0.9)["strikes"][0]["gexC"] == pytest.approx(
        expected * 0.9
    )
    assert positioning([linear], 0, 100, None)["strikes"][0]["gexC"] is None
    assert positioning([dict(linear, oi=-1)], 0, 100, 0.9)["strikes"][0]["gexC"] is None
