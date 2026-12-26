"""Normalize Binance market order filters into instrument metadata."""

from decimal import Decimal as D
from math import lcm

ZERO = D(0)


def common_step(a, b):
    places = min(a.as_tuple().exponent, b.as_tuple().exponent)
    return D(lcm(int(a.scaleb(-places)), int(b.scaleb(-places)))).scaleb(places)


def binance_rules(filters, spot):
    lot = [
        row for kind, row in filters.items() if kind in {"LOT_SIZE", "MARKET_LOT_SIZE"}
    ]
    steps = [D(row["stepSize"]) for row in lot if D(row["stepSize"]) > 0]
    if not steps:
        return {}
    step = steps[0]
    for extra in steps[1:]:
        step = common_step(step, extra)
    minima = [D(row["minQty"]) for row in lot]
    maxima = [D(row["maxQty"]) for row in lot if D(row["maxQty"]) > 0]
    minimum = filters.get("MIN_NOTIONAL", {})
    bounded = filters.get("NOTIONAL", {})
    min_notional = [ZERO]
    if minimum and (not spot or minimum.get("applyToMarket")):
        min_notional.append(D(minimum.get("minNotional") or minimum["notional"]))
    if bounded.get("applyMinToMarket"):
        min_notional.append(D(bounded["minNotional"]))
    return dict(
        marketOrderStep=str(step),
        minimumQuantity=str(max(minima)),
        maximumQuantity=str(min(maxima)) if maxima else None,
        minimumNotional=str(max(min_notional)),
        maximumNotional=bounded.get("maxNotional")
        if bounded.get("applyMaxToMarket")
        else None,
        marketOrderRules=True,
    )
