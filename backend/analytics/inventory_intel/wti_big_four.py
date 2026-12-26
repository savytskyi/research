"""WTI price vs U.S. Big Four inventories (monthly scatter) on Market Pulse.

Inputs, nothing collected again:
* Big Four weekly ending stocks: the us_detail charts ``big4_incl_spr`` / ``big4_ex_spr`` (us_detail.combine), each
  week carrying its WPSR release instant (events database, else the Wednesday 10:30 ET rule).
* WTI price: EIA Cushing spot RWTC (lib/spot_prices.py, $/bbl, daily). Listed CL1 history is far too short for 2015+.

Monthly alignment (point in time): one observation per completed calendar month since ``start``. The price is the
month's last spot session with a value; the inventory is the newest week whose WPSR release instant is at or before
that session's settlement (14:30 ET), so a price is never paired with stocks not yet published. The newest priced
session (normally in the current, incomplete month) is matched the same way and shown as the latest point; it is not
part of the fitted sample.

Model: ln(price) = a + b * stocks (billion bbl), ordinary least squares, i.e. price = exp(a) * exp(b * stocks).
It is monotone and never turns upward at the edges (a quadratic can), so it stays stable just outside the sample.
A month whose price is not positive cannot enter the log fit; it is kept, plotted and listed, never dropped silently.
Residual outliers (|standardised log residual| > outlier_z) are flagged, not removed. Fitted prices are a description
of the 2015+ co-movement ("historical inventory-implied price"), not a fair value and not a forecast.

Look-ahead: the plotted curve is fitted on every completed month, so its value at a past month uses later data
(in-sample). Comparisons over time therefore use real-time values: each month from the ``realtime_min_months``-th on is
compared with the same model fitted only on the months before it (expanding window). The latest point is never in the
fit, so its curve value is already real time. The latest residual's percentile ranks it among those real-time
residuals; monthly residuals are strongly autocorrelated, so the rank comes with the lag-1 autocorrelation and the
implied effective sample size, and is withheld below ``percentile_min_effective_n``. Nothing here tests whether the
residual predicts later prices.
"""

from bisect import bisect_right
from datetime import date, datetime, time
import math

from backend.common.stats import midpoint_percentile

from .data import NEW_YORK, parse_instant
from . import us_detail

KB_PER_BILLION = 1_000_000


def settlement(day):
    """The spot session's settlement instant (WTI spot is assessed at the NYMEX 14:30 ET settlement)."""
    return datetime.combine(date.fromisoformat(day), time(14, 30), NEW_YORK)


class Known:
    """Weekly stocks indexed by release instant: which week was the newest published at a given moment."""

    def __init__(self, points):
        rows = sorted(
            (parse_instant(p.released_at), p.period, p) for p in points if p.released_at
        )
        self.instants = [r[0] for r in rows]
        self.points = [r[2] for r in rows]

    def at(self, instant):
        i = bisect_right(self.instants, instant)
        if not i:
            return None
        # Release instants follow week order, but take the newest week released so far in case one was delayed.
        return max(self.points[max(0, i - 3) : i], key=lambda p: p.period)


def month_end_sessions(prices, start_month):
    """{YYYY-MM: (date, price)}: the last session with a value in each month from start_month."""
    out = {}
    for day in sorted(prices):
        if day[:7] >= start_month and prices[day] is not None:
            out[day[:7]] = (day, prices[day])
    return out


def pair(day, price, known):
    p = known.at(settlement(day))
    if p is None:
        return None
    return dict(
        price_date=day,
        price=price,
        week_ending=p.period,
        released_at=p.released_at,
        stocks=p.value / KB_PER_BILLION,
        stocks_kb=p.value,
        lag_days=(date.fromisoformat(day) - date.fromisoformat(p.period)).days,
    )


def observations(prices, points, start_month):
    """(monthly, latest): completed months before the newest priced session's month, and that newest session."""
    known = Known(points)
    priced = sorted(d for d, v in prices.items() if v is not None)
    if not priced:
        return [], None
    current = priced[-1][:7]
    monthly = []
    for month, (day, price) in sorted(month_end_sessions(prices, start_month).items()):
        if month >= current:
            continue
        row = pair(day, price, known)
        if row:
            monthly.append(dict(row, month=month))
    latest = pair(priced[-1], prices[priced[-1]], known)
    return monthly, latest and dict(latest, month=current)


