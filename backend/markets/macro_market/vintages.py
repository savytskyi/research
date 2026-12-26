"""Research views of independently retained publisher editions."""

from collections import defaultdict
from datetime import date, timedelta

from backend.markets.macro_market import publisher_vintages as archive


# These workbook columns have no independently verified common level base.
# Within-edition growth and snapshots remain valid.
UNVERIFIED_LEVEL_BASES = {
    "PhiladelphiaFed-ROUTPUT",
    "PhiladelphiaFed-IPT",
    "PhiladelphiaFed-PCPI",
    "PhiladelphiaFed-PCPIX",
}


def definition(row, frequency):
    return dict(
        units=row["unit"],
        frequency=frequency,
        seasonal_adjustment="NSA" if frequency == "daily" else "SA",
        methodology=row["methodology"],
        time_precision=row["time_precision"],
    )


def change(period, before, after):
    first, latest = before["value"], after["value"]
    return dict(
        date=period,
        first=first,
        first_date=before["availability_date"],
        latest=latest,
        latest_date=after["availability_date"],
        delta=latest - first,
        percent=100 * (latest - first) / first
        if not after["unit"].startswith("Percent") and first > 0
        else None,
    )


def as_of(rows, cutoff):
    selected = archive.at(rows, cutoff)
    if not selected:
        return selected
    sample = next(iter(selected.values()))
    days = {"quarter": 92, "month": 31}.get(sample["time_precision"], 32)
    if sample["source_dataset"].startswith(("Board-H1", "DOL-")):
        days = 8
    elif sample["source_dataset"].startswith("BEA-GDP"):
        days = 92
    # A missing edition does not extend an old snapshot indefinitely.
    if cutoff.date() > date.fromisoformat(sample["available_at"][:10]) + timedelta(
        days=days
    ):
        return {}
    return selected


def _growth_pairs(edition, frequency):
    # Limit periodic snapshots to recent observation periods. A history
    # reconstructed decades later supplies coverage from its edition onward.
    # Allow the following quarter for publishers' periodic snapshots.
    limit = 183 if frequency == "quarterly" else 72
    for period, row in edition.items():
        observation = date.fromisoformat(period)
        lag = (date.fromisoformat(row["availability_date"]) - observation).days
        if not 0 < lag <= limit or observation.year == 1:
            continue
        prior = edition.get(str(observation.replace(year=observation.year - 1)))
        if (
            prior
            and prior["value"] > 0
            and prior["unit"] == row["unit"]
            and prior["methodology"] == row["methodology"]
        ):
            yield period, row, prior


def growth_points(rows, frequency):
    """Use a prior-year comparator from the same vintage as each numerator."""
    first = {}
    unavailable = set()
    for _, candidates in archive.edition_boundaries(rows):
        edition = archive.agreeing_edition(candidates)
        if not edition:
            # An ambiguous first growth reading stays missing even after a revision.
            unavailable.update(
                period
                for candidate in candidates
                for period, _, _ in _growth_pairs(candidate, frequency)
            )
            continue
        for period, row, prior in _growth_pairs(edition, frequency):
            if period not in first and period not in unavailable:
                first[period] = {
                    **point(row),
                    "value": 100 * (row["value"] / prior["value"] - 1),
                }
    return list(first.values())


def read(view, item, mode, day=None):
    rows = (
        archive.records(
            view.db,
            item["source_series_id"],
            end=archive.cutoff(day) if mode == "asof" else None,
            max_id=view.vintage_cutoff(item["source"]),
        )
        if item["source"] in archive.CATALOG_SOURCES
        else []
    )
    if mode in ("first", "original", "revisions"):
        rows = [
            row
            for row in rows
            if row["source_dataset"].split("/")[0] not in UNVERIFIED_LEVEL_BASES
        ]
    grouped = defaultdict(list)
    for _, edition in archive.editions(rows):
        for period, row in edition.items():
            grouped[period].append(row)

    checked = max((r["retrieved_at"] for r in rows), default=None)
    first = min((r["availability_date"] for r in rows), default=None)
    last = max((r["available_at"][:10] for r in rows), default=None)
    result = dict(
        first_date=first,
        last_as_of=max(last, checked[:10]) if checked and last else last,
        checked_at=checked,
        definition=None,
        comparable=False,
        points=[],
        observations=[],
        recent=[],
        intervals=[],
        eras=[],
        through=day or last,
    )
    frequency = item["frequency"]
    if mode == "growth":
        result["points"] = growth_points(rows, frequency)
        result["definition"] = dict(
            units="Percent, year over year",
            frequency=frequency,
            seasonal_adjustment="SA",
        )
        return result
    if mode == "intervals":
        result["intervals"] = [
            dict(
                available=r["availability_date"],
                through=r["valid_through_date"],
                value=r["value"],
                definition=definition(r, frequency),
                edition=r["edition"],
                available_at=r["available_at"],
                time_precision=r["time_precision"],
                receipt_path=r["receipt_path"],
            )
            for r in grouped.get(day, ())
        ]
        return result

    selected = as_of(rows, archive.cutoff(day or last)) if last else {}
    if not selected:
        return result
    basis = definition(next(iter(selected.values())), frequency)
    result["definition"] = basis
    meta = item["metadata"]
    units = meta.get("fred_units")
    result["comparable"] = (
        basis["units"].removeprefix("Index ") == str(units).removeprefix("Index ")
        and meta.get("fred_seasonal_adjustment") == basis["seasonal_adjustment"]
    )
    if mode == "asof":
        result["points"] = [point(row) for _, row in sorted(selected.items())]
        return result

    selected_at = next(iter(selected.values()))["available_at"]
    for period, versions in sorted(grouped.items()):
        matching = [
            r
            for r in versions
            if definition(r, frequency) == basis and r["available_at"] <= selected_at
        ]
        if not matching:
            continue
        if mode in ("first", "original"):
            row = next(
                (r for r in matching if mode == "first" or r["first_release"]), None
            )
            if row:
                result["points"].append(point(row))
        elif mode == "revisions":
            latest = selected.get(period)
            if latest:
                result["observations"].append(change(period, matching[0], latest))
            result["recent"].extend(
                change(period, before, after)
                for before, after in zip(matching, matching[1:])
                if before["value"] != after["value"]
            )
    result["recent"].sort(
        key=lambda row: (row["latest_date"], row["date"]), reverse=True
    )
    del result["recent"][12:]
    return result


def point(row):
    result = dict(
        date=row["period"],
        value=row["value"],
        available=row["available_at"][:10],
        available_at=row["available_at"],
        edition=row["edition"],
        time_precision=row["time_precision"],
    )
    if row["first_release"]:
        result["publisher_date"] = row["publication_date"]
    return result
