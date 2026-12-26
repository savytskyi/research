from backend.common.common import ROOT
from backend.collectors.world_bank.adapter import load
from backend.collectors.world_bank.indicators import INDICATORS

if __name__ == "__main__":
    for indicator in INDICATORS:
        list(load((ROOT / f"data/clean/world_bank/{indicator}.json").read_text()))
    print("World Bank snapshots validated")
