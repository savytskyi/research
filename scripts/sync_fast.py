"""
Trading-critical tier: safe to run intraday; expected to take minutes (see the run summary).

  options       IBKR options history snapshot + gamma + implied volatility, inside the configured
                schedule windows only (sync_options.py --job snapshot --if-due; skipped if TWS is closed)
  collectors    EIA weekly, EIA spot/futures/cracks (pricing), CPC/TSA context,
                CFTC/ICE COT, Baker Hughes rigs
  model         validation, monthly model, features, latest + current trading snapshot
  events        NGA maritime warnings, GDACS disaster alerts
  energy        NOAA weather, Gulf of Mexico offshore disruptions; normalizes the
                tier's catalog sources only
  offline       infrastructure status, market context, oil market assessment

    python -m scripts.sync_fast                 # run
    python -m scripts.sync_fast --list          # show jobs only
    python -m scripts.sync_fast --skip-options  # without IBKR

See docs/collectors.md. Exit codes: 0 ok, 1 a job failed, 75 another run holds this tier.
"""

from backend.orchestration.runner import cli
from backend.orchestration.tiers import FAST


if __name__ == "__main__":
    raise SystemExit(cli(FAST))
