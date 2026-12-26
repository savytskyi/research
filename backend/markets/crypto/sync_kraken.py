"""Dashboard collector entry point for kraken."""

from backend.markets.crypto.sync import main

if __name__ == "__main__":
    raise SystemExit(main("kraken"))
