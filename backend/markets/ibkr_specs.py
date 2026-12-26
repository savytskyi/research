"""Translate canonical futures roots into IBKR contract request fields."""

from .instruments import FUTURES

# IBKR symbol aliases for exchange roots.
_SYMBOLS = {"SR3": "SOFR3", "SO3": "SONIA.N"}


def future_identity(product):
    spec = FUTURES[product]
    return {
        "symbol": _SYMBOLS.get(product, product),
        "exchange": spec.exchange,
        "currency": spec.currency,
    }


def future_request(product):
    return {
        **future_identity(product),
        "trading_class": product,
        "multiplier": FUTURES[product].multiplier,
    }


def option_underlying_request(product):
    return {**future_identity(product), "future_trading_class": product}
