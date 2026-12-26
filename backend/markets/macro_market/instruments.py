"""Shared cross-asset instrument definitions for macro event studies and return series."""

from datetime import time
from zoneinfo import ZoneInfo

MARKETS = {
    "cl_m1": ("WTI crude (CL)", "CL", "USD/bbl", time(14, 30)),
    "ng_m1": ("Natural gas (NG)", "NG", "USD/MMBtu", time(14, 30)),
    "gc_m1": ("Gold (GC)", "GC", "USD/troy oz", time(13, 30)),
    "si_m1": ("Silver (SI)", "SI", "USD/troy oz", time(13, 25)),
    "btc": ("Bitcoin (Binance BTC/USDT)", "binance:spot:BTCUSDT", "USDT", None),
    "eth": ("Ethereum (Binance ETH/USDT)", "binance:spot:ETHUSDT", "USDT", None),
    "btc_usd": ("Bitcoin (Kraken BTC/USD)", "kraken:spot:XXBTZUSD", "USD", None),
    "eth_usd": ("Ethereum (Kraken ETH/USD)", "kraken:spot:XETHZUSD", "USD", None),
}
EQUITIES = {
    "spy": ("S&P 500 ETF (SPY)", "SPY"),
    "qqq": ("Nasdaq-100 ETF (QQQ)", "QQQ"),
    "ief": ("7–10 year Treasury ETF (IEF)", "IEF"),
    "tlt": ("20+ year Treasury ETF (TLT)", "TLT"),
}
FX = {
    "eurusd": ("EUR/USD", "DEXUSEU", "USD/EUR"),
    "usdjpy": ("USD/JPY", "DEXJPUS", "JPY/USD"),
    "gbpusd": ("GBP/USD", "DEXUSUK", "USD/GBP"),
    "usdcad": ("USD/CAD", "DEXCAUS", "CAD/USD"),
    "usdchf": ("USD/CHF", "DEXSZUS", "CHF/USD"),
    "audusd": ("AUD/USD", "DEXUSAL", "USD/AUD"),
}
INSTRUMENTS = {
    name: dict(label=label, unit=unit, outright=True)
    for name, (label, _, unit, _) in MARKETS.items()
}
INSTRUMENTS.update(
    {
        name: dict(label=label, unit="USD", outright=True)
        for name, (label, _) in EQUITIES.items()
    }
)
INSTRUMENTS.update(
    {
        name: dict(label=label + " (Fed noon rate)", unit=unit, outright=True)
        for name, (label, _, unit) in FX.items()
    }
)
NEW_YORK = ZoneInfo("America/New_York")
