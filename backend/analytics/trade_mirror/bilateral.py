"""Canonical bilateral pairs for every customs product family.

One shard per product: each exporter -> importer -> month pair carries the importer's report and the exporter's report
side by side (never added), after one source per reporter, flow, partner and month has been chosen with the shared
precedence (trade_mirror/rules.py). Quantities are mass in metric tonnes; volume units (US Census barrels) are listed
as excluded and stay in the crude mirror layer. /api/global-trade/bilateral only filters these pairs.
"""

import hashlib
import json
from collections import Counter, defaultdict

from backend.analytics.trade_mirror.rules import (
    basis_class,
    market_of,
    reporter_month_source,
    to_tonnes,
)

METHOD_VERSION = 2
SIDE = ("source", "t", "estimated", "basis")
COLUMNS = [
    "exporter",
    "importer",
    "period",
    *(f"importer_{k}" for k in SIDE),
    *(f"exporter_{k}" for k in SIDE),
    "preferred_basis",
    "subsumed_in_exporter_view",
    "subsumed_in_importer_view",
]
TOTAL_COLUMNS = ["reporter", "flow", "period", "source", "t"]
NOTES = [
    "Each pair is one exporter, one importer and one month. The importer's report (imports by partner) and the exporter's "
    "report (exports by partner) describe the same flow and are kept side by side, never added. preferred_basis is the "
    "importer report, or the exporter report where the importer published none (an exporter-reported mirror).",
    "Where two sources publish the same reporter, flow and month, the whole partner breakdown comes from one of them, "
    "chosen by config/trade_mirror.json source_precedence (national customs before UN Comtrade, the EPDK regulatory panel "
    "last); the other source's rows are dropped and counted, never mixed in, because sources can attribute the same "
    "cargo to different partners.",
    "A member of an aggregate market (EU27_2020) is marked subsumed in a view where the aggregate itself reports the same "
    "counterpart and month (Comext extra-EU trade), so a sum over counterparts never counts it twice.",
    "Quantities are mass in metric tonnes (Comext 100 kg converted). Mass is never converted to barrels; volume-only "
    "measures (US Census barrels) are excluded here and appear in the crude mirror layer in their native unit.",
    "Sums over pairs are observed partial flows, a lower bound on trade with the listed counterparts, never national totals. "
    "Reported totals (partner = world) are the reporter's own published figures, kept separately.",
]


def fingerprint(slices, config):
    basis = [
        METHOD_VERSION,
        config["source_precedence"],
        config["aggregate_markets"],
        config["measure_roles"],
        sorted((s["id"], s["sha256"]) for s in slices),
    ]
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()


def quantity_slices(index, config):
    """National quantity slices by product; volume or unknown units are reported, never converted."""
    by_product, excluded = defaultdict(list), []
    for entry in index["slices"]:
        if entry["district"] not in ("national", "-"):
            continue
        if (
            config["measure_roles"].get(entry["source"], {}).get(entry["measure"])
            != "quantity"
        ):
            continue
        if to_tonnes(1.0, entry["unit"]) is None:
            excluded.append(
                dict(
                    source=entry["source"],
                    reporter=entry["reporter"],
                    product=entry["product"],
                    flow=entry["flow"],
                    measure=entry["measure"],
                    unit=entry["unit"],
                    reason="not a mass unit",
                )
            )
            continue
        by_product[entry["product"]].append(entry)
    return by_product, excluded


