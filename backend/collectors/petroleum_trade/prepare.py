"""Publish immutable frontend shards. All analytics are calculated during sync."""

from collections import defaultdict
import hashlib
import json
import os
import re
import resource
import sys
from time import perf_counter
from pathlib import Path
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.heavy_slot import collector_waiting
from backend.storage.path_io import atomic_write_bytes, data_exists, read_dataset_csv
from backend.markets.energy.time import shift
from backend.collectors.petroleum_trade.normalize import census_country
from backend.collectors.petroleum_trade.preparation_cache import (
    ReporterCache,
    preparation_version,
    track_read,
)
from datetime import date, datetime, timedelta, timezone

NOTES = [
    (
        "Customs merchandise flows are separate from tanker arrivals and regulatory EPDK reports. "
        "Importer and exporter mirror reports, sources, scopes and alternate quantities are never "
        "summed into global flows. Exports already include re-exports; no separate re-export "
        "increment is added."
    ),
    (
        "Condensate is separate only where the native tariff line identifies it. HS 270900 may "
        "include condensate; HS6 light oils and other petroleum oils cannot be relabeled gasoline, "
        "diesel, jet or fuel oil. Japan import mapping follows verified annual tariff revisions "
        "from 2012. Exports identify diesel/fuel oil but kerosene includes jet and motor gasoline "
        "includes aviation use."
    ),
    (
        "Japan shares use separately published national Values by Commodity denominators when "
        "synchronized for the same month and measure; unmatched denominators remain unavailable. "
        "The Korean priority-country panel is not a national denominator. Unknown country codes and "
        "confidential chapter buckets are retained in native evidence and excluded from country rankings."
    ),
    (
        "India MEIDB imports are credited by country of consignment, not origin; origin is null and "
        "shipment_country retains the reported partner. Exports use customs-declared destination, "
        "not last known destination. The same distinction applies to India Comtrade primary-partner "
        "views. India quantities are net of packing; import values CIF, export values FOB. April "
        "2026 code changes and fuel blends remain explicit."
    ),
    "Observed lag is first retained fetch or known release minus reporting month-end; first fetch is an upper bound, never an invented publication date. Revisions retain prior immutable snapshots.",
    (
        "Census general imports use customs value; exports use FAS value and include domestic "
        "exports and re-exports. Merchandise geography includes Puerto Rico, foreign trade zones "
        "and U.S. Virgin Islands. USD and EUR are never added or FX-converted."
    ),
    "Comext EU27_2020 uses fixed membership and the published EXT_EU27_2020 denominator. EU member and EU aggregate series are never summed. Intra-EU consignment is excluded from origin analysis.",
    "Product families sum observed disjoint tariff lines. Missing/suppressed lines are not zero. Gas oil includes heating gasoil; CN 2025 gas oil includes bio-based carbon. Jet is kerosene-type jet only. Biodiesel blends remain separate.",
    "UK partner records before 2021 derive from intra-EU consignment reporting and are excluded from origin shares; the published fixed EU27 denominator is retained, so these flows enter the unidentified residual.",
    "Concentration is the lower bound from identified supplier shares of published totals; unallocated residual is shown. Incomplete panels are not renormalized to 100%.",
    (
        "Replacement uses matched reported suppliers only; new or absent supplier records are not "
        "treated as zero. Value-based changes also reflect prices. Replacement is an accounting "
        "proxy: capped non-Russian gains versus Russian decline in the same calendar month of 2021. "
        "It does not trace feedstock origin or establish causation."
    ),
    "Census customs timing, geography, crude/condensate coverage and quantities differ from EIA energy statistics. JODI energy balances use different definitions. No interchangeable totals or density conversions are assumed.",
    "Quantity 2 is an alternate published measure and is never added to quantity 1. Comext supplementary units are not supplied by this dataset and are kept native, outside quantity analytics.",
]


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def verified(root, entry):
    content = (root / entry["file"]).read_bytes()
    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError("Trade partition checksum mismatch")
    envelope = json.loads(content)
    raw = (root / envelope["raw"]).read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != entry["raw_sha256"]
        or envelope["raw_sha256"] != entry["raw_sha256"]
    ):
        raise ValueError("Raw trade checksum mismatch")
    return envelope


def measure_rows(row):
    measures = row["measures"]
    if row["source"] == "Comext":
        # A sparse cube can publish value without weight (or vice versa).
        # Include that missing component so family aggregation cannot hide it.
        measures = {**{"VALUE_IN_EUROS": None, "QUANTITY_IN_100KG": None}, **measures}
    for field, value in measures.items():
        if field == "SUPPLEMENTARY_QUANTITY":
            continue
        if field == "VALUE_IN_EUROS":
            unit = "EUR"
        elif field in ("GEN_VAL_MO", "ALL_VAL_MO"):
            unit = "USD"
        elif field == "QUANTITY_IN_100KG":
            unit = "tonnes"
            value = value / 10 if value is not None else None
        else:
            unit = row.get("units", {}).get(field)
            if not unit or unit in ("-", "N/A", "X"):
                continue
            factors = {
                "kg": ("tonnes", 0.001),
                "litres": ("m3", 0.001),
                "BBL": ("bbl", 1),
                "T": ("tonnes", 1),
                "KGM": ("tonnes", 0.001),
                "L": ("m3", 0.001),
                "LIT": ("m3", 0.001),
                "M3": ("m3", 1),
                "KG": ("tonnes", 0.001),
                "KGS": ("tonnes", 0.001),
                "TON": ("tonnes", 1),
                "MT": ("tonnes", 1),
                "KL": ("m3", 1),
                "thousand JPY": ("JPY", 1000),
                "million USD": ("USD", 1000000),
            }
            if unit in factors:
                unit, factor = factors[unit]
                value = value * factor if value is not None else None
        yield field, unit, value


