"""IMF PortWatch global monitor: oil ports, maritime chokepoints and disruption events.

Daily observations are stored wide (one row per entity and UTC day, every native
metric as a column) in an append-only revision ledger made of immutable,
checksummed segments. Each run re-fetches a trailing revision window (entities
new to the configuration receive full history) and appends only first
observations, changed values and withdrawals. A generation then publishes
content-addressed per-entity series with derived features, configured group
aggregates, disruption events and a latest snapshot. ``current.json`` is the
single commit point.

Meaning and limits:
- values are AIS-derived estimates; tanker is a vessel class, not crude/product;
- tonnes are modelled payload from draught/deadweight, not customs records;
- chokepoint transits are not unique voyages and must not be summed across
  adjacent chokepoints;
- group sums cover monitored ports only, never national totals, and are blank
  for any day on which a member that should report has not reported.
"""

import gzip
import io
import json
import random
import re
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from backend.collectors.monitoring.official_store import digest, read_json
from backend.collectors.monitoring.portwatch_client import CATEGORIES, Client
from backend.collectors.monitoring.portwatch_policy import (
    portwatch_usage,
    require_portwatch_access,
)
from backend.common.common import atomic_write_json, utc_now
from backend.common.file_lock import locked
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.storage.path_io import (
    atomic_write_bytes,
    atomic_write_csv,
    data_digest,
    data_exists,
    read_data_bytes,
    read_dataset_csv,
)

from .portwatch_global_features import (
    FEATURE_SUFFIXES as FEATURE_SUFFIXES,
    GROUP_FIELDS as GROUP_FIELDS,
    SERIES_META as SERIES_META,
    add_features as add_features,
    coverage_table as coverage_table,
    entity_series as entity_series,
    group_series as group_series,
)

SOURCE = "portwatch_global"
SCHEMA_VERSION = 1
CLEAN = "data/clean/portwatch_global"
RAW = "data/raw/portwatch_global"
METHODOLOGY = "IMF_PortWatch_Tracking_Trade_From_Space"
ATTRIBUTION = "Sources: UN Global Platform; IMF PortWatch (https://portwatch.imf.org/)"
ROLES = ("crude_export", "crude_import", "product_hub", "mixed")
DATASETS = ("ports", "chokepoints", "disruptions")


def _metric_fields(bases):
    fields = {}
    for base, total, metric, unit in bases:
        for category in CATEGORIES:
            name = total if category == "total" else f"{base}_{category}"
            fields[name] = (metric, category, unit)
    return fields


PORT_FIELDS = _metric_fields(
    (
        ("portcalls", "portcalls", "port_calls", "calls"),
        ("import", "import", "estimated_imports", "metric_tons"),
        ("export", "export", "estimated_exports", "metric_tons"),
    )
)
CHOKEPOINT_FIELDS = _metric_fields(
    (
        ("n", "n_total", "transit_calls", "transits"),
        ("capacity", "capacity", "estimated_transit_volume", "metric_tons"),
    )
)
LEDGER_META = (
    "record_id",
    "revision_id",
    "supersedes_revision_id",
    "revision_status",
    "entity_id",
    "entity_name",
    "iso3",
    "country",
    "date",
    "source_object_id",
    "retrieved_at",
    "available_at",
    "source_updated_at",
    "source_url",
    "raw_path",
    "raw_sha256",
    "quality_flag",
)


@dataclass(frozen=True)
class DailySpec:
    name: str
    daily_item: str
    registry_item: str
    fields: dict
    identity: tuple  # daily-layer identity fields beyond portid/portname
    sums: tuple  # (parts, cargo, tanker, total, tolerance)
    key_fields: tuple  # fields that receive derived features

    @property
    def columns(self):
        return LEDGER_META + tuple(self.fields)


def _sums(bases, total_names, tolerances):
    return tuple(
        ([f"{b}_{c}" for c in CATEGORIES[:4]], f"{b}_cargo", f"{b}_tanker", t, tol)
        for b, t, tol in zip(bases, total_names, tolerances)
    )


SPECS = {
    "ports": DailySpec(
        "ports",
        "ports_daily",
        "ports_registry",
        PORT_FIELDS,
        ("country", "ISO3"),
        _sums(
            ("portcalls", "import", "export"),
            ("portcalls", "import", "export"),
            (0, 5, 5),
        ),
        GROUP_FIELDS,
    ),
    "chokepoints": DailySpec(
        "chokepoints",
        "chokepoints_daily",
        "chokepoints_registry",
        CHOKEPOINT_FIELDS,
        (),
        _sums(("n", "capacity"), ("n_total", "capacity"), (0, 5)),
        ("n_tanker", "capacity_tanker", "n_total", "capacity"),
    ),
}

DISRUPTION_NATIVE = {
    "eventid": ("esriFieldTypeInteger",),
    "eventtype": ("esriFieldTypeString",),
    "eventname": ("esriFieldTypeString",),
    "htmlname": ("esriFieldTypeString",),
    "htmldescription": ("esriFieldTypeString",),
    "alertlevel": ("esriFieldTypeString",),
    "country": ("esriFieldTypeString",),
    "fromdate": ("esriFieldTypeDate",),
    "todate": ("esriFieldTypeDate",),
    "severitytext": ("esriFieldTypeString",),
    "lat": ("esriFieldTypeSingle", "esriFieldTypeDouble"),
    "long": ("esriFieldTypeSingle", "esriFieldTypeDouble"),
    "editdate": ("esriFieldTypeDate",),
    "affectedports": ("esriFieldTypeString",),
    "n_affectedports": ("esriFieldTypeSmallInteger", "esriFieldTypeInteger"),
    "affectedpopulation": ("esriFieldTypeString",),
    "pageid": ("esriFieldTypeString",),
    "ObjectId": ("esriFieldTypeOID",),
}
EVENT_TYPES = {
    "TC": "Tropical cyclone",
    "EQ": "Earthquake",
    "FL": "Flood",
    "VO": "Volcano",
    "DR": "Drought",
    "WF": "Wildfire",
    "OT": "Other disruption (e.g. conflict, trade or security)",
}
ALERT_LEVELS = ("GREEN", "ORANGE", "RED")
DISRUPTION_SEMANTIC = (
    "event_id",
    "event_type",
    "event_name",
    "title",
    "description",
    "alert_level",
    "countries",
    "from_at",
    "to_at",
    "edit_at",
    "severity",
    "lat",
    "lon",
    "affected_ids",
    "n_affected",
    "affected_population",
    "page_id",
)
DISRUPTION_COLUMNS = (
    ("record_id", "revision_id", "supersedes_revision_id", "revision_status")
    + DISRUPTION_SEMANTIC
    + (
        "source_object_id",
        "retrieved_at",
        "available_at",
        "source_updated_at",
        "source_url",
        "raw_path",
        "raw_sha256",
        "quality_flag",
    )
)


# --------------------------------------------------------------------------- configuration


def load_config(root):
    root = Path(root)
    local = root / "config/portwatch_global.local.json"
    path = local if local.exists() else root / "config/portwatch_global.json"
    config = json.loads(path.read_text())
    if not config["ports"] and not config["chokepoints"]:
        raise ValueError(
            "Configure authorized ports or chokepoints in config/portwatch_global.local.json"
        )
    return config


