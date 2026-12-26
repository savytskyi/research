"""Project paths shared by Python entry points."""

import os
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
# Existing installs use the checkout as their runtime root. A separate root can
# hold data, state, logs, reports, config and .env independently of the source.
ROOT = Path(os.environ.get("SR_RUNTIME_ROOT") or CHECKOUT).expanduser().resolve()
