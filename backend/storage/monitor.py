"""Periodic system sample for production diagnosis: ``python -m backend.storage monitor [--coverage]``.

The scheduler starts it every few minutes (a short-lived child process, so neither DuckDB nor a slow ``ioreg`` can
stall scheduling). One ``system.sample`` event per run, in the ``system`` stream, with:

* **physical disk I/O** of each disk holding a database, the spill directory or the logs, as rates since the
  previous sample: read/write MB/s, read/write IOPS and average service time per operation. macOS: the
  IOBlockStorageDriver statistics of the whole disk (``ioreg``); Linux: ``/proc/diskstats``. This is the device,
  i.e. all programs on it (the 10 TB disk is shared), unlike the per-process logical counters in ``storage.summary``.
* **memory**: free/compressed/wired, page-ins/outs and swap-ins/outs per second, swap used, memory pressure level.
* **space**: free GB on the database volume, internal disk, spill directory and log directory; bytes in the DuckDB
  spill directory (temporary disk usage); log directory size.
* **databases**: file and WAL bytes per database and growth since the previous sample.
* with ``--coverage`` (every 30 min): per database, rows and last update of each dataset family, ingest checkpoints
  (historical import progress: rows committed, complete or not) — read under each database's shared lock, briefly.

State between samples (previous counters) lives in ``<lock dir>/monitor.json`` on the internal SSD.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from backend.common import obs
from .config import MARKER


def _run(cmd, timeout=20):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        ).stdout
    except Exception:
        return ""


def _whole_disk(path):
    """BSD whole-disk name (disk2) on macOS, block device name (sdb) on Linux, for the filesystem holding path."""
    p = Path(path)
    while not p.exists():
        p = p.parent
    if sys.platform == "darwin":
        df = _run(["/bin/df", "-P", str(p)]).splitlines()
        device = df[1].split()[0] if len(df) > 1 else str(p)
        out = _run(["/usr/sbin/diskutil", "info", device])
        m = re.search(r"Part of Whole:\s+(\S+)", out)
        name = m.group(1) if m else None
        # APFS containers (disk1, disk6 …) sit on a physical store: report the store, i.e. the real device
        store = re.search(r"APFS Physical Store:\s+(\S+)", out)
        if store:
            name = re.sub(r"s\d+$", "", store.group(1))
        return name
    try:
        dev = os.stat(p).st_dev
        sysfs = Path(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}").resolve()
        return (
            sysfs.parent.name
            if (sysfs.parent / "stat").exists() and sysfs.parent.name != "block"
            else sysfs.name
        )
    except Exception:
        return None


def disk_counters():
    """{disk: {read_bytes, write_bytes, read_ops, write_ops, read_ns, write_ns}} (cumulative since boot)."""
    out = {}
    if sys.platform == "darwin":
        text = _run(
            [
                "/usr/sbin/ioreg",
                "-r",
                "-c",
                "IOBlockStorageDriver",
                "-k",
                "Statistics",
                "-l",
                "-w0",
            ]
        )
        pending = None
        for line in text.splitlines():
            if (
                '"Statistics" = {' in line
                and '"Operations (Write)"' in line
                and "Total Time" in line
            ):
                stats = dict(re.findall(r'"([^"]+)"=(\d+)', line))
                pending = {
                    "read_bytes": int(stats.get("Bytes (Read)", 0)),
                    "write_bytes": int(stats.get("Bytes (Write)", 0)),
                    "read_ops": int(stats.get("Operations (Read)", 0)),
                    "write_ops": int(stats.get("Operations (Write)", 0)),
                    "read_ns": int(stats.get("Total Time (Read)", 0)),
                    "write_ns": int(stats.get("Total Time (Write)", 0)),
                }
                continue
            m = re.search(r'"BSD Name" = "(disk\d+)"', line)
            if m and pending is not None:
                out[m.group(1)] = pending
                pending = None
    elif Path("/proc/diskstats").exists():
        for line in Path("/proc/diskstats").read_text().splitlines():
            f = line.split()
            if len(f) >= 14:
                out[f[2]] = {
                    "read_ops": int(f[3]),
                    "read_bytes": int(f[5]) * 512,
                    "read_ns": int(f[6]) * 10**6,
                    "write_ops": int(f[7]),
                    "write_bytes": int(f[9]) * 512,
                    "write_ns": int(f[10]) * 10**6,
                }
    return out


def memory():
    out = {}
    if sys.platform == "darwin":
        vm = _run(["/usr/bin/vm_stat"])
        page = (
            int(re.search(r"page size of (\d+)", vm).group(1))
            if "page size" in vm
            else 4096
        )
        vals = {
            k.strip().strip('"'): int(v)
            for k, v in re.findall(r"^([^:]+):\s+(\d+)\.", vm, re.M)
        }
        out.update(
            free_mb=round(vals.get("Pages free", 0) * page / 2**20),
            compressed_mb=round(
                vals.get("Pages occupied by compressor", 0) * page / 2**20
            ),
            wired_mb=round(vals.get("Pages wired down", 0) * page / 2**20),
            _pageins=vals.get("Pageins", 0),
            _pageouts=vals.get("Pageouts", 0),
            _swapins=vals.get("Swapins", 0),
            _swapouts=vals.get("Swapouts", 0),
        )
        swap = _run(["/usr/sbin/sysctl", "-n", "vm.swapusage"])
        m = re.search(r"used = ([\d.]+)M", swap)
        out["swap_used_mb"] = float(m.group(1)) if m else None
        level = _run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"]).strip()
        out["memory_free_pct"] = int(level) if level.isdigit() else None
    elif Path("/proc/meminfo").exists():
        info = {
            k: int(v.split()[0])
            for k, v in (
                l.split(":", 1) for l in Path("/proc/meminfo").read_text().splitlines()
            )
        }
        vmstat = dict(l.split() for l in Path("/proc/vmstat").read_text().splitlines())
        out.update(
            free_mb=round(info.get("MemAvailable", 0) / 1024),
            swap_used_mb=round(
                (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / 1024
            ),
            _pageins=int(vmstat.get("pgpgin", 0)),
            _pageouts=int(vmstat.get("pgpgout", 0)),
            _swapins=int(vmstat.get("pswpin", 0)),
            _swapouts=int(vmstat.get("pswpout", 0)),
        )
    return out


def _dir_bytes(path):
    total = 0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def _free_gb(path):
    try:
        return round(shutil.disk_usage(path).free / 1e9, 1)
    except OSError:
        return None


def coverage(st):
    """Per DuckDB database: dataset families (rows, last update) and ingest checkpoints. Brief shared-lock reads."""
    out = {}
    for name, db in st.databases.items():
        if db.engine != "duckdb" or not db.path.exists():
            continue
        try:
            with db.read() as con:
                datasets = con.execute(
                    "SELECT split_part(dataset, '.', 2) AS family, count(*), sum(row_count), max(updated_at) "
                    "FROM _datasets GROUP BY 1 ORDER BY 1"
                ).fetchall()
                checkpoints = con.execute(
                    "SELECT dataset, count(*), sum(rows_committed), bool_and(complete), max(updated_at) "
                    "FROM _ingest_checkpoints GROUP BY 1 ORDER BY 1"
                ).fetchall()
            out[name] = {
                "datasets": {
                    r[0]: {
                        "datasets": r[1],
                        "rows": int(r[2] or 0),
                        "last_update": r[3],
                    }
                    for r in datasets
                },
                "checkpoints": {
                    r[0]: {
                        "scopes": r[1],
                        "rows_committed": int(r[2] or 0),
                        "complete": bool(r[3]),
                        "last_update": r[4],
                    }
                    for r in checkpoints
                },
            }
        except Exception as exc:
            out[name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return out


def sample(st, with_coverage=False, state_path=None):
    s = st.settings
    state_path = Path(state_path or s.lock_dir / "monitor.json")
    try:
        previous = json.loads(state_path.read_text())
    except Exception:
        previous = {}
    now = time.time()
    dt = max(1e-6, now - previous.get("at", now)) if previous.get("at") else None
    paths = {
        "databases": s.storage_dir,
        "temp": s.temp_dir,
        "logs": obs.log_dir(),
        "root": s.root,
    }
    disks = {k: _whole_disk(v) for k, v in paths.items()}
    counters = disk_counters()
    io = {}
    for disk in sorted({d for d in disks.values() if d}):
        cur = counters.get(disk)
        if cur is None:
            continue
        entry = {"role": [k for k, v in disks.items() if v == disk]}
        prev = previous.get("disks", {}).get(disk)
        if prev and dt:
            d = {k: cur[k] - prev.get(k, 0) for k in cur}
            if all(v >= 0 for v in d.values()):
                entry.update(
                    read_mb_s=round(d["read_bytes"] / dt / 1e6, 3),
                    write_mb_s=round(d["write_bytes"] / dt / 1e6, 3),
                    read_iops=round(d["read_ops"] / dt, 2),
                    write_iops=round(d["write_ops"] / dt, 2),
                    read_ms_per_op=round(d["read_ns"] / d["read_ops"] / 1e6, 2)
                    if d["read_ops"]
                    else None,
                    write_ms_per_op=round(d["write_ns"] / d["write_ops"] / 1e6, 2)
                    if d["write_ops"]
                    else None,
                )
        io[disk] = entry
    mem = memory()
    if previous.get("memory") and dt:
        for k in ("_pageins", "_pageouts", "_swapins", "_swapouts"):
            if k in mem and k in previous["memory"]:
                mem[k[1:] + "_per_s"] = round(
                    max(0, mem[k] - previous["memory"][k]) / dt, 2
                )
    raw_mem = {k: v for k, v in mem.items() if k.startswith("_")}
    dbs = {}
    for name, db in st.databases.items():
        size = db.path.stat().st_size if db.path.exists() else 0
        wal_path = Path(str(db.path) + (".wal" if db.engine == "duckdb" else "-wal"))
        wal = wal_path.stat().st_size if wal_path.exists() else 0
        prev = previous.get("databases", {}).get(name, {})
        dbs[name] = {
            "bytes": size,
            "wal_bytes": wal,
            "growth_bytes": size - prev["bytes"] if "bytes" in prev else None,
        }
    record = dict(
        interval_s=round(dt, 1) if dt else None,
        disks=io,
        memory={k: v for k, v in mem.items() if not k.startswith("_")},
        space={
            "database_volume_free_gb": _free_gb(s.storage_dir),
            "internal_free_gb": _free_gb(s.root),
            "temp_free_gb": _free_gb(s.temp_dir) if s.temp_dir.exists() else None,
            "temp_bytes": _dir_bytes(s.temp_dir) if s.temp_dir.exists() else 0,
            "log_bytes": _dir_bytes(obs.log_dir()) if obs.log_dir().exists() else 0,
        },
        databases=dbs,
        storage_available=all((Path(d) / MARKER).is_file() for d in s.managed_dirs),
    )
    if with_coverage:
        record["coverage"] = coverage(st)
    warnings = []
    free = record["space"]["database_volume_free_gb"]
    if free is not None and free < 100:
        warnings.append(f"database volume: {free} GB free")
    if (
        record["space"]["internal_free_gb"] is not None
        and record["space"]["internal_free_gb"] < 30
    ):
        warnings.append(f"internal disk: {record['space']['internal_free_gb']} GB free")
    if (mem.get("swapouts_per_s") or 0) > 50:
        warnings.append(f"swapping: {mem['swapouts_per_s']} swap-outs/s")
    for name, d in dbs.items():
        if d["wal_bytes"] > 4 * max(s.checkpoint_bytes, s.handover_checkpoint_bytes):
            warnings.append(f"{name}: WAL {d['wal_bytes'] / 1e6:.0f} MB")
    obs.event(
        "system.sample",
        stream="system",
        level="warning" if warnings else "info",
        warnings=warnings or None,
        **record,
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(
            {
                "at": now,
                "disks": {d: counters[d] for d in io if d in counters},
                "memory": raw_mem,
                "databases": {n: {"bytes": v["bytes"]} for n, v in dbs.items()},
                "sampled_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    )
    os.replace(tmp, state_path)
    return record
