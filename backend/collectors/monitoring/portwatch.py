"""Verified IMF PortWatch ArcGIS daily data, immutable vintages and physical proxies."""

from contextlib import suppress
from datetime import date, timedelta
import json
import gzip
import io
import shutil
import math
import re
import uuid

import pandas as pd

from backend.storage.path_io import data_digest, read_data_bytes, read_dataset_csv
from backend.storage.path_io import atomic_write_csv
from backend.common.common import atomic_write_json, utc_now
from backend.collectors.monitoring.portwatch_client import (
    CATALOG as CATALOG,
    CATEGORIES as CATEGORIES,
    Client,
)
from backend.collectors.monitoring.portwatch_observations import (
    COLUMNS,
    METRICS,
    coverage_for,
    current_rows,
)
from backend.collectors.monitoring.portwatch_validation import validate_outputs
from backend.collectors.monitoring.official_store import (
    digest,
    read_json,
    utc_timestamp,
)
from backend.common.file_lock import locked


GLOBAL_RAW = "data/raw/portwatch_global"


def check_config(config):
    ids = [p["port_id"] for p in config["ports"]]
    if (
        not ids
        or len(ids) != len(set(ids))
        or any(not re.fullmatch(r"[a-zA-Z0-9]+", p) for p in ids)
    ):
        raise ValueError("Invalid or duplicate configured port IDs")
    if config["revision_days"] < 1 or config["freshness_days"] < 1:
        raise ValueError("Invalid sync/freshness window")
    names = [c["name"] for c in config["comparisons"]]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate comparison names")
    for port in config["ports"]:
        if (
            not port.get("region_id")
            or not port.get("port_name")
            or not port.get("iso3")
        ):
            raise ValueError("Incomplete port mapping")
    for c in config["comparisons"]:
        if (
            not c["left"]
            or not c["right"]
            or len(set(c["left"] + c["right"])) != len(c["left"] + c["right"])
        ):
            raise ValueError("Overlapping/duplicate comparison members")
        if not set(c["left"] + c["right"]) <= set(ids):
            raise ValueError("Comparison includes an unmonitored port")


def validate_metadata(metadata):
    fields = {f["name"]: f["type"] for f in metadata["fields"]}
    required = {
        "date",
        "year",
        "month",
        "day",
        "portid",
        "portname",
        "country",
        "ISO3",
        "ObjectId",
    } | set(METRICS)
    if not required <= fields.keys() or fields["date"] != "esriFieldTypeDateOnly":
        raise ValueError("PortWatch schema changed")
    if any(
        fields[m] not in ("esriFieldTypeInteger", "esriFieldTypeDouble")
        for m in METRICS
    ):
        raise ValueError("Non-numeric metric schema")
    if not metadata["advancedQueryCapabilities"]["supportsPagination"]:
        raise ValueError("Pagination no longer supported")


def validate_attributes(a, port, today):
    day = date.fromisoformat(a["date"])
    if day.isoformat() != a["date"] or day > today:
        raise ValueError("Invalid/future observation date")
    if (a["year"], a["month"], a["day"]) != (day.year, day.month, day.day):
        raise ValueError("Date components disagree")
    if (a["portid"], a["portname"], a["ISO3"]) != (
        port["port_id"],
        port["port_name"],
        port["iso3"],
    ):
        raise ValueError("Port identity changed; review mapping")
    for field, (metric, _, _) in METRICS.items():
        value = a[field]  # Absent fields fail; explicit nulls remain missing.
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            or (metric == "portcalls" and value != int(value))
        ):
            raise ValueError("Invalid metric value: " + field)
    # Shipment estimates are rounded by the provider; do not demand exact addition.
    for base in ("portcalls", "import", "export"):
        parts = [a[base + "_" + c] for c in CATEGORIES[:4]]
        cargo, tanker, total = a[base + "_cargo"], a[base + "_tanker"], a[base]
        tolerance = 0 if base == "portcalls" else 5
        if (
            all(v is not None for v in parts + [cargo])
            and abs(sum(parts) - cargo) > tolerance
        ):
            raise ValueError("Category coverage sum mismatch")
        if (
            all(v is not None for v in (cargo, tanker, total))
            and abs(cargo + tanker - total) > tolerance
        ):
            raise ValueError("Total/category sum mismatch")