def reused_comtrade(root, path, timings, inputs):
    """Reuse audited snapshots; do not collect or copy a second Comtrade dataset."""
    from backend.collectors.comtrade.adapter import load_snapshot

    started = perf_counter()
    content = track_read(path, inputs, root)
    snapshot = json.loads(content)
    digest = hashlib.sha256(content).hexdigest()
    del content
    for partition in snapshot["periods"].values():
        raw_hashes = partition.get("raw", [])
        if not raw_hashes:
            raise ValueError("Comtrade raw provenance missing")
        for raw_hash in raw_hashes:
            if not re.fullmatch(r"[a-f0-9]{64}", raw_hash):
                raise ValueError("Invalid Comtrade raw checksum")
            raw = track_read(root / f"data/raw/comtrade/{raw_hash}.json", inputs, root)
            if hashlib.sha256(raw).hexdigest() != raw_hash:
                raise ValueError("Comtrade raw checksum mismatch")
    timings["input_reading"] += perf_counter() - started
    started = perf_counter()
    rows = []
    for definition, points in load_snapshot(snapshot):
        if definition.metric not in (
            "imports",
            "exports",
        ) or definition.scope not in ("national", "bilateral"):
            continue
        for point in points:
            partition = snapshot["periods"][point.period[:7].replace("-", "")]
            meta = definition.metadata
            partner = (
                definition.origin_country
                if definition.metric == "imports"
                else definition.destination_country
            )
            rows.append(
                dict(
                    source="UN Comtrade",
                    reporter=definition.country,
                    product=definition.product,
                    flow=definition.metric,
                    district="national",
                    district_name="National",
                    period=point.period[:7],
                    partner=partner if definition.scope == "bilateral" else "WORLD",
                    partner_name=meta.get("partner_label") or "World",
                    partner_kind="country"
                    if definition.scope == "bilateral"
                    else "total",
                    code=meta["hs_code"],
                    classification="HS6",
                    classification_year=int(point.period[:4]),
                    code_label=definition.title,
                    measures={meta["measure"]: point.value},
                    units={meta["measure"]: definition.unit},
                    partner_basis="reported primary partner; imports normally origin, exports destination",
                    source_url=meta["source_url"],
                    published_at=partition.get("availability", {}).get("lastReleased"),
                    fetched_at=partition.get("fetched_at"),
                    first_seen_at=(point.metadata.get("native") or {}).get(
                        "_first_seen_at"
                    )
                    or partition.get("fetched_at"),
                    release_status="revisable",
                    reexports="included in exports",
                )
            )
            rows[-1]["raw_response_sha256"] = partition["raw"]
            native = point.metadata.get("native") or {}
            estimate_field = {
                "netWgt": "isNetWgtEstimated",
                "qty": "isQtyEstimated",
                "altQty": "isAltQtyEstimated",
            }.get(meta["measure"])
            rows[-1]["quantity_estimated"] = (
                native.get(estimate_field) if estimate_field else None
            )
            if definition.country == "IN":
                rows[-1]["partner_basis"] = (
                    "country of consignment"
                    if definition.metric == "imports"
                    else "customs-declared destination; last known destination not compiled"
                )
                if definition.metric == "imports":
                    rows[-1]["partner"] = (
                        meta.get("shipment_country") or partner or "WORLD"
                    )
    timings["normalization"] += perf_counter() - started
    return (
        str(path.relative_to(root)),
        dict(
            source="UN Comtrade",
            records=len(rows),
            checked_at=None,
            raw_sha256=digest,
        ),
        dict(rows=rows, raw_sha256=digest),
    )


