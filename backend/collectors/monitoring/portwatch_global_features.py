"""Rolling features, coverage and complete-group aggregation for PortWatch."""

from datetime import date, timedelta

import pandas as pd

GROUP_FIELDS = ("portcalls_tanker", "export_tanker", "import_tanker", "portcalls")


FEATURE_SUFFIXES = ("7d", "30d", "7d_prior_year", "7d_yoy_pct", "7d_z1y")


def add_features(frame, fields, dataset_last_date, provisional_days):
    """Calendar-complete rolling features for one entity; missing days stay missing."""
    frame = frame.set_index(pd.to_datetime(frame["date"])).sort_index()
    index = pd.date_range(frame.index.min(), frame.index.max(), freq="D")
    out = frame.reindex(index)
    out["date"] = index.strftime("%Y-%m-%d")
    out["observed"] = out["entity_id"].notna() if "entity_id" in out else True
    for field in fields:
        values = out[field].astype(float)
        avg7 = values.rolling(7, min_periods=7).mean()
        prior = avg7.shift(364)  # Same weekday, previous year.
        baseline = avg7.shift(7).rolling(365, min_periods=180)
        sd = baseline.std(ddof=1)
        out[f"{field}_7d"] = avg7
        out[f"{field}_30d"] = values.rolling(30, min_periods=30).mean()
        out[f"{field}_7d_prior_year"] = prior
        out[f"{field}_7d_yoy_pct"] = (avg7 / prior.where(prior > 0) - 1) * 100
        out[f"{field}_7d_z1y"] = (avg7 - baseline.mean()) / sd.where(sd > 0)
        for (
            suffix
        ) in FEATURE_SUFFIXES:  # Derived values only; native observations stay exact.
            out[f"{field}_{suffix}"] = out[f"{field}_{suffix}"].round(3)
    cutoff = (
        date.fromisoformat(dataset_last_date) - timedelta(days=provisional_days - 1)
    ).isoformat()
    out["provisional"] = out["date"] >= cutoff
    return out.reset_index(drop=True)


SERIES_META = (
    "date",
    "observed",
    "provisional",
    "quality_flag",
    "revision_status",
    "retrieved_at",
)


def entity_series(rows, spec, dataset_last_date, provisional_days):
    columns = (
        list(SERIES_META)
        + list(spec.fields)
        + [f"{f}_{s}" for f in spec.key_fields for s in FEATURE_SUFFIXES]
    )
    series = {}
    for entity_id, group in rows.groupby("entity_id", sort=True):
        featured = add_features(
            group, spec.key_fields, dataset_last_date, provisional_days
        )
        series[entity_id] = featured[columns]
    return series


def coverage_table(
    dataset, config, entities, rows, ledger, mismatched, dataset_last_date
):
    meta = {p["port_id"]: p for p in config["ports"]}
    out = []
    revised = ledger[ledger["revision_status"] == "revised"] if len(ledger) else ledger
    for e in entities:
        own = rows[rows["entity_id"] == e["entity_id"]] if len(rows) else rows
        base = dict(
            dataset=dataset,
            entity_id=e["entity_id"],
            entity_name=e["entity_name"],
            iso3=e["iso3"],
            role=meta.get(e["entity_id"], {}).get("role", ""),
            region_id=meta.get(e["entity_id"], {}).get("region_id", ""),
            registry_note=mismatched.get(e["entity_id"], ""),
        )
        if not len(own):
            out.append(
                dict(
                    base,
                    status="registry_mismatch"
                    if e["entity_id"] in mismatched
                    else "no_data",
                    first_date="",
                    last_date="",
                    observed_days=0,
                    missing_days=0,
                    missing_value_days=0,
                    flagged_days=0,
                    revised_values=0,
                    lag_days="",
                )
            )
            continue
        first, last = own["date"].min(), own["date"].max()
        span = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
        lag = (date.fromisoformat(dataset_last_date) - date.fromisoformat(last)).days
        status = (
            "registry_mismatch"
            if e["entity_id"] in mismatched
            else "lagging"
            if lag > 0
            else "gaps"
            if span > len(own)
            else "ok"
        )
        out.append(
            dict(
                base,
                status=status,
                first_date=first,
                last_date=last,
                observed_days=len(own),
                missing_days=span - len(own),
                missing_value_days=int((own["quality_flag"] == "missing_values").sum()),
                flagged_days=int(
                    (own["quality_flag"] == "category_sum_mismatch").sum()
                ),
                revised_values=int((revised["entity_id"] == e["entity_id"]).sum())
                if len(revised)
                else 0,
                lag_days=lag,
            )
        )
    return pd.DataFrame(out)


def group_series(rows, coverage, groups, dataset_last_date, provisional_days):
    """Strict sums: blank whenever any member that has started reporting is missing that day."""
    if not len(rows):
        return {}, []
    pivots = {
        f: rows.pivot(index="date", columns="entity_id", values=f) for f in GROUP_FIELDS
    }
    started = coverage[coverage["first_date"] != ""].set_index("entity_id")[
        "first_date"
    ]
    result, summary = {}, []
    for g in groups:
        members = [m for m in g["members"] if m in started.index]
        if not members:
            summary.append(
                dict(g, members_with_data=[], first_date="", last_complete_date="")
            )
            continue
        first = min(started[m] for m in members)
        index = pd.date_range(first, dataset_last_date, freq="D").strftime("%Y-%m-%d")
        expected = pd.DataFrame({m: index >= started[m] for m in members}, index=index)
        frame = pd.DataFrame({"date": index, "entity_id": g["group_id"]}, index=index)
        frame["members_expected"] = expected.sum(axis=1)
        for field in GROUP_FIELDS:
            values = pivots[field].reindex(index=index, columns=members)
            present = values.notna() & expected
            reporting = present.sum(axis=1)
            frame[field] = (
                values.where(expected)
                .sum(axis=1, min_count=1)
                .where(reporting == frame["members_expected"])
            )
            if field == GROUP_FIELDS[0]:
                frame["members_reporting"] = reporting
        frame["complete"] = frame["members_reporting"] == frame["members_expected"]
        featured = add_features(
            frame.reset_index(drop=True),
            GROUP_FIELDS,
            dataset_last_date,
            provisional_days,
        )
        columns = [
            "date",
            "members_expected",
            "members_reporting",
            "complete",
            "provisional",
            *GROUP_FIELDS,
            *[f"{f}_{s}" for f in GROUP_FIELDS for s in FEATURE_SUFFIXES],
        ]
        result[g["group_id"]] = featured[columns]
        complete_dates = featured.loc[featured["complete"], "date"]
        summary.append(
            dict(
                g,
                members_with_data=members,
                first_date=first,
                last_complete_date=complete_dates.max() if len(complete_dates) else "",
            )
        )
    return result, summary
