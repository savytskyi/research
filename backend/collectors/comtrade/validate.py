"""Validate committed source snapshots before Energy normalization."""

from backend.common.common import ROOT
from backend.collectors.comtrade.adapter import load

if __name__ == "__main__":
    for path in (ROOT / "data/clean/comtrade").glob("*.json"):
        list(load(path.read_bytes()))
    print("Comtrade committed snapshots validated")