def product_shard(product, slices, base, config):
    """Deduplicated, matched pairs and reported totals for one product family."""
    precedence, aggregates = config["source_precedence"], config["aggregate_markets"]
    rows_by_month = defaultdict(
        lambda: defaultdict(list)
    )  # (reporter, flow, period) -> source -> (kind, key, item)
    bases, periods = defaultdict(Counter), defaultdict(set)

    for entry in slices:
        content = (base / entry["file"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"Trade slice checksum mismatch: {entry['id']}")
        for row in json.loads(content)["rows"]:
            t = to_tonnes(row["value"], entry["unit"])
            if t is None:
                continue  # Suppressed or missing: not an observation.
            item = dict(
                source=entry["source"],
                reporter=entry["reporter"],
                period=row["period"],
                t=t,
            )
            periods[entry["source"]].add(row["period"])
            month = rows_by_month[(entry["reporter"], entry["flow"], row["period"])][
                entry["source"]
            ]
            if row["partner_kind"] == "total":
                month.append(("total", None, item))
            elif (
                row["partner_kind"] == "country"
                and row.get("partner_iso2")
                and row["partner_iso2"] != entry["reporter"]
            ):
                item.update(
                    estimated=row.get("quantity_estimated"),
                    basis=basis_class(row.get("partner_basis")),
                )
                bases[entry["source"]][row.get("partner_basis") or "unknown"] += 1
                month.append(("partner", row["partner_iso2"], item))

    flows, totals, dropped = {}, {}, Counter()
    for (reporter, flow, period), by_source in rows_by_month.items():
        winner = reporter_month_source(by_source, precedence)
        for source, items in by_source.items():
            if source != winner:
                dropped[(winner, source)] += len(items)
                continue
            for kind, partner, item in items:
                key = (
                    (reporter, flow, period)
                    if kind == "total"
                    else (reporter, flow, partner, period)
                )
                if key in (totals if kind == "total" else flows):
                    raise ValueError(f"{source} repeats {key} within one product")
                (totals if kind == "total" else flows)[key] = item

    pairs = {}
    for (reporter, flow, partner, period), item in flows.items():
        exporter, importer, side = (
            (partner, reporter, "importer")
            if flow == "imports"
            else (reporter, partner, "exporter")
        )
        pair = pairs.setdefault(
            (exporter, importer, period), dict(importer=None, exporter=None)
        )
        pair[side] = item
    rows = []
    for (exporter, importer, period), pair in sorted(pairs.items()):

        def subsumed(member, other, as_importer):
            market, is_member = market_of(member, aggregates)
            if is_member is None:
                return None
            key = (other, market, period) if as_importer else (market, other, period)
            return market if key in pairs else None

        side = lambda s: (
            [None] * len(SIDE)
            if s is None
            else [s["source"], s["t"], s["estimated"], s["basis"]]
        )
        rows.append(
            [
                exporter,
                importer,
                period,
                *side(pair["importer"]),
                *side(pair["exporter"]),
                "importer" if pair["importer"] else "exporter",
                subsumed(importer, exporter, True),
                subsumed(exporter, importer, False),
            ]
        )
    sources = []
    for source in sorted({s["source"] for s in slices}):
        own = [s for s in slices if s["source"] == source]
        sources.append(
            dict(
                source=source,
                measures=sorted({s["measure"] for s in own}),
                first_period=min(periods[source], default=None),
                last_period=max(periods[source], default=None),
                reporters=len({s["reporter"] for s in own}),
                partner_bases=[
                    dict(text=text, rows=n, basis=basis_class(text))
                    for text, n in bases[source].most_common()
                ],
            )
        )
    return dict(
        schema_version=1,
        method_version=METHOD_VERSION,
        product=product,
        unit="tonnes",
        notes=NOTES,
        sources=sources,
        columns=COLUMNS,
        pairs=rows,
        total_columns=TOTAL_COLUMNS,
        totals=[
            [r, f, p, i["source"], i["t"]] for (r, f, p), i in sorted(totals.items())
        ],
        duplicates_dropped=[
            dict(kept=k, dropped=d, count=n) for (k, d), n in sorted(dropped.items())
        ],
    )


def validate(shard):
    problems, at = [], {c: i for i, c in enumerate(COLUMNS)}
    seen = set()
    for row in shard["pairs"]:
        key = (row[at["exporter"]], row[at["importer"]], row[at["period"]])
        if key in seen:
            problems.append(f"{shard['product']} {key} repeated")
        seen.add(key)
        if row[at["exporter"]] == row[at["importer"]]:
            problems.append(f"{shard['product']} {key} self-trade")
        sides = [row[at[f"{s}_t"]] for s in ("importer", "exporter")]
        if all(v is None for v in sides):
            problems.append(f"{shard['product']} {key} has no report")
        if any(v is not None and v < 0 for v in sides):
            problems.append(f"{shard['product']} {key} negative")
        if row[at[f"{row[at['preferred_basis']]}_t"]] is None:
            problems.append(f"{shard['product']} {key} preferred side missing")
    return problems


def build_bilateral(root, config, index, previous):
    """(catalog entries, {file: bytes}) for every product; unchanged inputs reuse the previous shard without reading slices."""
    base = root / "data/derived/petroleum_trade"
    by_product, excluded = quantity_slices(index, config)
    reuse = {e["product"]: e for e in (previous or {}).get("products", [])}
    entries, shards, problems = [], {}, []
    for product, slices in sorted(by_product.items()):
        stamp = fingerprint(slices, config)
        old = reuse.get(product)
        content = None
        if old and old.get("fingerprint") == stamp:
            path = root / "data/derived/trade_mirror" / old["file"]
            if path.exists():
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() != old["sha256"]:
                    content = None
        if content is None:
            shard = product_shard(product, slices, base, config)
            problems += validate(shard)
            content = json.dumps(
                shard, separators=(",", ":"), allow_nan=False, sort_keys=True
            ).encode()
        shard = json.loads(content)
        digest = hashlib.sha256(content).hexdigest()
        file = f"bilateral/{product}-{digest[:20]}.json"
        shards[file] = content
        periods = [r[2] for r in shard["pairs"]]
        entries.append(
            dict(
                product=product,
                file=file,
                sha256=digest,
                fingerprint=stamp,
                pairs=len(shard["pairs"]),
                first_period=min(periods, default=None),
                last_period=max(periods, default=None),
                sources=[
                    dict(
                        source=s["source"],
                        first_period=s["first_period"],
                        last_period=s["last_period"],
                        reporters=s["reporters"],
                    )
                    for s in shard["sources"]
                ],
            )
        )
    if problems:
        raise ValueError(f"Bilateral validation failed: {json.dumps(problems[:50])}")
    return dict(
        method_version=METHOD_VERSION,
        unit="tonnes",
        notes=NOTES,
        products=entries,
        excluded=excluded,
    ), shards