def observation_metadata(row, envelope, entry, measure=None):
    import calendar

    year, month = map(int, row["period"].split("-"))
    end = date(year, month, calendar.monthrange(year, month)[1])
    published = row.get("published_at")
    fetched = (
        row.get("fetched_at") or envelope.get("fetched_at") or entry.get("checked_at")
    )
    first_seen = (
        row.get("measure_first_seen_at", {}).get(measure)
        or row.get("first_seen_at")
        or fetched
    )

    def lag(stamp):
        try:
            return (date.fromisoformat(stamp[:10]) - end).days if stamp else None
        except (TypeError, ValueError):
            return None

    is_country = row["partner_kind"] == "country"
    partner = row["partner"] if is_country else None
    if row["source"] == "Census" and is_country:
        try:
            partner = census_country(row["partner_name"])["iso2"]
        except ValueError:
            partner = None
    origin = partner if row["flow"] == "imports" else row["reporter"]
    if (
        "origin basis unverified" in row.get("partner_basis", "")
        or row.get("partner_basis") == "country of consignment"
    ):
        origin = None if row["flow"] == "imports" else origin
    destination = row["reporter"] if row["flow"] == "imports" else partner
    if row.get("dataset_kind") == "regulatory" and row["flow"] == "exports":
        destination = None
    return dict(
        partner_iso2=partner,
        origin_country=origin,
        goods_origin_country=origin if row["flow"] == "imports" else None,
        exporter_country=row["reporter"] if row["flow"] == "exports" else None,
        reported_flow_from_country=partner
        if row["flow"] == "imports"
        else row["reporter"],
        reported_flow_to_country=row["reporter"]
        if row["flow"] == "imports"
        else partner,
        destination_country=destination,
        partner_basis=row.get("partner_basis"),
        quantity_estimated=row.get("quantity_estimated"),
        source_total_inconsistent=row.get("source_total_inconsistent", False),
        validation_flags=row.get("validation_flags", {}),
        dataset_kind=row.get("dataset_kind", "customs"),
        revised_at=row.get("revised_at"),
        classification_source=row.get("classification_source"),
        classification_sha256=row.get("classification_sha256"),
        published_at=published,
        fetched_at=fetched,
        first_seen_at=first_seen,
        shipment_country=partner
        if row.get("partner_basis") == "country of consignment"
        else None,
        partner_basis_source=row.get("partner_basis_source"),
        raw_response_sha256=row.get(
            "raw_response_sha256",
            [entry["raw_sha256"]] if entry.get("raw_sha256") else [],
        ),
        publication_basis=row.get(
            "publication_basis",
            "release vintage date; first publication may be earlier",
        ),
        publication_lag_days=lag(published),
        observed_fetch_lag_days=lag(first_seen),
        release_status=row.get("release_status", "revisable"),
        source_url=row.get("source_url")
        or envelope.get("task", {}).get("url")
        or (
            "https://ec.europa.eu/eurostat/api/comext/dissemination/statistics/1.0/data/DS-045409"
            if row["source"] == "Comext"
            else "https://api.census.gov/data/timeseries/intltrade/"
            + row["flow"]
            + ("/porths" if row["district"].startswith("port:") else "/hs")
            if row["source"] == "Census"
            else None
        ),
        reexports=row.get(
            "reexports", "included in export total; no separate increment"
        ),
    )


def change(value, previous):
    return {
        "change": value - previous
        if value is not None and previous is not None
        else None,
        "pct": 100 * (value / previous - 1) if value is not None and previous else None,
    }


