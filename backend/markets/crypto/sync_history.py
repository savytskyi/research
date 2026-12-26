"""Fast-tier entry point for bounded public crypto backfill."""

import os


from backend.markets.crypto.history import main

if __name__ == "__main__":
    os.nice(10)
    raise SystemExit(main())
