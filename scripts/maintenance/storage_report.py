"""Storage monitoring: the whole volume, size per data area, growth, and disk-full forecast.

Writes reports/storage/storage_latest.json and appends one row per run to
reports/storage/storage_history.csv. Run nightly by maintenance/daily.py (never per request).

- volume: capacity, used (capacity - free: the whole APFS container, every volume) and free.
- data: nominal (st_size) and allocated (st_blocks) bytes of data/ and its areas.
- storage databases (storage/, config/storage.json): 'storage_databases' (every configured database file with its
  WAL: <name>.duckdb + .wal, system.sqlite + -wal/-shm) and one 'db_<name>' area per database, at the paths the
  storage layer uses (SR_STORAGE_DIR / SR_STORAGE_DB_* may move them off data/; data/db is the fallback), plus
  'storage_spill' (DuckDB spill directory). Areas marked legacy=True are pre-DuckDB files, reported while they exist.
- outside_dashboard: volume used minus data/ allocated (system, Docker, home, scratchpads...).
- scratch_copies: production data/state copies in Claude scratchpads (maintenance/scratch_copies.py),
  with the bytes they alone keep alive. Each large copy is an explicit alert. Nothing is deleted.
- growth: data/ growth and the volume's actual free-space decline, per run and 7-day average.
  days_to_full uses the fastest of these rates (conservative): data/ growth alone missed
  ~11 GB/day of scratchpad pinning in November 2026.

Status is 'critical' when free space is below 20 GB or the disk would fill within 7 days,
'warning' below 50 GB or 30 days, or when a scratchpad copy pins production blocks, else 'ok'.
"""

import csv
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from scripts.maintenance import scratch_copies  # noqa: E402
from backend.common.paths import ROOT

AREAS = {
    "energy_objects": "data/energy/objects",
    "energy_raw": "data/energy/raw",
    "energy_catalog_db": "data/energy/catalog.sqlite3",
    "oil_market_legacy_objects": "data/derived/oil_market/objects",
    "oil_market_compact_store": "data/derived/oil_market/cas",
    "oil_market_ledger": "data/derived/oil_market/ledger.sqlite3",
    "petroleum_trade_slices": "data/derived/petroleum_trade/slices",
    "history_cache": "state/oil_market_history_cache",
    "clean": "data/clean",
    "raw": "data/raw",
    "derived": "data/derived",
    "data_total": "data",
}
# Pre-DuckDB stores, reported while the files exist (nothing reads them once their module is ported).
LEGACY_AREAS = {"energy_catalog_db", "oil_market_ledger"}
DEFAULT_STORAGE_DIR = "data/db"
DATABASE_SUFFIXES = (".duckdb", ".sqlite")
GB = 1e9


def storage_paths(root):
    """({database name: file path}, storage directory, spill directory or None) of root's storage layer
    (storage.for_root); data/db and the database files found there when it is unavailable."""
    root = Path(root)
    try:
        import backend.storage as storage

        settings = storage.for_root(root).settings
        return (
            {name: Path(db.path) for name, db in settings.databases.items()},
            Path(settings.storage_dir),
            Path(settings.temp_dir),
        )
    except Exception:  # noqa: BLE001 - a report must not fail on the storage configuration
        directory = root / DEFAULT_STORAGE_DIR
        found = (
            sorted(p for p in directory.iterdir() if p.suffix in DATABASE_SUFFIXES)
            if directory.is_dir()
            else []
        )
        return {p.stem: p for p in found}, directory, None


def _display(root, path):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(path)


def size(path):
    """(nominal bytes, files, allocated bytes); a database file includes its WAL (SQLite -wal/-shm, DuckDB .wal)."""
    path = Path(path)
    if path.is_file():
        stats = [
            p.stat()
            for p in [path]
            + [path.with_name(path.name + s) for s in ("-wal", "-shm", ".wal")]
            if p.exists()
        ]
        return sum(s.st_size for s in stats), 1, sum(s.st_blocks * 512 for s in stats)
    total = count = allocated = 0
    for dirpath, _, files in os.walk(path):
        for name in files:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except FileNotFoundError:
                continue
            total += st.st_size
            allocated += st.st_blocks * 512
            count += 1
    return total, count, allocated


