"""Read and summarize retained archives and published energy evidence."""

import csv
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from backend.common.common import atomic_write_json
from backend.common.json_rows import json_array_rows
from backend.common.redaction import redact_sensitive_text
from backend.storage.path_io import data_digest, read_data_rows


def read(path, default=None):
    try:
        if not path.exists():
            return {} if default is None else default
        result = json.loads(path.read_text())
        if not isinstance(result, dict):
            raise ValueError("Expected a JSON object")
        return result
    except (OSError, ValueError) as exc:
        return {"_read_error": redact_sensitive_text(f"{path.name}: {exc}")}


def freshness(latest, limit, now, source=None, frequency=None, source_series_id=None):
    if not latest or limit is None:
        return "unknown"
    dt = datetime.fromisoformat(latest.replace("Z", "+00:00"))
    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    age = (now - dt).total_seconds() / 86400
    from backend.common.release_schedule import schedule_for_energy_source

    schedule = schedule_for_energy_source(source, frequency, source_series_id)
    if age >= 0 and schedule:
        from backend.common.release_schedule import release_status

        return (
            "stale"
            if release_status(schedule, dt, now)["state"] == "overdue"
            else "fresh"
        )
    return "future_observation" if age < 0 else "stale" if age > limit else "fresh"


def calendar_periods(first, last, frequency, source=None):
    """Periods on the ``frequency`` grid from ``first`` through ``last`` inclusive, or None."""
    try:
        start, end = (
            datetime.fromisoformat(first[:19]),
            datetime.fromisoformat(last[:19]),
        )
    except (TypeError, ValueError):
        return None
    if (
        frequency == "weekly"
        and source in ("CFTC", "CFTC TFF")
        and last >= "2026-12-14"
        and end >= start
    ):
        from backend.common.cot import START, week, next_position

        count = 0
        if start.date() < START:
            count = (START - week(start.date())).days // 7
        day = max(start.date(), START)
        while day <= end.date():
            count += 1
            day = next_position(day)
        return count
    months = (end.year - start.year) * 12 + end.month - start.month
    span = {
        "annual": end.year - start.year,
        "quarterly": months // 3,
        "monthly": months,
        "weekly": round((end - start).days / 7),
        "daily": (end - start).days,
        "hourly": int((end - start).total_seconds() // 3600),
    }.get(frequency)
    return span + 1 if span is not None and span >= 0 else None


def _event_rows(path):
    """Rows of an event table: a tabular dataset (.csv, stored in DuckDB) or a gzip archive (.csv.gz/.json.gz)."""
    if not path.name.endswith(".gz"):
        yield from read_data_rows(path)
        return
    import gzip

    with gzip.open(path, "rt", encoding="utf-8-sig") as handle:
        if ".json" in path.name:
            yield from json_array_rows(handle)
            return
        # Archived event geometries can exceed the default CSV field limit.
        previous_limit = csv.field_size_limit(2**31 - 1)
        try:
            yield from csv.DictReader(handle)
        finally:
            csv.field_size_limit(previous_limit)


def event_outputs(root, source):
    """Inspect immutable manifest files, validating the bytes we count."""
    manifest = read(root / f"data/clean/{source}/current.json")
    if manifest.get("_read_error"):
        raise ValueError(manifest["_read_error"])
    tables = []
    entries = []

    def flatten(name, entry):
        if entry.get("encoding") == "partitioned-json-v1":
            for partition, spec in entry.get("partitions", {}).items():
                flatten(name + "/" + partition, spec)
        elif entry.get("path"):
            entries.append((name, entry))
        else:
            for child, spec in entry.items():
                if isinstance(spec, dict):
                    flatten(name + "/" + child, spec)

    for name, entry in manifest.get("files", {}).items():
        flatten(name, entry)
    for name, entry in entries:
        if not entry.get("path", "").endswith(
            (".csv", ".csv.gz", ".json.gz")
        ) or name.startswith("display_"):
            continue
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to((root / "data/clean" / source).resolve()):
            raise ValueError("Unsafe event manifest path")
        if data_digest(path) != entry["sha256"]:
            raise ValueError(f"{source}/{name} checksum mismatch")
        count = 0
        first = last = None
        for row in _event_rows(path):
            count += 1
            date = (
                None
                if (
                    name.split("/")[0] in ("coverage", "indicators", "identities")
                    or "features" in name
                    or str(row.get("observed", "")).lower() == "false"
                )
                else (
                    row.get("observed_at")
                    or row.get("observation_date")
                    or row.get("observation_at")
                    or row.get("date")
                    or row.get("period")
                )
            )
            if date:
                first = min(first, date) if first else date
                last = max(last, date) if last else date
        tables.append(
            dict(
                dataset=name,
                record_count=count,
                first_observation=first,
                latest_observation=last,
                path=entry["path"],
                sha256=entry["sha256"],
            )
        )
    return tables


class ArchiveChecksums:
    """SHA-256 of raw archives, re-hashed only when a file changed (size, mtime, inode) or at least daily.

    Every health report (end of each runner cycle) re-read the whole JODI/CFTC/ICE archive set, ~1.9 GB of HDD
    reads, to re-verify unchanged files. Collectors replace archives atomically (new inode and mtime), so an
    unchanged stat means unchanged bytes; damage in place is still caught by the daily full re-hash."""

    MAX_AGE = 86400

    def __init__(self, root):
        self.path = Path(root) / "state/archive_checksums.json"
        try:
            self.entries = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.entries = {}
        self.dirty = False

    def sha256(self, path):
        import time

        info = path.stat()
        stamp = [info.st_size, info.st_mtime_ns, info.st_ino]
        entry = self.entries.get(str(path))
        if (
            entry
            and entry["stamp"] == stamp
            and time.time() - entry["verified_at"] < self.MAX_AGE
        ):
            return entry["sha256"]
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        self.entries[str(path)] = dict(
            stamp=stamp, sha256=digest, verified_at=time.time()
        )
        self.dirty = True
        return digest

    def save(self):
        if self.dirty:
            try:
                atomic_write_json(self.entries, self.path)
            except OSError:
                pass
            self.dirty = False


def archive_progress(root, source, year):
    """Known file coverage is distinct from observation/report completeness."""
    expected = []
    if source in ("CFTC", "ICE"):
        name = source.lower()
        files = read(root / f"state/{name}_cot_manifest.json").get("files", {})
        suffix = ".zip" if source == "CFTC" else ".csv"
        keys = (["baseline"] if source == "CFTC" else []) + list(
            map(str, range(2017 if source == "CFTC" else 2011, year + 1))
        )
        for key in keys:
            filename = "cot_baseline.zip" if key == "baseline" else f"cot_{key}{suffix}"
            expected.append(
                (
                    f"{name}/{key}",
                    root / f"data/raw/cftc/{name}/{filename}",
                    files.get(key, {}),
                )
            )
    elif source == "JODI":
        start = read(root / "config/settings.json").get("jodi_start_year", 2002)
        for kind in ("primary", "secondary"):
            files = read(root / f"state/jodi_{kind}_manifest.json").get("files", {})
            for key in map(str, range(start, year + 1)):
                expected.append(
                    (
                        f"{kind}/{key}",
                        root / f"data/raw/jodi/{kind}/{kind}_{key}.csv",
                        files.get(key, {}),
                    )
                )
    if not expected:
        return None
    missing, invalid = [], []
    verified = ArchiveChecksums(root)
    for key, path, entry in expected:
        if not path.exists() or not entry.get("sha256"):
            missing.append(key)
        elif verified.sha256(path) != entry["sha256"]:
            invalid.append(key)
    verified.save()
    valid = len(expected) - len(missing) - len(invalid)
    return dict(
        expected_files=len(expected),
        verified_files=valid,
        missing_files=missing,
        invalid_files=invalid,
        known_file_coverage_pct=round(100 * valid / len(expected), 2),
        scope="Configured annual archives only; does not prove complete non-null observations or original publication vintages",
    )


def trade_partitions(root, source):
    result = []
    for name, entry in (
        read(root / "data/clean/petroleum_trade/manifest.json")
        .get("partitions", {})
        .items()
    ):
        if entry.get("source") != source:
            continue
        path = (root / entry["file"]).resolve()
        if not path.is_relative_to(
            (root / "data/clean/petroleum_trade/partitions").resolve()
        ):
            raise ValueError("Unsafe petroleum trade partition path")
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"{source}/{name} checksum mismatch")
        rows = json.loads(content)["rows"]
        dates = [r["period"] for r in rows if r.get("period")]
        result.append(
            dict(
                dataset=name,
                record_count=len(rows),
                first_observation=min(dates, default=None),
                latest_observation=max(dates, default=None),
                path=entry["file"],
                sha256=entry["sha256"],
                last_upstream_fetch=entry.get("checked_at"),
            )
        )
    return result


