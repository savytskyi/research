# fmt: off
"""Event-reaction subsystem: IBKR intraday futures bars around event-database events.

  sessions   CME trading dates, settlement and session-end instants (New York wall time -> UTC)
  contracts  listed CL/HO/RB contracts valid at an instant (no continuous symbols, no look-ahead)
  bars       local bar cache (fundamentals.duckdb; formerly data/event_reactions/bars.sqlite3) and the IBKR pacing guard
  history    IBKR historical-bar collection through options.ibkr.IbkrGateway
  compute    pure reaction maths from cached bars (synchronized spreads and cracks)
  store      reaction tables in the event database, independent of the raw bars
  study      filtered aggregate statistics with minimum-sample warnings
  cli        python -m backend.analytics.events.reactions.cli fetch | compute | status | study
"""
# fmt: on

import json
from pathlib import Path
from backend.common.paths import ROOT
from backend.markets.ibkr_specs import future_identity


def load_config(root=ROOT):
    config = json.loads((Path(root) / "config/event_reactions.json").read_text())
    config["products"] = {
        product: {**future_identity(product), "trading_class": product, **settings}
        for product, settings in config["products"].items()
    }
    return config