def area_sizes(root, areas):
    """{name: (nominal bytes, files, allocated bytes)} of every area, walking each directory tree once: an area inside
    another (data/energy/objects inside data/) is counted during the enclosing walk instead of being walked again.
    (Overlapping walks stat-ed the ~110k energy objects three times per night on the USB HDD.)"""
    root = Path(root)
    result, trees = {}, {}
    for name, relative in areas.items():
        path = root / relative
        if not path.exists():
            result[name] = (0, 0, 0)
        elif path.is_file():
            result[name] = size(path)
        else:
            trees[name] = Path(relative).parts
    tops = {
        parts
        for parts in trees.values()
        if not any(len(o) < len(parts) and parts[: len(o)] == o for o in trees.values())
    }
    totals = {name: [0, 0, 0] for name in trees}
    for top in tops:
        inside = {
            name: parts for name, parts in trees.items() if parts[: len(top)] == top
        }
        base = root.joinpath(*top)
        for dirpath, _, files in os.walk(base):
            rel = Path(dirpath).relative_to(base).parts
            here = [
                name
                for name, parts in inside.items()
                if (top + rel)[: len(parts)] == parts
            ]
            for file in files:
                try:
                    st = os.lstat(os.path.join(dirpath, file))
                except FileNotFoundError:
                    continue
                for name in here:
                    totals[name][0] += st.st_size
                    totals[name][1] += 1
                    totals[name][2] += st.st_blocks * 512
    result.update({name: tuple(v) for name, v in totals.items()})
    return result


def legacy_snapshots(root):
    total = count = 0
    directory = root / "data/derived/oil_market"
    if directory.exists():
        for item in os.scandir(directory):
            if item.is_file() and item.name.endswith(".json") and len(item.name) == 69:
                total += item.stat().st_size
                count += 1
    return total, count


def growth(rows, now, data_bytes):
    """(bytes/day since the previous run, bytes/day over the last 7 days)."""
    day = week = None
    if rows:
        hours = (
            now - datetime.fromisoformat(rows[-1]["measured_at"])
        ).total_seconds() / 3600
        if hours > 0:
            day = (data_bytes - int(rows[-1]["data_bytes"])) * 24 / hours
    recent = [
        r
        for r in rows
        if (now - datetime.fromisoformat(r["measured_at"])).total_seconds() <= 7 * 86400
    ]
    if recent:
        days = (
            now - datetime.fromisoformat(recent[0]["measured_at"])
        ).total_seconds() / 86400
        if days >= 0.5:
            week = (data_bytes - int(recent[0]["data_bytes"])) / days
    return day, week


def free_decline(rows, now, free):
    """(bytes/day the volume's free space fell since the previous run, same over the last 7 days).
    Positive means less free space. Rows from before free_bytes was recorded are ignored."""
    rows = [r for r in rows if r.get("free_bytes")]
    day = week = None
    if rows:
        hours = (
            now - datetime.fromisoformat(rows[-1]["measured_at"])
        ).total_seconds() / 3600
        if hours > 0:
            day = (int(rows[-1]["free_bytes"]) - free) * 24 / hours
    recent = [
        r
        for r in rows
        if (now - datetime.fromisoformat(r["measured_at"])).total_seconds() <= 7 * 86400
    ]
    if recent:
        days = (
            now - datetime.fromisoformat(recent[0]["measured_at"])
        ).total_seconds() / 86400
        if days >= 0.5:
            week = (int(recent[0]["free_bytes"]) - free) / days
    return day, week


