from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.markets.instruments import FUTURES
from backend.markets.options.domain import OptionContract, StrategyLeg, Underlying
from backend.markets.options.ibkr_chain import normalize_quote
from backend.markets.options.portfolio import option_price
from backend.markets.options.strategies.economics import (
    aggregate_greeks,
    net_premium,
    payoff,
)


@pytest.mark.parametrize(
    ("symbol", "strike", "premium", "cash", "theta"),
    [
        ("ZC", "452", "5.25", "262.50", "-9"),
        ("ZW", "550", "5.25", "262.50", "-9"),
        ("ZS", "1050", "5.25", "262.50", "-9"),
        ("CL", "75", "0.0525", "52.50", "-1.8"),
        ("NG", "4", "0.0525", "525", "-18"),
        ("GC", "2600", "0.0525", "5.25", "-0.18"),
        ("SI", "31", "0.0525", "262.50", "-9"),
        ("SPY", "590", "0.0525", "5.25", "-0.18"),
    ],
)
def test_ibkr_model_and_strategy_cash_units(symbol, strike, premium, cash, theta):
    spec = FUTURES.get(symbol)
    strike, premium, cash, theta = map(Decimal, (strike, premium, cash, theta))
    contract = OptionContract(
        Underlying("future" if spec else "etf", f"{symbol}:202703" if spec else symbol),
        spec.exchange if spec else "OPRA",
        spec.options.monthly_class if spec else "SPY",
        date(2027, 2, 19),
        strike,
        "C",
        Decimal(spec.multiplier if spec else 100),
        "USD",
        "USD",
        "american",
        "physical",
        "USD",
        "one-underlying-futures-contract" if spec else "100-standard-shares",
        price_magnifier=Decimal(spec.price_magnifier if spec else 1),
    )
    quote = normalize_quote(
        contract,
        SimpleNamespace(
            raw={
                "bid": float(premium),
                "ask": float(premium),
                "modelGreeks": {
                    "optPrice": 0.0525,
                    "undPrice": float(strike / contract.price_magnifier),
                    "delta": 0.5,
                    "gamma": 3.19,
                    "theta": -0.0018,
                    "vega": 0.0035,
                },
            },
            captured_at=datetime(2027, 1, 5, tzinfo=UTC),
            last_tick_at=None,
        ),
    )
    assert quote.model_price == pytest.approx(float(premium))
    assert quote.underlying_price == pytest.approx(float(strike))
    assert quote.greeks.delta == 0.5
    assert quote.greeks.gamma == pytest.approx(3.19 / float(contract.price_magnifier))
    legs = (StrategyLeg(contract, Decimal(1)),)
    entry = net_premium(legs, (premium,))
    assert entry == -cash
    risk = payoff(legs, entry)
    assert risk.max_loss == cash
    assert risk.breakevens == (strike + premium,)
    exposures = aggregate_greeks(legs, {contract: quote})
    assert float(exposures.theta) == pytest.approx(float(theta))
    assert float(exposures.vega) == pytest.approx(0.0035 * float(contract.multiplier))


def test_option_mark_only_scales_model_fallback():
    model = {"model_opt_price": 0.0525}
    assert option_price(model, 100) == (5.25, "model")
    assert option_price(dict(model, bid=4.5, ask=5.5), 100) == (5.0, "mid")
    assert option_price(dict(model, last=6), 100) == (6, "last")
    assert option_price(dict(model, close=7), 100) == (7, "close")
