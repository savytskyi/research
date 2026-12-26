"""
Slow tier: weekly/monthly and heavy jobs. Run weekly (and after monthly releases).

  collectors    JODI, EIA International, customs/petroleum trade backfill
  model         validation and model rebuild
  events        GFW (Saudi terminals), Copernicus, FIRMS, flare context (satellite)
  energy        World Bank, Energy Institute, Eurostat, UN Comtrade; full
                normalization of every catalog source
  offline       AIS prototype, infrastructure status, customs preparation, Russian
                seaborne evidence, publisher vintages, assessment

Frozen jobs (gfw_shipping) run only with --include-frozen.

    python -m scripts.sync_slow
    python -m scripts.sync_slow --eia-international-full-backfill

See docs/collectors.md. Exit codes: 0 ok, 1 a job failed, 75 another run holds a tier.
"""

from backend.orchestration.runner import cli
from backend.orchestration.tiers import SLOW


if __name__ == "__main__":
    raise SystemExit(cli(SLOW))
