"""Which collector process owns each exchange feed."""

from .spot_venues import SOCKETS

# Raise this when the exchange between the collector and its workers changes. The
# collector outlives deployments, so a restarted worker can be newer than its parent.
PROTOCOL = 1
PROTOCOL_MISMATCH = 78  # EX_CONFIG

# Kraken's spot and perpetual books each carry hundreds of messages per second.
WORKERS = ("binance", "kraken-spot", "kraken-perp", "hyperliquid", "spot-venues")


def owner(instrument):
    """The worker for a listing ID such as ``kraken:spot:XBTUSDT``."""
    exchange, _, rest = instrument.partition(":")
    if exchange == "kraken":
        return "kraken-spot" if rest.startswith("spot:") else "kraken-perp"
    return "spot-venues" if exchange in SOCKETS else exchange


def route_owner(route):
    if route in SOCKETS:
        return "spot-venues"
    if route.startswith("kraken-spot"):
        return "kraken-spot"
    if route.startswith("kraken"):
        return "kraken-perp"
    return route.partition("-")[0]


def worker_exchange(worker):
    """The exchange whose database and catalogs the worker uses, if it has one."""
    return None if worker == "spot-venues" else worker.partition("-")[0]