def normalize(a, receipt, port, updated_at, previous):
    rows = []
    for field, (metric, category, unit) in METRICS.items():
        rid = f"portwatch:{a['portid']}:{a['date']}:{field}"
        prior = previous.get(rid)
        value = "" if a[field] is None else str(a[field])
        semantic = {
            "value": value,
            "port_name": a["portname"],
            "country": a["country"],
            "iso3": a["ISO3"],
            "region_id": port["region_id"],
        }
        if prior and all(prior[k] == v for k, v in semantic.items()):
            continue
        row = dict.fromkeys(COLUMNS, "")
        row.update(
            schema_version="2",
            record_id=rid,
            revision_id=rid
            + ":"
            + digest(
                [
                    prior["revision_id"] if prior else "",
                    semantic,
                    receipt["retrieved_at"],
                ]
            ),
            supersedes_revision_id=prior["revision_id"] if prior else "",
            observation_date=a["date"],
            date=a["date"],
            time_precision="day",
            downloaded_at=receipt["retrieved_at"],
            retrieved_at=receipt["retrieved_at"],
            available_at=receipt["retrieved_at"],
            availability_quality="captured",
            source="portwatch",
            source_url=receipt["source_url"],
            source_record_id=str(a["ObjectId"]),
            source_class="physical_activity",
            asset_id="portwatch:" + a["portid"],
            region_id=port["region_id"],
            raw_path=receipt["raw_path"],
            raw_sha256=receipt["raw_sha256"],
            quality_flag="missing" if value == "" else "ok",
            quality_notes="AIS-derived port proxy; tanker is not a crude commodity classification.",
            port_id=a["portid"],
            port_name=a["portname"],
            country=a["country"],
            iso3=a["ISO3"],
            metric=metric,
            value=value,
            unit=unit,
            vessel_category=category,
            source_field=field,
            source_updated_at=updated_at,
            revision_status="revised" if prior else "first_observed",
            methodology_id="IMF_PortWatch_Tracking_Trade_From_Space",
        )
        rows.append(row)
    return rows


def read_generation(root, manifest=None):
    manifest = manifest or read_json(root / "data/clean/portwatch/current.json")
    if not manifest:
        return None, []
    required = {
        "port_activity_revisions",
        "port_activity_daily",
        "port_activity_features_daily",
        "saudi_port_comparisons_daily",
        "port_coverage",
    }
    if set(manifest["files"]) != required:
        raise ValueError("Missing/unexpected PortWatch datasets")
    for entry in manifest["files"].values():
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to((root / "data/clean/portwatch/versions").resolve()):
            raise ValueError("Unsafe generation path")
        if data_digest(path) != entry["sha256"]:
            raise ValueError("PortWatch generation checksum mismatch")
    ledger = read_dataset_csv(
        root / manifest["files"]["port_activity_revisions"]["path"],
        dtype=str,
        keep_default_na=False,
    ).to_dict("records")
    return manifest, ledger


