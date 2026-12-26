from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json

import numpy as np
import pytest

from backend.markets.options.analytics.chain_analytics import broker_chain, stored_chain
from backend.markets.options.analytics.spot_delta import SpotDelta
from backend.markets.options.domain import (
    OptionChain,
    OptionContract,
    OptionQuote,
    Underlying,
)
from backend.markets.options.rates import FixedRate
from backend.markets.options.volatility.calculator import atm_volatility
from backend.markets.options.volatility.quotes import StrikeRow

CAPTURED = datetime(2026, 12, 14, 17, tzinfo=UTC)
RATES = FixedRate(0.04)


@pytest.mark.parametrize(
    "symbol,series,multiplier,cutoff,price",
    [
        ("NG", "ON", 10000, "14:30", 3.75),
        ("GC", "OG", 100, "13:30", 4300),
        ("SI", "SO", 5000, "13:25", 57),
        ("HG", "HXE", 25000, "13:00", 5.2),
        ("ZC", "OZC", 5000, "14:20", 440),
        ("ZW", "OZW", 5000, "14:20", 540),
        ("ZS", "OZS", 5000, "14:20", 1060),
    ],
)
def test_stored_exact_future_contracts(symbol, series, multiplier, cutoff, price):
    expiry = dict(
        symbol=symbol,
        trading_class=series,
        expiry="20261228",
        multiplier=multiplier,
        future_multiplier=multiplier,
        underlying_con_id=42,
    )
    rows = [
        dict(
            strike=price,
            right=right,
            multiplier=multiplier,
            bid=0.019 * price,
            ask=0.021 * price,
            model_iv=0.23,
            open_interest=200 if right == "C" else 60,
            captured_at=CAPTURED,
            future_price=price,
            market_data_type=1,
            underlying_con_id=42,
        )
        for right in ("C", "P")
    ]
    snapshot = {"captured_at": CAPTURED}
    result = stored_chain(expiry, rows, snapshot, RATES)
    assert result["expiry_at"] == f"2026-12-28T{cutoff}:00-05:00"
    assert result["implied_move"] > 0
    assert result["straddle_move"]["move"] == pytest.approx(0.04 * price)
    assert result["delta_sensitivity"]["known_oi"] == 260
    a, b = (result["scenarios"][side]["total"] for side in "AB")
    assert a["vanna"] == -b["vanna"]
    assert a["hedge_futures"] == -a["combined_delta_change"]
    assert stored_chain(dict(expiry, future_multiplier=1), rows, snapshot, RATES)[
        "reason"
    ]
    for offset in (-601, 1):
        ineligible = dict(
            rows[0],
            last_tick_at=CAPTURED + timedelta(seconds=offset),
            future_price=price * 2,
            strike=price * 2,
            open_interest=20000,
        )
        replay = stored_chain(expiry, rows + [ineligible], snapshot, RATES)
        assert replay["delta_sensitivity"]["known_oi"] == 260
        assert replay["straddle_move"]["move"] == pytest.approx(0.04 * price)
    rows[1]["underlying_con_id"] = 99
    rows[0]["open_interest"] = -1
    result = stored_chain(expiry, rows, snapshot, RATES)
    assert result["straddle_move"] is None
    assert result["delta_sensitivity"] is None


def equity_chain(
    kind="etf",
    identifier="303",
    series="QQQ",
    expiry=date(2026, 12, 24),
    captured=CAPTURED,
):
    index = kind == "index"
    listing = Underlying(kind, identifier)
    contracts = tuple(
        OptionContract(
            listing,
            ("XNAS" if identifier == "ndx-index" else "XCBO") if index else "OPRA",
            series,
            expiry,
            Decimal(100),
            right,
            Decimal(100),
            "USD",
            "USD",
            "european" if index else "american",
            "cash" if index else "physical",
            "USD",
            (
                "opening-settlement-value"
                if series.endswith("-AM")
                else "closing-settlement-value"
            )
            if index
            else "100-standard-shares",
        )
        for right in ("C", "P")
    )
    quotes = tuple(
        OptionQuote(
            c,
            "ibkr",
            captured,
            captured,
            bid=2,
            ask=2.2,
            open_interest=100,
            model_implied_volatility=0.24,
            model_underlying_price=100,
            dividend_pv=0.06,
            underlying_price=100,
            market_data="delayed",
        )
        for c in contracts
    )
    return OptionChain(listing, "ibkr", captured, contracts, quotes)


