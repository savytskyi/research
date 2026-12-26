"""Count verified CL study outcomes without fitting models or running inference."""

from collections import defaultdict
from datetime import date, timedelta

from backend.analytics.positioning_research.stats import independent_count

from . import options_data, options_study, saved


def eligible(inputs, split):
    """Return holdout entry indices by test, plus unique eligible study windows."""
    samples = defaultdict(list)
    windows = set()
    for row in options_study.outcomes(inputs):
        samples[row["expiry_family"], row["horizon"]].append(row)
        if row["outcome"]:
            windows.add((row["session"], row["expiry_family"], row["horizon"]))
    tests = {}
    for (expiry, horizon), rows in samples.items():
        forecast_ids = {
            row["i"] for row, _ in options_study.forecast_samples(rows, horizon, split)
        }
        for regime in options_study.REGIMES:
            for row in rows:
                iv = row.get("iv")
                if row["session"] < split or (
                    regime != "all"
                    and (
                        iv is None
                        or (iv >= options_study.HIGH_IV) != (regime == "higher")
                    )
                ):
                    continue
                metrics = [
                    key
                    for key, value in row["outcome"].get("pairs", {}).items()
                    if value is not None
                ]
                if row["i"] in forecast_ids:
                    metrics.extend(options_study.FEATURES)
                for metric in metrics:
                    tests.setdefault((expiry, horizon, regime, metric), {})[
                        row["session"]
                    ] = row["i"]
    return tests, windows


def inspect(root, start, end, split, artifact):
    saved_inputs = artifact["inputs"]["cl_options"] if artifact else None
    previous_method = (
        saved_inputs is not None
        and saved_inputs.get("exposure_comparison_version")
        != options_data.EXPOSURE_COMPARISON_VERSION
    )
    comparable = (
        saved_inputs is not None
        and not previous_method
        and not artifact.get("obsolete")
    )
    if not comparable:
        current = options_data.load(root, start, end)
        split = options_study.validation_date(current, end, split)
        baseline, old_windows = {}, set()
        refresh_start = start
    else:
        saved_end = date.fromisoformat(artifact["parameters"]["end"])
        # Refresh the boundary where multi-session labels can mature, with
        # extra context for adjacent captures, weekends and holiday closures.
        refresh_start = max(start, str(saved_end - timedelta(days=21)))
        context_start = max(
            start, str(date.fromisoformat(refresh_start) - timedelta(days=7))
        )
        tail = options_data.load(root, context_start, end)
        baseline, old_windows = eligible(saved_inputs, split)
        records = [r for r in saved_inputs["records"] if r["session"] < refresh_start]
        records.extend(r for r in tail["records"] if r["session"] >= refresh_start)
        days = options_data.sessions(
            start, str(date.fromisoformat(end) + timedelta(days=10))
        )
        index = {day: i for i, day in enumerate(days)}
        current = {"records": [dict(row, i=index[row["entry"]]) for row in records]}
    tests, windows = eligible(current, split)
    rows = []
    minimum = options_study.MIN_DISJOINT
    for expiry in options_data.EXPIRIES:
        for horizon in options_data.HORIZONS:
            for regime in options_study.REGIMES:
                for metric in options_study.METRICS:
                    key = expiry, horizon, regime, metric
                    entries = tests.get(key, {})
                    prior = baseline.get(key, {})
                    added = entries.keys() - prior.keys()
                    independent = independent_count(entries.values(), horizon)
                    previous = independent_count(prior.values(), horizon)
                    gain = max(0, independent - previous)
                    rows.append(
                        dict(
                            expiry=expiry,
                            horizon=horizon,
                            regime=regime,
                            metric=metric,
                            eligible=len(entries),
                            independent=independent,
                            new_eligible=len(added)
                            if comparable or not artifact
                            else None,
                            new_independent=gain
                            if comparable or not artifact
                            else None,
                            ready=bool(
                                comparable
                                and added
                                and (
                                    previous < minimum <= independent or gain >= minimum
                                )
                            ),
                        )
                    )
    return dict(
        last_study_at=artifact["created_at"] if saved_inputs is not None else None,
        id=artifact["id"] if artifact else None,
        start=start,
        end=end,
        validation_start=split,
        refreshed_from=refresh_start,
        eligible=len(windows),
        new_eligible=len(windows - old_windows) if comparable else None,
        previous_exposure_method=previous_method,
        minimum=minimum,
        minimum_training=options_study.MIN_TRAIN,
        ready=any(row["ready"] for row in rows),
        rows=rows,
        can_rerun=bool(
            artifact
            and split > start
            and (
                artifact.get("obsolete")
                or 2 <= artifact["methodology"]["quantlab"] <= saved.METHODOLOGY_VERSION
            )
        ),
    )