def validate_ledger(root, ledger):
    seen, revisions, hashes, payloads = {}, set(), {}, {}
    available = {}
    # Resolving is filesystem work (one lstat per component); a generation cites a few raw files across ~10^4 rows.
    global_base, local_base = (
        (root / GLOBAL_RAW).resolve(),
        (root / "data/raw/portwatch").resolve(),
    )
    located = {}
    for r in ledger:
        if set(r) != set(COLUMNS) or r["revision_id"] in revisions:
            raise ValueError("Schema/duplicate revision failure")
        revisions.add(r["revision_id"])
        if r["supersedes_revision_id"] != seen.get(r["record_id"], ""):
            raise ValueError("Broken revision chain")
        seen[r["record_id"]] = r["revision_id"]
        metric, category, unit = METRICS[r["source_field"]]
        if (r["metric"], r["vessel_category"], r["unit"]) != (metric, category, unit):
            raise ValueError("Unit/category mismatch")
        captured = utc_timestamp(r["available_at"])
        if r["record_id"] in available and captured < available[r["record_id"]]:
            raise ValueError("Nonmonotonic vintage availability")
        available[r["record_id"]] = captured
        if (
            r["available_at"] != r["retrieved_at"]
            or r["downloaded_at"] != r["retrieved_at"]
        ):
            raise ValueError("Invalid vintage availability")
        if (
            date.fromisoformat(r["date"]) > captured.date()
            or r["date"] != r["observation_date"]
        ):
            raise ValueError("Invalid observation date")
        if (
            r["source"] != "portwatch"
            or r["source_class"] != "physical_activity"
            or r["published_at"]
            or r["availability_quality"] != "captured"
            or r["schema_version"] != "2"
        ):
            raise ValueError("Invalid source/availability")
        expected_id = f"portwatch:{r['port_id']}:{r['date']}:{r['source_field']}"
        if (
            r["record_id"] != expected_id
            or r["asset_id"] != "portwatch:" + r["port_id"]
        ):
            raise ValueError("Invalid evidence identity")
        if r["revision_status"] != (
            "revised" if r["supersedes_revision_id"] else "first_observed"
        ):
            raise ValueError("Invalid revision status")
        if r["quality_flag"] != ("missing" if r["value"] == "" else "ok"):
            raise ValueError("Invalid missing-value quality")
        if r["value"] != "":
            v = float(r["value"])
            if not math.isfinite(v) or v < 0 or (metric == "portcalls" and v != int(v)):
                raise ValueError("Invalid normalized value")
        if r["raw_path"] not in located:
            raw = (root / r["raw_path"]).resolve()
            located[r["raw_path"]] = raw, raw.is_relative_to(global_base)
        raw, from_global = located[r["raw_path"]]
        if not from_global and not raw.is_relative_to(local_base):
            raise ValueError("Unsafe raw path")
        if raw not in hashes:
            # Derived revisions cite the global collector's gzip-compressed, content-addressed responses.
            content = (
                gzip.decompress(read_data_bytes(raw))
                if from_global
                else read_data_bytes(raw)
            )
            hashes[raw] = digest(content)
            attrs = [f["attributes"] for f in json.loads(content)["features"]]
            payloads[raw] = {
                (str(a["ObjectId"]), a["portid"], a["date"]): a for a in attrs
            }
            if len(payloads[raw]) != len(attrs):
                raise ValueError("Duplicate raw source records")
        if hashes[raw] != r["raw_sha256"]:
            raise ValueError("Raw checksum mismatch")
        a = payloads[raw].get((r["source_record_id"], r["port_id"], r["date"]))
        if a is None:
            raise ValueError("Missing raw source record")
        for column, native in (
            ("port_name", "portname"),
            ("country", "country"),
            ("iso3", "ISO3"),
        ):
            if r[column] != a[native]:
                raise ValueError("Normalized identity disagrees with raw source")
        native = a[r["source_field"]]
        if (native is None) != (r["value"] == "") or (
            native is not None and float(r["value"]) != native
        ):
            raise ValueError("Normalized value disagrees with raw source")


