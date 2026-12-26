"""Existing benchmark datasets shared with other dashboard sections."""

import json


def shared_daily(root):
    path = root / "config/equities.json"
    return json.loads(path.read_text()).get("shared_daily", {}) if path.exists() else {}


def shared_closes(root, symbol):
    # This producer publishes total-return closes, with no OHLC fields.
    from backend.markets.pricing.equity_history import read_snapshot

    snapshot = read_snapshot(root, symbol) or {}
    return [
        dict(date=row["date"], close=row["close"], provider="ibkr", volume=None)
        for row in snapshot.get("bars", [])
        if row.get("close") is not None
    ]