def check_config(config):
    catalog = config["catalog"]
    for key in (
        "ports_daily",
        "ports_registry",
        "chokepoints_daily",
        "chokepoints_registry",
        "disruptions",
    ):
        if not re.fullmatch(r"[0-9a-f]{32}", catalog.get(key, "")):
            raise ValueError("Invalid catalog item: " + key)
    for key, low in (
        ("revision_days", 7),
        ("provisional_days", 1),
        ("freshness_days", 1),
        ("keep_generations", 2),
        ("batch_size", 1),
        ("backfill_batch_size", 1),
        ("full_reconcile_days", 1),
    ):
        if not isinstance(config.get(key), int) or config[key] < low:
            raise ValueError("Invalid setting: " + key)
    if (
        max(config["batch_size"], config["backfill_batch_size"]) > 50
        or not 0 < config["max_withdrawn_share"] < 1
    ):
        raise ValueError("Invalid batch/withdrawal setting")
    ids = [p["port_id"] for p in config["ports"]] + [
        c["chokepoint_id"] for c in config["chokepoints"]
    ]
    if len(ids) != len(set(ids)) or any(
        not re.fullmatch(r"[A-Za-z0-9]+", i) for i in ids
    ):
        raise ValueError("Invalid or duplicate configured IDs")
    for p in config["ports"]:
        if not p.get("port_name") or not re.fullmatch(r"[A-Z]{3}", p.get("iso3") or ""):
            raise ValueError("Incomplete port mapping: " + p["port_id"])
        if p["role"] not in ROLES or p["region_id"] not in config["regions"]:
            raise ValueError("Unknown role/region: " + p["port_id"])
    ports = {p["port_id"] for p in config["ports"]}
    group_ids = [g["id"] for g in config.get("groups", [])]
    if len(group_ids) != len(set(group_ids)) or any(
        not g.startswith("custom:") for g in group_ids
    ):
        raise ValueError("Custom group IDs must be unique and prefixed custom:")
    for g in config.get("groups", []):
        if (
            not g["members"]
            or len(set(g["members"])) != len(g["members"])
            or not set(g["members"]) <= ports
        ):
            raise ValueError("Invalid custom group members: " + g["id"])


def entities_for(config, dataset):
    if dataset == "ports":
        return [
            dict(entity_id=p["port_id"], entity_name=p["port_name"], iso3=p["iso3"])
            for p in config["ports"]
        ]
    return [
        dict(entity_id=c["chokepoint_id"], entity_name=c["name"], iso3="")
        for c in config["chokepoints"]
    ]


def country_names(root):
    try:
        countries = json.loads((Path(root) / "config/countries.json").read_text())[
            "countries"
        ]
        return {c["iso3"]: c["display_name"] for c in countries}
    except (OSError, ValueError, KeyError):
        return {}


def group_definitions(config, names):
    """Monitored-port groups: countries, export terminals per country, regions, roles, custom."""
    ports = config["ports"]
    groups = []
    for iso3 in sorted({p["iso3"] for p in ports}):
        label = names.get(iso3, iso3)
        members = [p["port_id"] for p in ports if p["iso3"] == iso3]
        groups.append(
            dict(
                group_id=f"country:{iso3}",
                name=f"{label} · monitored ports",
                kind="country",
                iso3=iso3,
                members=members,
            )
        )
        exports = [
            p["port_id"]
            for p in ports
            if p["iso3"] == iso3 and p["role"] == "crude_export"
        ]
        if exports:
            groups.append(
                dict(
                    group_id=f"country_export:{iso3}",
                    name=f"{label} · crude export terminals",
                    kind="country_export",
                    iso3=iso3,
                    members=exports,
                )
            )
    for region_id, label in sorted(config["regions"].items()):
        members = [p["port_id"] for p in ports if p["region_id"] == region_id]
        if members:
            groups.append(
                dict(
                    group_id=f"region:{region_id}",
                    name=label,
                    kind="region",
                    iso3="",
                    members=members,
                )
            )
    for role in ("crude_export", "crude_import"):
        members = [p["port_id"] for p in ports if p["role"] == role]
        groups.append(
            dict(
                group_id=f"role:{role}",
                name=f"All monitored {role.replace('_', ' ')} ports",
                kind="role",
                iso3="",
                members=members,
            )
        )
    for g in config.get("groups", []):
        groups.append(
            dict(
                group_id=g["id"],
                name=g["name"],
                kind="custom",
                iso3="",
                members=list(g["members"]),
            )
        )
    return groups


# --------------------------------------------------------------------------- transport


class SourceChangedDuringDownload(ValueError):
    """The provider published a different edition while pages were being read."""


class ArcGISQueryError(ValueError):
    """An ArcGIS error body (HTTP 200 with {'error': ...}); same message as before for health and logs."""

    def __init__(self, error):
        super().__init__(f"ArcGIS query failed: {error}")
        self.code = error.get("code") if isinstance(error, dict) else None


class GlobalClient(Client):
    """Gated ArcGIS client; raw responses are content-addressed and gzip-compressed."""

    # Since 2026-10-30 the service intermittently answers valid read queries with {'error': {'code': 400,
    # 'Unable to perform query'}}; the identical query succeeds when repeated. Reads are idempotent, so a few
    # spaced retries are safe; a query that keeps failing still fails its dataset.
    # 2026-11-10..17: bad spells outlasted 4 attempts (~35-50 s), so the ~640-request full ports reconcile failed
    # every day; 6 attempts ride out ~2.5-4 min.
    ARCGIS_RETRY_CODES = {400, 429, 500, 502, 503, 504}
    ARCGIS_ATTEMPTS = 6
    ARCGIS_RETRY_SECONDS = 5

    def __init__(
        self,
        root,
        fetch=get,
        pause_seconds=0.0,
        sleep=time.sleep,
        jitter=random.uniform,
    ):
        super().__init__(root, fetch)
        self.pause = pause_seconds
        self.sleep, self.jitter = sleep, jitter

    def request(self, url, **params):
        for attempt in range(1, self.ARCGIS_ATTEMPTS + 1):
            try:
                return self._request(url, **params)
            except ArcGISQueryError as error:
                if (
                    error.code not in self.ARCGIS_RETRY_CODES
                    or attempt == self.ARCGIS_ATTEMPTS
                ):
                    raise
                wait = self.ARCGIS_RETRY_SECONDS * 2 ** (attempt - 1)
                self.sleep(wait + self.jitter(0, wait * 0.5))

    def _request(self, url, **params):
        require_portwatch_access(self.root)
        if self.receipts and self.pause:
            self.sleep(
                self.pause
            )  # Keep the incremental load on the public service light.
        response = self.fetch(url, params={"f": "json", **params}, timeout=90)
        captured = utc_now()
        sha = digest(response.content)
        path = f"{RAW}/payloads/{sha[:2]}/{sha}.json.gz"
        if not (self.root / path).exists():
            atomic_write_bytes(
                self.root / path, gzip.compress(response.content, mtime=0)
            )
        receipt = dict(
            source_url=response.url,
            retrieved_at=captured,
            raw_path=path,
            raw_sha256=sha,
            http_status=response.status_code,
        )
        self.receipts.append(receipt)
        body = response.json()
        if "error" in body:
            raise ArcGISQueryError(body["error"])
        return body, receipt

    def pages(self, url, metadata, where):
        """Keyset pagination on the object ID with count reconciliation; no silent truncation.

        Deep resultOffset pages are slow on this service (≈20 s at offset 30,000 versus ≈4 s
        for an ObjectId range), so each page continues after the last object ID received.
        """
        oid = metadata["objectIdField"]
        count, _ = self.request(url + "/query", where=where, returnCountOnly="true")
        expected = count["count"]
        rows, last = [], None
        size = min(metadata["maxRecordCount"], 1000)
        while len(rows) < expected:
            clause = where if last is None else f"({where}) AND {oid} > {last}"
            body, receipt = self.request(
                url + "/query",
                where=clause,
                outFields="*",
                returnGeometry="false",
                orderByFields=oid + " ASC",
                resultRecordCount=size,
            )
            page = [f["attributes"] for f in body["features"]]
            if not page:
                raise ValueError("Truncated query")
            ids = [a[oid] for a in page]
            if (
                ids != sorted(ids)
                or len(set(ids)) != len(ids)
                or (last is not None and ids[0] <= last)
            ):
                raise ValueError("Unordered object IDs in keyset page")
            rows.extend((a, receipt) for a in page)
            last = ids[-1]
        if len(rows) != expected:
            raise ValueError("Query count mismatch")
        return rows


