"""Entry point for the dashboard's Equities scheduler registration."""

from backend.markets.equities.sync import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["scheduled"]))
