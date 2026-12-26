"""Public level-one and minute-candle WebSocket messages."""

from .model import bar, dec, iso_ms, liquidation

URLS = {
    "binance-spot": "wss://stream.binance.com/ws",
    "binance-usd": "wss://fstream.binance.com/market/ws",
    "binance-book": "wss://fstream.binance.com/public/ws",
    "binance-coin": "wss://dstream.binance.com/ws",
    "kraken-trades": "wss://futures.kraken.com/ws/v1",
    "kraken-spot": "wss://ws.kraken.com/v2",
    "kraken-perp": "wss://uws.kraken.com/v2/public",
    "hyperliquid": "wss://api.hyperliquid.xyz/ws",
}


def belongs(route, item):
    if not route.startswith(item.exchange):
        return False
    if item.exchange == "binance":
        if item.market == "spot":
            return route == "binance-spot"
        if item.inverse:
            return route == "binance-coin"
        return route in ("binance-usd", "binance-book")
    if route == "kraken-trades":
        return item.market == "perp"
    return item.exchange == "hyperliquid" or route.endswith(item.market)


def subscriptions(route, symbols, taker_symbols=(), mark_symbols=()):
    if route.startswith("binance"):
        channels = {
            "binance-spot": ("kline_1m", "bookTicker"),
            "binance-usd": ("kline_1m", "forceOrder"),
            "binance-book": ("bookTicker",),
            "binance-coin": ("kline_1m", "bookTicker", "forceOrder"),
        }[route]
        streams = [
            f"{symbol.lower()}@{channel}" for symbol in symbols for channel in channels
        ]
        if route == "binance-usd":
            streams.extend(f"{symbol.lower()}@markPrice@1s" for symbol in mark_symbols)
        for offset in range(0, len(streams), 200):
            yield dict(
                method="SUBSCRIBE", params=streams[offset : offset + 200], id=1 + offset
            )
    elif route == "kraken-trades":
        for offset in range(0, len(symbols), 50):
            yield dict(
                event="subscribe",
                feed="trade",
                product_ids=symbols[offset : offset + 50],
            )
        yield dict(event="subscribe", feed="heartbeat")
    elif route.startswith("kraken"):
        derivatives = route == "kraken-perp"
        asset = {"asset_class": "derivatives"} if derivatives else {}
        ticker = {} if derivatives else {"event_trigger": "bbo"}
        yield dict(
            method="subscribe",
            params=dict(channel="ohlc", symbol=symbols, interval=1, **asset),
        )
        yield dict(
            method="subscribe",
            params=dict(channel="ticker", symbol=symbols, **ticker, **asset),
        )
    else:
        for symbol in mark_symbols:
            yield dict(
                method="subscribe",
                subscription=dict(type="activeAssetCtx", coin=symbol),
            )
        for symbol in symbols:
            yield dict(method="subscribe", subscription=dict(type="bbo", coin=symbol))
            yield dict(
                method="subscribe",
                subscription=dict(type="candle", coin=symbol, interval="1m"),
            )
        for symbol in taker_symbols:
            yield dict(
                method="subscribe", subscription=dict(type="trades", coin=symbol)
            )


def updates(route, packet, received):
    """Yield (native symbol, kind, event time, payload)."""
    if route.startswith("binance"):
        if packet.get("e") == "markPriceUpdate":
            yield (
                packet["s"],
                "mark",
                packet["E"],
                (packet["p"], packet.get("r") or None),
            )
        elif packet.get("e") == "forceOrder":
            order = packet["o"]
            if order["X"] == "FILLED":
                identity = f"{order['T']}:{order['S']}:{order['ap']}:{order['z']}"
                event = liquidation(
                    identity, order["T"], order["S"].lower(), order["ap"], order["z"]
                )
                yield order["s"], "liquidation", event.time_ms, event
        elif "k" in packet:
            data = packet["k"]
            candle = bar(data["t"], *(data[key] for key in ("o", "h", "l", "c", "v")))
            yield packet["s"], "candle", packet["E"], (candle, data["x"])
        elif "b" in packet and "a" in packet:
            yield (
                packet["s"],
                "quote",
                packet.get("E", received),
                (packet["b"], packet["a"]),
            )
        return
    if route == "kraken-trades":
        feed = packet.get("feed")
        if feed not in ("trade", "trade_snapshot"):
            return
        for row in packet["trades"] if feed == "trade_snapshot" else [packet]:
            if row.get("type") == "liquidation":
                event = liquidation(
                    row["uid"],
                    row["time"],
                    row["side"].lower(),
                    row["price"],
                    row["qty"],
                )
                yield packet["product_id"], "liquidation", event.time_ms, event
        return
    channel = packet.get("channel")
    if route.startswith("kraken"):
        if channel == "ohlc":
            event = iso_ms(packet["timestamp"]) if packet.get("timestamp") else received
            for row in packet["data"]:
                candle = bar(
                    iso_ms(row["interval_begin"]),
                    *(row[key] for key in ("open", "high", "low", "close", "volume")),
                )
                yield row["symbol"], "candle", event, (candle, False)
        elif channel == "ticker":
            for row in packet["data"]:
                event = iso_ms(row["timestamp"]) if row.get("timestamp") else received
                yield row["symbol"], "quote", event, (row.get("bid"), row.get("ask"))
                yield (
                    row["symbol"],
                    "ticker",
                    event,
                    dict(
                        price=row.get("last"),
                        return24h=row.get("change_pct"),
                        volume24h=row.get("volume"),
                        funding=row.get("relative_funding_rate"),
                        openInterest=row.get("open_interest"),
                    ),
                )
    elif channel == "activeAssetCtx":
        row = packet["data"]
        ctx = row["ctx"]
        # The stream has no exchange timestamp. Use receipt time for live freshness.
        yield row["coin"], "mark", received, (ctx["markPx"], ctx.get("funding"))
    elif channel == "trades":
        for row in packet["data"]:
            side = {"B": "buy", "A": "sell"}.get(row["side"])
            quantity = dec(row["sz"])
            if side and quantity is not None and quantity > 0:
                yield (
                    row["coin"],
                    "taker_trade",
                    row["time"],
                    (row["tid"], side, quantity),
                )
    elif channel == "bbo":
        row = packet["data"]
        yield (
            row["coin"],
            "quote",
            row["time"],
            tuple(level["px"] if level else None for level in row["bbo"]),
        )
    elif channel == "candle":
        data = packet["data"]
        for row in data if isinstance(data, list) else [data]:
            candle = bar(row["t"], *(row[key] for key in ("o", "h", "l", "c", "v")))
            yield row["s"], "candle", received, (candle, False)
