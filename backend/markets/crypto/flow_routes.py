"""Which sockets carry which trades and books, and the messages that subscribe to them."""

from collections import defaultdict
from .catalog import FLOW_IDS
from .order_book import DEPTH
from . import spot_venues
from .streams import URLS as CORE_URLS

KRAKEN_SPOT_BOOK_ROUTES = ("kraken-spot", "kraken-spot-book-2", "kraken-spot-book-3")

# An event on one of these sockets shows that every quiet book on it is current too.
PROGRESS_ROUTES = ("binance-spot", *KRAKEN_SPOT_BOOK_ROUTES)

# A stream this far behind cannot catch up while the market is busy. A new connection
# starts from a current snapshot and loses seconds where a backlog loses minutes.
LAG_RECONNECT_ROUTES = (*PROGRESS_ROUTES, "kraken-perp")

TIMED_BOOK_ROUTES = {
    "binance-spot",
    "binance-book",
    "binance-coin",
    "hyperliquid",
    "kraken-perp",
    *KRAKEN_SPOT_BOOK_ROUTES,
    *spot_venues.SOCKETS,
}

KRAKEN_SPOT_TRADE_ROUTE = "kraken-spot-trades"

# Kraken does not send missed perpetual trades again after a reconnect. On a socket of
# their own they survive the reconnects of the lagging book stream.
KRAKEN_PERP_TRADE_ROUTE = "kraken-perp-trades"

KRAKEN_SPOT_ROUTES = (*KRAKEN_SPOT_BOOK_ROUTES, KRAKEN_SPOT_TRADE_ROUTE)

URLS = {
    **CORE_URLS,
    **spot_venues.SOCKETS,
    **dict.fromkeys(KRAKEN_SPOT_ROUTES, CORE_URLS["kraken-spot"]),
    KRAKEN_PERP_TRADE_ROUTE: CORE_URLS["kraken-perp"],
}

# Hyperliquid's fast book has five levels twice a second. The full book has
# twenty levels and arrives about every 18 seconds.
FAST_DEPTH = 5

ROUTES = (
    "binance-spot",
    "binance-usd",
    "binance-book",
    "binance-coin",
    *KRAKEN_SPOT_ROUTES,
    "kraken-perp",
    KRAKEN_PERP_TRADE_ROUTE,
    "hyperliquid",
    *spot_venues.SOCKETS,
)


def on_route(route, item, trades, book):
    if not route.startswith(item.exchange):
        return False, False
    if item.exchange == "binance":
        if item.market == "spot" or item.inverse:
            matches = route == (
                "binance-spot" if item.market == "spot" else "binance-coin"
            )
            return matches and trades, matches and book
        return route == "binance-usd" and trades, route == "binance-book" and book
    if item.exchange == "kraken":
        if item.market == "perp":
            return (
                route == KRAKEN_PERP_TRADE_ROUTE and trades,
                route == "kraken-perp" and book,
            )
        return route.endswith(item.market) and trades, route.endswith(
            item.market
        ) and book
    if route in spot_venues.SOCKETS:
        return False, book
    return trades, book


def channels_for(route, items, depths=None):
    """Every exchange channel a route needs, in subscription order."""
    depths = depths or {}
    channels = []
    for symbol, (_, trades, book) in items.items():
        if route.startswith("binance"):
            name = symbol.lower()
            if trades:
                kind = "trade" if route == "binance-spot" else "aggTrade"
                channels.append((f"{name}@{kind}",))
            if book:
                channels.append((f"{name}@depth@100ms",))
        elif route.startswith("kraken"):
            if trades:
                channels.append(("trade", None, symbol))
            if book:
                channels.append(("book", depths.get(symbol, DEPTH), symbol))
        elif route in spot_venues.SOCKETS:
            channels.append((symbol,))
        else:
            if trades:
                channels.append(("trades", False, symbol))
            if book:
                channels.append(("l2Book", False, symbol))
                if symbol in depths:
                    channels.append(("l2Book", True, symbol))
    return channels


def channel_requests(route, channels, *, subscribe=True):
    """Exchange messages which add or remove channels on an open socket."""
    if not channels:
        return
    method = "subscribe" if subscribe else "unsubscribe"
    if route.startswith("binance"):
        yield dict(method=method.upper(), params=[name for (name,) in channels], id=1)
    elif route.startswith("kraken"):
        groups = {}
        for channel, depth, symbol in channels:
            groups.setdefault((channel, depth), []).append(symbol)
        for (channel, depth), symbols in sorted(
            groups.items(), key=lambda group: group[0][0] != "trade"
        ):
            params = dict(channel=channel, symbol=symbols)
            if subscribe:
                params["snapshot"] = True
            if route.startswith("kraken-perp"):
                params["asset_class"] = "derivatives"
            if depth is not None:
                params["depth"] = depth
            yield dict(method=method, params=params)
    else:
        for kind, fast, symbol in channels:
            subscription = dict(type=kind, coin=symbol)
            if fast:
                subscription["fast"] = True
            yield dict(method=method, subscription=subscription)


def requests_for(route, items, depths=None):
    if route in spot_venues.SOCKETS:
        yield from spot_venues.subscribe(route, items)
    else:
        yield from channel_requests(route, channels_for(route, items, depths))


def feed_terms(item):
    """Listing fields which decide how its book is read. Others may change freely."""
    return item.id, item.specs.get("tickSize"), item.specs.get("quantityDecimals")


def subscription_changes(route, before, after):
    """Messages that move an open socket to a new plan, or None if it must reconnect.

    Both plans are ``(items, depths)``. A listing whose book stays subscribed must
    keep its depth, so a delta can never be applied to a book of another depth.
    """
    if route in spot_venues.SOCKETS:
        return None
    (old, old_depths), (new, new_depths) = before, after
    for symbol in old.keys() & new.keys():
        if feed_terms(old[symbol][0]) != feed_terms(new[symbol][0]):
            return None
        resized = old_depths.get(symbol) != new_depths.get(symbol)
        if route != "hyperliquid" and resized and old[symbol][2] and new[symbol][2]:
            return None
    prior, wanted = (channels_for(route, *plan) for plan in (before, after))
    removed = [channel for channel in prior if channel not in set(wanted)]
    added = [channel for channel in wanted if channel not in set(prior)]
    return [
        *channel_requests(route, removed, subscribe=False),
        *channel_requests(route, added),
    ]


def dropped_feeds(before, after):
    """The trades and books which the new plan no longer collects."""
    dropped = {}
    for symbol, (item, trades, book) in before.items():
        _, keep_trades, keep_book = after.get(symbol, (item, False, False))
        lost = trades and not keep_trades, book and not keep_book
        if any(lost):
            dropped[symbol] = (item, *lost)
    return dropped


def regular_flow_items(listings, settings):
    by_id = {}
    counts = defaultdict(int)
    for item in sorted(listings, key=lambda item: (item.id not in FLOW_IDS, item.id)):
        if not item.active:
            continue
        flags = settings.get(item.id, {})
        default = item.id in FLOW_IDS
        trades, book = flags.get("trades", default), flags.get("book", default)
        if (trades or book) and counts[item.exchange] < 24:
            counts[item.exchange] += 1
            by_id[item.id] = (item, trades, book)

    return by_id
