"""Fixed CL options tests with matched controls and a chronological holdout."""

from collections import Counter
from datetime import date, timedelta
from math import floor, log

import numpy as np

from backend.analytics.positioning_research.stats import holm, independent_count
from backend.markets.options.analytics import expected_move
from backend.markets.options.volatility.pipeline import parse_time

from backend.markets.pricing.bar_editions import day_cutoff

from . import options_data, validation

MIN_DISJOINT = 20
MIN_TRAIN = 20
HIGH_IV = 0.35
REGIMES = ("all", "lower", "higher")
FEATURES = ("gamma", "vanna", "charm", "combined")
METRICS = (
    "wall_touch",
    "wall_touch_distance",
    "flip_touch",
    "flip_close_beyond",
    "flip_followthrough",
    "move_rmse_calibration",
    "move_range_coverage",
    "move_qlike",
    *FEATURES,
)


def roundness(level):
    cents = round(level * 100) % 100
    return 0 if cents == 0 else 1 if cents == 50 else 2


def match_level(target, start, controls, *, match_roundness=True):
    """Interpolate the touch rate between closer and farther same-side controls."""
    if target is None or abs(target - start) < 0.01:
        return None
    candidates = [
        level
        for level in controls
        if (level - start) * (target - start) > 0
        and (not match_roundness or roundness(level) == roundness(target))
        and abs(level - target) <= (1.5 if match_roundness else 0.5)
    ]
    lower = max((x for x in candidates if x < target), default=None)
    upper = min((x for x in candidates if x > target), default=None)
    if lower is None or upper is None:
        return None
    return lower, upper, (upper - target) / (upper - lower)


def touch(level, bars):
    # A range that traded entirely beyond the level after a gap does not count.
    return any(lo <= level <= hi for _, hi, lo, _, _ in bars)


def levels(record, target, controls, *, match_roundness=True):
    bars = record["bars"]
    op, terminal = bars[0][0], bars[-1][3]
    spot = record["spot"]
    if target is None or (target - op) * (target - spot) <= 0:
        return None
    controls = [level for level in controls if (level - spot) * (target - spot) > 0]
    match = match_level(target, op, controls, match_roundness=match_roundness)
    if not match:
        return None
    lower, upper, weight = match
    hits = tuple(touch(x, bars) for x in (target, lower, upper))
    side = 1 if target > op else -1
    beyond = tuple(side * (terminal - x) > 0 for x in (target, lower, upper))
    return dict(
        touch=(int(hits[0]), weight * hits[1] + (1 - weight) * hits[2]),
        close_beyond=(
            int(hits[0] and beyond[0]),
            weight * (hits[1] and beyond[1]) + (1 - weight) * (hits[2] and beyond[2]),
        ),
        followthrough=(int(beyond[0]), weight * beyond[1] + (1 - weight) * beyond[2])
        if all(hits)
        else None,
    )


