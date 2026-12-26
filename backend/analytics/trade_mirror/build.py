"""Source-aware crude mirror flows for exporters with thin or stale own reporting.

Offline: reads the checksum-verified petroleum_trade publication, EIA-814 company imports and JODI crude exports.
Importer-reported (mirror) and exporter-reported (direct) records stay separate; a sum of observed destinations
is a lower bound labelled as such, never a national export total. Missing routes stay missing.
"""

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from time import perf_counter


from backend.markets.energy.countries import by_iso2, country
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import (
    atomic_write_bytes,
    data_digest,
    data_exists,
    read_dataset_csv,
)
from backend.analytics.trade_mirror.bilateral import build_bilateral
from backend.analytics.trade_mirror.rules import (
    basis_class,
    market_of,
    read_json,
    reporter_month_source,
    select,
)
from backend.common.seasonal_dates import month_range

SCHEMA_VERSION = 1
METHOD_VERSION = 2
EIA_COMPANY = "data/clean/eia_petroleum/company.csv"
JODI_EXPORTS = "data/clean/jodi/crude_exports_kbd.csv"
UPSTREAM = "data/derived/petroleum_trade"
OUT = "data/derived/trade_mirror"
OBSERVED, ZERO, NOT_LISTED, SUPPRESSED, NOT_PUBLISHED = (
    "observed",
    "reported_zero",
    "not_listed",
    "suppressed",
    "not_published",
)

NOTES = [
    "Mirror records are imports reported by an importing country with the exporter as partner. Direct records are "
    "the exporter's own reports (UN Comtrade exports by destination, JODI crude export totals). The two are never "
    "summed, netted or substituted for one another; comparisons show them side by side.",
    "An observed-destination subtotal adds only the importing markets that published a numeric quantity for the "
    "month, in one native unit. It is a lower bound on what reached those markets, not national exports: unreported "
    "markets, China, transshipment hubs, ship-to-ship transfers, floating storage and re-exports are outside it.",
    "Units are never converted. Tonnes (Comext, Japan, India, EPDK, Comtrade net weight) and barrels (US Census, "
    "EIA-814) form separate subtotals; no density or kb/d conversion is assumed. Values in different currencies are "
    "retained per record and never aggregated.",
    "Timing: customs record the month goods clear the importer's customs, typically 2-8 weeks after loading for "
    "seaborne crude (longer for long-haul voyages, bonded storage or floating storage). Exporter loadings and "
    "importer arrivals therefore fall in different months; month-to-month gaps between them are not losses.",
    "Partner basis differs by source: Comext, Japan, US Census and EIA-814 credit the country of origin; India "
    "TradeStat (and India in Comtrade) credits the country of consignment, so crude shipped via a third country is "
    "attributed to it; EPDK reports a regulatory partner whose basis is unverified. Every record carries its basis. "
    "Blending or transshipment (for example via Malaysia, Singapore, Oman, the UAE or Egypt) can assign origin to "
    "the hub country, so sanctioned-origin crude can appear under another exporter or not at all.",
    "Product scope: Comext and US Census separate natural-gas condensate from crude; HS 2709 sources (UN Comtrade, "
    "Japan, India) and EIA-814 crude include condensate. Market observations add the disjoint crude and condensate "
    "lines of one source; product_scope on each observation states which definition applies.",
    "Overlaps are resolved before aggregation: one importing market contributes one source per month (precedence "
    "in config/trade_mirror.json; a source without a numeric quantity is skipped), EU member reports are subsumed "
    "by the Comext EU27 aggregate when it is present, and every overlap with its alternatives is published.",
    "Coverage counts importing markets, not volume: monitored markets are those that have ever recorded a positive "
    'quantity from the exporter in these inputs. "Not listed" means the market published the month without a record '
    "for the exporter (no recorded trade, confidential or unallocated), which is not the same as a reported zero.",
]


def market_name(market):
    if market == "EU27_2020":
        return "European Union (EU27, extra-EU imports)"
    return by_iso2().get(market, {}).get("display_name", market)