def prepared_tables(root, source, index, relative):
    """Inspect dedicated quote/outlook outputs without treating forecasts as observations."""
    if source not in ("Pricing", "STEO", "OPEC") or not index:
        return []
    base = (root / relative).parent.resolve()
    tables = []
    for entry in index.get("series" if source == "Pricing" else "vintages", []):
        if not entry.get("file"):
            continue
        path = (base / entry["file"]).resolve()
        if not path.is_relative_to(base):
            raise ValueError("Unsafe prepared output path")
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"{source} prepared checksum mismatch")
        data = json.loads(content)
        if source == "Pricing":
            points = data.get("points", [])
            actual = [p.get("date") for p in points if p.get("value") is not None]
        elif source == "STEO":
            points = [p for curve in data.get("curves", {}).values() for p in curve]
            actual = [
                p.get("period")
                for p in points
                if p.get("status") == "historical" and p.get("value") is not None
            ]
        else:
            points = data.get("production", []) + data.get("forecasts", [])
            actual = [
                p.get("period")
                for p in data.get("production", [])
                if p.get("value") is not None
            ]
        dates = [d for d in actual if d]
        tables.append(
            dict(
                dataset=entry.get("id") or entry.get("vintage"),
                record_count=len(points),
                first_observation=min(dates, default=None),
                latest_observation=max(dates, default=None),
                path=str(Path(relative).parent / path.relative_to(base)),
                sha256=entry["sha256"],
                kind="quote_points"
                if source == "Pricing"
                else "published_outlook_rows_including_forecasts_and_repeated_vintage_history",
            )
        )
    return tables