def fit(rows, outlier_z):
    """Exponential fit on positive prices. Returns None below 3 usable months."""
    used = [r for r in rows if r["price"] > 0]
    n = len(used)
    if n < 3:
        return None
    xs = [r["stocks"] for r in used]
    ys = [math.log(r["price"]) for r in used]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    log_res = [y - (a + b * x) for x, y in zip(xs, ys)]
    sd = math.sqrt(sum(e * e for e in log_res) / (n - 2)) if n > 2 else 0.0
    se_b = sd / math.sqrt(sxx)
    prices = [r["price"] for r in used]
    mp = sum(prices) / n
    fitted = [math.exp(a + b * x) for x in xs]
    sst = sum((p - mp) ** 2 for p in prices)
    r2 = 1 - sum((p - f) ** 2 for p, f in zip(prices, fitted)) / sst if sst else None
    sst_log = sum((y - my) ** 2 for y in ys)
    r2_log = 1 - sum(e * e for e in log_res) / sst_log if sst_log else None
    outliers = [
        dict(month=r["month"], price=r["price"], stocks=r["stocks"], z=e / sd)
        for r, e in zip(used, log_res)
        if sd and abs(e / sd) > outlier_z
    ]
    return dict(
        a=a,
        b=b,
        b_se=se_b,
        n=n,
        r2=r2,
        r2_log=r2_log,
        log_residual_sd=sd,
        pct_per_100mb=(math.exp(b * 0.1) - 1) * 100,
        x_min=min(xs),
        x_max=max(xs),
        outliers=outliers,
        excluded=[
            dict(
                month=r["month"],
                price=r["price"],
                reason="price not positive: no logarithm",
            )
            for r in rows
            if r["price"] <= 0
        ],
    )


def predict(model, stocks):
    return math.exp(model["a"] + model["b"] * stocks)


def curve(model, lo, hi, steps=60):
    return [
        dict(stocks=x, price=predict(model, x))
        for x in (lo + (hi - lo) * i / steps for i in range(steps + 1))
    ]


def residual_pct(price, model_price):
    return (price / model_price - 1) * 100


def realtime(monthly, min_months, outlier_z):
    """Expanding-window residuals: month i against the fit on months 0..i-1 (no later data). Sets rt_* on each row
    from the min_months-th month on (None before) and returns a summary, or None when no month qualifies."""
    slopes = []
    for i, row in enumerate(monthly):
        model = fit(monthly[:i], outlier_z) if i >= min_months else None
        if model is None:
            row.update(rt_model=None, rt_residual=None, rt_residual_pct=None)
            continue
        value = predict(model, row["stocks"])
        row.update(
            rt_model=value,
            rt_residual=row["price"] - value,
            rt_residual_pct=residual_pct(row["price"], value),
        )
        slopes.append((row["month"], model["b"]))
    if not slopes:
        return None
    return dict(
        min_months=min_months,
        n=len(slopes),
        start=slopes[0][0],
        end=slopes[-1][0],
        b_min=min(b for _, b in slopes),
        b_max=max(b for _, b in slopes),
    )


def autocorrelation(values):
    n = len(values)
    if n < 3:
        return None
    mean = sum(values) / n
    denom = sum((v - mean) ** 2 for v in values)
    return (
        sum((values[i] - mean) * (values[i - 1] - mean) for i in range(1, n)) / denom
        if denom
        else None
    )


def percentile(value, history, min_effective_n):
    """Mid-rank percentile of `value` among `history` (real-time residual %), with the autocorrelation caveat.
    Effective n = n (1 - rho) / (1 + rho) for an AR(1)-like series (rho floored at 0)."""
    n = len(history)
    if not n:
        return dict(
            value=None,
            n=0,
            lag1_autocorrelation=None,
            effective_n=None,
            meaningful=False,
            reason="no real-time residuals yet",
        )
    rho = autocorrelation(history)
    r = max(rho or 0.0, 0.0)
    effective_n = n * (1 - r) / (1 + r)
    meaningful = effective_n >= min_effective_n
    return dict(
        value=midpoint_percentile(value, history) if meaningful else None,
        n=n,
        lag1_autocorrelation=rho,
        effective_n=effective_n,
        min_effective_n=min_effective_n,
        meaningful=meaningful,
        reason=None
        if meaningful
        else f"about {effective_n:.0f} effectively independent months, fewer than {min_effective_n}",
    )


