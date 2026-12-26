"""Classification of the CL prompt curve from listed calendar spreads."""

import math

CURVE_RULES = dict(
    spreads=["CL1-CL2", "CL1-CL3", "CL1-CL6"],
    flat_band_pct_of_front_per_month=0.10,
    flat_band_usd_per_month_without_front=0.10,
    minimum_spreads=2,
    settlement_stale_after_days=5,
    live_stale_after_days=1,
    change_sessions={"1D": 1, "5D": 5, "20D": 20},
    important_change_usd={"1D": 0.25, "5D": 0.50, "20D": 1.00},
    steepening_window="5D",
    steepening_threshold_usd=0.25,
    percentile_lookback_days=1826,
    percentile_minimum_sessions=252,
    direction="backwardation = bullish prompt tightness, contango = bearish; flat/mixed = neutral",
)

CURVE_SPREADS = (
    ("cl1_cl2", "CL1 − CL2", 2),
    ("cl1_cl3", "CL1 − CL3", 3),
    ("cl1_cl6", "CL1 − CL6", 6),
)


def curve_structure(value, months, front):
    """Per-month slope against a flat band proportional to the front price."""
    if value is None or not math.isfinite(value):
        return None, None
    rules = CURVE_RULES
    slope = value / (months - 1)
    band = (
        rules["flat_band_pct_of_front_per_month"] / 100 * front
        if front is not None and math.isfinite(front) and front > 0
        else rules["flat_band_usd_per_month_without_front"]
    )
    return (
        "backwardation" if slope > band else "contango" if slope < -band else "flat"
    ), slope


def curve_regime(structures):
    """structures: {spread: structure}. Opposing spreads are 'mixed', never averaged."""
    values = [s for s in structures.values() if s]
    if len(values) < CURVE_RULES["minimum_spreads"]:
        return None
    back, contango = values.count("backwardation"), values.count("contango")
    if back and contango:
        return "mixed"
    return "backwardation" if back >= 2 else "contango" if contango >= 2 else "flat"
