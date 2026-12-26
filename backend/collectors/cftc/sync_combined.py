"""CFTC Disaggregated Futures-and-Options Combined collector (NYMEX WTI, ICE WTI).

Writes cl_nymex_fo.csv / wti_ice_fo.csv beside, never into, the futures-only files.
ICE Brent combined rows come from the ICE file and are extracted by 42_brent_ice.py.
"""

import argparse

from ._sync import extract_combined_market, sync_cftc_combined


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)

    sync_cftc_combined(full=args.full)
    extract_combined_market("cl_nymex_fo")
    extract_combined_market("wti_ice_fo")


if __name__ == "__main__":
    raise SystemExit(main())
