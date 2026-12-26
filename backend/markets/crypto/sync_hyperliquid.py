"""Dashboard collector entry point for hyperliquid."""

from backend.markets.crypto.sync import main

if __name__ == "__main__":
    raise SystemExit(main("hyperliquid"))