def analyze(rows):
    """Rows are already a single source/reporter/product/flow/district/measure/unit."""
    by_period = defaultdict(dict)
    for row in rows:
        if row["partner"] in by_period[row["period"]]:
            raise ValueError("Duplicate analytical partner")
        by_period[row["period"]][row["partner"]] = row

    def denominator(partners):
        if any(
            r.get("source") in ("Japan Customs", "India TradeStat", "EPDK regulatory")
            for r in partners.values()
        ) and (
            len({r.get("published_at") for r in partners.values()}) > 1
            or any(r.get("mixed_publication_vintages") for r in partners.values())
        ):
            return None  # National and bilateral revision vintages must agree.
        if any(r.get("source_total_inconsistent") for r in partners.values()):
            return None
        totals = [r["value"] for r in partners.values() if r["partner_kind"] == "total"]
        total = totals[0] if len(totals) == 1 else None
        identified = sum(
            r["value"]
            for r in partners.values()
            if r["partner_kind"] == "country" and r["value"] is not None
        )
        return (
            total
            if total is not None and total > 0 and identified <= total * 1.000001
            else None
        )

    for period, partners in sorted(by_period.items()):
        totals = [r for r in partners.values() if r["partner_kind"] == "total"]
        total = totals[0]["value"] if len(totals) == 1 else None
        countries = [r for r in partners.values() if r["partner_kind"] == "country"]
        ranked = sorted(
            (r for r in countries if r["value"] is not None),
            key=lambda r: (-r["value"], r["partner"]),
        )
        ranks = {}
        last_value = None
        rank = 0
        for position, r in enumerate(ranked, 1):
            if position == 1 or r["value"] != last_value:
                rank = position
            ranks[r["partner"]] = rank
            last_value = r["value"]
        good_total = total is not None and total > 0
        coverage = (
            sum(r["value"] for r in countries if r["value"] is not None) / total
            if good_total
            else None
        )
        # Duplicate or incomparable numerator/denominator -> suppress share analytics.
        good_total = good_total and coverage <= 1.000001
        vintage_match = not any(
            r.get("source") in ("Japan Customs", "India TradeStat", "EPDK regulatory")
            for r in partners.values()
        ) or (
            len({r.get("published_at") for r in partners.values()}) <= 1
            and not any(r.get("mixed_publication_vintages") for r in partners.values())
        )
        good_total = (
            good_total
            and vintage_match
            and not any(r.get("source_total_inconsistent") for r in partners.values())
        )
        hhi = (
            sum(
                (r["value"] / total * 100) ** 2
                for r in countries
                if r["value"] is not None
            )
            if good_total
            else None
        )
        previous_period = shift(period + "-01", "monthly", -1)[:7]
        last_year = shift(period + "-01", "monthly", -12)[:7]
        baseline = "2021" + period[4:]
        current_codes = sorted(totals[0].get("codes", [])) if len(totals) == 1 else []

        def comparable_denominator(other_period):
            others = by_period.get(other_period, {})
            candidates = [r for r in others.values() if r["partner_kind"] == "total"]
            if len(candidates) == 1 and current_codes == sorted(
                candidates[0].get("codes", [])
            ):
                return denominator(others)
            return None

        base_total = comparable_denominator(baseline)
        previous_total = comparable_denominator(previous_period)
        year_total = comparable_denominator(last_year)
        rolling_months = [
            by_period.get(month, {})
            for month in (
                period,
                previous_period,
                shift(period + "-01", "monthly", -2)[:7],
            )
        ]
        for row in partners.values():
            value = row["value"]
            previous = (
                by_period.get(previous_period, {}).get(row["partner"], {}).get("value")
            )
            year = by_period.get(last_year, {}).get(row["partner"], {}).get("value")
            previous_row = by_period.get(previous_period, {}).get(row["partner"], {})
            year_row = by_period.get(last_year, {}).get(row["partner"], {})
            mom_comparable = sorted(row.get("codes", [])) == sorted(
                previous_row.get("codes", [])
            )
            yoy_comparable = sorted(row.get("codes", [])) == sorted(
                year_row.get("codes", [])
            )
            base = (
                by_period.get(baseline, {}).get(row["partner"], {}).get("value")
                if period > "2021-12"
                else None
            )
            base_row = by_period.get(baseline, {}).get(row["partner"], {})
            if sorted(row.get("codes", [])) != sorted(base_row.get("codes", [])):
                base = None
            window_rows = [month.get(row["partner"], {}) for month in rolling_months]
            window = [r.get("value") for r in window_rows]
            window_comparable = all(
                sorted(r.get("codes", [])) == sorted(row.get("codes", []))
                for r in window_rows
            )
            row.update(
                mom=change(value, previous if mom_comparable else None),
                yoy=change(value, year if yoy_comparable else None),
                baseline_2021=base,
                mom_comparable=mom_comparable,
                yoy_comparable=yoy_comparable,
                denominator_status="revision_vintage_mismatch"
                if not vintage_match
                else "published"
                if good_total
                else "unavailable_or_inconsistent",
                baseline_change=change(value, base)["change"],
                rolling_3m=sum(window) / 3
                if window_comparable and all(v is not None for v in window)
                else None,
                share_is_lower_bound=bool(
                    totals
                    and sorted(row.get("codes", []))
                    != sorted(totals[0].get("codes", []))
                ),
                share_pct=100 * value / total
                if good_total and value is not None and row["partner_kind"] == "country"
                else None,
                hhi_lower_bound=hhi if row["partner_kind"] == "total" else None,
                identified_coverage_pct=coverage * 100
                if good_total and row["partner_kind"] == "total"
                else None,
            )
            row["share_change_pp"] = (
                row["share_pct"] - 100 * base / base_total
                if row["share_pct"] is not None and base is not None and base_total
                else None
            )
            row["rank"] = ranks.get(row["partner"])
            row["share_mom_pp"] = (
                row["share_pct"] - 100 * previous / previous_total
                if mom_comparable
                and row["share_pct"] is not None
                and previous is not None
                and previous_total
                else None
            )
            row["share_yoy_pp"] = (
                row["share_pct"] - 100 * year / year_total
                if yoy_comparable
                and row["share_pct"] is not None
                and year is not None
                and year_total
                else None
            )
        russian = next(
            (r for r in countries if r["partner"] == "RU" or r["partner"] == "4621"),
            None,
        )
        matched_gains = [
            max(0, r["baseline_change"])
            for r in countries
            if r is not russian and r["baseline_change"] is not None
        ]
        gains = sum(matched_gains) if matched_gains else None
        decline = (
            max(0, -russian["baseline_change"])
            if russian and russian["baseline_change"] is not None
            else None
        )
        for row in totals:
            imports = row.get("flow", "imports") == "imports"
            row.update(
                russian_share_pct=russian["share_pct"] if russian else None,
                unidentified_value=max(
                    0,
                    total
                    - sum(r["value"] for r in countries if r["value"] is not None),
                )
                if good_total
                else None,
                unidentified_share_pct=max(0, 100 - coverage * 100)
                if good_total
                else None,
                russian_decline_vs_2021=decline if imports else None,
                non_russian_gains_vs_2021=gains if imports else None,
                replacement_proxy_pct=min(gains / decline, 1) * 100
                if imports and decline and gains is not None
                else None,
            )
    return sorted(rows, key=lambda r: (r["period"], r["partner"]))