def build_features(current, config, computed_at):
    df = pd.DataFrame(current)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    features = []
    for (pid, field), g in df.groupby(["port_id", "source_field"], sort=True):
        g = g.set_index(pd.to_datetime(g["date"])).sort_index()
        values = g["value"].reindex(
            pd.date_range(g.index.min(), g.index.max(), freq="D")
        )
        prior = values.shift(1)
        out = pd.DataFrame({"value_1d": values})
        for days in (7, 30):
            out[f"average_{days}d"] = values.rolling(days, min_periods=days).mean()
            baseline = prior.rolling(days, min_periods=days).mean()
            out[f"change_vs_prior_{days}d"] = values - baseline
            out[f"pct_change_vs_prior_{days}d"] = (
                values / baseline.where(baseline != 0) - 1
            ) * 100
        baseline = prior.rolling(365, min_periods=90)
        out["baseline_count"] = baseline.count()
        out["baseline_mean"] = baseline.mean()
        out["deviation_from_baseline"] = values - out["baseline_mean"]
        sd = baseline.std(ddof=1)
        out["zscore_365d"] = (values - out["baseline_mean"]) / sd.where(sd > 0)
        # Percentile compares today's value with prior nonmissing values only.
        out["percentile_365d"] = values.rolling(366, min_periods=91).apply(
            lambda a: (
                100
                * ((a[:-1] < a[-1]).sum() + 0.5 * (a[:-1] == a[-1]).sum())
                / pd.notna(a[:-1]).sum()
                if pd.notna(a[-1]) and pd.notna(a[:-1]).sum() >= 90
                else float("nan")
            ),
            raw=True,
        )
        out["date"] = out.index.strftime("%Y-%m-%d")
        out["port_id"], out["source_field"] = pid, field
        out["metric"], out["vessel_category"], out["unit"] = METRICS[field]
        out["computed_at"] = out["available_at"] = computed_at
        out["rule_version"] = "portwatch_features_v1"
        features.append(out.reset_index(drop=True))
    comparisons = []
    for field, g in df.groupby("source_field"):
        pivot = g.pivot(index="date", columns="port_id", values="value")
        for c in config["comparisons"]:
            left = pivot.reindex(columns=c["left"]).sum(
                axis=1, min_count=len(c["left"])
            )
            right = pivot.reindex(columns=c["right"]).sum(
                axis=1, min_count=len(c["right"])
            )
            out = pd.DataFrame(
                {
                    "left_value": left,
                    "right_value": right,
                    "difference": left - right,
                    "ratio": left / right.where(right != 0),
                }
            )
            out["comparison"], out["source_field"] = c["name"], field
            out["unit"] = METRICS[field][2]
            out["left_ports_json"], out["right_ports_json"] = (
                json.dumps(c["left"]),
                json.dumps(c["right"]),
            )
            out["computed_at"] = out["available_at"] = computed_at
            out["rule_version"] = "portwatch_comparisons_v1"
            comparisons.append(out.reset_index())
    comparison_columns = [
        "date",
        "left_value",
        "right_value",
        "difference",
        "ratio",
        "comparison",
        "source_field",
        "unit",
        "left_ports_json",
        "right_ports_json",
        "computed_at",
        "available_at",
        "rule_version",
    ]
    return pd.concat(features, ignore_index=True), (
        pd.concat(comparisons, ignore_index=True)
        if comparisons
        else pd.DataFrame(columns=comparison_columns)
    )


def window_start(port_id, manifest, revision_days, full=False):
    if full or not manifest or port_id not in manifest["coverage"]:
        return None
    return (
        date.fromisoformat(manifest["coverage"][port_id]["last_date"])
        - timedelta(days=revision_days - 1)
    ).isoformat()


def require_fresh(coverage, config):
    if any(c["age_days"] > config["freshness_days"] for c in coverage.values()):
        raise ValueError("Stale PortWatch observations")


def _record_failure(root, config, attempted, poll_path, old_health, detail, **poll):
    """Record a failed attempt in the poll file and provider health, best effort: a failure here must not replace
    the sync error that the caller re-raises."""
    with suppress(Exception):
        atomic_write_json(
            {"attempted_at": attempted, **poll, "status": "failed", "detail": detail},
            poll_path,
        )
    with suppress(Exception):
        health(root, attempted, False, detail, {}, config, previous=old_health)