def read_raw(root, path, sha):
    target = (Path(root) / path).resolve()
    if not target.is_relative_to((Path(root) / RAW).resolve()):
        raise ValueError("Unsafe raw path")
    content = gzip.decompress(read_data_bytes(target))
    if digest(content) != sha:
        raise ValueError("Raw checksum mismatch: " + path)
    return json.loads(content)


def _in_clause(ids):
    return "portid IN (" + ",".join("'" + i + "'" for i in ids) + ")"


def _chunks(items, size):
    return [items[i : i + size] for i in range(0, len(items), size)]


def _iso_ms(value):
    return (
        ""
        if value is None
        else datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    )


# --------------------------------------------------------------------------- daily observations


def validate_daily_metadata(spec, meta):
    fields = {f["name"]: f["type"] for f in meta["fields"]}
    required = {
        "date",
        "year",
        "month",
        "day",
        "portid",
        "portname",
        "ObjectId",
        *spec.identity,
        *spec.fields,
    }
    if not required <= fields.keys() or fields["date"] != "esriFieldTypeDateOnly":
        raise ValueError(f"PortWatch {spec.name} schema changed")
    if any(
        fields[f] not in ("esriFieldTypeInteger", "esriFieldTypeDouble")
        for f in spec.fields
    ):
        raise ValueError(f"PortWatch {spec.name} non-numeric metric schema")
    if not meta["advancedQueryCapabilities"]["supportsPagination"]:
        raise ValueError("Pagination no longer supported")


def observations_frame(spec, records, entities, today):
    """Validate native attributes and return wide observation rows.

    Structural problems (schema, identity, dates, impossible values, duplicates)
    raise. Category totals that disagree with their parts are kept and flagged.
    """
    fields = list(spec.fields)
    if not records:
        return pd.DataFrame(columns=spec.columns)
    attrs = pd.DataFrame([a for a, _ in records])
    receipts = pd.DataFrame([r for _, r in records])
    missing = {
        "date",
        "year",
        "month",
        "day",
        "portid",
        "portname",
        "ObjectId",
        *spec.identity,
        *fields,
    } - set(attrs.columns)
    if missing:
        raise ValueError("Missing native fields: " + ", ".join(sorted(missing)))
    days = pd.to_datetime(attrs["date"], format="%Y-%m-%d", errors="coerce")
    if days.isna().any() or (days.dt.date > today).any():
        raise ValueError("Invalid/future observation date")
    if (
        (attrs["year"] != days.dt.year)
        | (attrs["month"] != days.dt.month)
        | (attrs["day"] != days.dt.day)
    ).any():
        raise ValueError("Date components disagree")
    by_id = {e["entity_id"]: e for e in entities}
    if not set(attrs["portid"]) <= by_id.keys():
        raise ValueError("Unrequested entity in response")
    expected_names = attrs["portid"].map(lambda i: by_id[i]["entity_name"])
    if (attrs["portname"] != expected_names).any():
        raise ValueError("Entity name changed in daily data; review mapping")
    if (
        "ISO3" in spec.identity
        and (attrs["ISO3"] != attrs["portid"].map(lambda i: by_id[i]["iso3"])).any()
    ):
        raise ValueError("Entity country changed in daily data; review mapping")
    values = pd.DataFrame(index=attrs.index)
    for field in fields:
        column = attrs[field]
        # pandas turns JSON null into NaN; anything non-numeric (including booleans) is rejected.
        if column.dtype == bool or (
            column.dtype == object
            and column.map(
                lambda v: (
                    v is not None
                    and v == v
                    and (isinstance(v, bool) or not isinstance(v, (int, float)))
                )
            ).any()
        ):
            raise ValueError("Invalid metric value: " + field)
        numeric = pd.to_numeric(column, errors="raise").astype(float)
        if (~np.isfinite(numeric[numeric.notna()])).any() or (numeric < 0).any():
            raise ValueError("Invalid metric value: " + field)
        values[field] = numeric
    for field, (_, _, unit) in spec.fields.items():
        if unit in ("calls", "transits") and (values[field].dropna() % 1 != 0).any():
            raise ValueError("Non-integer count: " + field)
    if attrs.duplicated(["portid", "date"]).any():
        raise ValueError("Duplicate entity/date in source response")
    flags = pd.Series("", index=attrs.index)
    for parts, cargo, tanker, total, tolerance in spec.sums:
        bad_parts = (
            values[parts].sum(axis=1, min_count=4) - values[cargo]
        ).abs() > tolerance
        bad_total = (values[cargo] + values[tanker] - values[total]).abs() > tolerance
        flags = flags.where(~(bad_parts | bad_total), "category_sum_mismatch")
    nulls = values.isna().any(axis=1)
    flags = flags.where(~nulls | (flags != ""), "missing_values")
    out = pd.DataFrame(
        {
            "entity_id": attrs["portid"],
            "entity_name": attrs["portname"],
            "iso3": attrs["ISO3"] if "ISO3" in attrs else "",
            "country": attrs["country"] if "country" in attrs else "",
            "date": attrs["date"],
            "source_object_id": attrs["ObjectId"].astype(str),
            "retrieved_at": receipts["retrieved_at"],
            "source_url": receipts["source_url"],
            "raw_path": receipts["raw_path"],
            "raw_sha256": receipts["raw_sha256"],
            "quality_flag": flags,
        }
    )
    out[["iso3", "country"]] = out[["iso3", "country"]].fillna("")
    return pd.concat([out, values], axis=1)


def fetch_daily(client, spec, config, entities, current, today, full=False):
    daily_url, meta = client.layer(config["catalog"][spec.daily_item])
    validate_daily_metadata(spec, meta)
    registry_url, registry_meta = client.layer(config["catalog"][spec.registry_item])
    ids = [e["entity_id"] for e in entities]
    registry = {}
    for chunk in _chunks(ids, 50):
        for a, _ in client.pages(registry_url, registry_meta, _in_clause(chunk)):
            registry[a["portid"]] = a
    mismatched, usable = {}, []
    for e in entities:
        found = registry.get(e["entity_id"])
        if found is None:
            mismatched[e["entity_id"]] = "missing from official registry"
        elif found["portname"] != e["entity_name"] or (
            spec.name == "ports" and found.get("ISO3") != e["iso3"]
        ):
            mismatched[e["entity_id"]] = (
                f"registry now {found['portname']!r} / {found.get('ISO3')!r}; review mapping"
            )
        else:
            usable.append(e)
    updated = meta["editingInfo"]["dataLastEditDate"]
    last_dates = (
        current.groupby("entity_id")["date"].max().to_dict() if len(current) else {}
    )
    window_start = None
    if last_dates and not full:
        newest = max(date.fromisoformat(d) for d in last_dates.values())
        window_start = (
            newest - timedelta(days=config["revision_days"] - 1)
        ).isoformat()
    windows, records = {}, []
    starts = {}
    for e in usable:
        if full or e["entity_id"] not in last_dates:
            starts[e["entity_id"]] = None
        else:
            # A lagging entity re-fetches from its own last day so a resumed feed leaves no hole.
            own = (
                date.fromisoformat(last_dates[e["entity_id"]])
                - timedelta(days=config["revision_days"] - 1)
            ).isoformat()
            starts[e["entity_id"]] = min(own, window_start)
    batches = {}
    for entity_id, start in starts.items():
        batches.setdefault(start, []).append(entity_id)
    # Full histories are fetched in small batches (fast keyset pages); windows in large ones (few pages).
    for start in sorted(batches, key=lambda v: (v is not None, v or "")):
        size = config["backfill_batch_size"] if start is None else config["batch_size"]
        for chunk in _chunks(batches[start], size):
            where = _in_clause(chunk) + (
                f" AND date >= DATE '{start}'" if start else ""
            )
            page = client.pages(daily_url, meta, where)
            records.extend(page)
            for entity_id in chunk:
                windows[entity_id] = start
            print(
                f"PortWatch {spec.name}: {len(chunk)} entities, {len(page)} rows ({start or 'full history'})",
                flush=True,
            )
    after, _ = client.request(daily_url)
    if after["editingInfo"]["dataLastEditDate"] != updated:
        raise SourceChangedDuringDownload("Source changed during download")
    frame = observations_frame(spec, records, usable, today)
    if len(frame):
        early = frame["entity_id"].map(windows).notna() & (
            frame["date"] < frame["entity_id"].map(windows).fillna("")
        )
        if early.any():
            raise ValueError("Out-of-window source date")
    return frame, dict(
        windows=windows,
        mismatched=mismatched,
        source_updated_at=_iso_ms(updated),
        window_start=window_start,
        full=all(v is None for v in starts.values()),
    )


