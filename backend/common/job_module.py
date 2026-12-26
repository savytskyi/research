"""Resolve stable collection-step IDs to Python modules.

Run history, retry state and source configuration use the original IDs.
"""

import re

_JOB_PACKAGES = {
    "agriculture": "backend.markets.agriculture",
    "api_weekly": "backend.collectors.api_weekly",
    "asian_oil": "backend.collectors.asian_oil",
    "asof": "backend.analytics.asof",
    "assessment": "backend.analytics.assessment",
    "aviation": "backend.collectors.aviation",
    "cftc": "backend.collectors.cftc",
    "comtrade": "backend.collectors.comtrade",
    "crypto": "backend.markets.crypto",
    "eia": "backend.collectors.eia",
    "energy": "backend.markets.energy",
    "energy_institute": "backend.collectors.energy_institute",
    "entsog": "backend.collectors.entsog",
    "equities": "backend.markets.equities",
    "eurostat": "backend.collectors.eurostat",
    "events": "backend.analytics.events",
    "fast": "backend.collectors.monitoring",
    "gacc": "backend.collectors.gacc",
    "gie": "backend.collectors.gie",
    "gulf": "backend.collectors.gulf",
    "inventory_hedger": "backend.analytics.inventory_hedger",
    "inventory_intel": "backend.analytics.inventory_intel",
    "jodi": "backend.collectors.jodi",
    "lib": "backend.common",
    "macro_market": "backend.markets.macro_market",
    "market_context": "backend.analytics.market_context",
    "market_depth": "backend.markets.market_depth",
    "market_intelligence": "backend.analytics.market_intelligence",
    "market_signals": "backend.analytics.market_signals",
    "market_structure": "backend.analytics.market_structure",
    "metals": "backend.markets.metals",
    "mysteel": "backend.collectors.mysteel",
    "official_inventories": "backend.collectors.official_inventories",
    "official_production": "backend.collectors.official_production",
    "opec": "backend.collectors.opec",
    "options": "backend.markets.options",
    "orchestration": "backend.orchestration",
    "petroleum_trade": "backend.collectors.petroleum_trade",
    "pipeline": "backend.analytics.pipeline",
    "positioning_model": "backend.analytics.positioning_model",
    "positioning_research": "backend.analytics.positioning_research",
    "pricing": "backend.markets.pricing",
    "quantlab": "backend.analytics.quantlab",
    "recovery": "backend.recovery",
    "rigs": "backend.collectors.rigs",
    "risk_intel": "backend.analytics.risk_intel",
    "russian_seaborne": "backend.analytics.russian_seaborne",
    "steo": "backend.collectors.steo",
    "storage": "backend.storage",
    "supply_demand": "backend.analytics.supply_demand",
    "tanker_activity": "backend.analytics.tanker_activity",
    "trade_mirror": "backend.analytics.trade_mirror",
    "trading_signals": "backend.analytics.trading_signals",
    "weather": "backend.collectors.weather",
    "world_bank": "backend.collectors.world_bank",
}


# These legacy step IDs still identify independent subprocesses and status rows.
_INVENTORIES = frozenset({"australia", "canada", "japan", "uk"})
_SATELLITE = frozenset({"firms", "gdacs", "flare_context"})
_JODI_EXTRACTIONS = frozenset(
    {
        "crude_production",
        "crude_exports",
        "crude_imports",
        "crude_closing_stocks",
        "crude_stock_change",
        "crude_refinery_intake",
        "total_products_demand",
        "total_products_closing_stocks",
        "jet_kerosene_demand",
    }
)


def job_entrypoint(step_id):
    """Return the module and fixed arguments for a registered step."""
    if step_id.startswith("backend."):
        return step_id, ()
    package, separator, script = step_id.partition("/")
    if not separator:
        return "scripts." + package.removesuffix(".py"), ()
    filename = re.sub(r"^\d+_", "", script.removesuffix(".py"))
    module = _JOB_PACKAGES[package]
    if package == "official_inventories":
        source = filename.removesuffix("_validate")
        if source in _INVENTORIES:
            args = (
                (source, "--validate-only")
                if filename.endswith("_validate")
                else (source,)
            )
            return f"{module}.sync", args
    if package == "fast":
        action, _, source = filename.partition("_")
        if action in {"collect", "validate"} and source in _SATELLITE:
            args = (source, "--validate-only") if action == "validate" else (source,)
            return f"{module}.satellite_evidence", args
    if package == "jodi" and filename in _JODI_EXTRACTIONS:
        return f"{module}.extract_series", (filename,)
    return f"{module}.{filename.replace('/', '.')}", ()


def job_module(step_id):
    """Return the module for a registered step (for entry point discovery)."""
    return job_entrypoint(step_id)[0]


def job_command(python, step_id, *args):
    module, fixed_args = job_entrypoint(step_id)
    return [python, "-m", module, *fixed_args, *args]