def sync(root, config, client=None, full=False):
    from backend.collectors.monitoring.provider_state import portwatch_access

    outcome = portwatch_access(root, "portwatch")
    if outcome is not None:
        return outcome
    check_config(config)
    client = client or Client(root)
    attempted = utc_now()
    poll_path = root / "data/raw/portwatch/polls" / (uuid.uuid4().hex + ".json")
    with locked(root, "portwatch"):
        old_health = read_json(root / "state/portwatch_health.json", {})
        try:
            manifest, ledger = read_generation(root)
            before_count = len(ledger)
            previous = {r["record_id"]: r for r in ledger}
            daily_url, meta = client.layer(config["daily_item_id"])
            validate_metadata(meta)
            ports_url, ports_meta = client.layer(config["ports_item_id"])
            where = (
                "portid IN ("
                + ",".join("'" + p["port_id"] + "'" for p in config["ports"])
                + ")"
            )
            registry = {
                a["portid"]: a for a, _ in client.pages(ports_url, ports_meta, where)
            }
            if set(registry) != {p["port_id"] for p in config["ports"]}:
                raise ValueError("Missing configured ports in official registry")
            updated = pd.to_datetime(
                meta["editingInfo"]["dataLastEditDate"], unit="ms", utc=True
            ).isoformat()
            old_ports = (
                {p["port_id"]: p for p in manifest["config"]["ports"]}
                if manifest
                else {}
            )
            for port in config["ports"]:
                pid = port["port_id"]
                if (registry[pid]["portname"], registry[pid]["ISO3"]) != (
                    port["port_name"],
                    port["iso3"],
                ):
                    raise ValueError("Registry mapping changed")
                # A mapping correction applies to all history, not just the lookback.
                mapping_changed = old_ports.get(pid) != port
                start = window_start(
                    pid, manifest, config["revision_days"], full or mapping_changed
                )
                predicate = f"portid = '{pid}'" + (
                    f" AND date >= DATE '{start}'" if start else ""
                )
                records = client.pages(daily_url, meta, predicate)
                if not records:
                    raise ValueError("Empty source coverage: " + pid)
                dates = set()
                for a, receipt in records:
                    validate_attributes(a, port, date.fromisoformat(attempted[:10]))
                    if a["date"] in dates or (start and a["date"] < start):
                        raise ValueError("Duplicate/out-of-window source date")
                    dates.add(a["date"])
                    ledger.extend(normalize(a, receipt, port, updated, previous))
                prior_dates = {
                    r["date"]
                    for r in previous.values()
                    if r["port_id"] == pid and (not start or r["date"] >= start)
                }
                if prior_dates - dates:
                    raise ValueError(
                        "Previously observed dates disappeared; review source withdrawal"
                    )
                print(
                    f"PortWatch {pid}: fetched {len(records)} days ({start or 'full history'})",
                    flush=True,
                )
            after, _ = client.request(daily_url)
            if (
                after["editingInfo"]["dataLastEditDate"]
                != meta["editingInfo"]["dataLastEditDate"]
            ):
                raise ValueError("Source changed during download; retry")
            return _commit(
                root,
                config,
                manifest,
                ledger,
                before_count,
                attempted,
                client.receipts,
                poll_path,
                updated,
                "Validated generation",
            )
        except Exception as exc:
            _record_failure(
                root,
                config,
                attempted,
                poll_path,
                old_health,
                str(exc),
                requests=client.receipts,
            )
            raise


