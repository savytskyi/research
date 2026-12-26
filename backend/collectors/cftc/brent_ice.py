import argparse

from ._sync import extract_combined_market, extract_market, sync_ice_cot


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)

    sync_ice_cot(full=args.full)
    extract_market("brent_ice")
    # The ICE file also carries the futures-and-options combined rows; they go to their own
    # derived file (config/cftc_combined_markets.json) and are never added to brent_ice.
    extract_combined_market("brent_ice_fo")


if __name__ == "__main__":
    raise SystemExit(main())
