"""Calendar-aware metrics. Missing history stays missing, with no interpolation."""

from datetime import date, timedelta
import statistics


def metrics(rows, key):
    points = {date.fromisoformat(r["period"]): float(r[key]) for r in rows}
    if not points:
        return None
    latest = max(points)
    value = points[latest]

    def change(days, percent=True):
        previous = points.get(latest - timedelta(days=days))
        return (
            ((value / previous - 1) * 100 if percent else value - previous)
            if previous
            else None
        )

    def percentile(values):
        return sum(v < value for v in values) / len(values) * 100

    history = list(points.values())
    # Require a year's span and at least 48 observations for distribution metrics.
    sufficient = len(history) >= 48 and (latest - min(points)).days >= 357
    seasonal = [
        v
        for d, v in points.items()
        if 1 <= latest.isocalendar().year - d.isocalendar().year <= 5
        and d.isocalendar().week == latest.isocalendar().week
    ]
    average = statistics.mean(seasonal) if len(seasonal) >= 2 else None
    result = dict(
        date=latest.isoformat(),
        current=value,
        wow_change=change(7, False),
        wow_pct=change(7),
        change_4w_pct=change(28),
        yoy_pct=change(364),
        historical_percentile=percentile(history) if sufficient else None,
        zscore=(value - statistics.mean(history)) / statistics.stdev(history)
        if sufficient and statistics.stdev(history)
        else None,
        seasonal_average=average,
        seasonal_deviation=value - average if average is not None else None,
        seasonal_deviation_pct=(value / average - 1) * 100 if average else None,
        observations=len(history),
        earliest=min(points).isoformat(),
        seasonal_years=len(seasonal),
    )
    for years in (5, 10):
        window = {
            d: v
            for d, v in points.items()
            if d >= latest - timedelta(days=years * 365.25)
        }
        complete = (
            len(window) >= years * 48
            and (latest - min(window)).days >= years * 365 - 14
        )
        result[f"percentile_{years}y"] = (
            percentile(list(window.values())) if complete else None
        )
    return result


def snapshot(rows):
    result = {
        p: metrics(rows, f"{p}_inventory_tonnes")
        for p in ("gasoline", "diesel", "combined")
    }
    # Do not turn weekly changes into outright crude-price predictions.
    pair = [result["gasoline"], result["diesel"]]
    tight = all(
        p
        and p["historical_percentile"] is not None
        and p["historical_percentile"] <= 25
        and p["change_4w_pct"] is not None
        and p["change_4w_pct"] < 0
        and p["seasonal_deviation"] is not None
        and p["seasonal_deviation"] < 0
        for p in pair
    )
    loose = all(
        p
        and p["historical_percentile"] is not None
        and p["historical_percentile"] >= 75
        and p["change_4w_pct"] is not None
        and p["change_4w_pct"] > 0
        and p["seasonal_deviation"] is not None
        and p["seasonal_deviation"] > 0
        for p in pair
    )
    result["interpretation"] = (
        "Tighter product-market balance: both products are low versus history and seasonality, with falling four-week inventories."
        if tight
        else "Looser product-market balance: both products are high versus history and seasonality, with rising four-week inventories."
        if loose
        else "No confirmed product-market tightness signal: history, seasonality and both product trends must agree."
    ) + " This is product-market context, not an outright crude-price forecast."
    return result