def forecast(free, rates):
    """Days until full at the fastest positive rate (conservative), or None when nothing grows."""
    rate = max((r for r in rates if r and r > 0), default=None)
    return (free / rate if rate else None), rate


def classify(free, days_to_full):
    if free < 20 * GB or (days_to_full is not None and days_to_full < 7):
        return "critical"
    if free < 50 * GB or (days_to_full is not None and days_to_full < 30):
        return "warning"
    return "ok"


def report(root=ROOT, now=None, scratch_root=scratch_copies.SCRATCH_ROOT):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    areas = {}
    measured = area_sizes(root, AREAS)
    for name, relative in AREAS.items():
        bytes_, files, allocated = measured[name]
        areas[name] = dict(
            path=relative, bytes=bytes_, files=files, allocated_bytes=allocated
        )
        if name in LEGACY_AREAS:
            areas[name]["legacy"] = True
    databases, storage_dir, spill = storage_paths(root)
    total = dict(path=_display(root, storage_dir), bytes=0, files=0, allocated_bytes=0)
    for name, path in sorted(databases.items()):
        bytes_, files, allocated = size(path) if path.exists() else (0, 0, 0)
        areas[f"db_{name}"] = dict(
            path=_display(root, path),
            bytes=bytes_,
            files=files,
            allocated_bytes=allocated,
        )
        for key, value in (
            ("bytes", bytes_),
            ("files", files),
            ("allocated_bytes", allocated),
        ):
            total[key] += value
    areas["storage_databases"] = total
    if spill is not None:
        bytes_, files, allocated = size(spill) if spill.exists() else (0, 0, 0)
        areas["storage_spill"] = dict(
            path=_display(root, spill),
            bytes=bytes_,
            files=files,
            allocated_bytes=allocated,
        )
    snap_bytes, snap_files = legacy_snapshots(root)
    areas["oil_market_legacy_snapshots"] = dict(
        path="data/derived/oil_market/<assessment>.json",
        bytes=snap_bytes,
        files=snap_files,
    )
    data_path = root / "data"
    disk = shutil.disk_usage(data_path if data_path.is_symlink() else root)
    history_path = root / "reports/storage/storage_history.csv"
    rows = []
    if history_path.exists():
        with history_path.open() as handle:
            rows = list(csv.DictReader(handle))
    data_bytes = areas["data_total"]["bytes"]
    data_allocated = areas["data_total"]["allocated_bytes"]
    day, week = growth(rows, now, data_bytes)
    # Free-space history from the SSD cannot predict when the external volume fills.
    volume_rows = [
        r
        for r in rows
        if r.get("volume_capacity_bytes") == str(disk.total)
        or (not data_path.is_symlink() and not r.get("volume_capacity_bytes"))
    ]
    free_day, free_week = free_decline(volume_rows, now, disk.free)
    days_to_full, rate = forecast(disk.free, (day, week, free_day, free_week))
    volume_used = disk.total - disk.free
    scratch = scratch_copies.scan(root, scratch_root)
    alerts = list(scratch["alerts"])
    try:
        from backend.analytics.assessment.history import history as saved_history

        history = saved_history(root)
    except Exception:  # the report never fails on the assessment history
        history = []
    runs = {}
    for entry in history:
        runs[entry["as_of"]] = runs.get(entry["as_of"], 0) + 1
    status = classify(disk.free, days_to_full)
    if alerts and status == "ok":
        status = "warning"
    result = dict(
        kind="storage",
        measured_at=now.isoformat(timespec="seconds"),
        status=status,
        alerts=alerts,
        disk=dict(total=disk.total, used=disk.used, free=disk.free),
        volume=dict(
            capacity=disk.total,
            used=volume_used,
            free=disk.free,
            note="used = capacity - free: the whole APFS container (all volumes, snapshots, clones)",
        ),
        data_bytes=data_bytes,
        data_allocated_bytes=data_allocated,
        outside_dashboard_bytes=volume_used - data_allocated,
        scratch_copies=scratch,
        growth_bytes_per_day=day,
        growth_bytes_per_day_7d=week,
        free_decline_bytes_per_day=free_day,
        free_decline_bytes_per_day_7d=free_week,
        forecast_rate_bytes_per_day=rate,
        days_to_full=days_to_full,
        areas=areas,
        assessments=dict(
            saved=len(history),
            runs_last_7_days={d: runs[d] for d in sorted(runs)[-7:]},
            compact_bytes_per_saved=(
                areas["oil_market_compact_store"]["bytes"] / len(history)
            )
            if history
            else None,
        ),
    )
    out = root / "reports/storage"
    out.mkdir(parents=True, exist_ok=True)
    (out / "storage_latest.json").write_text(json.dumps(result, indent=2))
    fields = (
        ["measured_at", "status", "free_bytes", "data_bytes"]
        + [f"{name}_bytes" for name in areas]
        + [
            "volume_capacity_bytes",
            "volume_used_bytes",
            "data_allocated_bytes",
            "outside_dashboard_bytes",
            "scratch_copies_allocated_bytes",
            "scratch_copies_not_in_production_bytes",
        ]
    )
    if rows and any(f not in rows[0] for f in fields):
        # New columns: rewrite the history once with the wider header (old rows keep blanks).
        header = list(rows[0]) + [f for f in fields if f not in rows[0]]
        with history_path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=header, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    if rows:
        fields = list(rows[0]) + [f for f in fields if f not in rows[0]]
    new = not history_path.exists()
    with history_path.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow(
            dict(
                measured_at=result["measured_at"],
                status=result["status"],
                free_bytes=disk.free,
                data_bytes=data_bytes,
                **{f"{name}_bytes": area["bytes"] for name, area in areas.items()},
                volume_capacity_bytes=disk.total,
                volume_used_bytes=volume_used,
                data_allocated_bytes=data_allocated,
                outside_dashboard_bytes=volume_used - data_allocated,
                scratch_copies_allocated_bytes=scratch["allocated_bytes"],
                scratch_copies_not_in_production_bytes=scratch[
                    "not_in_production_bytes"
                ],
            )
        )
    return result


