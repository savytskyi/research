"""Build page-level catalog shards from normalized series metadata."""

from collections import Counter
from datetime import date
import hashlib
import os
from backend.storage.path_io import atomic_write_bytes
from .store import dump


def matches(series, view):
    metric, commodity, product, source = (
        series["metric"],
        series["commodity"],
        series["product"],
        series["source"],
    )
    if view == "prices":
        return metric == "price"
    if view == "positioning":
        return metric in ("positioning", "open_interest")
    if view == "overview":
        return True
    if view == "oil":
        return commodity == "oil"
    if view == "oil-balance":
        return commodity == "oil" and metric in BALANCE_METRICS
    if view == "supply":
        return commodity == "oil" and metric in ("production", "supply")
    if view == "production":
        return commodity == "oil" and metric == "production"
    if view in ("consumption", "demand"):
        return commodity == "oil" and metric in ("consumption", "product_supplied")
    if view == "products":
        return (
            commodity == "oil"
            and metric in BALANCE_METRICS
            and product
            not in (
                "crude",
                "crude_and_feedstocks",
                "total_oil",
                "total_petroleum_products",
            )
        )
    if view == "refining":
        return (
            commodity == "oil"
            and product
            in (
                "crude",
                "crude_and_feedstocks",
                "total_oil",
                "total_petroleum_products",
                "refinery_feedstocks",
                "ngl",
                "additives_oxygenates",
                "other_hydrocarbons",
                "biofuels_blending",
            )
            and metric in ("capacity", "throughput", "utilization")
        )
    if view == "trade":
        return metric in ("imports", "exports", "net_imports", "net_exports")
    if view == "inventories":
        return metric in ("stocks", "stock_adjustment", "stock_change", "storage")
    if view == "drilling":
        return (
            source == "BakerHughes"
            and series.get("country") == "US"
            and metric == "rig_count"
        )
    if view == "shipping":
        return metric in ("shipping_activity", "port_activity")
    if view == "aviation":
        return metric == "flights" and product == "aviation"
    if view == "gas-lng":
        return commodity in ("gas", "lng")
    if view == "macro":
        return source in ("World Bank", "FRED")
    if view == "long-term":
        return source == "Energy Institute" and series["frequency"] == "annual"
    if view == "weather":
        return commodity == "weather"
    return False


BALANCE_METRICS = (
    "production",
    "consumption",
    "product_supplied",
    "imports",
    "exports",
    "net_imports",
    "net_exports",
    "throughput",
    "stocks",
    "stock_change",
)
VIEWS = (
    "overview",
    "oil",
    "oil-balance",
    "production",
    "supply",
    "consumption",
    "products",
    "refining",
    "trade",
    "inventories",
    "drilling",
    "shipping",
    "aviation",
    "gas-lng",
    "macro",
    "long-term",
    "weather",
    "prices",
    "positioning",
    "data-sources",
)


def has_data(item):
    return (item.get("summary") or {}).get("latest_value") is not None


def page_matches(item, view):
    if matches(item, view):
        return True
    if view == "macro":
        return (
            item["source"] == "Energy Institute"
            and item["frequency"] == "annual"
            and (
                (
                    item["product"] == "total_oil"
                    and item["metric"] == "consumption"
                    and item["unit"] == "kb/d"
                )
                or (
                    item["product"] == "all_energy"
                    and item["metric"] in ("consumption", "supply")
                    and item["unit"] == "EJ"
                )
            )
        ) or (
            item["source"] == "JODI"
            and item["product"] == "total_petroleum_products"
            and item["metric"] == "consumption"
            and item["unit"] == "kb/d"
        )
    if view == "aviation":
        return (
            item["product"] == "jet_kerosene"
            and item["metric"] in ("consumption", "product_supplied")
            and item["frequency"] in ("monthly", "annual")
        )
    if view == "weather":
        return (
            item["metric"] in ("consumption", "product_supplied", "storage", "stocks")
            or item["source"] == "GIE AGSI"
        )
    return False


