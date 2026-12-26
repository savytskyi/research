import argparse
from ._sync import sync_jodi


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--full", action="store_true")
    args = p.parse_args(argv)
    sync_jodi("secondary", full=args.full)


if __name__ == "__main__":
    raise SystemExit(main())