def _same(left, right):
    return (left == right) | (left.isna() & right.isna())


def merge_daily(spec, current, incoming, windows, observed_at, max_withdrawn_share):
    """Return new ledger rows: first observations, revisions and withdrawals."""
    fields = list(spec.fields)
    inc = incoming.copy()
    inc["record_id"] = inc["entity_id"] + ":" + inc["date"]
    prior = (
        current.set_index("record_id")
        if len(current)
        else pd.DataFrame(columns=list(spec.columns)).set_index("record_id")
    )
    joined = inc.join(
        prior[
            [
                "revision_id",
                "revision_status",
                "entity_name",
                "iso3",
                "country",
                *fields,
            ]
        ],
        on="record_id",
        rsuffix="_prior",
    )
    unchanged = joined["revision_id"].notna() & (
        joined["revision_status"] != "withdrawn"
    )
    for column in ("entity_name", "iso3", "country"):
        unchanged &= joined[column] == joined[column + "_prior"]
    for field in fields:
        unchanged &= _same(
            joined[field], pd.to_numeric(joined[field + "_prior"], errors="coerce")
        )
    new = joined[~unchanged].copy()
    new["supersedes_revision_id"] = new["revision_id"].fillna("")
    new["revision_status"] = np.where(
        new["supersedes_revision_id"] != "", "revised", "first_observed"
    )
    # Withdrawals: previously visible dates inside a fetched window that the source no longer returns.
    visible = (
        current[current["revision_status"] != "withdrawn"] if len(current) else current
    )
    gone = []
    in_window = 0
    for entity_id, start in windows.items():
        rows = visible[visible["entity_id"] == entity_id] if len(visible) else visible
        if start is not None and len(rows):
            rows = rows[rows["date"] >= start]
        in_window += len(rows)
        if len(rows):
            gone.append(rows[~rows["record_id"].isin(inc["record_id"])])
    withdrawn = pd.concat(gone) if gone else pd.DataFrame(columns=list(spec.columns))
    # Mass disappearance looks like a source outage or truncation, not a correction.
    worst = withdrawn["entity_id"].value_counts().max() if len(withdrawn) else 0
    if len(withdrawn) > max(10, max_withdrawn_share * in_window) or worst > 7:
        raise ValueError(
            f"{len(withdrawn)} previously published days disappeared (up to {worst} for one "
            "entity); refusing to withdraw them"
        )
    if len(withdrawn):
        withdrawn = withdrawn.copy()
        withdrawn["supersedes_revision_id"] = withdrawn["revision_id"]
        withdrawn["revision_status"] = "withdrawn"
        withdrawn[fields] = np.nan
        withdrawn["retrieved_at"] = observed_at
        withdrawn[["source_object_id", "raw_path", "raw_sha256", "source_url"]] = ""
        withdrawn["quality_flag"] = "withdrawn"
    rows = pd.concat(
        [
            new.drop(
                columns=[c for c in new.columns if c.endswith("_prior")]
                + ["revision_id"]
            ),
            withdrawn.drop(columns=["revision_id"]),
        ],
        ignore_index=True,
    )
    if not len(rows):
        return pd.DataFrame(columns=list(spec.columns))
    rows["available_at"] = rows["retrieved_at"]
    rows["revision_id"] = [
        digest(
            [
                r["record_id"],
                r["supersedes_revision_id"],
                r["revision_status"],
                [None if v != v else v for v in (r[f] for f in fields)],
                r["retrieved_at"],
            ]
        )
        for r in rows.to_dict("records")
    ]
    return (
        rows[list(spec.columns)]
        .sort_values(["entity_id", "date"], kind="stable")
        .reset_index(drop=True)
    )


# --------------------------------------------------------------------------- disruptions


def validate_disruption_metadata(meta):
    fields = {f["name"]: f["type"] for f in meta["fields"]}
    for name, types in DISRUPTION_NATIVE.items():
        if fields.get(name) not in types:
            raise ValueError("PortWatch disruptions schema changed: " + name)


def disruptions_frame(records):
    rows = []
    seen = set()
    for a, receipt in records:
        if set(DISRUPTION_NATIVE) - set(a):
            raise ValueError("Missing disruption fields")
        if (
            not isinstance(a["eventid"], int)
            or a["eventid"] in seen
            or a["fromdate"] is None
        ):
            raise ValueError("Invalid or duplicate disruption event")
        seen.add(a["eventid"])
        affected = [
            p.strip() for p in (a["affectedports"] or "").split(";") if p.strip()
        ]
        flags = []
        if a["eventtype"] not in EVENT_TYPES:
            flags.append("unknown_event_type")
        if a["alertlevel"] not in ALERT_LEVELS:
            flags.append("unknown_alert_level")
        if a["todate"] is not None and a["todate"] < a["fromdate"]:
            flags.append("end_before_start")
        if (a["n_affectedports"] or 0) != len(affected):
            flags.append("affected_count_mismatch")
        rows.append(
            dict(
                event_id=str(a["eventid"]),
                event_type=a["eventtype"] or "",
                event_name=a["eventname"] or "",
                title=a["htmlname"] or "",
                description=a["htmldescription"] or "",
                alert_level=a["alertlevel"] or "",
                countries=a["country"] or "",
                from_at=_iso_ms(a["fromdate"]),
                to_at=_iso_ms(a["todate"]),
                edit_at=_iso_ms(a["editdate"]),
                severity=a["severitytext"] or "",
                lat="" if a["lat"] is None else repr(float(a["lat"])),
                lon="" if a["long"] is None else repr(float(a["long"])),
                affected_ids=";".join(affected),
                n_affected=""
                if a["n_affectedports"] is None
                else str(a["n_affectedports"]),
                affected_population=a["affectedpopulation"] or "",
                page_id=a["pageid"] or "",
                source_object_id=str(a["ObjectId"]),
                retrieved_at=receipt["retrieved_at"],
                source_url=receipt["source_url"],
                raw_path=receipt["raw_path"],
                raw_sha256=receipt["raw_sha256"],
                quality_flag=";".join(flags),
            )
        )
    return pd.DataFrame(
        rows,
        columns=[
            c
            for c in DISRUPTION_COLUMNS
            if c
            not in (
                "record_id",
                "revision_id",
                "supersedes_revision_id",
                "revision_status",
                "available_at",
                "source_updated_at",
            )
        ],
    )


