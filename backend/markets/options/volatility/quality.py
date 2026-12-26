"""Data-quality grading for one expiry's volatility result (pure).

quality: good | degraded | invalid. ``flags`` explain why; the UI shows values for good and
degraded results and an em dash for invalid ones.
"""

from dataclasses import dataclass

from .quotes import DELAYED, DELAYED_FROZEN, FROZEN, LIVE

GOOD, DEGRADED, INVALID = "good", "degraded", "invalid"
# Flags that downgrade an otherwise valid result.
DEGRADING = {
    "delayed",
    "frozen",
    "forward_fallback",
    "stale_quotes",
    "partial_chain",
    "near_expiry",
    "k0_put_only",
    "k0_call_only",
    "k0_unquoted",
    "underlying_moved",
    "unknown_feed",
}


@dataclass(frozen=True)
class QualityPolicy:
    min_dte_days: float = 2.0  # very short expiries: tiny T amplifies quote noise
    max_stale_share: float = 0.2  # stale share of quoted options before flagging
    max_underlying_move_pct: float = 1.0  # futures midpoint range during the snapshot

    @classmethod
    def from_config(cls, settings):
        return cls(**(settings or {}))


def feed_flags(market_data_types):
    """IBKR market data types of the accepted quotes: 1 live, 2 frozen, 3 delayed, 4 delayed-frozen."""
    types = {t for t, n in market_data_types.items() if n}
    flags = []
    if types & {DELAYED, DELAYED_FROZEN}:
        flags.append("delayed")
    if types & {FROZEN, DELAYED_FROZEN}:
        flags.append("frozen")
    if types and types <= {LIVE}:
        flags.append("live")
    if types - {LIVE, FROZEN, DELAYED, DELAYED_FROZEN}:
        flags.append("unknown_feed")
    return flags


def assess(
    result,
    *,
    forward_source,
    market_data_types,
    stale,
    quoted,
    dte,
    range_limited,
    underlying_move_pct,
    policy=QualityPolicy(),
):
    """Returns (quality, flags). ``result`` is a calculator.VarianceResult."""
    flags = feed_flags(market_data_types)
    if forward_source is None:
        flags.append("no_forward")
    elif forward_source != "midpoint":
        flags.append("forward_fallback")
    if quoted + stale and stale / (quoted + stale) > policy.max_stale_share:
        flags.append("stale_quotes")
    # A wing still quoted at the last retrieved strike only matters when the strike filter,
    # not the exchange listing, cut the chain.
    if range_limited and (result.truncated_low or result.truncated_high):
        flags.append("partial_chain")
    if dte is not None and dte < policy.min_dte_days:
        flags.append("near_expiry")
    if (
        underlying_move_pct is not None
        and underlying_move_pct > policy.max_underlying_move_pct
    ):
        flags.append("underlying_moved")
    flags.extend(w for w in result.warnings if w not in flags)
    if result.status == "insufficient_strikes":
        flags.append("insufficient_strikes")
    elif result.status != "ok":
        flags.append("calculation_invalid")
    if result.status != "ok" or forward_source is None:
        return INVALID, flags
    return (DEGRADED if DEGRADING & set(flags) else GOOD), flags