def observed(record):
    if not record.get("bars") or "spot" not in record:
        return {}
    bars = record["bars"]
    op, close = bars[0][0], bars[-1][3]
    h, iv, rv = record["horizon"], record["iv"], record["rv"]
    strike_rows = sorted(record["strikes"], key=lambda row: (-row[1], row[0]))
    wall, wall_distance = None, None
    if len(strike_rows) >= 4 and strike_rows[0][1] > 0:
        wall_strike = strike_rows[0][0]
        controls = [x for x, _ in strike_rows[max(1, len(strike_rows) // 4) :]]
        wall = levels(record, wall_strike, controls)
        wall_distance = levels(record, wall_strike, controls, match_roundness=False)
    flip = record["flip"]
    flip_result = None
    if flip and record["crossings"] == 1:
        # Ordinary quarter-dollar-shifted levels retain the proxy's cent-grid roundness class.
        flip_controls = [round(flip + shift / 4, 2) for shift in range(-6, 7) if shift]
        if strike_rows:
            flip_controls = [x for x in flip_controls if x != strike_rows[0][0]]
        flip_result = levels(record, flip, flip_controls)
    pairs = {
        "wall_touch": wall["touch"] if wall else None,
        "wall_touch_distance": wall_distance["touch"] if wall_distance else None,
        **{
            f"flip_{key}": flip_result[key] if flip_result else None
            for key in ("touch", "close_beyond", "followthrough")
        },
    }
    out = dict(pairs=pairs)
    if any(bar[2] <= 0 for bar in bars):
        return dict(out, return_status="non_positive_price")
    actual = log(close / op)
    out["actual"] = actual
    if iv is None:
        return out
    # Quote IV is annualized. Re-anchor the frozen IV at entry for an h-session estimate.
    width = expected_move.implied_move(op, iv, h / 252) / op
    # The forecast is a proportional price band. Report its coverage and RMS calibration separately.
    pairs["move_range_coverage"] = (int(abs(close / op - 1) <= width), 0.6826894921)
    pairs["move_rmse_calibration"] = (actual**2, width**2)
    if rv:
        variance = rv["intraday"] + (h - 1) * rv["daily"]
        if variance > 0:
            pairs["move_qlike"] = (
                log(variance) + actual**2 / variance,
                log(width**2) + actual**2 / width**2,
            )
        out["baseline"] = [iv, rv["momentum"], rv["daily"]]
    return out


def sufficient_training(rows, horizon):
    return independent_count([r["i"] for r in rows], horizon) >= MIN_TRAIN


def predict(x, y, item):
    center = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale == 0] = 1
    z = (x - center) / scale
    ridge = np.eye(x.shape[1])
    beta = np.linalg.solve(z.T @ z + ridge * len(y) * 0.10, z.T @ (y - y.mean()))
    return float(y.mean() + ((item - center) / scale) @ beta)


def bars_as_of(row, cutoff):
    versions = row.get("bar_editions")
    if versions is None:
        known = row.get("labels_known")
        return row["bars"] if known is not None and known < cutoff else None
    bars = [
        options_data.select_bar(
            [(parse_time(at), *values) for at, *values in series], cutoff
        )
        for series in versions
    ]
    return bars if all(bars) else None


def outcome_as_of(row, cutoff):
    if row.get("bar_editions") is None:
        known = row.get("labels_known")
        return row["outcome"] if known is not None and known < cutoff else {}
    return observed(dict(row, bars=bars_as_of(row, cutoff)))


def forecast_samples(rows, horizon, validation_start):
    """Yield holdout rows with enough nonoverlapping labels known at their cutoff."""
    candidates = [r for r in rows if r.get("changes") is not None]
    for test in candidates:
        if test["session"] < validation_start or "baseline" not in test["outcome"]:
            continue
        cutoff = parse_time(test["cutoff"])
        train = [
            dict(r, outcome=outcome)
            for r in candidates
            if r["last"] < test["entry"]
            and "baseline" in (outcome := outcome_as_of(r, cutoff))
        ]
        if sufficient_training(train, horizon):
            yield test, train


def incremental(rows, horizon, validation_start):
    """Walk-forward errors with identical rows, the same fit, and verified label availability."""
    result = {}
    for test, train in forecast_samples(rows, horizon, validation_start):
        xs = np.asarray([r["outcome"]["baseline"] for r in train])
        changes = np.asarray([r["changes"] for r in train])
        ys = np.asarray([r["outcome"]["actual"] for r in train])
        actual, item, new = (
            test["outcome"]["actual"],
            np.asarray(test["outcome"]["baseline"]),
            np.asarray(test["changes"]),
        )
        base = predict(xs, ys, item)
        result[test["i"]] = {
            name: (
                (actual - base) ** 2,
                (
                    actual
                    - predict(
                        np.column_stack((xs, changes[:, ix])), ys, np.r_[item, new[ix]]
                    )
                )
                ** 2,
            )
            for name, ix in zip(FEATURES, ([0], [1], [2], [0, 1, 2]), strict=True)
        }
    return result


def summarize(rows, h, phase, forecasts):
    counts = Counter()
    for r in rows:
        counts["has_expiry"] += bool(r["expiry"])
        counts["has_chain"] += "spot" in r
        counts["has_bars"] += bool(r["bars"])
        counts["non_positive_price"] += (
            r["outcome"].get("return_status") == "non_positive_price"
        )
        counts["has_iv"] += r.get("iv") is not None
        counts["has_straddle"] += r.get("straddle") is not None
        counts["has_wall"] += (
            bool(r.get("strikes")) and max(x[1] for x in r["strikes"]) > 0
        )
        counts["has_flip"] += r.get("crossings") == 1
        counts["has_changes"] += r.get("changes") is not None
        counts["has_benchmark_inputs"] += "baseline" in r["outcome"]
        counts["has_incremental_inputs"] += (
            r.get("changes") is not None and "baseline" in r["outcome"]
        )
        counts["has_forecast"] += r["i"] in forecasts
    estimates = {}
    for metric in METRICS:
        pairs = []
        for r in rows:
            value = (
                forecasts.get(r["i"], {}).get(metric)
                if metric in FEATURES
                else r["outcome"].get("pairs", {}).get(metric)
            )
            if value is not None:
                pairs.append((r["i"], *value))
        summary = validation.paired_comparison(
            pairs, h, minimum=MIN_DISJOINT if phase == "holdout" else len(pairs) + 1
        )
        estimates[metric] = summary
    return dict(n=len(rows), counts=dict(counts), estimates=estimates)


def validation_date(inputs, end, split):
    dates = inputs["coverage"].get("selected_dates", [])
    return split or (dates[floor(2 * len(dates) / 3)] if len(dates) >= 2 else end)


def outcomes(inputs):
    return [
        dict(
            r,
            outcome=observed(r),
            labels_known=max((parse_time(bar[4]) for bar in r["bars"]), default=None)
            if r["bars"]
            else None,
        )
        for r in inputs["records"]
    ]


def evaluate(inputs, start, end, validation_start):
    coverage = inputs["coverage"]
    validation_start = validation_date(inputs, end, validation_start)
    buckets = []
    adjusted = []
    records = outcomes(inputs)
    development_cutoff = day_cutoff(
        str(date.fromisoformat(validation_start) - timedelta(days=1))
    )
    for expiry in options_data.EXPIRIES:
        for h in options_data.HORIZONS:
            sample = [
                r for r in records if r["horizon"] == h and r["expiry_family"] == expiry
            ]
            forecasts = incremental(sample, h, validation_start)
            for regime in REGIMES:
                group = [
                    r
                    for r in sample
                    if regime == "all"
                    or (
                        r.get("iv") is not None
                        and (r["iv"] >= HIGH_IV) == (regime == "higher")
                    )
                ]
                development = []
                for r in group:
                    if r["session"] < validation_start and r["last"] < validation_start:
                        record = dict(r, bars=bars_as_of(r, development_cutoff))
                        development.append(dict(record, outcome=observed(record)))
                holdout = [r for r in group if r["session"] >= validation_start]
                phases = dict(
                    development=summarize(development, h, "development", {}),
                    holdout=summarize(holdout, h, "holdout", forecasts),
                )
                adjusted.extend(phases["holdout"]["estimates"].values())
                buckets.append(
                    dict(
                        expiry=expiry,
                        horizon=h,
                        regime=regime,
                        purged=len(group) - len(development) - len(holdout),
                        **phases,
                    )
                )
    for estimate, p in zip(
        adjusted,
        holm([r["p"] if r["p"] is not None else 1.0 for r in adjusted]),
        strict=True,
    ):
        estimate["adjusted_p"] = p if estimate["p"] is not None else None
    return dict(
        study="cl_options",
        start=start,
        end=end,
        validation_start=validation_start,
        coverage=coverage,
        **(
            {"exposure_comparison_version": inputs["exposure_comparison_version"]}
            if "exposure_comparison_version" in inputs
            else {}
        ),
        minimum_nonoverlap=MIN_DISJOINT,
        minimum_training=MIN_TRAIN,
        regime_cutoff=HIGH_IV,
        family_size=len(adjusted),
        buckets=buckets,
        audits=[
            {
                **(
                    {"comparison_coverage": r["comparison_coverage"]}
                    if "comparison_coverage" in r
                    else {}
                ),
                **{
                    k: r.get(k)
                    for k in (
                        "session",
                        "run_id",
                        "cutoff",
                        "entry",
                        "last",
                        "expiry_family",
                        "horizon",
                        "contract",
                        "expiry",
                        "series",
                        "oi_day",
                        "observed_legs",
                        "gamma_legs",
                        "missing_bars",
                        "window_exclusion",
                        "rv",
                        "iv",
                        "straddle",
                        "changes",
                        "crossings",
                    )
                },
                "full_window": r["bars"] is not None,
                "return_status": r["outcome"].get("return_status"),
                "eligible_metrics": [
                    k for k, v in r["outcome"].get("pairs", {}).items() if v is not None
                ],
            }
            for r in records
        ],
    )