def comparisons(root, slices):
    """Matched monthly barrel context; customs and energy totals remain distinct."""
    import calendar
    from backend.collectors.petroleum_trade.normalize import number

    census_months = {}
    for entry in slices:
        if (
            entry["source"],
            entry["product"],
            entry["flow"],
            entry["district"],
            entry["measure"],
        ) != ("Census", "crude", "imports", "-", "GEN_QY1_MO") or entry["unit"] not in (
            "BBL",
            "bbl",
        ):
            continue
        for row in entry["rows"]:
            if row["partner_kind"] == "total":
                census_months[row["period"]] = row["value"]
    paths = {
        "JODI": root / "data/clean/jodi/crude_imports_kbd.csv",
        "EIA": root / "data/clean/eia_petroleum/company.csv",
    }
    detail = (
        "Monthly US crude context only; definition_match=false. JODI KBD × calendar days × 1000; "
        "EIA-814 reported company MBBL × 1000, including territories and excluding national estimates. "
        "Native Census BBL only. Customs geography, timing and crude/condensate definitions differ. "
        "Weekly EIA estimates are not reconciled."
    )
    if not census_months:
        return dict(
            status="unavailable",
            rows=[],
            sources={
                k: "no_compatible_census_months" if data_exists(p) else "unavailable"
                for k, p in paths.items()
            },
            detail=detail,
        )
    values = {}
    statuses = {}

    def period(text):
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", text):
            raise ValueError("Invalid comparison month")
        return text

    for source, path in paths.items():
        if not data_exists(path):
            statuses[source] = "unavailable"
            continue
        monthly = {}
        missing = set()
        try:
            frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
            required = (
                {"REF_AREA", "UNIT_MEASURE", "TIME_PERIOD", "OBS_VALUE"}
                if source == "JODI"
                else {"period", "units", "value", "PROD_NAME"}
            )
            if not required <= set(frame.columns):
                raise ValueError("Unexpected comparison columns")
            for row in frame.to_dict("records"):
                if source == "JODI":
                    if (
                        row["REF_AREA"] not in ("US", "USA")
                        or row["UNIT_MEASURE"] != "KBD"
                    ):
                        continue
                    p = period(row["TIME_PERIOD"])
                    if p not in census_months:
                        continue
                    if p in monthly:
                        raise ValueError("Duplicate JODI month")
                    v = number(row["OBS_VALUE"])
                    y, m = map(int, p.split("-"))
                    monthly[p] = (
                        v * calendar.monthrange(y, m)[1] * 1000
                        if v is not None
                        else None
                    )
                else:
                    if row["PROD_NAME"].strip().upper() not in (
                        "CRUDE OIL",
                        "CRUDE OIL,FOREIGN",
                    ):
                        continue
                    p = period(row["period"])
                    if p not in census_months:
                        continue
                    if row["units"] != "MBBL":
                        raise ValueError("Unexpected EIA comparison units")
                    v = number(row["value"])
                    if v is None:
                        missing.add(p)
                    monthly[p] = monthly.get(p, 0) + (v * 1000 if v is not None else 0)
            values[source] = {
                p: None if p in missing else v for p, v in monthly.items()
            }
            statuses[source] = "context_only" if monthly else "no_matching_months"
        except (OSError, ValueError, KeyError):
            # A broken contextual file must not prevent publication of customs data.
            statuses[source] = "invalid_or_unreadable_source"
    matched = []
    for p, v in sorted(census_months.items()):
        if any(p in data for data in values.values()):
            matched.append(
                dict(
                    period=p,
                    census_bbl=v,
                    jodi_bbl=values.get("JODI", {}).get(p),
                    eia_reported_bbl=values.get("EIA", {}).get(p),
                    definition_match=False,
                )
            )
    return dict(
        status="context_only" if matched else "no_compatible_units",
        rows=matched,
        sources=statuses,
        detail=detail,
    )


# Superseded content-addressed slices stay this long after a newer publication (readers holding the previous
# index, the web server's cached copy); without pruning every republication keeps its predecessor.
SLICE_GRACE_DAYS = 7
# Resuming rereads the finished reporters' checkpoints, so work this long before handing over the memory slot.
YIELD_AFTER_SECONDS = 15 * 60


class PreparationYielded(Exception):
    """Stopped at a saved checkpoint because a collector waits for the memory slot."""


def prune_slices(root, live, now=None, delete=False):
    """Unreferenced slices past the grace period: listed in reports/petroleum_trade_slice_cleanup.json, and removed
    only with delete=True (PETROLEUM_TRADE_PRUNE_SLICES=1 in prepare). Returns how many qualify."""
    base = root / "data/derived/petroleum_trade"
    now = now or datetime.now(timezone.utc)
    cutoff = now.timestamp() - SLICE_GRACE_DAYS * 86400
    candidates = []
    with os.scandir(base / "slices") as entries:
        for entry in entries:
            if entry.name.endswith(".json") and f"slices/{entry.name}" not in live:
                stat = entry.stat()
                if stat.st_mtime < cutoff:
                    candidates.append((entry.path, stat.st_size))
    if delete:
        for path, _ in candidates:
            os.unlink(path)
    atomic_write_json(
        dict(
            checked_at=now.isoformat(timespec="seconds"),
            grace_days=SLICE_GRACE_DAYS,
            deleted=delete,
            referenced=len(live),
            candidates=len(candidates),
            candidate_bytes=sum(size for _, size in candidates),
        ),
        root / "reports/petroleum_trade_slice_cleanup.json",
    )
    return len(candidates)


def cleanup_due(root, now=None):
    """Checking ~90,000 slices takes many minutes on the external drive, so once per grace period is enough."""
    report = read(root / "reports/petroleum_trade_slice_cleanup.json", {})
    checked = report.get("checked_at")
    now = now or datetime.now(timezone.utc)
    return not checked or now - datetime.fromisoformat(checked) >= timedelta(
        days=SLICE_GRACE_DAYS
    )


