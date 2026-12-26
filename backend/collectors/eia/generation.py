"""Refresh Lower 48 hourly gas-fired electricity generation."""

from backend.collectors.eia.hourly import DATASET

from .sync_all_eia import main


if __name__ == "__main__":
    raise SystemExit(main([DATASET]))