def browser_series(item):
    # Full definitions/provenance stay in immutable history, not every selector.
    keys = (
        "dataset",
        "edition",
        "measure",
        "level",
        "name",
        "operator",
        "code",
        "facility_type",
        "gie_field",
        "entity_id",
        "indicator",
        "kind",
        "components",
        "coverage_note",
        "definition",
        "product_definition",
        "source_url",
        "archival",
        "attribution",
        "licence",
        "licence_url",
        "world_bank_source_id",
        "fred_seasonal_adjustment",
    )
    return {
        **{k: v for k, v in item.items() if k not in ("file", "sha256", "metadata")},
        "metadata": {k: v for k, v in item.get("metadata", {}).items() if k in keys},
    }


# Sync status/times change on every collector run while a series' content does not. They stay out of
# content-addressed view objects, so unchanged views reuse their existing object, and are published once
# per catalog as sync_states (current.json); frontend/server/energy/energy.ts withSync() puts them back on read.
SYNC_FIELDS = (
    "last_success_at",
    "last_upstream_success_at",
    "sync_status",
    "upstream_fetch_status",
    "normalization_status",
    "cached_fallback",
)


# Rotating integrity verification of reused objects. Readers (frontend/server/energy/energy.ts, assessment/data.py) verify
# every object's SHA-256 on read and refuse a mismatch, but the size check below cannot see a damaged object of the
# right size, so each publication also re-hashes the existing objects of one of VERIFY_BUCKETS SHA-prefix buckets,
# chosen by UTC day: every object is fully verified at least once per VERIFY_BUCKETS days of publications (~1/16 of
# the store, about a minute of HDD reads per publication), and a mismatch is repaired at once from the payload in
# hand. ``maintenance/verify_energy_objects.py`` verifies the whole store on demand.
try:
    VERIFY_BUCKETS = max(1, int(os.environ.get("SR_ENERGY_VERIFY_BUCKETS", "16")))
except ValueError:  # a malformed setting must not break every import of this module
    VERIFY_BUCKETS = 16
object_stats = Counter()


def _verify_today(sha, day=None):
    day = date.today().toordinal() if day is None else day
    return int(sha[:8], 16) % VERIFY_BUCKETS == day % VERIFY_BUCKETS


def object_summary():
    """One log line: objects written, reused, verified and repaired by this publication."""
    counts = ", ".join(f"{k} {v}" for k, v in sorted(object_stats.items())) or "none"
    return (
        f"Energy objects: {counts} (checksum bucket {date.today().toordinal() % VERIFY_BUCKETS + 1}"
        f"/{VERIFY_BUCKETS} verified today)"
    )


def write_object(root, payload):
    """Content-addressed object; an existing file is reused, not rewritten.

    An existing object of the payload's size is taken to be the payload: objects are named by their SHA-256 and only
    ever written whole by atomic_write_bytes (temporary file + rename), so a torn or partial write cannot carry the
    final name. Re-hashing every existing object read the whole store back on each publication (2026-12-07: 110k
    objects x 40 KiB at 7 ms each, ~13 min of small reads on the external HDD). A size mismatch is rewritten; damage
    that keeps the size is caught by the rotating verification above (and by every reader's checksum)."""
    sha = hashlib.sha256(payload).hexdigest()
    path = root / "data/energy" / f"objects/{sha}.json"
    try:
        current = path.stat().st_size
    except FileNotFoundError:
        current = None
    if current is None:
        object_stats["written"] += 1
        atomic_write_bytes(path, payload)
    elif current != len(payload):
        object_stats["repaired_size"] += 1
        atomic_write_bytes(path, payload)
    elif _verify_today(sha):
        object_stats["verified"] += 1
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            object_stats["repaired_checksum"] += 1
            atomic_write_bytes(path, payload)
    else:
        object_stats["reused"] += 1
    return {"file": f"objects/{sha}.json", "sha256": sha}


def stable_row(item):
    return {k: v for k, v in item.items() if k not in SYNC_FIELDS}


def sync_states(series):
    """Sync fields per source/dataset (they come from the dataset's latest run); any row that differs is kept by id."""
    by_dataset, by_series = {}, {}
    for item in series:
        state = {k: item[k] for k in SYNC_FIELDS if k in item}
        if (
            by_dataset.setdefault(f"{item['source']}\t{item.get('dataset')}", state)
            != state
        ):
            by_series[item["id"]] = state
    return {"by_dataset": by_dataset, "by_series": by_series}