def merge_disruptions(current, incoming, observed_at, source_updated_at):
    inc = incoming.copy()
    inc["record_id"] = "event:" + inc["event_id"]
    prior = (
        current.set_index("record_id")
        if len(current)
        else pd.DataFrame(columns=list(DISRUPTION_COLUMNS)).set_index("record_id")
    )
    rows = []
    for r in inc.to_dict("records"):
        old = prior.loc[r["record_id"]] if r["record_id"] in prior.index else None
        if (
            old is not None
            and old["revision_status"] != "withdrawn"
            and all(old[c] == r[c] for c in DISRUPTION_SEMANTIC)
        ):
            continue
        rows.append(
            dict(
                r,
                supersedes_revision_id="" if old is None else old["revision_id"],
                revision_status="first_observed" if old is None else "revised",
            )
        )
    visible = (
        current[current["revision_status"] != "withdrawn"] if len(current) else current
    )
    if len(visible) and not len(inc):
        raise ValueError(
            "Disruption layer returned no events; refusing to withdraw all events"
        )
    for r in (
        visible[~visible["record_id"].isin(inc["record_id"])].to_dict("records")
        if len(visible)
        else []
    ):
        rows.append(
            dict(
                r,
                supersedes_revision_id=r["revision_id"],
                revision_status="withdrawn",
                retrieved_at=observed_at,
                source_object_id="",
                raw_path="",
                raw_sha256="",
                source_url="",
                quality_flag="withdrawn",
            )
        )
    if not rows:
        return pd.DataFrame(columns=list(DISRUPTION_COLUMNS))
    out = pd.DataFrame(rows)
    out["available_at"] = out["retrieved_at"]
    out["source_updated_at"] = source_updated_at
    out["revision_id"] = [
        digest(
            [
                r["record_id"],
                r["supersedes_revision_id"],
                r["revision_status"],
                [r[c] for c in DISRUPTION_SEMANTIC],
                r["retrieved_at"],
            ]
        )
        for r in out.to_dict("records")
    ]
    return (
        out[list(DISRUPTION_COLUMNS)]
        .sort_values("record_id", kind="stable")
        .reset_index(drop=True)
    )


def fetch_disruptions(client, config, current):
    url, meta = client.layer(config["catalog"]["disruptions"])
    validate_disruption_metadata(meta)
    updated = meta["editingInfo"]["dataLastEditDate"]
    records = client.pages(url, meta, "1=1")
    after, _ = client.request(url)
    if after["editingInfo"]["dataLastEditDate"] != updated:
        raise ValueError("Disruption layer changed during download; retry next run")
    print(f"PortWatch disruptions: {len(records)} events", flush=True)
    return disruptions_frame(records), _iso_ms(updated)


# --------------------------------------------------------------------------- ledger storage


def _write_gz_csv(frame):
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as zipped:
        with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
            frame.to_csv(text, index=False)
    return buffer.getvalue()


def _read_gz_csv(content):
    return pd.read_csv(
        io.BytesIO(gzip.decompress(content)), dtype=str, keep_default_na=False
    )


def columns_for(dataset):
    return DISRUPTION_COLUMNS if dataset == "disruptions" else SPECS[dataset].columns


def typed(dataset, frame):
    """Text ledger columns stay strings; metric columns become floats (blank = missing)."""
    frame = frame.reindex(columns=list(columns_for(dataset)), fill_value="")
    fields = set(SPECS[dataset].fields) if dataset != "disruptions" else set()
    for column in frame.columns:
        if column in fields:
            frame[column] = pd.to_numeric(
                frame[column].replace("", np.nan), errors="raise"
            ).astype(float)
        else:
            frame[column] = frame[column].fillna("").astype(str)
    return frame


def write_segment(root, dataset, frame):
    """Store one immutable ledger segment as an edition of dataset clean.portwatch_global.ledger.<dataset>.segment
    (typed rows in physical.duckdb). The manifest entry records the digest of its canonical rendering."""
    content = frame[list(columns_for(dataset))].to_csv(index=False).encode("utf-8")
    path = f"{CLEAN}/ledger/{dataset}/versions/{digest(content)}/segment.csv"
    if not data_exists(Path(root) / path):
        atomic_write_bytes(Path(root) / path, content)
    return dict(path=path, sha256=data_digest(Path(root) / path), rows=len(frame))


def read_object(root, entry, prefix):
    path = (Path(root) / entry["path"]).resolve()
    if not path.is_relative_to((Path(root) / CLEAN / prefix).resolve()):
        raise ValueError("Unsafe PortWatch path")
    content = read_data_bytes(path)
    if digest(content) != entry["sha256"]:
        raise ValueError("PortWatch checksum mismatch: " + entry["path"])
    return content


def _read_segment(root, entry):
    """One ledger segment as strings: a stored edition, or a pre-DuckDB .csv.gz file (historical import only)."""
    if entry["path"].endswith(".csv.gz"):
        return _read_gz_csv(read_object(root, entry, "ledger"))
    path = (Path(root) / entry["path"]).resolve()
    if not path.is_relative_to((Path(root) / CLEAN / "ledger").resolve()):
        raise ValueError("Unsafe PortWatch path")
    if not data_exists(path) or data_digest(path) != entry["sha256"]:
        raise ValueError("PortWatch checksum mismatch: " + entry["path"])
    return read_dataset_csv(path, dtype=str, keep_default_na=False)


def read_ledger(root, manifest, dataset):
    segments = manifest["ledger"][dataset] if manifest else []
    frames = []
    for entry in segments:
        frame = _read_segment(root, entry)
        if len(frame) != entry["rows"] or list(frame.columns) != list(
            columns_for(dataset)
        ):
            raise ValueError("Ledger segment schema/row mismatch: " + entry["path"])
        frames.append(frame)
    if not frames:
        return typed(dataset, pd.DataFrame(columns=list(columns_for(dataset))))
    return typed(dataset, pd.concat(frames, ignore_index=True))


def latest_revisions(ledger):
    if not len(ledger):
        return ledger
    return ledger.drop_duplicates("record_id", keep="last").reset_index(drop=True)


def validate_ledger(dataset, ledger):
    """Revision chain, identity and availability invariants over the whole ledger."""
    if not len(ledger):
        return
    if ledger["revision_id"].duplicated().any():
        raise ValueError(f"{dataset}: duplicate revision IDs")
    previous = (
        ledger.groupby("record_id", sort=False)["revision_id"].shift(1).fillna("")
    )
    if not (ledger["supersedes_revision_id"] == previous).all():
        raise ValueError(f"{dataset}: broken revision chain")
    first = ledger["supersedes_revision_id"] == ""
    status = ledger["revision_status"]
    if not (
        (first & (status == "first_observed"))
        | (~first & status.isin(["revised", "withdrawn"]))
    ).all():
        raise ValueError(f"{dataset}: invalid revision status")
    if not (ledger["available_at"] == ledger["retrieved_at"]).all():
        raise ValueError(f"{dataset}: invalid availability")
    stamps = pd.to_datetime(ledger["available_at"], utc=True, format="ISO8601")
    if (stamps.groupby(ledger["record_id"]).diff() < pd.Timedelta(0)).any():
        raise ValueError(f"{dataset}: nonmonotonic vintage availability")
    if dataset == "disruptions":
        if not (ledger["record_id"] == "event:" + ledger["event_id"]).all():
            raise ValueError("disruptions: invalid identity")
        return
    if not (ledger["record_id"] == ledger["entity_id"] + ":" + ledger["date"]).all():
        raise ValueError(f"{dataset}: invalid identity")
    if (pd.to_datetime(ledger["date"]).dt.date > stamps.dt.date).any():
        raise ValueError(f"{dataset}: observation after capture")
    values = ledger[list(SPECS[dataset].fields)]
    if (values < 0).any().any():
        raise ValueError(f"{dataset}: negative values")
    withdrawn = status == "withdrawn"
    if values[withdrawn].notna().any().any():
        raise ValueError(f"{dataset}: withdrawn rows must not carry values")