@pytest.mark.parametrize(
    "kind,identifier,series,cutoff",
    [
        ("etf", "303", "QQQ", "13:00"),
        ("etf", "ibkr-756733", "SPY", "13:00"),
        ("etf", "ibkr-9579970", "IWM", "13:00"),
        ("index", "spx-index", "SPX-AM", "09:30"),
        ("index", "spx-index", "SPX-PM", "13:00"),
        ("index", "ndx-index", "NDX-PM", "13:00"),
        ("index", "rut-index", "RUT-PM", "13:00"),
    ],
)
def test_broker_chain_pricing(kind, identifier, series, cutoff):
    result = broker_chain(equity_chain(kind, identifier, series), RATES)
    assert result["expiry_at"] == f"2026-12-24T{cutoff}:00-05:00"
    assert result["implied_move"] > 0
    assert result["straddle_move"]["move"] == pytest.approx(4.2)
    assert result["straddle_move"]["flags"] == ["delayed"]
    assert result["hedge_unit"] == (
        "shares" if kind == "etf" else "USD delta per index point"
    )
    assert result["delta_sensitivity"]["rows_used"] == 2
    assert result["delta_sensitivity"]["known_oi"] == 200
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "fields,message",
    [
        ({"market_data": "frozen"}, "only frozen quotes"),
        ({"market_data": "delayed_frozen"}, "only frozen quotes"),
        ({"indicative": True}, "only indicative quotes"),
        ({"market_data": None}, "feed could not be verified"),
    ],
)
def test_broker_chain_explains_ineligible_feeds(fields, message):
    chain = equity_chain("index", "spx-index", "SPX-AM")
    quotes = tuple(replace(quote, **fields) for quote in chain.quotes)
    result = broker_chain(replace(chain, quotes=quotes), RATES)
    assert message in result["reason"]
    assert result["implied_move"] is None
    assert result["straddle_move"] is None


def test_quote_quality_and_derivative_quality_are_independent():
    chain = equity_chain()
    call, put = chain.quotes
    result = broker_chain(
        replace(
            chain,
            quotes=(replace(call, dividend_pv=None), replace(put, open_interest=None)),
        ),
        RATES,
    )
    assert result["straddle_move"] is not None
    assert result["implied_move"] is not None
    assert result["delta_sensitivity"] is None
    assert set(result["excluded"]) == {"no_verified_dividend_carry", "no_open_interest"}

    result = broker_chain(replace(chain, quotes=(replace(call, bid=3), put)), RATES)
    assert result["straddle_move"] is None
    assert result["implied_move"] is None
    assert result["delta_sensitivity"]["rows_used"] == 2

    expired = equity_chain("index", "spx-index", "SPX-AM", expiry=CAPTURED.date())
    assert broker_chain(expired, RATES)["reason"]
    assert broker_chain(
        replace(chain, captured_at=CAPTURED + timedelta(minutes=11)), RATES
    )["reason"]
    assert broker_chain(
        replace(chain, quotes=(call, replace(put, market_data="live"))), RATES
    )["reason"]


def test_american_delta_respects_exercise_and_converges_for_non_dividend_call():
    spot, strike = np.array([100.0, 50.0]), np.array([100.0, 100.0])
    years, iv = np.array([0.25, 0.1]), np.array([0.25, 0.2])
    is_call = np.array([True, False])
    args = spot, strike, is_call
    american = SpotDelta(0.04, np.zeros(2), True).delta(*args, years=years, iv=iv)
    european = SpotDelta(0.04, np.zeros(2), False).delta(*args, years=years, iv=iv)
    assert american[0] == pytest.approx(european[0], abs=0.002)
    assert american[1] == -1.0


def test_cl_atm_iv_distinguishes_one_quote_from_a_straddle():
    single = atm_volatility(100, 0.1, 1, [StrikeRow(100, call=2)])
    paired = atm_volatility(100, 0.1, 1, [StrikeRow(100, call=2, put=2)])
    assert single.method == "single_strike"
    assert paired.method == "k0_straddle"
    assert single.volatility == paired.volatility
