"""Complete reporter snapshots -> existing Energy Series/Observation boundary."""

import json
from collections import defaultdict
from backend.markets.energy.models import Series, Observation
from backend.markets.energy.units import convert
from backend.markets.energy.time import period as validate_period
from .mapping import (
    product,
    iso,
    number,
    deduplicate,
    VERSIONS,
    VERSION_CODES,
    partner_country,
)

SOURCE = "UN Comtrade"


def load(content):
    return load_snapshot(json.loads(content))


def load_snapshot(snapshot):
    grouped = {}
    reporter = iso(snapshot["reporter_iso"])
    for period, partition in sorted(snapshot["periods"].items()):
        validate_period(f"{period[:4]}-{period[4:]}-01", "monthly")
        if len(period) != 6:
            raise ValueError("Invalid Comtrade period")
        rows = deduplicate(partition["rows"])
        versions = {r["classificationCode"] for r in rows}
        expected = partition.get("availability", {}).get("classificationCode")
        if len(versions) > 1 or (expected and versions - {expected}):
            raise ValueError("Mixed or unexpected nomenclature in Comtrade partition")
        world_keys = {
            (str(r["cmdCode"]), r["flowCode"])
            for r in rows
            if str(r["partnerCode"]) == "0"
        }
        version = expected or next(iter(versions), "H6")
        # Explicit absence in a completed query is null, never zero. Keep this
        # distinct from a native row whose physical measure is missing. Only codes
        # that exist in the period's nomenclature were queried.
        for code in VERSION_CODES.get(version, ()):
            for flow in ("M", "X"):
                if (code, flow) not in world_keys:
                    rows.append(
                        dict(
                            period=period,
                            reporterISO=reporter,
                            freqCode="M",
                            typeCode="C",
                            flowCode=flow,
                            partnerCode=0,
                            partnerISO="W00",
                            partnerDesc="World",
                            partner2Code=0,
                            customsCode="C00",
                            motCode=0,
                            cmdCode=code,
                            classificationCode=version,
                            _not_reported=True,
                        )
                    )
        for row in rows:
            if str(row["period"]) != period or iso(row["reporterISO"]) != reporter:
                raise ValueError("Wrong reporter/period in Comtrade partition")
            if (
                row["freqCode"] != "M"
                or row["typeCode"] != "C"
                or row["flowCode"] not in ("M", "X")
            ):
                raise ValueError("Unexpected trade frequency/type/flow")
            if (
                str(row["partner2Code"]) != "0"
                or row["customsCode"] != "C00"
                or str(row["motCode"]) != "0"
            ):
                raise ValueError(
                    "Unexpected secondary partner/customs/transport dimensions"
                )
            p, title = product(row["cmdCode"], row["classificationCode"])
            metric = "imports" if row["flowCode"] == "M" else "exports"
            world = str(row["partnerCode"]) == "0"
            # Only officially identified special/historical areas may lack an ISO country.
            partner = partner_country(row["partnerCode"], row["partnerISO"])
            scope = (
                "national" if world else "bilateral" if partner else "special_partner"
            )
            origin = partner if metric == "imports" else reporter
            if reporter == "IN" and metric == "imports":
                origin = None  # DGCIS primary import partner is consignment.
            destination = reporter if metric == "imports" else partner
            date = f"{period[:4]}-{period[4:]}-01"
            metadata = dict(
                native=None if row.get("_not_reported") else row,
                availability=partition.get("availability"),
                raw_response_sha256=partition.get("raw", []),
            )
            measures = [("netWgt", "kg", "tonnes"), ("primaryValue", "USD", "USD")]
            quantity_units = {8: "kg", 7: "litres", 12: "m3", 19: "bbl"}
            for field, unit_field in (
                ("qty", "qtyUnitCode"),
                ("altQty", "altQtyUnitCode"),
            ):
                if row.get(unit_field) in quantity_units:
                    native_unit = quantity_units[row[unit_field]]
                    measures.append((field, native_unit, native_unit))
            for field, unit, target in measures:
                value = number(row.get(field))
                definition = Series(
                    SOURCE,
                    f"HS6/{row['cmdCode']}/{row['flowCode']}/{row['partnerCode']}/{field}",
                    reporter,
                    "oil",
                    p,
                    metric,
                    "monthly",
                    target,
                    f"{title} {metric}"
                    + (f" · {row.get('partnerDesc', partner)}" if not world else ""),
                    origin_country=origin,
                    destination_country=destination,
                    scope=scope,
                    stale_after_days=150,
                    metadata=dict(
                        source_url="https://comtradeplus.un.org/",
                        measure=field,
                        hs_code=str(row["cmdCode"]),
                        nomenclatures=VERSIONS,
                        reporter_note=snapshot.get("reporter_note"),
                        shipment_country=partner
                        if reporter == "IN" and metric == "imports"
                        else None,
                        partner_code=row["partnerCode"],
                        partner_label=row.get("partnerDesc"),
                        definition=(
                            "India: imports country of consignment; exports customs-declared destination. Country of origin and last known export destination not compiled."
                            if reporter == "IN"
                            else "Reported primary partner; imports normally origin, exports last known destination. No mirror substitution."
                        ),
                        partner_basis_source="https://www.dgciskol.gov.in/writereaddata/Downloads/20251010175904NMDS.pdf"
                        if reporter == "IN"
                        else None,
                        caveat="HS6 cannot isolate gasoline, naphtha, diesel, jet or fuel oil. No mass-to-barrel conversion.",
                    ),
                )
                entry = grouped.setdefault(definition.id, (definition, []))
                entry[1].append(
                    Observation(
                        date,
                        convert(value, unit, target).value,
                        value,
                        unit,
                        {},
                        metadata={
                            **metadata,
                            "value_status": "not_reported"
                            if row.get("_not_reported")
                            else "missing"
                            if value is None
                            else "reported_zero"
                            if value == 0
                            else "available",
                        },
                    )
                )
    # LPG basket is explicitly propane + butanes only, never a guessed all-LPG total.
    by_dimensions = defaultdict(dict)
    for definition, points in list(grouped.values()):
        if definition.product in ("propane", "butane"):
            by_dimensions[
                (
                    definition.metric,
                    definition.unit,
                    definition.scope,
                    definition.metadata["partner_code"],
                    definition.metadata["measure"],
                )
            ][definition.product] = (definition, points)
    from dataclasses import replace

    for pair in by_dimensions.values():
        if set(pair) != {"propane", "butane"}:
            continue
        a, ap = pair["propane"]
        _, bp = pair["butane"]
        aa, bb = {p.period: p for p in ap}, {p.period: p for p in bp}
        definition = replace(
            a,
            product="lpg",
            source_series_id=a.source_series_id.replace("271112", "271112+271113"),
            title=a.title.replace("Liquefied propane", "LPG (propane + butanes)"),
            metadata={
                **a.metadata,
                "hs_code": "271112+271113",
                "definition": "Sum of propane and butanes only; both components required.",
            },
        )
        points = []
        for date in sorted(aa.keys() | bb.keys()):
            x, y = aa.get(date), bb.get(date)
            value = (
                x.original_value + y.original_value
                if x
                and y
                and x.original_value is not None
                and y.original_value is not None
                else None
            )
            unit = (
                a.unit
                if a.metadata["measure"] in ("qty", "altQty")
                else "kg"
                if a.unit == "tonnes"
                else "USD"
            )
            points.append(
                Observation(
                    date,
                    convert(value, unit, a.unit).value,
                    value,
                    unit,
                    {},
                    metadata={
                        "formula": "271112 + 271113; strict missing propagation",
                        "inputs": [
                            x.metadata if x else None,
                            y.metadata if y else None,
                        ],
                    },
                )
            )
        grouped[definition.id] = definition, points
    # Same-source national net imports, using exact matching periods and measures.
    pairs = defaultdict(dict)
    for definition, points in list(grouped.values()):
        if definition.scope == "national" and definition.product == "crude":
            pairs[(definition.unit, definition.metadata["measure"])][
                definition.metric
            ] = (definition, points)
    for pair in pairs.values():
        if set(pair) != {"imports", "exports"}:
            continue
        a, ap = pair["imports"]
        _, bp = pair["exports"]
        aa, bb = {p.period: p for p in ap}, {p.period: p for p in bp}
        definition = replace(
            a,
            metric="net_imports",
            source_series_id=a.source_series_id + "/net",
            title="Crude petroleum net imports",
            origin_country=None,
            destination_country=None,
            metadata={
                **a.metadata,
                "definition": "Imports minus exports, exact period; both required.",
            },
        )
        points = []
        for date in sorted(aa.keys() | bb.keys()):
            x, y = aa.get(date), bb.get(date)
            value = (
                x.original_value - y.original_value
                if x
                and y
                and x.original_value is not None
                and y.original_value is not None
                else None
            )
            unit = (
                a.unit
                if a.metadata["measure"] in ("qty", "altQty")
                else "kg"
                if a.unit == "tonnes"
                else "USD"
            )
            points.append(
                Observation(
                    date,
                    convert(value, unit, a.unit).value,
                    value,
                    unit,
                    {},
                    metadata={
                        "formula": "imports - exports",
                        "inputs": [
                            x.metadata if x else None,
                            y.metadata if y else None,
                        ],
                    },
                )
            )
        grouped[definition.id] = definition, points
    # The normalizer consumes one series at a time into Arrow batches. Drop the
    # parsed reporter and each consumed group instead of retaining both copies.
    del snapshot, by_dimensions, pairs
    for series_id in tuple(grouped):
        definition, points = grouped.pop(series_id)
        seen = set()
        for point in points:
            if point.period in seen:
                raise ValueError(
                    f"Duplicate normalized period: {definition.id}/{point.period}"
                )
            seen.add(point.period)
            if (
                convert(
                    point.original_value, point.original_unit, definition.unit
                ).value
                != point.value
            ):
                raise ValueError("Invalid normalized conversion")
        yield definition, points