def _prepare_group(
    root, envelopes, code_years, code_reference, partition_coverage, timings
):
    started = perf_counter()
    grouped = {}
    fine_keys = {
        (
            r["source"],
            r["reporter"],
            r["period"],
            r["flow"],
            r["district"],
            r["code"][:6],
            m,
        )
        for _, _, e in envelopes
        for r in e["rows"]
        if len(r["code"]) == 8 and r["source"] == "India TradeStat"
        for m in r["measures"]
    }
    epdk_report_flows = {
        (r["period"], r["flow"])
        for _, _, e in envelopes
        if e.get("task", {}).get("kind") in ("report", "pdf")
        for r in e["rows"]
        if r["source"] == "EPDK regulatory"
    }
    for key, entry, envelope in envelopes:
        partition_coverage.append(
            dict(
                id=key,
                source=entry["source"],
                records=entry["records"],
                checked_at=entry["checked_at"],
            )
        )
        for row in envelope["rows"]:
            if (
                row["source"] == "EPDK regulatory"
                and envelope.get("task", {}).get("kind") == "annex"
                and (row["period"], row["flow"]) in epdk_report_flows
            ):
                continue  # Native report and annex are overlapping views, never increments.
            code_id = (row["source"], row["classification"], row["code"])
            code_years[code_id].add(row["classification_year"])
            code_reference[code_id] = dict(
                code=row["code"],
                source=row["source"],
                classification=row["classification"],
                label=row["code_label"],
                product=row["product"],
                native_product_definitions=row.get("native_product_definitions", []),
                classification_source=row.get("classification_source"),
            )
            if row["partner_kind"] == "excluded":
                continue
            if row["source"] == "Census" and row["partner_kind"] == "country":
                try:
                    census_country(row["partner_name"])
                except ValueError:
                    continue  # Unresolved country/aggregate areas are never ranked.
            for measure, unit, value in measure_rows(row):
                if (
                    len(row["code"]) == 6
                    and (
                        row["source"],
                        row["reporter"],
                        row["period"],
                        row["flow"],
                        row["district"],
                        row["code"],
                        measure,
                    )
                    in fine_keys
                ):
                    continue  # A collected native HS8 panel replaces its overlapping HS6 parent.
                slice_key = tuple(
                    row[k]
                    for k in ("source", "reporter", "product", "flow", "district")
                ) + (measure, unit)
                obs_key = slice_key + (row["period"], row["partner"])
                item = grouped.get(obs_key)
                if item is None:
                    item = grouped[obs_key] = dict(
                        source=row["source"],
                        reporter=row["reporter"],
                        product=row["product"],
                        flow=row["flow"],
                        district=row["district"],
                        district_name=row["district_name"],
                        measure=measure,
                        unit=unit,
                        period=row["period"],
                        partner=row["partner"],
                        partner_name=row["partner_name"],
                        partner_kind=row["partner_kind"],
                        value=0.0,
                        missing=False,
                        codes=[],
                        lineage=[],
                        inputs=[],
                    )
                metadata = observation_metadata(row, envelope, entry, measure)
                item["inputs"].append(
                    dict(
                        code=row["code"],
                        measure=measure,
                        native_unit=row.get("units", {}).get(measure),
                        **metadata,
                    )
                )
                if len(item["inputs"]) == 1:
                    item.update(metadata)
                if row["code"] in item["codes"]:
                    raise ValueError(
                        "Overlapping trade partitions; refusing double count"
                    )
                item["codes"].append(row["code"])
                item["lineage"].append(entry["raw_sha256"])
                if value is None:
                    item["missing"] = True
                else:
                    item["value"] += value
    slices = {}
    for obs_key, row in grouped.items():
        if row.pop("missing"):
            row["value"] = None
        row["lineage"] = sorted(set(row["lineage"]))
        inputs = row["inputs"]
        row["raw_response_sha256"] = sorted(
            {h for i in inputs for h in i["raw_response_sha256"]}
        )
        row["source_urls"] = sorted(
            {i["source_url"] for i in inputs if i.get("source_url")}
        )
        row["source_url"] = (
            row["source_urls"][0] if len(row["source_urls"]) == 1 else None
        )
        row["quantity_estimated"] = (
            True
            if any(i.get("quantity_estimated") for i in inputs)
            else False
            if all(i.get("quantity_estimated") is False for i in inputs)
            else None
        )
        row["source_total_inconsistent"] = any(
            i.get("source_total_inconsistent") for i in inputs
        )
        row["mixed_publication_vintages"] = len({i["published_at"] for i in inputs}) > 1
        for field in ("first_seen_at", "fetched_at", "published_at"):
            stamps = [i.get(field) for i in inputs]
            row[field] = max(stamps) if all(stamps) else None
        import calendar

        y, m = map(int, row["period"].split("-"))
        end = date(y, m, calendar.monthrange(y, m)[1])
        for field, stamp in [
            ("publication_lag_days", row["published_at"]),
            ("observed_fetch_lag_days", row["first_seen_at"]),
        ]:
            row[field] = (date.fromisoformat(stamp[:10]) - end).days if stamp else None
        slices.setdefault(obs_key[:7], []).append(row)
    timings["aggregation"] += perf_counter() - started
    started = perf_counter()
    index = []
    comparison_slices = []
    coverage_by_source = defaultdict(lambda: (set(), set()))
    for key, rows in slices.items():
        rows = analyze(rows)
        periods = {r["period"] for r in rows}
        first_period = min(periods)
        last_period = max(periods)
        meta = dict(
            zip(
                (
                    "source",
                    "reporter",
                    "product",
                    "flow",
                    "district",
                    "measure",
                    "unit",
                ),
                key,
            )
        )
        slice_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:20]
        body = dict(schema_version=1, meta=meta, rows=rows)
        content = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        digest = hashlib.sha256(content).hexdigest()
        file = f"slices/{slice_id}-{digest[:20]}.json"
        target = root / "data/derived/petroleum_trade" / file
        # Keep verified content-addressed files and their existing inode.
        timings["index_preparation"] += perf_counter() - started
        started = perf_counter()
        try:
            with target.open("rb") as handle:
                unchanged = (
                    os.fstat(handle.fileno()).st_size == len(content)
                    and hashlib.file_digest(handle, "sha256").hexdigest() == digest
                )
        except FileNotFoundError:
            unchanged = False
        if not unchanged:
            atomic_write_bytes(target, content)
        timings["publication"] += perf_counter() - started
        started = perf_counter()
        index.append(
            dict(
                id=slice_id,
                **meta,
                district_name=rows[0]["district_name"],
                file=file,
                sha256=digest,
                first_period=first_period,
                last_period=last_period,
                records=len(rows),
                reporting_age_days=(
                    datetime.now(timezone.utc).date()
                    - date.fromisoformat(last_period + "-01")
                ).days,
                observed_months=len(periods),
                numeric_months=len(
                    {r["period"] for r in rows if r["value"] is not None}
                ),
                latest_numeric_partner_count=len(
                    {
                        r["partner_iso2"]
                        for r in rows
                        if r["period"] == last_period
                        and r["partner_kind"] == "country"
                        and r.get("partner_iso2")
                        and r["value"] is not None
                    }
                ),
                missing_months=[
                    shift(first_period + "-01", "monthly", n)[:7]
                    for n in range(
                        (int(last_period[:4]) - int(first_period[:4])) * 12
                        + int(last_period[5:])
                        - int(first_period[5:])
                        + 1
                    )
                    if shift(first_period + "-01", "monthly", n)[:7] not in periods
                ],
                latest_partners=sorted(
                    {
                        r["partner_iso2"]
                        for r in rows
                        if r["period"] == last_period
                        and r["partner_kind"] == "country"
                        and r["partner_iso2"]
                    }
                ),
                partners=sorted(
                    {
                        r["partner_iso2"]
                        for r in rows
                        if r["partner_kind"] == "country" and r["partner_iso2"]
                    }
                ),
            )
        )
        source_periods, source_partners = coverage_by_source[meta["source"]]
        source_periods.update(periods)
        source_partners.update(r["partner_iso2"] for r in rows if r.get("partner_iso2"))
        if key[0] == "Census" and key[2:] in (
            ("crude", "imports", "-", "GEN_QY1_MO", "BBL"),
            ("crude", "imports", "-", "GEN_QY1_MO", "bbl"),
        ):
            comparison_slices.append(
                dict(**meta, rows=[r for r in rows if r["partner_kind"] == "total"])
            )
    timings["index_preparation"] += perf_counter() - started
    return index, comparison_slices, coverage_by_source


