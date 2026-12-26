"""Dashboard collector entry point for binance."""

from backend.markets.crypto.sync import main

if __name__ == "__main__":
    raise SystemExit(main("binance"))
