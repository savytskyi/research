"""The public execution model. Plugins can register others."""

import math

from ..signals.model import ExecutionModel, Param

DEFAULT = "execution.bar_price"


def to_tick(price, tick, side):
    """Round to a tradable price against the order: up for a buy, down for a sell."""
    if not tick:
        return price
    steps = price / tick
    nearest = round(steps)
    if abs(steps - nearest) > 1e-6:
        nearest = math.ceil(steps) if side > 0 else math.floor(steps)
    # The product of a step count and a decimal tick is not the decimal price itself.
    return round(nearest * tick, 10)


def bar_price(history, order):
    """The triggering bar price. Market and stop orders pay slippage, limits do not."""
    if order.kind == "limit":
        return order.price
    tick = order.terms.tick or 0.0
    slip = order.params["slippage_ticks"] * tick
    slip += abs(order.price) * order.params["slippage_bps"] / 10_000
    return to_tick(order.price + order.side * slip, tick, order.side)


def register(registry):
    registry.execution(
        ExecutionModel(
            id=DEFAULT,
            description="Fills the whole order at the bar price plus fixed slippage",
            price=bar_price,
            params=(
                Param("slippage_ticks", 0.0, "Ticks per fill", minimum=0, maximum=1000),
                Param("slippage_bps", 0.0, "Basis points per fill", minimum=0, maximum=1000),
            ),
        )
    )  # fmt: skip