def sync_from_global(root, config):
    """Default collection: extend the Saudi ledger from the committed global PortWatch generation.

    fast/portwatch_global.py already fetches these four ports from the same Daily_Ports_Data layer.
    No request is made here. Each global revision newer than this ledger's latest capture of that
    port-day is normalized from the raw response it cites, so existing vintages and revision chains
    are kept and later global revisions append to them. ``sync`` (``--direct-api``) remains the
    independent fallback for when the global collector is unavailable.
    """
    from backend.collectors.monitoring.provider_state import portwatch_access
    from backend.collectors.monitoring import portwatch_global as pg

    outcome = portwatch_access(root, "portwatch", history=True)
    if outcome is not None:
        return outcome
    check_config(config)
    attempted = utc_now()
    poll_path = root / "data/raw/portwatch/polls" / (uuid.uuid4().hex + ".json")
    with locked(root, "portwatch"):
        old_health = read_json(root / "state/portwatch_health.json", {})
        try:
            manifest, ledger = read_generation(root)
            before_count = len(ledger)
            previous = {r["record_id"]: r for r in ledger}
            ports = {p["port_id"]: p for p in config["ports"]}
            old_ports = (
                {p["port_id"]: p for p in manifest["config"]["ports"]}
                if manifest
                else {}
            )
            if manifest and any(
                old_ports.get(pid) != port for pid, port in ports.items()
            ):
                raise ValueError(
                    "Port mapping changed; rebuild history with collect_portwatch.py --direct-api --full-backfill"
                )
            with locked(root, pg.SOURCE):
                global_manifest = pg.read_manifest(root)
                if not global_manifest:
                    raise ValueError(
                        "No committed portwatch_global generation; run fast/collect_portwatch_global.py"
                    )
                global_ports = {
                    e["entity_id"]: e
                    for e in pg.entities_for(global_manifest["config"], "ports")
                }
                if set(ports) - set(global_ports):
                    raise ValueError(
                        "portwatch_global does not cover "
                        + ", ".join(sorted(set(ports) - set(global_ports)))
                    )
                rows = pg.read_ledger(root, global_manifest, "ports")
                rows = rows[rows["entity_id"].isin(list(ports))]
                captured = {}
                for r in ledger:
                    key = (r["port_id"], r["date"])
                    captured[key] = max(captured.get(key, ""), r["available_at"])
                raw_cache = {}
                today = date.fromisoformat(attempted[:10])
                latest = dict(
                    zip(rows["record_id"], rows["revision_id"])
                )  # ledger order: last wins
                for row in rows.to_dict("records"):
                    if row["available_at"] <= captured.get(
                        (row["entity_id"], row["date"]), ""
                    ):
                        continue  # this ledger already holds a capture at least as recent
                    if row["revision_status"] == "withdrawn":
                        if latest[row["record_id"]] != row["revision_id"]:
                            continue  # the source restored this day later; its newer revision follows
                        raise ValueError(
                            "Previously observed dates disappeared; review source withdrawal"
                        )
                    if row["raw_path"] not in raw_cache:
                        raw = pg.read_raw(root, row["raw_path"], row["raw_sha256"])
                        raw_cache[row["raw_path"]] = {
                            str(f["attributes"]["ObjectId"]): f["attributes"]
                            for f in raw["features"]
                        }
                    a = raw_cache[row["raw_path"]].get(row["source_object_id"])
                    if a is None or (a["portid"], a["date"]) != (
                        row["entity_id"],
                        row["date"],
                    ):
                        raise ValueError(
                            "Global revision disagrees with its raw source record"
                        )
                    port = ports[row["entity_id"]]
                    validate_attributes(a, port, today)
                    receipt = dict(
                        source_url=row["source_url"],
                        retrieved_at=row["retrieved_at"],
                        raw_path=row["raw_path"],
                        raw_sha256=row["raw_sha256"],
                    )
                    new = normalize(
                        a, receipt, port, row["source_updated_at"], previous
                    )
                    previous.update((r["record_id"], r) for r in new)
                    ledger.extend(new)
            updated = max(
                (r["source_updated_at"] for r in ledger if r["source_updated_at"]),
                default="",
            )
            print(
                f"PortWatch: {len(ledger) - before_count} metric revisions derived from portwatch_global "
                f"(committed {global_manifest['committed_at']})",
                flush=True,
            )
            return _commit(
                root,
                config,
                manifest,
                ledger,
                before_count,
                attempted,
                [],
                poll_path,
                updated,
                "Validated generation derived from portwatch_global",
                derived_from=dict(
                    source="portwatch_global",
                    committed_at=global_manifest["committed_at"],
                ),
            )
        except Exception as exc:
            _record_failure(
                root,
                config,
                attempted,
                poll_path,
                old_health,
                str(exc),
                requests=[],
                derived_from="portwatch_global",
            )
            raise


