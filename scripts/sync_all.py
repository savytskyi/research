"""
Full refresh: every tier (fast + daily + slow) in one pass. Takes hours.

For routine use prefer the tiers (see docs/collectors.md):
  python -m scripts.sync_fast     intraday, trading-critical, minutes
  python -m scripts.sync_daily    once a day
  python -m scripts.sync_slow     weekly / after monthly releases

This command runs the union of the three tier definitions in
orchestration/tiers.py with a single validation/model rebuild, a single full
energy normalization and a single assessment, so its order is: options,
collectors, validation and model, fast/event sources, offline stages. Frozen
jobs run only with --include-frozen. It holds every tier lock, so a tier
started meanwhile exits with code 75 instead of running the same collectors twice.

Offline modes (no fetching):
  --prepare-oil-market   audit and prepare the daily assessment from local files
  --rebuild-energy       rebuild the energy presentation from retained observations

Individual scripts remain runnable manually.
"""

from backend.orchestration.runner import cli
from backend.orchestration.tiers import ALL
from backend.common.paths import ROOT


def offline_modes(parser):
    parser.add_argument(
        "--prepare-oil-market",
        action="store_true",
        help="Audit and prepare the daily assessment from existing normalized files without fetching",
    )
    parser.add_argument(
        "--rebuild-energy",
        action="store_true",
        help="Rebuild energy presentation from retained observations without fetching",
    )

    def handle(args):
        if args.prepare_oil_market:
            from backend.analytics.assessment.prepare import prepare

            result = prepare(ROOT)
            print(
                f"Oil assessment {result['as_of']}: {result['overall']['direction']} "
                f"({result['overall']['confidence']} confidence); existing local datasets only"
            )
            return 0
        if args.rebuild_energy:
            from backend.markets.energy.sync import rebuild_presentation

            result = rebuild_presentation(ROOT)
            print(
                f"Published energy generation {result.get('generation')}: {result.get('derived')} series derived, "
                f"{result.get('changed')} changed, from committed observations; no source fetches"
            )
            return 0
        return None

    return handle


def main(argv=None):
    return cli(ALL, argv, extra=offline_modes)


if __name__ == "__main__":
    code = main()
    if code:
        raise SystemExit(code)