def verify_raw(root, dataset, ledger):
    """Every live revision must match the content-addressed raw response it cites."""
    rows = ledger[ledger["revision_status"] != "withdrawn"]
    for (path, sha), group in rows.groupby(["raw_path", "raw_sha256"]):
        features = read_raw(root, path, sha)["features"]
        if dataset == "disruptions":
            native = disruptions_frame(
                [
                    (
                        f["attributes"],
                        dict(
                            retrieved_at="",
                            source_url="",
                            raw_path=path,
                            raw_sha256=sha,
                        ),
                    )
                    for f in features
                ]
            )
            native = native.set_index("source_object_id")
            for r in group.to_dict("records"):
                source = native.loc[r["source_object_id"]]
                if any(
                    source[c] != r[c] for c in DISRUPTION_SEMANTIC if c in source.index
                ):
                    raise ValueError("Disruption revision disagrees with raw source")
            continue
        spec = SPECS[dataset]
        attrs = pd.DataFrame([f["attributes"] for f in features])
        attrs["source_object_id"] = attrs["ObjectId"].astype(str)
        attrs = attrs.set_index("source_object_id")
        if not set(group["source_object_id"]) <= set(attrs.index):
            raise ValueError("Missing raw source record")
        source = attrs.loc[group["source_object_id"]]
        if (source["portid"].to_numpy() != group["entity_id"].to_numpy()).any() or (
            source["date"].to_numpy() != group["date"].to_numpy()
        ).any():
            raise ValueError("Ledger identity disagrees with raw source")
        for field in spec.fields:
            a = source[field].astype(float).to_numpy()
            b = group[field].to_numpy(dtype=float)
            if not np.array_equal(a, b, equal_nan=True):
                raise ValueError(f"{dataset}: {field} disagrees with raw source")


# --------------------------------------------------------------------------- derived tables


def visible_rows(ledger):
    current = latest_revisions(ledger)
    if not len(current):
        return current
    return (
        current[current["revision_status"] != "withdrawn"]
        .sort_values(["entity_id", "date"])
        .reset_index(drop=True)
    )


def disruption_view(ledger, config):
    current = latest_revisions(ledger)
    if not len(current):
        return pd.DataFrame(
            columns=list(DISRUPTION_COLUMNS)
            + ["event_type_label", "monitored_ports", "monitored_chokepoints"]
        )
    current = current[current["revision_status"] != "withdrawn"].copy()
    ports = {p["port_id"] for p in config["ports"]}
    chokepoints = {c["chokepoint_id"] for c in config["chokepoints"]}
    affected = current["affected_ids"].str.split(";")
    current["event_type_label"] = (
        current["event_type"].map(EVENT_TYPES).fillna("Unknown")
    )
    current["monitored_ports"] = affected.map(
        lambda ids: ";".join(i for i in ids if i in ports)
    )
    current["monitored_chokepoints"] = affected.map(
        lambda ids: ";".join(i for i in ids if i in chokepoints)
    )
    return current.sort_values(
        ["from_at", "event_id"], ascending=[False, True]
    ).reset_index(drop=True)


def _latest_values(frame, date_value, fields):
    if not date_value:
        return {}
    row = frame[frame["date"] == date_value]
    if not len(row):
        return {}
    row = row.iloc[0]
    out = {}
    for field in fields:
        for name in (field, *[f"{field}_{s}" for s in FEATURE_SUFFIXES]):
            value = row[name]
            out[name] = None if pd.isna(value) else round(float(value), 4)
    return out


def snapshot(
    config, coverage, series, group_summary, groups_data, disruptions, dataset_dates
):
    """Latest values per entity (at its last date) and per group (at its last complete date)."""
    entities = []
    for r in coverage.to_dict("records"):
        spec = SPECS[r["dataset"]]
        frame = series[r["dataset"]].get(r["entity_id"])
        entities.append(
            dict(
                r,
                latest=_latest_values(frame, r["last_date"], spec.key_fields)
                if frame is not None
                else {},
            )
        )
    groups = [
        dict(
            group_id=g["group_id"],
            name=g["name"],
            kind=g["kind"],
            iso3=g["iso3"],
            members=g["members"],
            members_with_data=g["members_with_data"],
            first_date=g["first_date"],
            last_complete_date=g["last_complete_date"],
            latest=_latest_values(
                groups_data[g["group_id"]], g["last_complete_date"], GROUP_FIELDS
            )
            if g["group_id"] in groups_data
            else {},
        )
        for g in group_summary
    ]
    events = (
        disruptions[
            [
                "event_id",
                "event_type",
                "alert_level",
                "from_at",
                "to_at",
                "monitored_ports",
                "monitored_chokepoints",
            ]
        ].to_dict("records")
        if len(disruptions)
        else []
    )
    return dict(
        schema_version=SCHEMA_VERSION,
        dataset_dates=dataset_dates,
        regions=config["regions"],
        entities=entities,
        groups=groups,
        events=events,
        key_fields={k: list(v.key_fields) for k, v in SPECS.items()},
        field_meta={
            k: {
                f: dict(metric=m, category=c, unit=u)
                for f, (m, c, u) in v.fields.items()
            }
            for k, v in SPECS.items()
        },
    )


