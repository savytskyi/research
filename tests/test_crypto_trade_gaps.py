from decimal import Decimal

import pytest

from backend.markets.crypto import trade_gaps
from backend.markets.crypto.flow_decode import trade
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import HOUR, INSTRUMENTS, MINUTE, Instrument

ITEM = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
T = 1_798_000_000_000 // HOUR * HOUR


def fill(uid, at, direction="Buy", price="100.0", quantity="0.5"):
    return dict(
        uid="event-" + uid,
        event=dict(
            Execution=dict(
                execution=dict(
                    uid=uid,
                    timestamp=at,
                    takerOrder=dict(direction=direction),
                    price=price,
                    quantity=quantity,
                )
            )
        ),
    )


class API:
    def __init__(self, *pages):
        self.pages = pages
        self.calls = []

    def query(self, url, *, params):
        self.calls.append((url, params))
        index = int(params.get("continuation_token", 0))
        token = (
            dict(continuationToken=str(index + 1))
            if index + 1 < len(self.pages)
            else {}
        )
        return dict(elements=self.pages[index], **token)


def rows(store):
    return trade_gaps.stored_trades(store, ITEM, T, T + HOUR)


def test_executions_follow_the_cursor_and_use_the_taker_side():
    api = API([fill("a", T)], [fill("b", T + 1, "Sell"), fill("late", T + HOUR)])
    pages = list(trade_gaps.executions(api, ITEM, T, T + HOUR))
    assert [[(row["id"], row["side"]) for row in page] for page in pages] == [
        [("a", "buy")],
        [("b", "sell")],
    ]
    assert api.calls[1][1]["continuation_token"] == "1"
    assert "PF_XBTUSD" in api.calls[0][0]


def test_a_repeated_cursor_stops_the_comparison():
    class Loop:
        def query(self, url, *, params):
            return dict(elements=[], continuationToken="same")

    with pytest.raises(ValueError, match="did not advance"):
        list(trade_gaps.executions(Loop(), ITEM, T, T + HOUR))


@pytest.mark.integration
def test_restores_only_missing_trades_and_is_repeatable(tmp_path):
    store = FlowStorage(tmp_path)
    # The feed has microseconds and its own IDs. Two equal fills share one millisecond.
    store.append(
        ITEM, "trades", [trade("7", (T + 5) * 1000 + 321, "buy", "100", "0.50")]
    )
    published = [
        fill("a", T + 5),
        fill("b", T + 5),
        fill("c", T + 9, "Sell", "99.5", "2"),
    ]
    result = trade_gaps.restore(store, API(published), ITEM, T, T + HOUR)
    assert (result["published"], result["stored"], result["restored"]) == (3, 1, 2)
    assert rows(store) == {
        (T + 5, "buy", Decimal(100).normalize(), Decimal("0.5")): 2,
        (T + 9, "sell", Decimal("99.5"), Decimal(2)): 1,
    }
    assert trade_gaps.restore(store, API(published), ITEM, T, T + HOUR)["restored"] == 0


@pytest.mark.integration
def test_writes_nothing_when_a_stored_trade_was_never_published(tmp_path):
    store = FlowStorage(tmp_path)
    store.append(ITEM, "trades", [trade("7", T + 5, "buy", "101", "1")])
    before = rows(store)
    with pytest.raises(ValueError, match="absent from Kraken's executions"):
        trade_gaps.restore(store, API([fill("a", T + 9)]), ITEM, T, T + HOUR)
    assert rows(store) == before


@pytest.mark.integration
def test_recurring_check_advances_only_after_success(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(
        trade_gaps,
        "instruments",
        lambda root: {ITEM.id: ITEM, INSTRUMENTS[0].id: INSTRUMENTS[0]},
    )
    monkeypatch.setattr(
        trade_gaps, "selection", lambda root: {ITEM.id: dict(trades=True)}
    )
    now = T + HOUR + trade_gaps.SETTLE
    path = tmp_path / "state" / "crypto_kraken_trades.json"

    monkeypatch.setattr(trade_gaps, "PublicApi", lambda *_: API([fill("a", T + 5)]))
    assert trade_gaps.check_recent(tmp_path, clock=lambda: now) == []
    state = trade_gaps.load_json(path)[ITEM.id]
    assert state["checked_until"] == T + HOUR
    assert state["checks"][0]["restored"] == 1

    class Broken:
        def query(self, *_, **__):
            raise ValueError("unavailable")

    monkeypatch.setattr(trade_gaps, "PublicApi", lambda *_: Broken())
    later = now + 15 * MINUTE
    assert "unavailable" in trade_gaps.check_recent(tmp_path, clock=lambda: later)[0]
    state = trade_gaps.load_json(path)[ITEM.id]
    assert (state["checked_until"], state["error"]) == (T + HOUR, "unavailable")


@pytest.mark.integration
def test_an_unmatched_window_is_retried_for_a_day_and_then_set_aside(
    tmp_path, monkeypatch
):
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(trade_gaps, "instruments", lambda root: {ITEM.id: ITEM})
    monkeypatch.setattr(
        trade_gaps, "selection", lambda root: {ITEM.id: dict(trades=True)}
    )
    path = tmp_path / "state" / "crypto_kraken_trades.json"
    trade_gaps.atomic_write_json({ITEM.id: dict(checked_until=T, checks=[])}, path)
    FlowStorage(tmp_path).append(
        ITEM, "trades", [trade("7", (T + 5) * 1000, "buy", "101", "1")]
    )
    monkeypatch.setattr(trade_gaps, "PublicApi", lambda *_: API([fill("a", T + 9)]))

    def check(now):
        failures = trade_gaps.check_recent(tmp_path, clock=lambda: now)
        return failures, trade_gaps.load_json(path)[ITEM.id]

    failures, state = check(T + 8 * HOUR)
    assert failures and state["checked_until"] == T and "unresolved" not in state
    failures, state = check(T + trade_gaps.SPAN + trade_gaps.RETRY_UNMATCHED)
    assert failures and state["checked_until"] == T + trade_gaps.SPAN
    assert [(gap["start"], gap["end"]) for gap in state["unresolved"]] == [
        (T, T + trade_gaps.SPAN)
    ]
    failures, state = check(T + trade_gaps.SPAN + trade_gaps.RETRY_UNMATCHED + MINUTE)
    assert not failures and state["checked_until"] > T + trade_gaps.SPAN
