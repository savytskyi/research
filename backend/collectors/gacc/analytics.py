"""Calendar-aware monthly trade analytics; no interpolation or crude-price score."""

import calendar
from datetime import date
import statistics
from backend.collectors.gacc.parser import latest_input_date

CONVERSION_SOURCE = "https://unstats.un.org/unsd/energy/yearbook/conversion.htm"
# Physical Barrel column, NOT the source's annualized Barrels/day column.
BARRELS_PER_TONNE = dict(
    CRUDE_OIL=7.32,
    GASOLINE=8.50,
    DIESEL=7.23,
    JET_FUEL=7.77,
    FUEL_OIL=6.91,
    LPG=11.65,
    NAPHTHA=8.74,
)


def kbd(tonnes, product, period):
    factor = BARRELS_PER_TONNE.get(product)
    if factor is None or tonnes is None:
        return None
    d = date.fromisoformat(period)
    return tonnes * factor / calendar.monthrange(d.year, d.month)[1] / 1000


def month_offset(period, offset):
    d = date.fromisoformat(period)
    year, month = divmod(d.year * 12 + d.month - 1 + offset, 12)
    return f"{year:04d}-{month + 1:02d}-01"


def metrics(rows):
    points = {r["period"]: float(r["value"]) for r in rows}
    if not points:
        return None
    latest = max(points)
    value = points[latest]

    def previous(n):
        return points.get(month_offset(latest, -n))

    def change(n):
        old = previous(n)
        return (value - old) / abs(old) * 100 if old else None

    history = [v for d, v in points.items() if d < latest]
    seasonal = [v for d, v in points.items() if d < latest and d[5:7] == latest[5:7]]

    def percentile(values):
        return 100 * sum(v < value for v in values) / len(values)

    sufficient = len(history) >= 24
    result = dict(
        date=latest,
        current=value,
        previous=previous(1),
        mom_pct=change(1),
        yoy_pct=change(12),
        change_3m_pct=change(3),
        change_3m=value - previous(3) if previous(3) is not None else None,
        historical_percentile=percentile(history) if sufficient else None,
        seasonal_percentile=percentile(seasonal) if len(seasonal) >= 3 else None,
        seasonal_average=statistics.mean(seasonal) if len(seasonal) >= 3 else None,
        zscore=(value - statistics.mean(history)) / statistics.stdev(history)
        if sufficient and statistics.stdev(history)
        else None,
        observations=len(points),
        earliest=min(points),
        missing_months=[
            month_offset(min(points), i)
            for i in range(
                (int(latest[:4]) - int(min(points)[:4])) * 12
                + int(latest[5:7])
                - int(min(points)[5:7])
                + 1
            )
            if month_offset(min(points), i) not in points
        ],
    )
    for n in (3, 6, 12):
        window = [points.get(month_offset(latest, -i)) for i in range(n)]
        result[f"average_{n}m"] = (
            statistics.mean(window) if all(v is not None for v in window) else None
        )
    return result


def derive(rows):
    derived = []
    indexed = {(r["product"], r["direction"], r["period"]): r for r in rows}
    for r in rows:
        value = kbd(r["value"], r["product"], r["period"])
        if value is not None:
            derived.append(
                dict(
                    r,
                    series=r["series"] + "_KBD",
                    value=value,
                    units="kb/d",
                    canonical_unit="kb/d",
                    derivation="tonnes_to_kbd",
                    input_derivation=r["derivation"],
                    input_series=r["series"],
                    barrels_per_tonne=BARRELS_PER_TONNE[r["product"]],
                    conversion_source=CONVERSION_SOURCE,
                )
            )
        if r["direction"] == "exports":
            other = indexed.get((r["product"], "imports", r["period"]))
            if other:
                net = dict(
                    r,
                    series=f"CHINA_{r['product']}_NET_EXPORTS",
                    value=r["value"] - other["value"],
                    direction="net_exports",
                    derivation="exports_minus_imports",
                    import_source_url=other["source_url"],
                    export_value=r["value"],
                    import_value=other["value"],
                    input_derivation=r["derivation"],
                    import_derivation=other["derivation"],
                    import_published_at=other.get("published_at"),
                    available_date=latest_input_date(
                        r.get("available_date"), other.get("available_date")
                    ),
                )
                derived.append(net)
    return derived


def snapshot(rows):
    derived = derive(rows)
    series = {}
    for r in rows + derived:
        series.setdefault(r["series"], []).append(r)
    return {key: metrics(values) for key, values in sorted(series.items())}