def summary(result):
    def gb(value):
        return "n/a" if value is None else f"{value / GB:,.1f} GB"

    volume, scratch = result["volume"], result["scratch_copies"]
    lines = [
        f"storage {result['status'].upper()}: free {gb(volume['free'])} of {gb(volume['capacity'])}, "
        f"days to full {'n/a' if result['days_to_full'] is None else round(result['days_to_full'], 1)} "
        f"(fastest rate {gb(result['forecast_rate_bytes_per_day'])}/day)",
        f"  volume used {gb(volume['used'])}: data/ {gb(result['data_allocated_bytes'])} allocated "
        f"({gb(result['data_bytes'])} nominal), outside the dashboard {gb(result['outside_dashboard_bytes'])}",
        f"  data/ growth {gb(result['growth_bytes_per_day'])}/day (7d {gb(result['growth_bytes_per_day_7d'])}/day); "
        f"free space fell {gb(result['free_decline_bytes_per_day'])}/day (7d {gb(result['free_decline_bytes_per_day_7d'])}/day)",
        f"  scratchpad production-data copies: {len(scratch['copies'])}, {gb(scratch['allocated_bytes'])} allocated, "
        f"{gb(scratch['not_in_production_bytes'])} held only by copies",
    ]
    lines += [f"  ALERT {alert}" for alert in result["alerts"]]
    for name, area in sorted(result["areas"].items(), key=lambda kv: -kv[1]["bytes"]):
        lines.append(
            f"  {name:30s} {gb(area['bytes']):>12s} {area['files']:>9,d} files"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    result = report(ROOT)
    print(summary(result))
    sys.exit(2 if result["status"] == "critical" else 0)