def _json_bytes(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")


def _store_object(root, content, suffix):
    sha = digest(content)
    path = f"{CLEAN}/objects/{sha}{suffix}"
    if not (Path(root) / path).exists():
        atomic_write_bytes(Path(root) / path, content)
    return dict(path=path, sha256=sha)


def build_outputs(root, config, ledgers):
    """Deterministic derived objects (no wall-clock values) from ledgers and configuration."""
    rows = {}
    for name in SPECS:
        visible = visible_rows(ledgers[name])
        configured = {e["entity_id"] for e in entities_for(config, name)}
        rows[name] = (
            visible[visible["entity_id"].isin(configured)] if len(visible) else visible
        )
    dataset_dates = {
        name: dict(
            first_date=rows[name]["date"].min() if len(rows[name]) else "",
            last_date=rows[name]["date"].max() if len(rows[name]) else "",
        )
        for name in SPECS
    }
    outputs, series, coverage_frames = dict(series={}), {}, []
    for name, spec in SPECS.items():
        last = dataset_dates[name]["last_date"]
        series[name] = (
            entity_series(rows[name], spec, last, config["provisional_days"])
            if last
            else {}
        )
        mismatched = config.get("_mismatched", {}).get(name, {})
        coverage_frames.append(
            coverage_table(
                name,
                config,
                entities_for(config, name),
                rows[name],
                ledgers[name],
                mismatched,
                last or "1970-01-01",
            )
        )
        outputs["series"][name] = {}
        for entity_id, frame in series[name].items():
            entry = _store_object(root, _write_gz_csv(frame), ".csv.gz")
            outputs["series"][name][entity_id] = dict(entry, rows=len(frame))
    coverage = pd.concat(coverage_frames, ignore_index=True)
    groups = group_definitions(config, country_names(root))
    groups_data, group_summary = (
        group_series(
            rows["ports"],
            coverage[coverage["dataset"] == "ports"],
            groups,
            dataset_dates["ports"]["last_date"],
            config["provisional_days"],
        )
        if dataset_dates["ports"]["last_date"]
        else ({}, [])
    )
    outputs["series"]["groups"] = {}
    for group_id, frame in groups_data.items():
        entry = _store_object(root, _write_gz_csv(frame), ".csv.gz")
        outputs["series"]["groups"][group_id] = dict(entry, rows=len(frame))
    disruptions = disruption_view(ledgers["disruptions"], config)
    outputs["coverage"] = _store_object(root, _write_gz_csv(coverage), ".csv.gz")
    outputs["disruptions"] = _store_object(root, _write_gz_csv(disruptions), ".csv.gz")
    outputs["snapshot"] = _store_object(
        root,
        _json_bytes(
            snapshot(
                config,
                coverage,
                series,
                group_summary,
                groups_data,
                disruptions,
                dataset_dates,
            )
        ),
        ".json",
    )
    return outputs, coverage, dataset_dates


# --------------------------------------------------------------------------- generations


def read_manifest(root):
    return read_json(Path(root) / CLEAN / "current.json")


def verify_manifest(root, manifest):
    if (
        manifest.get("schema_version") != SCHEMA_VERSION
        or manifest.get("source") != SOURCE
    ):
        raise ValueError("Unsupported PortWatch global manifest")
    for dataset in DATASETS:
        for entry in manifest["ledger"][dataset]:
            read_object(root, entry, "ledger")
    files = manifest["files"]
    for entry in [
        files["coverage"],
        files["disruptions"],
        files["snapshot"],
        *[e for group in files["series"].values() for e in group.values()],
    ]:
        read_object(root, entry, "objects")


def load_current(root, tables=(), ids=None):
    """Read the committed manifest and, optionally, observed rows of current series (all or `ids`)."""
    manifest = read_manifest(root)
    if not manifest:
        return None, {}
    out = {}
    for table in tables:
        dataset = table.removesuffix("_daily")
        frames = []
        for entity_id, entry in manifest["files"]["series"][dataset].items():
            if ids is not None and entity_id not in ids:
                continue
            frame = _read_gz_csv(read_object(root, entry, "objects"))
            frame = frame[frame["observed"] == "True"].copy()
            frame.insert(0, "entity_id", entity_id)
            frames.append(frame)
        frame = (
            pd.concat(frames, ignore_index=True)
            if frames
            else pd.DataFrame(
                columns=["entity_id", *SERIES_META, *SPECS[dataset].fields]
            )
        )
        names = {
            e["entity_id"]: e["entity_name"]
            for e in entities_for(manifest["config"], dataset)
        }
        frame["entity_name"] = frame["entity_id"].map(names)
        frame["source_url"] = "https://portwatch.imf.org/"
        for field in SPECS[dataset].fields:
            frame[field] = pd.to_numeric(frame[field].replace("", np.nan))
        out[table] = frame
    return manifest, out


def _referenced(manifest):
    files = manifest["files"]
    paths = {
        files["coverage"]["path"],
        files["disruptions"]["path"],
        files["snapshot"]["path"],
    }
    paths |= {e["path"] for group in files["series"].values() for e in group.values()}
    return paths


def prune(root, keep):
    """Keep the newest generations' objects; ledger segments and raw payloads are never deleted."""
    directory = Path(root) / CLEAN / "generations"
    current = read_manifest(root)
    current_path = directory / (current["generation"] + ".json") if current else None
    # Multiple commits can share a second-resolution timestamp. Always retain
    # the authoritative pointer rather than relying on filesystem tie ordering.
    manifests = sorted(
        (p for p in directory.glob("*.json") if p != current_path),
        key=lambda p: (json.loads(p.read_text())["committed_at"], p.stat().st_mtime_ns),
    )
    retain = max(0, keep - (1 if current else 0))
    for old in manifests[: max(0, len(manifests) - retain)]:
        old.unlink()
    referenced = _referenced(current) if current else set()
    for path in directory.glob("*.json"):
        referenced |= _referenced(json.loads(path.read_text()))
    for path in (Path(root) / CLEAN / "objects").glob("*"):
        if str(path.relative_to(root)) not in referenced:
            path.unlink()


def _config_digest(config):
    return digest({k: v for k, v in config.items() if not k.startswith("_")})


def incomplete_collection(statuses):
    return any(
        row["status"] == "failed" or row.get("full_reconcile_deferred")
        for row in statuses.values()
    )


def sync(root, config, client=None, full=False):
    from backend.collectors.monitoring.provider_state import portwatch_access

    outcome = portwatch_access(root, "portwatch_global")
    if outcome is not None:
        return outcome
    root = Path(root)
    check_config(config)
    client = client or GlobalClient(root, pause_seconds=config["request_pause_seconds"])
    attempted = utc_now()
    today = date.fromisoformat(attempted[:10])
    poll_path = root / RAW / "polls" / (uuid.uuid4().hex + ".json")
    with locked(root, SOURCE):
        manifest = read_manifest(root)
        if manifest:
            verify_manifest(root, manifest)
        ledgers = {d: read_ledger(root, manifest, d) for d in DATASETS}
        segments = {
            d: list(manifest["ledger"][d]) if manifest else [] for d in DATASETS
        }
        statuses = {
            d: dict((manifest or {}).get("datasets", {}).get(d, {})) for d in DATASETS
        }
        mismatched = {}
        added = 0
        for name in DATASETS:
            reconcile_error = None
            try:
                current = latest_revisions(ledgers[name])
                if name == "disruptions":
                    incoming, updated = fetch_disruptions(client, config, current)
                    revisions = merge_disruptions(current, incoming, utc_now(), updated)
                    detail = f"{len(incoming)} events"
                    mismatched[name], last_full = (
                        {},
                        attempted,
                    )  # Always a full refresh.
                else:
                    spec = SPECS[name]
                    # The trailing window misses older restatements; reconcile all history periodically.
                    last_full = statuses[name].get("last_full_at", "")
                    due = (
                        full
                        or not last_full
                        or (pd.Timestamp(attempted) - pd.Timestamp(last_full)).days
                        >= config["full_reconcile_days"]
                    )
                    try:
                        incoming, info = fetch_daily(
                            client,
                            spec,
                            config,
                            entities_for(config, name),
                            current,
                            today,
                            due,
                        )
                    except (ArcGISQueryError, SourceChangedDuringDownload) as exc:
                        # Keep collecting current data if a scheduled historical reconciliation fails.
                        # If the publisher edited a trailing window in flight, retry it once from new metadata.
                        fallback = due and not full and len(current)
                        changed = isinstance(exc, SourceChangedDuringDownload)
                        if not fallback and not (changed and not due):
                            raise
                        reason = redact_sensitive_text(exc)
                        if fallback:
                            reconcile_error = reason
                        action = "falling back to" if fallback else "retrying"
                        print(
                            f"PortWatch {name}: {reason}; {action} the trailing window",
                            flush=True,
                        )
                        incoming, info = fetch_daily(
                            client,
                            spec,
                            config,
                            entities_for(config, name),
                            current,
                            today,
                            False,
                        )
                    revisions = merge_daily(
                        spec,
                        current,
                        incoming,
                        info["windows"],
                        utc_now(),
                        config["max_withdrawn_share"],
                    )
                    revisions["source_updated_at"] = info["source_updated_at"]
                    updated, mismatched[name] = (
                        info["source_updated_at"],
                        info["mismatched"],
                    )
                    last_full = attempted if info["full"] else last_full
                    detail = (
                        f"{len(incoming)} rows fetched from "
                        f"{'full history' if info['full'] else info['window_start']}"
                        + (
                            f"; {len(info['mismatched'])} registry mismatches"
                            if info["mismatched"]
                            else ""
                        )
                        + (
                            f"; full reconcile deferred: {reconcile_error}"
                            if reconcile_error
                            else ""
                        )
                    )
                combined = (
                    pd.concat(
                        [ledgers[name], typed(name, revisions)], ignore_index=True
                    )
                    if len(revisions)
                    else ledgers[name]
                )
                validate_ledger(name, combined)
                if len(revisions):
                    extended = segments[name] + [write_segment(root, name, revisions)]
                    # Derive from the serialized ledger so sync and validation see identical values.
                    ledgers[name] = read_ledger(
                        root, dict(ledger={name: extended}), name
                    )
                    segments[name] = extended
                    added += len(revisions)
                statuses[name] = dict(
                    status="partial" if mismatched[name] or reconcile_error else "ok",
                    last_attempt_at=attempted,
                    last_success_at=utc_now(),
                    source_updated_at=updated,
                    new_revisions=len(revisions),
                    detail=detail,
                    registry_mismatches=mismatched[name],
                    last_full_at=last_full,
                    full_reconcile_deferred=bool(reconcile_error),
                )
            except Exception as exc:
                message = redact_sensitive_text(exc)
                print(f"PortWatch {name} failed: {message}", flush=True)
                statuses[name] = dict(
                    statuses[name],
                    status="failed",
                    last_attempt_at=attempted,
                    last_failure_at=utc_now(),
                    detail=message,
                )
                mismatched[name] = statuses[name].get("registry_mismatches", {})
        failed = [d for d in DATASETS if statuses[d]["status"] == "failed"]
        if len(failed) == len(DATASETS):
            _poll(poll_path, attempted, client, "failed", statuses)
            health(root, attempted, statuses, None, config)
            raise RuntimeError(
                "All PortWatch global datasets failed: "
                + "; ".join(statuses[d]["detail"] for d in DATASETS)
            )
        effective = dict(config, _mismatched=mismatched)
        # Always derive: outputs also depend on code and reference files (e.g. country names), and
        # content addressing makes an unchanged rebuild write nothing new.
        files, coverage, dataset_dates = build_outputs(root, effective, ledgers)
        rebuild = (
            manifest is None
            or files != manifest["files"]
            or dataset_dates != manifest["dataset_dates"]
        )
        committed = utc_now()
        new_manifest = dict(
            source=SOURCE,
            schema_version=SCHEMA_VERSION,
            committed_at=committed,
            computed_at=committed if rebuild else manifest["computed_at"],
            config=config,
            config_sha256=_config_digest(config),
            mismatched=mismatched,
            usage=_usage_summary(root),
            attribution=ATTRIBUTION,
            datasets=statuses,
            dataset_dates=dataset_dates,
            ledger=segments,
            files=files,
            generation=uuid.uuid4().hex,
            parent_generation=manifest["generation"] if manifest else "",
        )
        verify_manifest(root, new_manifest)
        _poll(
            poll_path,
            attempted,
            client,
            "partial"
            if any(row["status"] != "ok" for row in statuses.values())
            else "ok",
            statuses,
        )
        atomic_write_json(
            new_manifest,
            root / CLEAN / "generations" / (new_manifest["generation"] + ".json"),
        )
        atomic_write_json(
            new_manifest, root / CLEAN / "current.json"
        )  # Single commit point.
        for action in (
            lambda: prune(root, config["keep_generations"]),
            lambda: health(root, attempted, statuses, new_manifest, config),
        ):
            try:
                action()
            except Exception as exc:  # Publication already succeeded.
                print(
                    "PortWatch global post-commit bookkeeping failed: "
                    + redact_sensitive_text(exc),
                    flush=True,
                )
        return new_manifest


def _usage_summary(root):
    usage = portwatch_usage(root) or {}
    return {k: usage.get(k, "") for k in ("basis", "decided_on", "written_permission")}


def _poll(path, attempted, client, status, statuses):
    try:
        atomic_write_json(
            {
                "attempted_at": attempted,
                "status": status,
                "requests": client.receipts,
                "datasets": statuses,
            },
            path,
        )
    except Exception:
        pass  # Diagnostics never mask the collection outcome.


def freshness(dataset_last_date, now, freshness_days):
    if not dataset_last_date:
        return "unknown", None
    age = (date.fromisoformat(now[:10]) - date.fromisoformat(dataset_last_date)).days
    return ("stale" if age > freshness_days else "fresh"), age


def health(root, attempted, statuses, manifest, config):

    with locked(root, "fast_source_freshness"):
        path = Path(root) / "state" / f"{SOURCE}_health.json"
        row = read_json(path, {})
        now = utc_now()
        partial = any(row["status"] != "ok" for row in statuses.values())
        row.update(
            schema_version="2",
            source=SOURCE,
            dataset="ports+chokepoints+disruptions",
            checked_at=now,
            last_attempt_at=attempted,
            poll_status="failed"
            if manifest is None
            else "partial"
            if partial
            else "ok",
            freshness_policy_id="portwatch_global_latest_day_v1",
            detail="; ".join(
                f"{d}: {statuses[d].get('status')} ({statuses[d].get('detail', '')})"
                for d in DATASETS
            ),
        )
        if manifest is not None:
            dates = manifest["dataset_dates"]
            states = {
                d: freshness(dates[d]["last_date"], now, config["freshness_days"])
                for d in SPECS
            }
            if not incomplete_collection(statuses):
                row["last_success_at"] = now
            row.update(
                latest_observation_at=min(
                    (dates[d]["last_date"] for d in SPECS if dates[d]["last_date"]),
                    default="",
                ),
                latest_available_at=manifest["committed_at"],
                freshness_status="stale"
                if any(s == "stale" for s, _ in states.values())
                else "fresh",
                datasets={
                    d: dict(
                        statuses[d],
                        **(
                            dict(
                                last_date=dates[d]["last_date"],
                                freshness=states[d][0],
                                age_days=states[d][1],
                            )
                            if d in SPECS
                            else {}
                        ),
                    )
                    for d in DATASETS
                },
            )
        else:
            row["freshness_status"] = row.get("freshness_status", "unknown")
        atomic_write_json(row, path)
        from backend.collectors.monitoring.provider_state import write_freshness_report

        write_freshness_report(Path(root), "portwatch_global")


# --------------------------------------------------------------------------- validation


def validate_committed(root, config):
    """Full re-verification: checksums, ledger chains, raw evidence and deterministic rebuild."""
    root = Path(root)
    check_config(config)
    manifest = read_manifest(root)
    if not manifest:
        raise ValueError("No committed PortWatch global generation")
    verify_manifest(root, manifest)
    if manifest["config_sha256"] != _config_digest(config):
        raise ValueError("Committed configuration differs; run collection")
    ledgers = {}
    for dataset in DATASETS:
        ledgers[dataset] = read_ledger(root, manifest, dataset)
        validate_ledger(dataset, ledgers[dataset])
        verify_raw(root, dataset, ledgers[dataset])
    files, coverage, dates = build_outputs(
        root, dict(config, _mismatched=manifest["mismatched"]), ledgers
    )
    if files != manifest["files"] or dates != manifest["dataset_dates"]:
        raise ValueError(
            "Published PortWatch outputs do not match a rebuild from the ledger"
        )
    now = utc_now()
    report = coverage.copy()
    report["age_days"] = report["last_date"].map(
        lambda d: (
            (date.fromisoformat(now[:10]) - date.fromisoformat(d)).days if d else ""
        )
    )
    report["dataset_freshness"] = report["dataset"].map(
        lambda d: freshness(dates[d]["last_date"], now, config["freshness_days"])[0]
    )
    report["result"] = np.where(
        (report["status"] == "ok") & (report["dataset_freshness"] == "fresh"),
        "PASS",
        "WARN",
    )
    atomic_write_csv(report, root / "reports/portwatch_global_quality_latest.csv")
    return report
