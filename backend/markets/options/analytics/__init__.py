"""Options analytics over stored IBKR snapshots.

formulas.py  every formula (canonical IV, moneyness, OTM smile, changes, volume spike, gamma/delta exposure)
snapshots.py snapshot catalog and preset resolution (current / previous / 1W / 1M / target)
queries.py   DuckDB aggregation (chain, strike level, totals, contract history)
gamma.py     gamma/GEX: dealer scenarios, aggregation strike->expiry->future->total, walls
gamma_store.py / gamma_service.py  gamma snapshot rows, summary cache, gamma_profile / gamma_history
black76.py / gamma_profile.py       Black-76 Greeks; static-IV gamma profile over futures prices, zero levels
gamma_history.py / gamma_history_service.py  comparisons, contract/rank series, rolls, walls,
             contributions, term structure, heatmap, attribution
session.py   Session: one request's read connection + short derived-cache writes (options.duckdb)
service.py   OptionsAnalytics: chain, strikes, smile, movers, strike history, heatmap, term structure
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import AnalyticsSettings, OptionsAnalytics

__all__ = ["AnalyticsSettings", "OptionsAnalytics"]


def __getattr__(name):
    if name in __all__:
        from . import service

        return getattr(service, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
