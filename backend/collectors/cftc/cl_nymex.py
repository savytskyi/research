from ._sync import extract_market


def main():
    extract_market("cl_nymex")
    # ICE WTI comes from the same CFTC disaggregated file; the Market Pulse positioning chart reads this derived history.
    extract_market("wti_ice")


if __name__ == "__main__":
    main()
