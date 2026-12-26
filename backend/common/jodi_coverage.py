"""Authoritative JODI reporting-coverage gate for research and snapshots.

The interactive catalog has a parity-tested mirror in frontend/server/energy/jodiCoverage.ts.

A month's cross-country sum is comparable with recent months only if the countries
that usually report have reported. Counting countries is not enough: a 1.4 mb/d
producer and a 5 kb/d producer weigh the same. So each month is gated on both

* count coverage: reporters / the 12-month maximum reporter count, and
* volume coverage: the typical volume of this month's reporters / the typical volume
  of every country that reported in the previous 12 months. A country's typical
  volume is the median absolute value of its reports in those 12 months.

Countries that have not reported for over 12 months are outside both references, so
the gate cannot see them. Their last known typical volume is reported separately
(`nonreporting_volume`, `nonreporting_countries`): the "global" sum excludes it.
"""

import numpy as np
import pandas as pd

WINDOW = 12


def reported_rows(frame):
    """Last finite report per country/month, including its matching quality code."""
    values = pd.to_numeric(frame["OBS_VALUE"], errors="coerce")
    valid = (
        np.isfinite(values)
        & frame["TIME_PERIOD"].astype(str).str.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])")
        & frame["REF_AREA"].notna()
        & frame["REF_AREA"].ne("")
    )
    return (
        frame.loc[valid]
        .assign(OBS_VALUE=values[valid])
        .drop_duplicates(["TIME_PERIOD", "REF_AREA"], keep="last")
    )


def jodi_coverage(panel, min_count_ratio, min_volume_ratio):
    """One row per reported month, one column per country, NaN = missing."""
    panel = panel.sort_index().where(lambda values: np.isfinite(values))
    months = pd.PeriodIndex(panel.index, freq="M").asi8
    reported = panel.notna()
    reporting = reported.sum(axis=1)
    count_starts = months.searchsorted(months - (WINDOW - 1))
    volume_starts = months.searchsorted(months - WINDOW)
    reference = pd.Series(
        [
            reporting.iloc[start : end + 1].max()
            for end, start in enumerate(count_starts)
        ],
        index=panel.index,
        dtype=float,
    )
    count_ratio = reporting.div(reference.where(reference > 0))
    magnitude = panel.abs()
    rows = []
    for position, start in enumerate(volume_starts):
        prior = magnitude.iloc[start:position]
        typical = prior.median()
        current = magnitude.iloc[position]
        members = typical.dropna().index.union(current.dropna().index)
        # A first-time reporter has no history; it counts at its own volume.
        weights = typical.reindex(members).fillna(current.reindex(members))
        total = weights.sum()
        present = weights[
            reported.iloc[position].reindex(members, fill_value=False)
        ].sum()
        volume_ratio = present / total if total > 0 else count_ratio.iloc[position]
        history = magnitude.iloc[:position]
        absent = [
            country
            for country in history.columns[history.notna().any()]
            if country not in members
        ]
        last_known = {
            country: history[country].dropna().tail(WINDOW).median()
            for country in absent
        }
        absent = sorted(absent, key=lambda country: (-last_known[country], country))
        rows.append(
            {
                "volume_ratio": volume_ratio,
                "nonreporting_volume": sum(last_known.values()),
                "nonreporting_countries": ",".join(absent),
            }
        )
    out = pd.DataFrame(
        rows,
        index=panel.index,
        columns=["volume_ratio", "nonreporting_volume", "nonreporting_countries"],
    )
    out.insert(0, "count_ratio", count_ratio)
    out.insert(0, "reference", reference)
    out.insert(0, "reporting", reporting)
    out["complete"] = count_ratio.ge(min_count_ratio) & out["volume_ratio"].ge(
        min_volume_ratio
    )
    return out


def thresholds(settings):
    return float(settings["jodi_min_coverage_ratio"]), float(
        settings["jodi_min_volume_coverage_ratio"]
    )
