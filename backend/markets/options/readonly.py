"""Application-level read-only guard for every IBKR API session (market data and research only).

The account behind TWS is a LIVE brokerage account. ib_async's ``readonly=True`` only skips the
open-order requests at connect; it does not stop ``placeOrder``. This module therefore enforces
read-only locally, before anything reaches the socket:

1. ``require_readonly(settings)`` fails closed unless the configuration says ``readonly: true``
   (config/options.json ``ibkr.readonly``; ``IBKR_READONLY=0`` in the environment disables it and
   is refused). Client id 0 is refused too: it binds manual TWS orders (reqAutoOpenOrders).
2. The default ``harden(ib)`` replaces every order/account-writing method of the ib_async ``IB`` instance and
   its ``Client`` with a stub that raises ``ReadOnlyViolation``, and wraps ``Client.sendMsg`` (the
   single path of every API message after the version handshake) with an allowlist of outgoing
   message ids: market data, historical data, contract metadata and session setup. Anything else
   (orders, cancels, exercise, FA changes, positions, account, executions, ...) raises before it is
   serialized onto the wire.
3. ib_async requests positions unconditionally at connect; ``harden`` answers that locally with an
   empty list. Startup fetches are disabled.
4. The dedicated margin session also allows account summary reads and accepts a single-option
   What-If packet through a separate serialized-packet check. Its general wire path still blocks
   order messages.

TWS's own "Read-Only API" setting (Global Configuration > API > Settings) must also stay enabled; it
is verified manually on the TWS computer and is never changed from here (deploy/ibkr-direct.md).
"""

from copy import copy

from .domain import broker_number

# Outgoing API message ids (ib_async/client.py) a data collector may send.
ALLOWED_MESSAGES = {
    1: "reqMktData",
    2: "cancelMktData",
    9: "reqContractDetails",
    17: "reqManagedAccts",
    20: "reqHistoricalData",
    25: "cancelHistoricalData",
    49: "reqCurrentTime",
    59: "reqMarketDataType",
    71: "startApi",
    78: "reqSecDefOptParams",
    87: "reqHeadTimeStamp",
    90: "cancelHeadTimeStamp",
    91: "reqMarketRule",
}

# Named for clear errors; the message allowlist blocks them (and everything unlisted) regardless.
BLOCKED_IB_METHODS = (
    "placeOrder",
    "cancelOrder",
    "reqGlobalCancel",
    "whatIfOrder",
    "whatIfOrderAsync",
    "exerciseOptions",
    "replaceFA",
    "reqAutoOpenOrders",
    "bracketOrder",
    "oneCancelsAll",
    "reqOpenOrders",
    "reqAllOpenOrders",
    "reqCompletedOrders",
    "reqExecutions",
)
BLOCKED_CLIENT_METHODS = (
    "placeOrder",
    "cancelOrder",
    "reqGlobalCancel",
    "exerciseOptions",
    "replaceFA",
    "reqAutoOpenOrders",
    "reqIds",
    "reqOpenOrders",
    "reqAllOpenOrders",
    "reqCompletedOrders",
    "reqExecutions",
)
MARKER = "_oil_readonly_guard"


class ReadOnlyViolation(RuntimeError):
    """A request that is not market data, historical data or contract metadata was about to be sent."""


class ReadOnlyConfigError(RuntimeError):
    """The IBKR session is not configured read-only; no connection is opened."""


def require_readonly(settings):
    if settings.get("readonly") is not True:
        raise ReadOnlyConfigError(
            "IBKR connection refused: ibkr.readonly must be true (config/options.json; "
            f"IBKR_READONLY must not disable it), got {settings.get('readonly')!r}"
        )
    if int(settings.get("client_id", 0)) == 0:
        raise ReadOnlyConfigError(
            "IBKR connection refused: client id 0 binds manual TWS orders; use a nonzero id"
        )


def connect_options():
    """Keyword arguments for ``IB.connect``: read-only and no account/order startup fetches."""
    from ib_async.ib import StartupFetchNONE

    return dict(readonly=True, fetchFields=StartupFetchNONE)


def _blocked(name):
    def stub(*_args, **_kwargs):
        raise ReadOnlyViolation(
            f"{name} is blocked: this IBKR session is market-data/research only"
        )

    stub.__name__ = name
    return stub