def variant(chart, points, prices, cfg):
    monthly, latest = observations(prices, points, cfg["start_month"])
    model = fit(monthly, cfg["outlier_z"])
    if model is None:
        return dict(
            id=chart["id"],
            title=chart["title"],
            formula=chart["formula"],
            includes_spr=chart["includes_spr"],
            available=False,
            reason="fewer than 3 months with a positive price and published stocks",
        )
    for r in monthly:
        r["model"] = predict(
            model, r["stocks"]
        )  # in-sample: the full-sample curve, fitted with later months too
        r["residual"] = r["price"] - r["model"]
    rt = realtime(monthly, cfg["realtime_min_months"], cfg["outlier_z"])
    if latest:
        # The fit covers every completed month and never the latest one, so this is the real-time value too.
        latest["model"] = predict(model, latest["stocks"])
        latest["residual"] = latest["price"] - latest["model"]
        latest["residual_pct"] = residual_pct(latest["price"], latest["model"])
        latest["percentile"] = percentile(
            latest["residual_pct"],
            [r["rt_residual_pct"] for r in monthly if r["rt_residual_pct"] is not None],
            cfg["percentile_min_effective_n"],
        )
        latest["in_sample_range"] = model["x_min"] <= latest["stocks"] <= model["x_max"]
        newest = max(points, key=lambda p: p.period)
        if newest.period > latest["week_ending"]:
            latest["newer_week"] = dict(
                week_ending=newest.period,
                released_at=newest.released_at,
                stocks=newest.value / KB_PER_BILLION,
            )
    lo = min(model["x_min"], latest["stocks"] if latest else model["x_min"])
    hi = max(model["x_max"], latest["stocks"] if latest else model["x_max"])
    return dict(
        id=chart["id"],
        title=chart["title"],
        formula=chart["formula"],
        includes_spr=chart["includes_spr"],
        available=True,
        model=model,
        monthly=monthly,
        latest=latest,
        curve=curve(model, lo, hi),
        realtime=rt,
        start=monthly[0]["month"] if monthly else None,
        end=monthly[-1]["month"] if monthly else None,
        lag_days=dict(
            min=min(r["lag_days"] for r in monthly),
            max=max(r["lag_days"] for r in monthly),
        )
        if monthly
        else None,
    )


def build(load, prices, cfg, release_recorded=lambda period: True):
    """`load(series_id)` -> SeriesData (us_detail inputs); `prices` {date: $/bbl | None} (RWTC)."""
    wcfg = cfg["wti_big_four"]
    detail = cfg["us_detail"]
    us_detail.validate(detail)
    charts = {c["id"]: c for c in detail["charts"]}
    series_cfg = detail["series"]
    first_week = f"{int(wcfg['start_month'][:4]) - 1}-12-01"
    variants = []
    for cid in wcfg["charts"]:
        chart = charts[cid]
        keys = chart["add"] + chart.get("subtract", [])
        info = dict(
            id=cid,
            title=chart["title"],
            formula=us_detail.formula(chart, series_cfg),
            includes_spr=us_detail.spr_count(chart, series_cfg) == 1,
        )
        loaded = {k: load(series_cfg[k]["id"]) for k in keys}
        absent = [
            series_cfg[k]["id"] for k in keys if not loaded[k] or not loaded[k].points
        ]
        if absent:
            variants.append(
                dict(
                    info,
                    available=False,
                    reason=f"not in the energy catalog: {', '.join(absent)}",
                )
            )
            continue
        components = [(1, loaded[k]) for k in chart["add"]] + [
            (-1, loaded[k]) for k in chart.get("subtract", [])
        ]
        points, missing = us_detail.combine(components, first_week)
        points = [p for p in points if p.period >= first_week]
        out = variant(info, points, prices, wcfg)
        out["missing_weeks"] = missing
        out["release_basis"] = dict(
            recorded=sum(1 for p in points if release_recorded(p.period)),
            rule=sum(1 for p in points if not release_recorded(p.period)),
        )
        variants.append(out)
    priced = [
        d for d, v in prices.items() if v is not None and d[:7] >= wcfg["start_month"]
    ]
    non_positive = [
        dict(date=d, price=v)
        for d, v in sorted(prices.items())
        if v is not None and v <= 0 and d[:7] >= wcfg["start_month"]
    ]
    return dict(
        variants=variants,
        start_month=wcfg["start_month"],
        outlier_z=wcfg["outlier_z"],
        descriptive=True,
        realtime_min_months=wcfg["realtime_min_months"],
        percentile_min_effective_n=wcfg["percentile_min_effective_n"],
        price=dict(
            series_id="RWTC",
            label="EIA WTI Cushing spot (FOB)",
            unit="$/bbl",
            start=min(priced) if priced else None,
            end=max(priced) if priced else None,
            sessions=len(priced),
            missing_sessions=sum(
                1
                for d, v in prices.items()
                if v is None and d[:7] >= wcfg["start_month"]
            ),
            non_positive=non_positive,
            source_url="https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D",
        ),
    )