def record_id(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def upstream_records(root, config, inputs, published, index, index_sha):
    """Mirror and direct records from the prepared customs publication (checksums re-verified)."""
    base = root / UPSTREAM
    index_path = base / "index.json"
    if index is None:
        inputs.append(
            dict(
                name="petroleum_trade",
                path=str(index_path.relative_to(root)),
                sha256=None,
                published_at=None,
                status="missing",
            )
        )
        return []
    if index.get("schema_version") != 1:
        raise ValueError("Unsupported petroleum_trade index")
    inputs.append(
        dict(
            name="petroleum_trade",
            path=str(index_path.relative_to(root)),
            sha256=index_sha,
            published_at=index.get("published_at"),
            status="read",
        )
    )
    priority, roles, products = (
        set(config["priority_exporters"]),
        config["measure_roles"],
        set(config["products"]),
    )
    records = []
    for entry in index["slices"]:
        if entry["product"] not in products or entry["district"] not in (
            "national",
            "-",
        ):
            continue
        if entry["flow"] == "imports":
            pass
        elif not (entry["flow"] == "exports" and entry["reporter"] in priority):
            continue
        content = (base / entry["file"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"Trade slice checksum mismatch: {entry['id']}")
        role = roles.get(entry["source"], {}).get(entry["measure"], "unclassified")
        for row in json.loads(content)["rows"]:
            if row["period"] < config["history_start"]:
                continue
            if entry["flow"] == "imports" and role == "quantity":
                published[(entry["source"], entry["reporter"])].add(row["period"])
            partner = (
                row.get("partner_iso2")
                if row["partner_kind"] == "country"
                else "WORLD"
                if row["partner_kind"] == "total"
                else None
            )
            if entry["flow"] == "imports":
                if partner not in priority:
                    continue
                perspective, exporter, importer = "mirror", partner, entry["reporter"]
            else:
                if partner is None:
                    continue
                perspective, exporter, importer = (
                    "direct",
                    entry["reporter"],
                    None if partner == "WORLD" else partner,
                )
            records.append(
                dict(
                    perspective=perspective,
                    source=entry["source"],
                    dataset_kind=row.get("dataset_kind", "customs"),
                    reporting_country=entry["reporter"],
                    partner_country=partner,
                    exporter_country=exporter,
                    importer_country=importer,
                    trade_direction=entry["flow"],
                    period=row["period"],
                    product=entry["product"],
                    codes=row.get("codes", []),
                    measure=entry["measure"],
                    measure_role=role,
                    unit=entry["unit"],
                    value=row["value"],
                    partner_basis=row.get("partner_basis"),
                    partner_basis_class=basis_class(row.get("partner_basis"))
                    if partner != "WORLD"
                    else "total",
                    quantity_estimated=row.get("quantity_estimated"),
                    provenance=dict(
                        upstream="petroleum_trade",
                        slice_id=entry["id"],
                        slice_sha256=entry["sha256"],
                        raw_response_sha256=row.get("raw_response_sha256", []),
                        source_url=row.get("source_url"),
                        published_at=row.get("published_at"),
                        first_seen_at=row.get("first_seen_at"),
                        release_status=row.get("release_status"),
                    ),
                )
            )
    return records


def eia_records(root, config, inputs, published, unmapped):
    """EIA-814 monthly company-level crude imports, summed per origin country (disjoint company lines)."""
    path = root / EIA_COMPANY
    if not data_exists(path):
        inputs.append(
            dict(
                name="EIA-814 company imports",
                path=EIA_COMPANY,
                sha256=None,
                published_at=None,
                status="missing",
            )
        )
        return []
    inputs.append(
        dict(
            name="EIA-814 company imports",
            path=EIA_COMPANY,
            sha256=data_digest(path),
            published_at=None,
            status="read",
        )
    )
    aliases, ignored = config["eia_country_aliases"], config["eia_unmapped"]
    totals = {}
    frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
    required = {"PROD_NAME", "CNTRY_NAME", "period", "value", "units"}
    if not required <= set(frame.columns):
        raise ValueError("Unexpected EIA-814 columns")
    for row in frame.to_dict("records"):
        if row["PROD_NAME"].strip().upper() not in ("CRUDE OIL", "CRUDE OIL,FOREIGN"):
            continue
        period = row["period"]
        if period < config["history_start"]:
            continue
        if row["units"] != "MBBL":
            raise ValueError(f"Unexpected EIA-814 unit: {row['units']}")
        published[("EIA-814", "US")].add(period)
        name = row["CNTRY_NAME"].strip().upper()
        if name in ignored:
            unmapped[("EIA-814", name)] = ignored[name]
            continue
        try:
            iso2 = aliases.get(name) or country(name)["iso2"]
        except ValueError:
            unmapped[("EIA-814", name)] = "no canonical country"
            continue
        item = totals.setdefault(
            (period, iso2),
            dict(
                value=0.0,
                lines=0,
                missing=False,
                names=set(),
                status=set(),
                urls=set(),
                seen=set(),
            ),
        )
        value = float(row["value"]) if row["value"] not in ("", None) else None
        if value is None:
            item["missing"] = True
        else:
            item["value"] += value * 1000
        item["lines"] += 1
        item["names"].add(name)
        item["status"].add(row.get("publication_status"))
        item["urls"].add(row.get("source_url"))
        item["seen"].add(row.get("first_seen_at"))
    priority = set(config["priority_exporters"])
    records = []
    for (period, iso2), item in sorted(totals.items()):
        if iso2 not in priority:
            continue
        records.append(
            dict(
                perspective="mirror",
                source="EIA-814",
                dataset_kind="company_survey",
                reporting_country="US",
                partner_country=iso2,
                exporter_country=iso2,
                importer_country="US",
                trade_direction="imports",
                period=period,
                product="crude",
                codes=["EIA-814:crude oil"],
                measure="QUANTITY",
                measure_role="quantity",
                unit="bbl",
                value=None if item["missing"] else item["value"],
                partner_basis="country of origin (EIA-814 company reports)",
                partner_basis_class="origin",
                quantity_estimated=False,
                company_lines=item["lines"],
                native_partner_names=sorted(item["names"]),
                provenance=dict(
                    upstream="eia_petroleum/company.csv",
                    source_url=sorted(u for u in item["urls"] if u)[0]
                    if any(item["urls"])
                    else None,
                    release_status=",".join(sorted(s for s in item["status"] if s)),
                    first_seen_at=max((s for s in item["seen"] if s), default=None),
                ),
            )
        )
    return records


def jodi_records(root, config, inputs):
    """JODI crude export totals: exporter-reported energy statistics, national total only."""
    path = root / JODI_EXPORTS
    if not data_exists(path):
        inputs.append(
            dict(
                name="JODI crude exports",
                path=JODI_EXPORTS,
                sha256=None,
                published_at=None,
                status="missing",
            )
        )
        return []
    inputs.append(
        dict(
            name="JODI crude exports",
            path=JODI_EXPORTS,
            sha256=data_digest(path),
            published_at=None,
            status="read",
        )
    )
    priority = set(config["priority_exporters"])
    rows = []
    frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
    if not {
        "REF_AREA",
        "TIME_PERIOD",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
        "OBS_VALUE",
    } <= set(frame.columns):
        raise ValueError("Unexpected JODI columns")
    for row in frame.to_dict("records"):
        if (
            row["REF_AREA"] not in priority
            or row["FLOW_BREAKDOWN"] != "TOTEXPSB"
            or row["UNIT_MEASURE"] != "KBD"
        ):
            continue
        if row["TIME_PERIOD"] < config["history_start"]:
            continue
        value = row["OBS_VALUE"].strip()
        rows.append((row, float(value) if value not in ("", "-", "x") else None))
    by_country = defaultdict(list)
    for row, value in rows:
        by_country[row["REF_AREA"]].append((row["TIME_PERIOD"], value, row))
    records = []
    for iso2, series in by_country.items():
        series.sort(key=lambda item: item[0])
        for i, (period, value, row) in enumerate(series):
            trailing = [v for _, v, _ in series[max(0, i - 12) : i] if v]
            # JODI fills unreported months of large exporters with 0 (Venezuela 2025-26); flag, never repair.
            suspect = (
                value == 0
                and bool(trailing)
                and sum(trailing) / len(trailing) >= config["suspect_zero_kbd"]
            )
            records.append(
                dict(
                    perspective="direct",
                    source="JODI",
                    dataset_kind="energy_statistics",
                    reporting_country=iso2,
                    partner_country="WORLD",
                    exporter_country=iso2,
                    importer_country=None,
                    trade_direction="exports",
                    period=period,
                    product="crude",
                    codes=["JODI:CRUDEOIL/TOTEXPSB"],
                    measure="OBS_VALUE",
                    measure_role="quantity",
                    unit="kb/d",
                    value=value,
                    partner_basis=None,
                    partner_basis_class="total",
                    quantity_estimated=None,
                    suspect_placeholder_zero=suspect,
                    assessment_code=row.get("ASSESSMENT_CODE"),
                    provenance=dict(
                        upstream="jodi/crude_exports_kbd.csv",
                        source_url="https://www.jodidata.org/oil/",
                        release_status=f"JODI assessment {row.get('ASSESSMENT_CODE')}",
                    ),
                )
            )
    return records


def market_observation(source_records):
    """One source's crude + condensate lines for one market/exporter/month; None value if any line is suppressed."""
    units = {r["unit"] for r in source_records}
    if len(units) != 1:
        raise ValueError("Mixed units inside one source observation")
    codes = [c for r in source_records for c in r["codes"]]
    if len(codes) != len(set(codes)):
        raise ValueError("Overlapping tariff lines; refusing double count")
    values = [r["value"] for r in source_records]
    products = sorted({r["product"] for r in source_records})
    first = source_records[0]
    return dict(
        source=first["source"],
        reporting_country=first["reporting_country"],
        unit=units.pop(),
        value=None if any(v is None for v in values) else sum(values),
        products=products,
        record_ids=sorted(r["id"] for r in source_records),
        partner_basis_class=first["partner_basis_class"],
        dataset_kind=first["dataset_kind"],
        product_scope="crude incl. condensate"
        if first["source"] not in ("Comext", "Census") or "condensate" in products
        else "crude excl. separately identified condensate",
    )


def analyze_exporter(exporter, records, published, config):
    """Overlap resolution, per-month market coverage and labelled lower-bound subtotals for one exporter."""
    aggregates, precedence = config["aggregate_markets"], config["source_precedence"]
    mirror = [
        r
        for r in records
        if r["perspective"] == "mirror" and r["measure_role"] == "quantity"
    ]
    groups = defaultdict(
        lambda: defaultdict(list)
    )  # (market, period) -> (source, reporter) -> records
    for r in mirror:
        groups[(r["market"], r["period"])][
            (r["source"], r["reporting_country"])
        ].append(r)
    market_sources = defaultdict(set)
    for (market, _), by_source in groups.items():
        market_sources[market].update(by_source)
    observations, overlaps = {}, []
    for (market, period), by_source in sorted(groups.items()):
        candidates = [market_observation(rs) for rs in by_source.values()]
        aggregate = [o for o in candidates if o["reporting_country"] == market]
        members = [
            o
            for o in candidates
            if o["reporting_country"] != market and market in aggregates
        ]
        if (
            market in aggregates
            and not any(o["value"] is not None for o in aggregate)
            and members
        ):
            # No usable aggregate: member reports form a partial view of the market, one source per member.
            by_member = defaultdict(list)
            for o in members:
                by_member[o["reporting_country"]].append(o)
            chosen = [select(os, precedence) for os in by_member.values()]
            numeric = [o for o in chosen if o["value"] is not None]
            units = {o["unit"] for o in numeric}
            if len(units) > 1:
                raise ValueError("Member reports in different units")
            selected = dict(
                source="+".join(sorted({o["source"] for o in chosen})),
                reporting_country="+".join(
                    sorted(o["reporting_country"] for o in chosen)
                ),
                unit=units.pop() if units else chosen[0]["unit"],
                value=sum(o["value"] for o in numeric) if numeric else None,
                products=sorted({p for o in chosen for p in o["products"]}),
                record_ids=sorted(i for o in chosen for i in o["record_ids"]),
                partner_basis_class="/".join(
                    sorted({o["partner_basis_class"] for o in chosen})
                ),
                dataset_kind="/".join(sorted({o["dataset_kind"] for o in chosen})),
                product_scope="/".join(sorted({o["product_scope"] for o in chosen})),
                partial_market=True,
                members=sorted(o["reporting_country"] for o in chosen),
            )
            reason = (
                "aggregate unavailable; member reports summed as a partial market view"
            )
        else:
            pool = aggregate or candidates
            # The source that published the reporter's month speaks for it, as in the bilateral pairs; another
            # source's record of this exporter is an alternative, never a fill-in.
            publishers = (
                {
                    s
                    for (s, r), months in published.items()
                    if r == market and period in months
                }
                if market not in aggregates
                else set()
            )
            winner = (
                reporter_month_source(publishers, precedence) if publishers else None
            )
            if winner and not any(o["source"] == winner for o in pool):
                overlaps.append(
                    dict(
                        market=market,
                        period=period,
                        selected=None,
                        reason=f"{winner} published the month without this exporter; not filled from another source",
                        candidates=[
                            {
                                k: o[k]
                                for k in (
                                    "source",
                                    "reporting_country",
                                    "unit",
                                    "value",
                                    "products",
                                    "record_ids",
                                )
                            }
                            for o in candidates
                        ],
                    )
                )
                continue
            selected = (
                next(o for o in pool if o["source"] == winner)
                if winner
                else select(pool, precedence)
            )
            selected = dict(selected, partial_market=False)
            reason = (
                "aggregate market report preferred over member reports"
                if aggregate and members
                else "source precedence"
            )
        if len(candidates) > 1:
            overlaps.append(
                dict(
                    market=market,
                    period=period,
                    selected=dict(
                        source=selected["source"],
                        reporting_country=selected["reporting_country"],
                    ),
                    reason=reason,
                    candidates=[
                        {
                            k: o[k]
                            for k in (
                                "source",
                                "reporting_country",
                                "unit",
                                "value",
                                "products",
                                "record_ids",
                            )
                        }
                        for o in candidates
                    ],
                )
            )
        observations[(market, period)] = selected
    monitored = sorted({m for (m, _), o in observations.items() if o["value"]})

    def market_published(market):
        sources = {
            key for key in published if market_of(key[1], aggregates)[0] == market
        }
        # An aggregate market's calendar is its aggregate report's; member reports cannot publish it.
        sources = {key for key in sources if key[1] == market} or sources
        return set().union(*(published[key] for key in sources)) if sources else set()

    calendars = {m: market_published(m) for m in monitored}
    observed_periods = sorted({p for (m, p), o in observations.items() if o["value"]})
    coverage, subtotals = [], []
    span = (
        month_range(observed_periods[0], max(max(c) for c in calendars.values()))
        if observed_periods
        else []
    )
    previous_markets = None
    for period in span:
        status = {}
        for market in monitored:
            o = observations.get((market, period))
            if o is None:
                status[market] = (
                    NOT_LISTED if period in calendars[market] else NOT_PUBLISHED
                )
            elif o["value"] is None:
                status[market] = SUPPRESSED
            else:
                status[market] = OBSERVED if o["value"] > 0 else ZERO
        by = lambda s: sorted(m for m, v in status.items() if v == s)
        published_count = sum(1 for v in status.values() if v != NOT_PUBLISHED)
        coverage.append(
            dict(
                period=period,
                monitored_markets=len(monitored),
                observed=by(OBSERVED),
                reported_zero=by(ZERO),
                not_listed=by(NOT_LISTED),
                suppressed=by(SUPPRESSED),
                not_published=by(NOT_PUBLISHED),
                observed_count=len(by(OBSERVED)),
                published_count=published_count,
                indicator=f"{len(by(OBSERVED))} of {len(monitored)} monitored importing markets report a flow; "
                f"{len(by(NOT_PUBLISHED))} not yet published or no longer reporting",
            )
        )
        by_unit = defaultdict(list)
        for market in monitored:
            if status[market] in (OBSERVED, ZERO):
                by_unit[observations[(market, period)]["unit"]].append(market)
        for unit, markets in sorted(by_unit.items()):
            parts = [
                dict(
                    market=m,
                    source=observations[(m, period)]["source"],
                    reporting_country=observations[(m, period)]["reporting_country"],
                    value=observations[(m, period)]["value"],
                    partner_basis_class=observations[(m, period)][
                        "partner_basis_class"
                    ],
                    product_scope=observations[(m, period)]["product_scope"],
                    partial_market=observations[(m, period)]["partial_market"],
                )
                for m in markets
            ]
            key = (unit, tuple(markets))
            subtotals.append(
                dict(
                    period=period,
                    unit=unit,
                    value=sum(p["value"] for p in parts),
                    markets=parts,
                    kind="observed_destination_subtotal",
                    is_national_total=False,
                    lower_bound=True,
                    comparable_to_previous_month=previous_markets is not None
                    and key in previous_markets,
                    partner_bases=sorted({p["partner_basis_class"] for p in parts}),
                    product_scopes=sorted({p["product_scope"] for p in parts}),
                    label=f"Sum of {len(parts)} observed importing market(s) in {unit}; not national exports",
                )
            )
        previous_markets = {
            (s["unit"], tuple(p["market"] for p in s["markets"]))
            for s in subtotals
            if s["period"] == period
        }
    market_audit = []
    for market in sorted(market_sources):
        own = [(p, o) for (m, p), o in observations.items() if m == market]
        positive = sorted(p for p, o in own if o["value"])
        market_audit.append(
            dict(
                market=market,
                name=market_name(market),
                sources=sorted(f"{s}:{r}" for s, r in market_sources[market]),
                monitored=market in monitored,
                first_observed=positive[0] if positive else None,
                last_observed=positive[-1] if positive else None,
                observed_months=len(positive),
                last_published=max(calendars[market])
                if market in calendars and calendars[market]
                else None,
                units=sorted({o["unit"] for _, o in own}),
                partner_bases=sorted({o["partner_basis_class"] for _, o in own}),
            )
        )
    return dict(
        observations=[
            dict(market=m, period=p, **o) for (m, p), o in sorted(observations.items())
        ],
        overlaps=overlaps,
        coverage=coverage,
        subtotals=subtotals,
        markets=market_audit,
        monitored=monitored,
    )


def direct_view(exporter, records):
    direct = [
        r
        for r in records
        if r["perspective"] == "direct" and r["measure_role"] == "quantity"
    ]
    jodi = sorted(
        (r for r in direct if r["source"] == "JODI"), key=lambda r: r["period"]
    )
    numeric = [
        r
        for r in jodi
        if r["value"] is not None and not r.get("suspect_placeholder_zero")
    ]
    partner = [
        r
        for r in direct
        if r["source"] != "JODI" and r["partner_country"] != "WORLD" and r["value"]
    ]
    by_period = defaultdict(set)
    for r in partner:
        by_period[r["period"]].add(r["partner_country"])
    return dict(
        jodi_first_numeric=numeric[0]["period"] if numeric else None,
        jodi_last_numeric=numeric[-1]["period"] if numeric else None,
        jodi_last_row=jodi[-1]["period"] if jodi else None,
        jodi_suspect_zero_months=[
            r["period"] for r in jodi if r.get("suspect_placeholder_zero")
        ],
        partner_report_sources=sorted(
            {f"{r['source']}:{r['reporting_country']}" for r in partner}
        ),
        partner_report_months=sorted(by_period),
        partner_destinations={p: sorted(v) for p, v in sorted(by_period.items())},
    )


def comparisons(records):
    """Exporter-reported and importer-reported quantities for the same pair and month, side by side."""
    direct = {
        (r["importer_country"], r["period"], r["unit"]): r
        for r in records
        if r["perspective"] == "direct"
        and r["measure_role"] == "quantity"
        and r["importer_country"]
        and r["value"] is not None
    }
    out = []
    for r in records:
        if (
            r["perspective"] != "mirror"
            or r["measure_role"] != "quantity"
            or r["value"] is None
        ):
            continue
        d = direct.get((r["reporting_country"], r["period"], r["unit"]))
        if d is None:
            continue
        out.append(
            dict(
                importer_country=r["reporting_country"],
                period=r["period"],
                unit=r["unit"],
                product=r["product"],
                mirror=dict(source=r["source"], value=r["value"], record_id=r["id"]),
                direct=dict(source=d["source"], value=d["value"], record_id=d["id"]),
                mirror_to_direct_ratio=r["value"] / d["value"] if d["value"] else None,
                note="Different reporters, timing and partner basis; neither value replaces the other.",
            )
        )
    return sorted(out, key=lambda c: (c["period"], c["importer_country"], c["product"]))


def validate(exporter, records, analysis):
    problems = []
    ids = [r["id"] for r in records]
    if len(ids) != len(set(ids)):
        problems.append("duplicate record ids")
    for r in records:
        if r["perspective"] == "mirror" and (
            r["trade_direction"] != "imports"
            or r["reporting_country"] == exporter
            or r["exporter_country"] != exporter
        ):
            problems.append(f"mirror record {r['id']} is not importer-reported")
        if r["perspective"] == "direct" and (
            r["trade_direction"] != "exports" or r["reporting_country"] != exporter
        ):
            problems.append(f"direct record {r['id']} is not exporter-reported")
        if r["value"] is not None and r["value"] < 0:
            problems.append(f"negative value {r['id']}")
    by_id = {r["id"]: r for r in records}
    for s in analysis["subtotals"]:
        markets = [p["market"] for p in s["markets"]]
        if len(markets) != len(set(markets)):
            problems.append(f"{s['period']} subtotal repeats a market")
        if s["is_national_total"] or not s["lower_bound"]:
            problems.append(f"{s['period']} subtotal labelled as a total")
        if abs(s["value"] - sum(p["value"] for p in s["markets"])) > 1e-6 * max(
            1, s["value"]
        ):
            problems.append(f"{s['period']} subtotal arithmetic")
    for o in analysis["observations"]:
        for rid in o["record_ids"]:
            r = by_id.get(rid)
            if r is None or r["perspective"] != "mirror" or r["unit"] != o["unit"]:
                problems.append(
                    f"{o['market']} {o['period']} observation lineage invalid"
                )
    for c in analysis["coverage"]:
        groups = (
            "observed",
            "reported_zero",
            "not_listed",
            "suppressed",
            "not_published",
        )
        if sum(len(c[g]) for g in groups) != c["monitored_markets"]:
            problems.append(f"{c['period']} coverage does not partition markets")
    return problems


def build(root=ROOT, *, write=True):
    root = Path(root)
    config = json.loads((root / "config/trade_mirror.json").read_text())
    for iso2 in [
        *config["priority_exporters"],
        *config["eia_country_aliases"].values(),
    ]:
        if iso2 not in by_iso2():
            raise ValueError(f"Unknown country code in trade_mirror config: {iso2}")
    started = perf_counter()
    try:
        content = (root / UPSTREAM / "index.json").read_bytes()
    except FileNotFoundError:
        upstream, upstream_digest = None, None
    else:
        upstream, upstream_digest = (
            json.loads(content),
            hashlib.sha256(content).hexdigest(),
        )
    inputs, published, unmapped = [], defaultdict(set), {}
    records = [
        *upstream_records(root, config, inputs, published, upstream, upstream_digest),
        *eia_records(root, config, inputs, published, unmapped),
        *jodi_records(root, config, inputs),
    ]
    for r in records:
        r["id"] = record_id(
            r["perspective"],
            r["source"],
            r["reporting_country"],
            r["partner_country"],
            r["product"],
            r["trade_direction"],
            r["period"],
            r["measure"],
        )
        r["market"], r["market_member"] = (
            market_of(r["reporting_country"], config["aggregate_markets"])
            if r["perspective"] == "mirror"
            else (None, None)
        )
    by_exporter = defaultdict(list)
    for r in records:
        by_exporter[r["exporter_country"]].append(r)
    published_at = utc_now()
    entries, problems, shards = [], {}, {}
    for exporter in config["priority_exporters"]:
        own = sorted(
            by_exporter.get(exporter, []),
            key=lambda r: (
                r["period"],
                r["perspective"],
                r["source"],
                r["reporting_country"],
                r["product"],
                r["measure"],
            ),
        )
        analysis = analyze_exporter(exporter, own, published, config)
        direct = direct_view(exporter, own)
        found = validate(exporter, own, analysis)
        if found:
            problems[exporter] = found
        latest = next(
            (c for c in reversed(analysis["coverage"]) if c["observed_count"]), None
        )
        observed_markets = {m["market"] for m in analysis["markets"] if m["monitored"]}
        blind = [
            dict(market=m, reason=reason)
            for m, reason in config["reference_importers"].items()
            if m != exporter and m not in observed_markets
        ]
        monitored = [m for m in analysis["markets"] if m["monitored"]]
        # The exporter vanished from a market that kept publishing (sanctions, rerouting, hub attribution) ...
        stopped = [
            dict(
                market=m["market"],
                last_observed=m["last_observed"],
                last_published=m["last_published"],
            )
            for m in monitored
            if m["last_published"] and m["last_observed"] < m["last_published"]
        ]
        # ... versus a market whose own publication trails the latest month seen elsewhere.
        lagging = [
            dict(market=m["market"], last_published=m["last_published"])
            for m in monitored
            if latest and m["last_published"] and m["last_published"] < latest["period"]
        ]
        body = dict(
            schema_version=SCHEMA_VERSION,
            method_version=METHOD_VERSION,
            exporter=exporter,
            exporter_name=market_name(exporter),
            notes=NOTES,  # No timestamp: unchanged inputs give the same shard.
            records=own,
            observations=analysis["observations"],
            overlaps=analysis["overlaps"],
            coverage=analysis["coverage"],
            subtotals=analysis["subtotals"],
            markets=analysis["markets"],
            direct=direct,
            comparisons=comparisons(own),
        )
        content = json.dumps(
            body, separators=(",", ":"), allow_nan=False, sort_keys=True
        ).encode()
        digest = hashlib.sha256(content).hexdigest()
        file = f"exporters/{exporter}-{digest[:20]}.json"
        shards[file] = content
        observed_periods = [
            c["period"] for c in analysis["coverage"] if c["observed_count"]
        ]
        entries.append(
            dict(
                exporter=exporter,
                name=market_name(exporter),
                file=file,
                sha256=digest,
                records=len(own),
                mirror=dict(
                    first_period=observed_periods[0] if observed_periods else None,
                    last_period=observed_periods[-1] if observed_periods else None,
                    months_with_observations=len(observed_periods),
                    monitored_markets=analysis["monitored"],
                    latest=latest
                    and {
                        k: latest[k]
                        for k in (
                            "period",
                            "observed",
                            "not_published",
                            "not_listed",
                            "observed_count",
                            "monitored_markets",
                            "indicator",
                        )
                    },
                    overlaps=len(analysis["overlaps"]),
                    markets=analysis["markets"],
                ),
                direct=direct,
                blind_spots=dict(
                    unobserved_reference_importers=blind,
                    exporter_absent_from_publishing_markets=stopped,
                    lagging_markets=lagging,
                ),
            )
        )
    if problems:
        raise ValueError(
            f"Trade mirror validation failed: {json.dumps(problems)[:2000]}"
        )
    bilateral, bilateral_shards = (
        build_bilateral(
            root,
            config,
            upstream,
            read_json(root / OUT / "index.json", {}).get("bilateral"),
        )
        if upstream
        else (dict(products=[], excluded=[]), {})
    )
    shards.update(bilateral_shards)
    index = dict(
        schema_version=SCHEMA_VERSION,
        method_version=METHOD_VERSION,
        published_at=published_at,
        inputs=inputs,
        notes=NOTES,
        priority_exporters=config["priority_exporters"],
        source_precedence=config["source_precedence"],
        aggregate_markets=config["aggregate_markets"],
        exporters=entries,
        bilateral=bilateral,
        unmapped_partners=[
            dict(source=s, name=n, reason=why)
            for (s, n), why in sorted(unmapped.items())
        ],
        validation=dict(
            status="passed",
            exporters_checked=len(entries),
            records=sum(e["records"] for e in entries),
            missing_inputs=[i["name"] for i in inputs if i["status"] == "missing"],
        ),
    )
    print(f"TRADE MIRROR rebuild seconds={perf_counter() - started:.2f}", flush=True)
    if write:
        started = perf_counter()
        out = root / OUT
        for file, content in shards.items():
            atomic_write_bytes(out / file, content)
        atomic_write_json(
            dict(
                published_at=published_at,
                exporters=[
                    dict(
                        exporter=e["exporter"],
                        mirror={k: v for k, v in e["mirror"].items() if k != "markets"},
                        direct=e["direct"]
                        and {
                            k: v
                            for k, v in e["direct"].items()
                            if k != "partner_destinations"
                        },
                        blind_spots=e["blind_spots"],
                    )
                    for e in entries
                ],
            ),
            root / "reports/trade_mirror_coverage.json",
        )
        atomic_write_json(index, out / "index.json")
        for folder in ("exporters", "bilateral"):
            for stale in (out / folder).glob("*.json"):
                if f"{folder}/{stale.name}" not in shards:
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError as exc:
                        print(f"TRADE MIRROR cleanup deferred: {exc}", flush=True)
        print(
            f"TRADE MIRROR publication seconds={perf_counter() - started:.2f}",
            flush=True,
        )
    return index


if __name__ == "__main__":
    result = build()
    for e in result["exporters"]:
        m = e["mirror"]
        print(
            f"{e['exporter']}: mirror {m['first_period']}..{m['last_period']} ({m['months_with_observations']} months), "
            f"{len(m['monitored_markets'])} markets; JODI last numeric {e['direct']['jodi_last_numeric']}"
        )
    for p in result["bilateral"]["products"]:
        print(
            f"bilateral {p['product']}: {p['pairs']} pairs, {p['first_period']}..{p['last_period']}"
        )