def _partition_groups(root, partitions, timings):
    by_source = defaultdict(list)
    for key, entry in partitions.items():
        by_source[entry["source"]].append((key, entry))
    for source, entries in by_source.items():
        started = perf_counter()
        envelopes = [(key, entry, verified(root, entry)) for key, entry in entries]
        timings["input_reading"] += perf_counter() - started
        yield source, envelopes
        del envelopes


def _log_timings(group, timings):
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_bytes = rss if sys.platform == "darwin" else rss * 1024
    print(
        "PETROLEUM PREPARE "
        + json.dumps(
            dict(
                group=group,
                seconds={k: round(v, 2) for k, v in timings.items()},
                peak_rss_mib=round(rss_bytes / 2**20, 1),
            )
        ),
        flush=True,
    )


def prepare(root=ROOT):
    root = Path(root)
    timings = defaultdict(float)
    began = started = perf_counter()
    manifest = read(
        root / "data/clean/petroleum_trade/manifest.json", {"partitions": {}}
    )
    timings["input_reading"] += perf_counter() - started
    code_years, code_reference = defaultdict(set), {}
    partition_coverage, index, comparison_slices = [], [], []
    coverage_by_source = defaultdict(lambda: (set(), set()))
    for group, envelopes in _partition_groups(root, manifest["partitions"], timings):
        group_index, group_comparisons, group_coverage = _prepare_group(
            root, envelopes, code_years, code_reference, partition_coverage, timings
        )
        index.extend(group_index)
        comparison_slices.extend(group_comparisons)
        for source, (periods, partners) in group_coverage.items():
            source_periods, source_partners = coverage_by_source[source]
            source_periods.update(periods)
            source_partners.update(partners)
        del envelopes
        _log_timings(group, timings)
    started = perf_counter()
    version = preparation_version()
    for path in sorted((root / "data/clean/comtrade").glob("*.json")):
        started = perf_counter()
        cache = ReporterCache(root, path, version)
        cached = cache.load()
        timings["input_reading"] += perf_counter() - started
        if cached is None:
            fingerprints, refs, partitions = {}, {}, []
            years = defaultdict(set)
            envelope = reused_comtrade(root, path, timings, fingerprints)
            entries, _, coverage = _prepare_group(
                root, [envelope], years, refs, partitions, timings
            )
            del envelope
            cached = dict(
                entries=entries,
                partition=partitions,
                references=[
                    [key, ref, sorted(years[key])] for key, ref in refs.items()
                ],
                coverage={
                    source: [sorted(periods), sorted(partners)]
                    for source, (periods, partners) in coverage.items()
                },
            )
            started = perf_counter()
            cache.save(fingerprints, **cached)
            timings["publication"] += perf_counter() - started
            if perf_counter() - began >= YIELD_AFTER_SECONDS and collector_waiting():
                raise PreparationYielded(path.stem)
        else:
            today = datetime.now(timezone.utc).date()
            for item in cached["entries"]:
                item["reporting_age_days"] = (
                    today - date.fromisoformat(item["last_period"] + "-01")
                ).days
        index.extend(cached["entries"])
        partition_coverage.extend(cached["partition"])
        for key, ref, years in cached["references"]:
            key = tuple(key)
            code_reference[key] = ref
            code_years[key].update(years)
        for source, (periods, partners) in cached["coverage"].items():
            source_periods, source_partners = coverage_by_source[source]
            source_periods.update(periods)
            source_partners.update(partners)
        _log_timings(f"UN Comtrade/{path.stem}", timings)
    started = perf_counter()
    codes = [
        dict(**ref, observed_years=sorted(code_years[key]))
        for key, ref in code_reference.items()
    ]
    result = dict(
        schema_version=1,
        published_at=utc_now(),
        slices=index,
        health=read(root / "state/petroleum_trade_health.json", {}),
        notes=NOTES,
        coverage=partition_coverage,
        code_reference=codes,
        mapping=read(root / "config/petroleum_trade.json", {}),
        comparisons=comparisons(root, comparison_slices),
        latency={
            "Census": "Monthly, typically about 5–6 weeks; revisions follow. API availability must be checked.",
            "Comext": "Monthly; extra-EU national transmission deadline 40 days, dissemination follows; revisions and confidentiality can delay detail.",
        },
    )
    national = read(root / "config/bilateral_trade.json", {})
    result["source_coverage"] = national.get("sources", {})
    result["priority_partners"] = national.get("priority_partners", [])
    result["revision_events"] = len(
        list((root / "data/clean/petroleum_trade/revisions").glob("*.json"))
    )
    result["actual_coverage"] = [
        dict(
            source=s["source"],
            reporter=s["reporter"],
            product=s["product"],
            flow=s["flow"],
            measure=s["measure"],
            unit=s["unit"],
            numeric_months=s["numeric_months"],
            latest_numeric_partner_count=s["latest_numeric_partner_count"],
            first_period=s["first_period"],
            last_period=s["last_period"],
            observed_months=s["observed_months"],
            missing_months=s["missing_months"],
            partner_count=len(s["partners"]),
            latest_partner_count=len(s["latest_partners"]),
            missing_latest_priority_partners=[
                p for p in result["priority_partners"] if p not in s["latest_partners"]
            ],
            missing_priority_partners=[
                p for p in result["priority_partners"] if p not in s["partners"]
            ],
        )
        for s in index
        if s["district"] in ("national", "-")
    ]
    result["health"].setdefault("sources", {}).update(
        read(root / "state/bilateral_trade_health.json", {}).get("sources", {})
    )
    comtrade_state = read(root / "state/comtrade_sync.json", {})
    if comtrade_state:
        result["health"]["sources"]["UN Comtrade"] = dict(
            status=comtrade_state.get("status", "unknown"),
            detail=comtrade_state.get("detail", ""),
            access_mode=comtrade_state.get("access_mode", "public_preview_partitioned"),
        )
    result["latency"].update(
        {
            "Japan Customs": "Release date and status retained from e-Stat; monthly observations exclude annual totals.",
            "Korea Customs": "Publication date unavailable from API; first observed fetch retained.",
            "EPDK regulatory": "Official first publication and revision dates when supplied; monthly license-holder reporting, not customs.",
            "India TradeStat": "Portal dissemination vintage; actual first-publication date unavailable.",
            "UN Comtrade": "Reporter release metadata; reporter-dependent lag. Existing collector reused; public preview queries are partitioned and truncation checked.",
        }
    )
    summary = []
    for source, (periods, partners) in sorted(coverage_by_source.items()):
        selected = [item for item in index if item["source"] == source]
        summary.append(
            dict(
                source=source,
                slices=len(selected),
                analytical_rows=sum(s["records"] for s in selected),
                months=len(periods),
                start=min(periods),
                end=max(periods),
                partners=len(partners),
            )
        )
    result["actual_source_summary"] = summary
    timings["index_preparation"] += perf_counter() - started
    started = perf_counter()
    atomic_write_json(
        dict(published_at=result["published_at"], sources=summary),
        root / "reports/bilateral_trade_coverage_summary.json",
    )
    atomic_write_json(
        dict(
            published_at=result["published_at"],
            coverage=result["actual_coverage"],
            sources=result["source_coverage"],
            health=result["health"],
            revision_events=result["revision_events"],
        ),
        root / "reports/bilateral_trade_coverage.json",
    )
    atomic_write_json(result, root / "data/derived/petroleum_trade/index.json")
    try:
        if cleanup_due(root):
            prune_slices(
                root,
                {s["file"] for s in index},
                delete=os.getenv("PETROLEUM_TRADE_PRUNE_SLICES", "").strip() == "1",
            )
    except OSError as exc:
        print(f"PETROLEUM PREPARE cleanup deferred: {exc}", flush=True)
    timings["publication"] += perf_counter() - started
    _log_timings("complete", timings)
    return result