def published_catalog(root):
    """The active derived publication (the latest published generation in fundamentals.duckdb, energy/generation.py):
    generation, published_at, revision cutoff, published series ids and the external collector health shown with it;
    None before the first generation. Collection status never depends on it (energy/coverage.py)."""
    from .catalog import Catalog, NotPublished

    catalog = Catalog(root)
    if not catalog.exists():
        return None
    try:
        with catalog.at() as view:
            return dict(
                kind="database",
                generation=view.generation,
                published_at=view.published_at,
                revision_watermark=view.info["revision_cutoff"],
                series=view.series_ids(),
                external_health=view.source_health("external"),
            )
    except NotPublished:
        return None


def macro_dataset_health(root, source, details, components, failures):
    """Bounded Administration rows for reviewed Macro datasets."""
    from backend.markets.macro_market import us_data

    if source in {provider for provider, _ in us_data.RELEASES.values()}:
        configured = {
            name: cfg["series_id"]
            for name, cfg in us_data.definitions(root).items()
            if us_data.publisher(cfg)[0] == source
        }
    elif source == "FRED":
        configured = {
            name: cfg["series_id"]
            for name, cfg in read(root / "config/fred_series.json").items()
            if isinstance(cfg, dict)
            and "series_id" in cfg
            and cfg.get("collect") is not False
        }
    elif source == "World Bank":
        from backend.collectors.world_bank.indicators import INDICATORS

        configured = {code: code for code in INDICATORS}
    elif source == "Eurostat":
        from backend.collectors.eurostat.macro import MACRO

        configured = {key: key for key in MACRO}
    elif source in ("BIS", "ECB", "OECD", "IMF"):
        from backend.markets.macro_market.data import DATASETS

        configured = {
            key: key for key, (provider, _, _) in DATASETS.items() if provider == source
        }
    elif source == "CFTC TFF":
        from backend.collectors.cftc.fx import FILE

        configured = {FILE: "Currency Traders in Financial Futures"}
    else:
        return None
    by_dataset = defaultdict(list)
    for row in details:
        by_dataset[row["dataset"]].append(row)
    checks = {item["dataset"]: item for item in components}
    errors = {item["dataset"]: item["detail"] for item in failures}
    result = []
    for dataset, code in sorted(configured.items(), key=lambda item: item[1]):
        series = by_dataset.get(dataset, [])
        check = checks.get(dataset, {})
        start = min(
            (row["first_observation"] for row in series if row["first_observation"]),
            default=None,
        )
        end = max(
            (
                row["latest_non_null_observation"]
                for row in series
                if row["latest_non_null_observation"]
            ),
            default=None,
        )
        freshness_states = {row["freshness"] for row in series}
        status = check.get("status")
        detail = errors.get(dataset)
        if not detail and status in ("error", "unavailable"):
            detail = check.get("detail")
        result.append(
            dict(
                dataset=dataset,
                series_code=code,
                first=start,
                last=end,
                numeric_observations=sum(
                    row["value_coverage"]["non_null_records"] for row in series
                ),
                published_series=sum(row["published"] for row in series),
                series=len(series),
                freshness="mixed"
                if len(freshness_states) > 1
                else next(iter(freshness_states), "missing"),
                status="error"
                if dataset in errors
                else status or ("retained" if series else "pending"),
                checked_at=check.get("checked_at"),
                collection_status=status,
                provider_status=check.get("provider_status"),
                provider_latest_observation=check.get("provider_latest_observation"),
                last_collection_success=check.get("last_success_at"),
                normalization_status="error"
                if dataset in errors
                else "ok"
                if series
                else None,
                error=redact_sensitive_text(detail)[:400] if detail else None,
            )
        )
    return result


