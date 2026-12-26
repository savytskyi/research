"""The volatility concepts in this repository. Never compare, mix or substitute across categories.

Every published volatility value carries one of these in a ``category`` field (``volatilityCategory`` in
camelCase payloads). Mirrored by ``VOLATILITY_CATEGORIES`` in frontend/src/lib/optionsVolatility.ts.
"""

# Our own model-free and ATM implied volatility from live IBKR CL futures-option quotes
# (options/volatility). The only input of the assessment's volatility regime.
MARKET_OPTIONS_IV = "market_options_iv"
# Third-party indices include Cboe OVX on USO ETF options and entitled CME CVOL or ICE Brent IV.
EXTERNAL_BENCHMARK = "external_benchmark"
# EIA STEO price-uncertainty bands: the options-implied volatility and threshold probabilities EIA
# publishes around NYMEX futures for its monthly outlook. Monthly horizon; not a daily market input.
FORECAST_UNCERTAINTY = "forecast_uncertainty"
# Historical (realized) volatility of one dated contract's settlements; not implied by options.
REALIZED = "realized"

CATEGORIES = (MARKET_OPTIONS_IV, EXTERNAL_BENCHMARK, FORECAST_UNCERTAINTY, REALIZED)

# Identifier of the retained historical OVX archive.
CANONICAL_OVX = "fred:ovx_daily"


def ovx_unavailable():
    """Status for the Cboe OVX index when a permitted live source is unavailable."""
    return dict(
        status="unavailable",
        category=EXTERNAL_BENCHMARK,
        detail="Cboe OVX requires an entitled source. FRED collection has ended.",
    )
