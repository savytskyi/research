"""Public spot catalogs and L2 protocol normalization for optional spot providers."""

from .http import PublicApi
from .model import Instrument, iso_ms
from .order_book import BookGap, level

SOCKETS = {
    "coinbase": "wss://ws-feed.exchange.coinbase.com",
    "bitstamp": "wss://ws.bitstamp.net",
    "okx": "wss://ws.okx.com/ws/v5/public",
}
CATALOGS = {
    "coinbase": "https://api.exchange.coinbase.com/products?type=spot",
    "bitstamp": "https://www.bitstamp.net/api/v2/markets/",
    "okx": "https://openapi.okx.com/api/v5/public/instruments?instType=SPOT",
}


class SpotCatalog(PublicApi):
    def __init__(self, session):
        super().__init__(session, {"public": 1})


def catalog_rows(venue, client, discover):
    if not discover:
        return None, {}
    payload = client.query(CATALOGS[venue])
    if venue == "okx":
        if payload["code"] != "0":
            raise ValueError("OKX instrument request failed")
        payload = payload["data"]
    if not isinstance(payload, list):
        raise ValueError(f"Invalid {venue} catalog")
    return [item for row in payload if (item := instrument(venue, row)) is not None], {}


def instrument(venue, row):
    if venue == "coinbase":
        base, quote, symbol = row["base_currency"], row["quote_currency"], row["id"]
        status = row["status"]
        # Coinbase can route USDC to the USD order book. Keep only the actual book.
        if row.get("alias_to") or row.get("alias"):
            status = "aliased"
        specs = dict(
            quantityStep=row["base_increment"],
            tickSize=row.get("quote_increment"),
            minimumNotional=row.get("min_market_funds"),
            marketOrders=status == "online"
            and not any(
                row.get(flag)
                for flag in (
                    "post_only",
                    "limit_only",
                    "cancel_only",
                    "auction_mode",
                    "trading_disabled",
                )
            ),
        )
        ws = symbol
    elif venue == "bitstamp":
        if row["market_type"] != "SPOT":
            return None
        base, quote, symbol = (
            row["base_currency"],
            row["counter_currency"],
            row["market_symbol"],
        )
        status = (
            "trading"
            if row["trading"] == "Enabled" and row.get("matching") != "Disabled"
            else "disabled"
        )
        specs = dict(
            quantityDecimals=int(row["base_decimals"]),
            minimumQuantity=row.get("minimum_order_amount"),
            maximumQuantity=row.get("maximum_order_amount"),
            minimumNotional=row.get("minimum_order_value"),
            maximumNotional=row.get("maximum_order_value"),
            marketOrders=status == "trading",
        )
        ws = f"order_book_{symbol}"
    else:
        if row["instType"] != "SPOT":
            return None
        base, quote, symbol = row["baseCcy"], row["quoteCcy"], row["instId"]
        status = "trading" if row["state"] == "live" else row["state"]
        specs = dict(
            quantityStep=row["lotSz"],
            tickSize=row.get("tickSz"),
            minimumQuantity=row["minSz"],
            maximumQuantity=row.get("maxLmtSz"),
            marketOrders=status == "trading",
        )
        ws = symbol
    specs["marketOrderRules"] = True
    return Instrument(
        venue,
        "spot",
        symbol,
        base,
        quote,
        base,
        status=status,
        ws_symbol=ws,
        specs=specs,
    )


def subscribe(venue, items):
    if venue == "coinbase":
        yield dict(
            type="subscribe",
            product_ids=list(items),
            channels=["level2_batch", "heartbeat"],
        )
    elif venue == "bitstamp":
        for channel in items:
            yield dict(event="bts:subscribe", data=dict(channel=channel))
    else:
        yield dict(
            op="subscribe",
            args=[dict(channel="books", instId=symbol) for symbol in items],
        )


def messages(venue, packet):
    kind = packet.get("type") if venue == "coinbase" else packet.get("event")
    if kind in {"error", "notice", "bts:error", "bts:request_reconnect"}:
        raise BookGap(f"{venue} requested reconnect or failed subscription")
    if venue == "coinbase":
        if kind in {"snapshot", "l2update"}:
            yield packet["product_id"], kind == "snapshot", packet
    elif venue == "bitstamp":
        if kind == "data":
            yield packet["channel"], True, packet["data"]
    elif kind == "subscribe":
        return
    elif packet.get("arg", {}).get("channel") == "books":
        action = packet["action"]
        if action not in {"snapshot", "update"}:
            raise BookGap("Unexpected OKX depth action")
        for row in packet["data"]:
            yield packet["arg"]["instId"], action == "snapshot", row


def apply(venue, state, snapshot, row):
    event = None
    if not snapshot and not state.initialized:
        raise BookGap(f"{venue} update before snapshot")
    if venue == "coinbase" and not snapshot:
        bids, asks = [], []
        for side, price, quantity in row["changes"]:
            if side not in ("buy", "sell"):
                raise BookGap("Unexpected Coinbase depth side")
            (bids if side == "buy" else asks).append(level(price, quantity))
        event = iso_ms(row["time"])
    else:
        bids, asks = (
            [level(*entry[:2]) for entry in row[side]] for side in ("bids", "asks")
        )
    if venue == "bitstamp":
        micros = int(row["microtimestamp"])
        if state.sequence is not None and micros < state.sequence:
            return False, None
        state.sequence = micros
        event = micros // 1000
    if venue == "okx":
        prior, sequence = int(row["prevSeqId"]), int(row["seqId"])
        if (
            sequence < 0
            or (snapshot and prior != -1)
            or (
                not snapshot
                and (prior != state.sequence or (prior == sequence and (bids or asks)))
            )
        ):
            raise BookGap("OKX sequence gap")
        state.sequence = sequence
        event = int(row["ts"])
    state.apply(bids, asks, snapshot=snapshot)
    return True, event