def vintage_dataset_health(root, state, now):
    configured = read(root / "config/fred_series.json")
    coverage = {item["source_series_id"]: item for item in state.get("components", [])}
    errors = {item["series"]: item["detail"] for item in state.get("errors", [])}
    result = []
    frozen = {
        cfg["series_id"]
        for cfg in configured.values()
        if isinstance(cfg, dict) and cfg.get("collect") is False and "series_id" in cfg
    }
    for code in sorted(
        {
            cfg["series_id"]
            for cfg in configured.values()
            if isinstance(cfg, dict)
            and "series_id" in cfg
            and (cfg.get("collect") is not False or cfg["series_id"] in coverage)
            and cfg.get("alfred") is not False
        }
    ):
        item = coverage.get(code, {})
        checked = item.get("last_successful_upstream_fetch")
        error = errors.get(code) if code not in frozen else None
        count = item.get("vintage_records", 0)
        result.append(
            dict(
                dataset=code,
                series_code=code,
                first=item.get("first_verified_observation"),
                last=item.get("latest_verified_observation"),
                vintage_records=count,
                numeric_observations=0,
                published_series=0,
                series=int(bool(count)),
                freshness=freshness(checked, 8, now) if checked else "missing",
                status="retained"
                if code in frozen
                else "error"
                if error
                else "ok"
                if checked
                else "pending",
                checked_at=checked,
                error=redact_sensitive_text(error)[:400] if error else None,
            )
        )
    return result
