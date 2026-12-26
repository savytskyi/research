"""
Daily tier: slower daily sources. Run once a day (e.g. early morning UTC).

  collectors    EIA petroleum detail, STEO, official production, Asian/China sources
                (NBS, PPAC, METI, ...), OPEC, Mysteel, GACC, release-date audit
  model         validation and model rebuild from the latest inputs
  events        PortWatch (Saudi + global), official maritime notices, Aramco news
  energy        national inventories (Canada, UK, Japan, Australia), aviation,
                ENTSOG, GIE; normalizes everything except slow-tier catalog sources
  offline       infrastructure status, Russian seaborne evidence, assessment

    python -m scripts.sync_daily
    python -m scripts.sync_daily --asian-oil-full-backfill

See docs/collectors.md. Exit codes: 0 ok, 1 a job failed, 75 another run holds this tier.
"""

from backend.orchestration.runner import cli
from backend.orchestration.tiers import DAILY


if __name__ == "__main__":
    raise SystemExit(cli(DAILY))
