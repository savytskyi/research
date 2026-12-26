import argparse
from ._sync import sync_cftc


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--full", action="store_true")
    a = p.parse_args(argv)
    sync_cftc(full=a.full)


if __name__ == "__main__":
    raise SystemExit(main())