def comparison_key(item):
    if item["source"] == "World Bank" or (
        item["source"] == "Energy Institute" and item["frequency"] == "annual"
    ):
        return dump(
            [
                item.get(k)
                for k in (
                    "source",
                    "source_series_id",
                    "unit",
                    "scope",
                    "commodity",
                    "product",
                    "metric",
                    "frequency",
                )
            ]
            + [item.get("metadata", {}).get("edition")]
        )
    return None


def prepare_views(catalog, root):
    """Prepare navigation, page/country shards and on-demand comparison cohorts."""

    def write(value):
        return write_object(root, dump(value).encode())

    all_series = catalog["series"]
    series = [
        stable_row(browser_series(s))
        for s in all_series
        if has_data(s) and (s["source"] != "UN Comtrade" or s["scope"] == "national")
    ]
    country_rows = {}
    for s in series:
        codes = {s.get("country")}
        if s["source"] == "ENTSOG":
            codes.update((s.get("origin_country"), s.get("destination_country")))
        for code in codes - {None}:
            country_rows.setdefault(code, []).append(s)
    country_sections, country_views = {}, {}
    for code in {c["iso2"] for c in catalog["countries"]}:
        rows = country_rows.get(code, [])
        tabs = [
            view
            for view in VIEWS
            if view != "data-sources" and any(matches(s, view) for s in rows)
        ]
        if (
            any(
                s.get("country") == code
                and s["source"] == "UN Comtrade"
                and has_data(s)
                for s in all_series
            )
            and "trade" not in tabs
        ):
            tabs.append("trade")
        country_sections[code] = tabs
        country_views[code] = {
            view: write([s for s in rows if page_matches(s, view)])
            for view in VIEWS
            if view != "data-sources"
        }
    views = {
        view: write([s for s in series if page_matches(s, view)]) for view in VIEWS
    }
    cohorts = {}
    for s in series:
        key = comparison_key(s)
        if key and s.get("country"):
            cohorts.setdefault(key, []).append(s)
    comparisons = {}
    for rows in cohorts.values():
        ref = write(rows)
        comparisons.update({s["id"]: ref for s in rows})
    sources = {}
    # Count the full normalized population, including bilateral shards and nulls.
    for item in all_series:
        row = sources.setdefault(
            item["source"],
            {
                "series_count": 0,
                "numeric_series": 0,
                "records": 0,
                "latest_observation": None,
                "last_sync": None,
                "frequencies": [],
                "warning_count": 0,
                "freshness_inputs": [],
                "cached_series": 0,
            },
        )
        row["series_count"] += 1
        row["numeric_series"] += int(has_data(item))
        row["records"] += item.get("observations", 0)
        row["cached_series"] += int(
            item.get("cached_fallback", False) or item.get("sync_status") != "ok"
        )
        if item["frequency"] not in row["frequencies"]:
            row["frequencies"].append(item["frequency"])
        row["warning_count"] += sum(item.get("warning_counts", {}).values())
        latest = (item.get("summary") or {}).get("latest_date")
        row["freshness_inputs"].append(
            {
                "latest_date": latest,
                "stale_after_days": item["stale_after_days"],
                "frequency": item["frequency"],
            }
        )
        if latest:
            row["latest_observation"] = max(row["latest_observation"] or latest, latest)
        last_sync = item.get("last_upstream_success_at")
        if last_sync:
            row["last_sync"] = max(row["last_sync"] or last_sync, last_sync)
    from .source_health import external_health

    return write(
        {
            "schema_version": 1,
            "views": views,
            "country_views": country_views,
            "country_sections": country_sections,
            "comparisons": comparisons,
            "countries": catalog["countries"],
            "sync_runs": catalog["sync_runs"],
            "source_health": catalog.get("source_health", {}),
            "external_health": external_health(root),
            "published_at": catalog["published_at"],
            "trade_shards": catalog.get("trade_shards", {}),
            "country_counts": {code: len(rows) for code, rows in country_rows.items()},
            "source_summaries": sources,
        }
    )