def message_id(msg):
    head = msg.split("\0", 1)[0]
    try:
        return int(head)
    except ValueError:
        return None


def checked_option_preview(client, order_id, contract, order):
    """Serialize away from the socket and verify the actual What-If wire flag."""
    from ib_async import LimitOrder
    from ib_async.client import Client

    version = client.serverVersion()
    if not (
        157 <= version <= 178
        and contract.secType in ("OPT", "FOP")
        and type(contract.conId) is int
        and contract.conId > 0
        and type(order_id) is int
        and order_id >= 0
        and type(contract.strike) in (float, int)
        and broker_number(contract.strike) is not None
        and not contract.deltaNeutralContract
        and order.whatIf is True
        and order.transmit is True
        and order.action in ("BUY", "SELL")
        and order.orderType == "LMT"
        and order.account
        and order.account in client.getAccounts()
        and (quantity := broker_number(order.totalQuantity)) is not None
        and quantity > 0
        and quantity % 1 == 0
        and (price := broker_number(order.lmtPrice)) is not None
        and price > 0
    ):
        raise ReadOnlyViolation("IBKR preview wire guard refused the request")

    # Reject field injection and rebuild from the minimum approved order fields.
    strings = (
        contract.symbol,
        contract.lastTradeDateOrContractMonth,
        contract.right,
        contract.multiplier,
        contract.exchange,
        contract.primaryExchange,
        contract.currency,
        contract.localSymbol,
        contract.tradingClass,
        contract.secIdType,
        contract.secId,
        order.account,
    )
    if any(not isinstance(value, str) or "\0" in value for value in strings):
        raise ReadOnlyViolation(
            "IBKR preview contains an invalid contract or account field"
        )
    clean = LimitOrder(
        order.action,
        int(quantity),
        float(price),
        account=order.account,
        tif="DAY",
        openClose="O",
        whatIf=True,
        transmit=True,
    )
    messages = []
    serializer = copy(client)
    serializer.conn = None
    serializer.isConnected = lambda: True
    serializer.sendMsg = messages.append
    Client.placeOrder(serializer, order_id, contract, clean)
    if len(messages) == 1:
        fields = messages[0].split("\0")
        # Single options have a fixed legacy wire layout. Server 177 removed
        # faProfile, shifting the What-If flag by one position.
        index = 85 if version < 177 else 84
        if (
            len(fields) > index
            and fields[:3] == ["3", str(order_id), str(contract.conId)]
            and fields[16:19] == [clean.action, str(int(quantity)), "LMT"]
            and broker_number(fields[19]) == price
            and fields[23:25] == [clean.account, "O"]
            and fields[27] == fields[index] == "1"
        ):
            return messages[0]
    raise ReadOnlyViolation("IBKR preview wire layout could not be verified")


def harden(ib, *, allow_option_previews=False):
    """Install the guard on an ib_async ``IB`` instance before it connects. Idempotent; returns ``ib``."""
    if is_hardened(ib):
        return ib
    for name in BLOCKED_IB_METHODS:
        setattr(ib, name, _blocked(f"IB.{name}"))
    client = ib.client
    for name in BLOCKED_CLIENT_METHODS:
        setattr(client, name, _blocked(f"Client.{name}"))
    send = client.sendMsg
    allowed = ALLOWED_MESSAGES.keys()
    if allow_option_previews:
        # Account summary and its cancellation are read-only and used only by
        # the dedicated preview session to identify the margin currency.
        allowed = allowed | {62, 63}

        def checked_preview(order_id, contract, order):
            return send(checked_option_preview(client, order_id, contract, order))

        client.placeOrder = checked_preview

    def guarded_send(msg):
        if (
            msg is not None
        ):  # None: ib_async's throttle flushing messages already checked
            ident = message_id(msg)
            if ident not in allowed:
                raise ReadOnlyViolation(
                    f"IBKR API message {ident} blocked before transmission: only market data, "
                    "historical data and contract metadata requests are allowed"
                )
        return send(msg)

    client.sendMsg = guarded_send

    async def no_positions():
        return []

    ib.reqPositionsAsync = (
        no_positions  # ib_async asks for positions at every connect; never sent
    )
    setattr(ib, MARKER, True)
    return ib


def is_hardened(ib):
    return getattr(ib, MARKER, False) is True
