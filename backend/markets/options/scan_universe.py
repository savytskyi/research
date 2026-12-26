"""Resolve private ticker universes through the Research listing catalog."""

from collections import defaultdict

from backend.common.common import read_json

from .standard_equity import symbol_listing


def scan_universes(root, instruments):
    by_symbol = defaultdict(list)
    for row in instruments:
        by_symbol[row["symbol"].upper()].append(row["key"])
    settings = read_json(root / "config/options_scan_universes.local.json", {}) or {}
    groups = []
    for group_id, group in settings.items():
        keys, unresolved = [], []
        funds = set(group.get("etfs", ()))
        for symbol in dict.fromkeys(group["tickers"]):
            symbol = symbol.strip().upper()
            matched = by_symbol[symbol]
            if len(matched) == 1:
                keys.append(matched[0])
            elif not matched and (
                item := symbol_listing(
                    f"{'fund' if symbol in funds else 'symbol'}-us-{symbol.lower().replace(' ', '-').replace('.', '-')}"
                )
            ):
                keys.append(f"{item.kind}:{item.id}")
            else:
                unresolved.append(symbol)
        groups.append(
            dict(
                id=group_id, name=group["name"], instruments=keys, unresolved=unresolved
            )
        )
    return groups
