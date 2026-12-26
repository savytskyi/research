"""Listed contracts valid at an event instant. Pure functions over options.models.FutureContract.

Rules:
  * A contract is tradable until its actual IBKR last-trade moment (date + lastTradeTime + time
    zone; CL 14:30 New York), the same rule as /pricing. At the event instant M1 is the earliest
    delivery month still tradable and M2 the next one. Contracts are fixed at the event: reactions
    through the next-day settlement follow those contracts and never roll mid-window.
  * IBKR serves expired futures only for about two years, so the catalog can be incomplete at its
    old end. A missing month must never promote M2 to M1: the delivery month just before M1 must
    be in the catalog and already expired at T0 (proof that nothing in front is missing), CL months
    must be consecutive and M1 must lie front_offset_months after the event month; otherwise the
    event is refused.
  * IBKR returns no lastTradeTime / timeZoneId for EXPIRED futures (observed 2026-10-14: CLV6 and
    older are blank, live CLX6 reports 20:30 Europe/Ljubljana = 14:30 New York). Without a time
    the shared rule would keep the contract tradable until midnight, so the product's configured
    last_trade_time (New York) is used instead; IBKR's own time always wins when present.
  * Cracks use the HO/RB contract of the SAME delivery month as CL M1 (always listed; HO/RB
    expire after the CL of the same month), so the legs never mix delivery months around rolls.
"""

from backend.markets.pricing.ibkr_futures import (
    contract_code,
    expiry_moment,
    last_trade_day,
)

from .sessions import NEW_YORK, parse_clock, utc, wall


class SelectionError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def delivery(future):
    return str(future.contract_month or "")[:6]


def month_index(yyyymm):
    return int(yyyymm[:4]) * 12 + int(yyyymm[4:6]) - 1


def expiry_of(future, spec):
    """Last-trade moment (UTC): IBKR's date + time + zone, or the date + the product's New York time when IBKR
    omits the time (expired contracts)."""
    if str(future.last_trade_time or "").strip() or not spec.get("last_trade_time"):
        return expiry_moment(future)
    return wall(last_trade_day(future), parse_clock(spec["last_trade_time"]))


def tradable(futures, spec, at):
    """Contracts of one product still trading at ``at``, by delivery month (one per conId)."""
    at = utc(at)
    unique = {}
    for future in futures:
        if spec.get("trading_class") and future.trading_class != spec["trading_class"]:
            continue
        if len(delivery(future)) != 6 or not delivery(future).isdigit():
            continue
        try:
            if expiry_of(future, spec) > at:
                unique.setdefault(future.con_id, future)
        except ValueError:
            continue
    return sorted(
        unique.values(), key=lambda f: (delivery(f), expiry_of(f, spec), f.con_id)
    )


def leg(role, product, future, spec):
    return dict(
        role=role,
        product=product,
        con_id=future.con_id,
        local_symbol=future.local_symbol,
        contract_id=contract_code(product, future.contract_month),
        delivery_month=f"{delivery(future)[:4]}-{delivery(future)[4:]}",
        expires_at=expiry_of(future, spec).isoformat().replace("+00:00", "Z"),
    )


def select_legs(catalog, products, at):
    """{role: leg} for m1, m2 (CL) and ho, rb (same delivery month as m1, when listed).

    catalog: {product: [FutureContract]}. Raises SelectionError when CL M1/M2 cannot be identified
    with certainty; HO/RB are simply absent when their month is not in the catalog."""
    at = utc(at)
    spec = products["CL"]
    cl = tradable(catalog.get("CL", []), spec, at)
    if len(cl) < 2:
        raise SelectionError(
            "no_contracts",
            f"fewer than two CL contracts tradable at {at:%Y-%m-%d %H:%M}Z in the catalog",
        )
    m1, m2 = cl[0], cl[1]
    local_month = at.astimezone(NEW_YORK)
    event_month = local_month.year * 12 + local_month.month - 1
    offsets = spec.get("front_offset_months") or [1, 2]
    if not offsets[0] <= month_index(delivery(m1)) - event_month <= offsets[-1]:
        raise SelectionError(
            "catalog_gap",
            f"CL M1 candidate {m1.local_symbol} is not {offsets[0]}-{offsets[-1]} months after "
            f"the event month: the true front contract is missing from the catalog",
        )
    before = [
        f
        for f in catalog.get("CL", [])
        if month_index(delivery(f)) == month_index(delivery(m1)) - 1
        and (not spec.get("trading_class") or f.trading_class == spec["trading_class"])
    ]
    if not before or any(expiry_of(f, spec) > at for f in before):
        raise SelectionError(
            "catalog_gap",
            f"the contract before {m1.local_symbol} is not in the catalog: cannot prove "
            f"{m1.local_symbol} was the front month at {at:%Y-%m-%d %H:%M}Z",
        )
    if month_index(delivery(m2)) - month_index(delivery(m1)) != 1:
        raise SelectionError(
            "catalog_gap",
            f"CL months {m1.local_symbol} and {m2.local_symbol} are not consecutive",
        )
    legs = {"m1": leg("m1", "CL", m1, spec), "m2": leg("m2", "CL", m2, spec)}
    for role, product in (("ho", "HO"), ("rb", "RB")):
        if product not in products:
            continue
        match = [
            f
            for f in tradable(catalog.get(product, []), products[product], at)
            if delivery(f) == delivery(m1)
        ]
        if match:
            legs[role] = leg(role, product, match[0], products[product])
    return legs