def _commit(
    root,
    config,
    manifest,
    ledger,
    before_count,
    attempted,
    receipts,
    poll_path,
    updated,
    detail,
    derived_from=None,
):
    """Validate, build and atomically publish a generation (shared by both collection modes).

    Raises before the current pointer moves; the caller's handler records the failure.
    """
    version = None
    try:
        validate_ledger(root, ledger)
        current = current_rows(ledger, config)
        computed = utc_now()
        coverage = coverage_for(current, config, computed)
        require_fresh(
            coverage, config
        )  # Gate both observations and features before publication.
        from backend.collectors.monitoring.portwatch_validation import validate_outputs

        unchanged = (
            manifest is not None
            and len(ledger) == before_count
            and manifest["config"] == config
        )
        if unchanged:
            # Reconcile the existing generation; keep its actual computation time.
            validate_outputs(root, manifest, ledger)
            new_manifest = manifest
        else:
            features, comparisons = build_features(current, config, computed)
            version = root / "data/clean/portwatch/versions" / uuid.uuid4().hex
            files = {}
            datasets = {
                "port_activity_revisions": pd.DataFrame(ledger, columns=COLUMNS),
                "port_activity_daily": pd.DataFrame(current, columns=COLUMNS),
                "port_activity_features_daily": features,
                "saudi_port_comparisons_daily": comparisons,
                "port_coverage": pd.DataFrame(
                    [{"port_id": p, **v} for p, v in coverage.items()]
                ),
            }
            for name, frame in datasets.items():
                path = version / (name + ".csv.gz")
                # Explicit compression; common atomic CSV temp paths end in .csv.
                path.parent.mkdir(parents=True, exist_ok=True)
                with (
                    path.open("wb") as handle,
                    gzip.GzipFile(fileobj=handle, mode="wb", mtime=0) as zipped,
                ):
                    with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                        frame.to_csv(text, index=False)
                files[name] = dict(
                    path=str(path.relative_to(root)), sha256=data_digest(path)
                )
            new_manifest = dict(
                source="portwatch",
                schema_version=2,
                computed_at=computed,
                files=files,
                coverage=coverage,
                config=config,
                source_updated_at=updated,
                parent_generation=manifest["files"]["port_activity_daily"]["path"]
                if manifest
                else "",
            )
            if derived_from:
                new_manifest["derived_from"] = derived_from
            # Validate serialized staged files as well as the in-memory observations.
            validate_outputs(root, new_manifest, ledger)
        # All fallible bookkeeping precedes the single authoritative commit point.
        # "prepared" does not claim publication; the current pointer is authoritative.
        atomic_write_json(
            {
                "attempted_at": attempted,
                "requests": receipts,
                "derived_from": derived_from,
                "status": "unchanged" if unchanged else "prepared",
                "generation": new_manifest["files"]["port_activity_daily"]["path"],
            },
            poll_path,
        )
        health(
            root,
            attempted,
            True,
            "Unchanged validated generation" if unchanged else detail,
            coverage,
            config,
            latest_available=max(r["available_at"] for r in current),
        )
        if not unchanged:
            atomic_write_json(new_manifest, root / "data/clean/portwatch/current.json")
        return new_manifest  # No fallible I/O after publication.
    except Exception:
        if version is not None:
            shutil.rmtree(version, ignore_errors=True)
        raise


def health(
    root,
    attempted,
    success,
    detail,
    coverage,
    config,
    latest_available=None,
    previous=None,
):
    with locked(root, "fast_source_freshness"):
        path = root / "state/portwatch_health.json"
        row = dict(previous) if previous is not None else read_json(path, {})
        row.update(
            schema_version="2",
            source="portwatch",
            dataset="port_activity_daily",
            checked_at=utc_now(),
            last_attempt_at=attempted,
            poll_status="ok" if success else "failed",
            detail=detail,
            freshness_policy_id="portwatch_configured_calendar_days_v1",
        )
        if success:
            row.update(
                last_success_at=utc_now(),
                latest_observation_at=max(v["last_date"] for v in coverage.values()),
                latest_available_at=latest_available or "",
                freshness_status="stale"
                if any(
                    v["age_days"] > config["freshness_days"] for v in coverage.values()
                )
                else "fresh",
            )
        else:
            row["freshness_status"] = "unknown"
        atomic_write_json(row, path)

        from backend.collectors.monitoring.provider_state import write_freshness_report

        write_freshness_report(root, "portwatch")


def validate_committed(root, config):
    check_config(config)
    manifest, ledger = read_generation(root)
    if not manifest:
        raise ValueError("No committed PortWatch generation")
    validate_ledger(root, ledger)
    if manifest["config"] != config:
        raise ValueError("Committed configuration differs; run collection")
    validate_outputs(root, manifest, ledger)
    coverage = coverage_for(current_rows(ledger, config), config, utc_now())
    results = [
        dict(
            port_id=pid,
            age_days=c["age_days"],
            missing_days=c["missing_days"],
            missing_values=c["missing_values"],
            status="WARN"
            if c["missing_days"]
            or c["missing_values"]
            or c["age_days"] > config["freshness_days"]
            else "PASS",
        )
        for pid, c in coverage.items()
    ]
    atomic_write_csv(
        pd.DataFrame(results), root / "reports/portwatch_quality_latest.csv"
    )
    require_fresh(coverage, config)
    return results
