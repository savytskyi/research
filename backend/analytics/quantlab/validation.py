"""Chronological validation for QuantLab's existing study rules."""

from datetime import date, timedelta
import math
from statistics import fmean

import numpy as np

from backend.analytics.positioning_research.stats import holm, independent_count
from backend.markets.pricing.clprices_ibkr import sessions

from . import studies

MIN_TRAIN_PER_GROUP = 10


def family(prices, candidates, op, threshold, horizons, end, *, scope):
    """One declared family of matched-versus-unmatched horizon comparisons."""
    comparisons = []
    for horizon in horizons:
        sample = studies.return_sample(prices, candidates, op, threshold, horizon, end)
        comparison = studies.conditional_comparison(sample, horizon)
        comparisons.append(
            dict(
                horizon=horizon,
                n=len(sample),
                nonoverlap=comparison["overlap"]["eligible"],
                **comparison["effect"],
            )
        )
    # Untestable members still count toward the size of the declared family.
    adjusted = holm([row["p"] if row["p"] is not None else 1.0 for row in comparisons])
    for row, p in zip(comparisons, adjusted, strict=True):
        row["adjusted_p"] = p if row["p"] is not None else None
    return dict(scope=scope, method="holm", comparisons=comparisons)


def walk_forward(prices, candidates, op, threshold, horizon, validation_start, end):
    """Contrast a declared rule's conditional mean with the unconditional mean.

    Both fit on the same expanding history. A daily settlement is admitted only
    on a later decision date because the signals have date-level cutoffs.
    """
    sample = studies.return_sample(prices, candidates, op, threshold, horizon, end)
    rows = []
    ordered = sorted(candidates.items())
    for i, match, actual in sample:
        signal_day = candidates[i][0]
        if signal_day < validation_start:
            continue
        cutoff = str(date.fromisoformat(signal_day) - timedelta(days=1))
        training = [[], []]
        for j, (_, _, score) in ordered:
            if j + horizon >= i or prices.sessions[j + horizon] > cutoff:
                break
            value = studies.outcome(prices, j, horizon, cutoff)
            if value is not None:
                training[studies.compare(score, op, threshold)].append((j, value))
        if (
            min(independent_count([j for j, _ in group], horizon) for group in training)
            < MIN_TRAIN_PER_GROUP
        ):
            continue
        train = training[0] + training[1]
        rows.append(
            dict(
                signal=signal_day,
                entry=prices.sessions[i],
                exit=prices.sessions[i + horizon],
                train_end=prices.sessions[max(j for j, _ in train) + horizon],
                train_n=len(train),
                actual=actual,
                prediction=fmean(value for _, value in training[match]),
                baseline=fmean(value for _, value in train),
            )
        )
    indices = [prices.index[row["entry"]] for row in rows]
    nonoverlap = independent_count(indices, horizon)
    errors = [row["actual"] - row["prediction"] for row in rows]
    baseline_errors = [row["actual"] - row["baseline"] for row in rows]
    model_mse = fmean(error**2 for error in errors) if rows else None
    baseline_mse = fmean(error**2 for error in baseline_errors) if rows else None
    difference = baseline_mse - model_mse if rows else None
    influence = None
    if nonoverlap >= studies.MIN_DISJOINT:
        first = indices[0]
        size = indices[-1] - first + 1
        influence = np.zeros(size)
        for i, error, baseline_error in zip(
            indices, errors, baseline_errors, strict=True
        ):
            influence[i - first] = (
                (baseline_error**2 - error**2 - difference) * size / len(rows)
            )
    return dict(
        n=len(rows),
        nonoverlap=nonoverlap,
        minimum_training_per_group=MIN_TRAIN_PER_GROUP,
        model_rmse=math.sqrt(model_mse) if rows else None,
        baseline_rmse=math.sqrt(baseline_mse) if rows else None,
        model_mae=fmean(map(abs, errors)) if rows else None,
        baseline_mae=fmean(map(abs, baseline_errors)) if rows else None,
        mse_skill=1 - model_mse / baseline_mse if baseline_mse else None,
        loss_effect=studies.mean_effect(difference, influence, horizon),
        rows=rows,
    )


def evaluate(
    prices,
    signals,
    start,
    end,
    validation_start,
    *,
    kind,
    op,
    threshold,
    horizon,
    side,
    bps,
    exit_op,
    exit_threshold,
    mode,
):
    development_end = str(date.fromisoformat(validation_start) - timedelta(days=1))
    validation = dict(mode=mode)
    for name, first, last in (
        ("development", start, development_end),
        ("holdout", validation_start, end),
    ):
        candidates = studies.entries(prices, signals, first, last)
        if kind == "strategy":
            calendar_start = str(date.fromisoformat(last) - timedelta(days=7))
            closing_sessions = sessions(calendar_start, last)
            result = studies.strategy(
                prices,
                candidates,
                op,
                threshold,
                horizon,
                last,
                side,
                bps,
                exit_op,
                exit_threshold,
                start=first,
                planned_close=closing_sessions[-1] if closing_sessions else None,
            )
        else:
            result = studies.conditional(
                prices, candidates, op, threshold, horizon, last
            )
        validation[name] = dict(
            start=first,
            end=last,
            result=result,
            coverage=studies.price_coverage(prices, first, last),
        )
    if mode == "walk_forward":
        candidates = studies.entries(prices, signals, start, end)
        validation["walk_forward"] = walk_forward(
            prices, candidates, op, threshold, horizon, validation_start, end
        )
    return validation


def paired_comparison(rows, horizon, *, minimum):
    """Compare two outcomes on identical sessions. A positive effect favors the first."""
    indices = [i for i, _, _ in rows]
    nonoverlap = independent_count(indices, horizon)
    left = fmean(left for _, left, _ in rows) if rows else None
    right = fmean(right for _, _, right in rows) if rows else None
    difference = None if left is None else left - right
    influence = None
    if nonoverlap >= minimum:
        first = min(indices)
        size = max(indices) - first + 1
        influence = np.zeros(size)
        for i, a, b in rows:
            influence[i - first] = (a - b - difference) * size / len(rows)
    return dict(
        n=len(rows),
        nonoverlap=nonoverlap,
        first_mean=left,
        second_mean=right,
        **studies.mean_effect(difference, influence, horizon),
    )
