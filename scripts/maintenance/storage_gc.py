"""Reference-aware storage garbage collector. REPORT-ONLY unless --apply is given.

Classes of reclaimable storage, each computed from explicit references, never from age alone:

energy_objects        data/energy/objects files (the former file publication, no longer written: the catalog
                      is published as generations in fundamentals.duckdb) referenced by nothing: not by the
                      former current.json (including its index objects, transitively), not by any saved assessment
                      (compact store or legacy files), and not by any other file under data/,
                      state/ or reports/. Objects younger than the grace period are always kept.
legacy_assessment     legacy data/derived/oil_market/objects/*.json and <assessment>.json files whose
                      exact bytes are verified to be reconstructible from the compact store.
cas_orphans           compact-store blobs that no stored object references (interrupted writes).
history_cache         state/oil_market_history_cache entries for histories no longer in the latest published
                      energy generation (a verified cache; misses are rebuilt).

Storage databases are never touched: nothing under the storage layer's directories (the database directory,
data/db by default or SR_STORAGE_DIR, and its lock and spill directories), no configured database file wherever
SR_STORAGE_DB_* puts it, and no *.duckdb, *.duckdb.wal or system.sqlite* file anywhere is ever a candidate,
deleted, rewritten or scanned for references (DuckDB compresses strings, so its bytes are no reliable reference source anyway, like the energy
catalog.sqlite3 that was never scanned either; the database files are also by far the largest files under data/).

--apply deletes only the classes named with --class, holds state/energy.lock and the assessment
publication lock, re-checks every candidate immediately before deleting it, and writes a deletion
log. Production runs this in report-only mode; deleting requires an explicit operator decision.
"""

import argparse
import fcntl
import gzip
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from backend.analytics.assessment.storage import Store  # noqa: E402
from backend.common.paths import ROOT

HEX = re.compile(rb"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
GRACE_HOURS = 12  # was 48 until 2026-11-19; see maintenance/daily.py
CLASSES = ("energy_objects", "legacy_assessment", "cas_orphans", "history_cache")
# Token cache for the energy reference scan (2026-11-22): the scan read ~50 GB of mostly unchanged
# files plus the whole assessment store twice per run (~4 h; killed under memory pressure before
# deleting anything). Only energy-object names are cached. Never scanned itself. Discarded after
# CACHE_MAX_AGE_DAYS, so every file is re-read in full at least weekly.
TOKEN_CACHE = "state/storage_gc_tokens.json"
CACHE_VERSION = 2
CACHE_MAX_AGE_DAYS = 7


DATABASE_SUFFIXES = (".duckdb", ".duckdb.wal")
DATABASE_PREFIXES = ("system.sqlite",)


def storage_protection(root):
    """(directories, file names) of root's storage layer that the GC must never touch (storage.for_root; data/db
    and the default lock/spill directories when it is unavailable)."""
    root = Path(root)
    dirs = {root / "data/db", root / "state/storage"}
    names = set()
    try:
        import backend.storage as storage

        settings = storage.for_root(root).settings
        dirs |= {
            Path(settings.storage_dir),
            Path(settings.lock_dir),
            Path(settings.temp_dir),
        }
        names |= {
            Path(db.path).name for db in settings.databases.values()
        }  # a file moved by SR_STORAGE_DB_*
    except Exception:  # noqa: BLE001 - fall back to the defaults above
        pass
    return {d.resolve() for d in dirs}, names


def is_protected(path, protection):
    """True for a storage database file (any WAL/journal of it) or anything inside a storage directory."""
    dirs, names = protection
    path = Path(path)
    name = path.name
    if name.endswith(DATABASE_SUFFIXES) or name.startswith(DATABASE_PREFIXES):
        return True
    if any(
        name == n or name.startswith(n + "-") or name.startswith(n + ".") for n in names
    ):
        return True
    resolved = path.resolve()
    return any(resolved == d or d in resolved.parents for d in dirs)


def _tokens(path):
    try:
        data = Path(path).read_bytes()
        if str(path).endswith(".gz"):
            data = gzip.decompress(data)
    except (OSError, EOFError, gzip.BadGzipFile):
        return []
    return list({m.decode() for m in HEX.findall(data)})


def _stat_key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns, st.st_ino]


def _scan_one(path):
    """(stat before, tokens, stat after): tokens are cacheable only if the file did not change while read."""
    before = _stat_key(path)
    tokens = _tokens(path)
    return before, "".join(sorted(tokens)), _stat_key(path)


def _joined(tokens):
    return "".join(sorted(tokens))


def _split(joined):
    return {joined[i : i + 64] for i in range(0, len(joined), 64)}


def _scan(paths, workers, cache=None, keep=None):
    """Every 64-hex token in paths that is in `keep` (all tokens when keep is None).

    `cache` maps a path to [size, mtime_ns, inode, concatenated tokens in keep]. A file whose size,
    mtime and inode are unchanged replays its cached tokens instead of being read again; every other
    file is read in full. Which files are scanned and which tokens count are as without the cache.
    """
    found = set()
    todo = []
    for path in map(str, paths):
        entry = cache.get(path) if cache is not None else None
        if entry is not None and entry[:3] == _stat_key(path):
            found |= _split(entry[3])
        else:
            todo.append(path)
    if todo:
        with ProcessPoolExecutor(workers) as pool:
            for path, (before, joined, after) in zip(
                todo, pool.map(_scan_one, todo, chunksize=64)
            ):
                tokens = _split(joined)
                if keep is not None:
                    tokens &= keep
                found |= tokens
                if cache is not None:
                    if before is not None and before == after:
                        cache[path] = before + [_joined(tokens)]
                    else:
                        cache.pop(path, None)
    return found


def _scan_immutable(paths, workers, state, keep):
    """Tokens in `keep` referenced by content-addressed files that are never rewritten (assessment store).

    `state` = {'files': [...], 'tokens': joined}: the union of references of the files already scanned.
    Only new files are read. If any scanned file is gone, the union is rebuilt from every current file,
    so references held only by deleted files do not linger. Updated in place.
    """
    current = set(map(str, paths))
    scanned = set(state.get("files", ()))
    tokens = _split(state.get("tokens", ""))
    if scanned - current:
        scanned, tokens = set(), set()
    new = sorted(current - scanned)
    if new:
        tokens |= _scan(new, workers, None, keep)
    state.update(files=sorted(current), tokens=_joined(tokens))
    return tokens & keep


def _load_token_cache(root):
    try:
        cache = json.loads((Path(root) / TOKEN_CACHE).read_bytes())
    except (OSError, ValueError):
        cache = None
    if (
        not isinstance(cache, dict)
        or cache.get("version") != CACHE_VERSION
        or time.time() - cache.get("created", 0) > CACHE_MAX_AGE_DAYS * 86400
    ):
        cache = dict(version=CACHE_VERSION, created=time.time(), files={}, immutable={})
    return cache


def _save_token_cache(root, cache, seen):
    """Keep only per-file entries for files scanned in this run; written atomically."""
    path = Path(root) / TOKEN_CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    cache["files"] = {k: v for k, v in cache["files"].items() if k in seen}
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cache, separators=(",", ":")))
    os.replace(tmp, path)


def _listing(directory, suffix):
    entries = {}
    if directory.exists():
        for item in os.scandir(directory):
            if item.name.endswith(suffix):
                entries[item.name[: -len(suffix)]] = item.stat()
    return entries


def _cas_files(store):
    blobs, refs = {}, {}
    if store.directory.exists():
        for dirpath, _, files in os.walk(store.directory):
            for name in files:
                path = Path(dirpath) / name
                if name.endswith(".json.gz") and "refs" in path.parts:
                    refs[name[:-8]] = path
                elif name.endswith(".gz"):
                    blobs[name[:-3]] = path
    return blobs, refs


def database_tokens(store, names):
    """Energy object names referenced by the assessment store in research.duckdb (blobs and node trees), read in
    batches; nothing when the store does not exist yet. Any other failure, such as a busy database, stops the
    collection: an unread reference would look like an unused object."""
    import duckdb
    from backend.analytics.assessment.storage import SCHEMA

    found = set()
    try:
        with store.storage().read("research") as con:
            for table, column in (("blobs", "content"), ("objects", "node")):
                cursor = con.execute(f"SELECT {column} FROM {SCHEMA}.{table}")
                while True:
                    rows = cursor.fetchmany(1000)
                    if not rows:
                        break
                    for (packed,) in rows:
                        found |= {
                            m.decode() for m in HEX.findall(gzip.decompress(packed))
                        } & names
    except duckdb.CatalogException:
        return found
    return found


def energy_references(root, store, workers):
    """Every energy object something still needs."""
    data = root / "data"
    energy = data / "energy/objects"
    names = set(_listing(energy, ".json"))
    # The former publication pointer (no longer updated since generations in fundamentals.duckdb replaced the file
    # publication) still pins what it lists; without it only saved assessments and other files pin objects.
    pointer = data / "energy/current.json"
    try:
        current = json.loads(pointer.read_bytes())
    except (OSError, ValueError):
        current = {}
    series = {s["sha256"] for s in current.get("series", []) if s.get("sha256")}
    keep = (set(_tokens(pointer)) & names) if current else set()
    cache = _load_token_cache(root)
    scanned = []
    # Index objects (not series histories) may reference further objects.
    frontier = keep - series
    while frontier:
        batch = [energy / f"{s}.json" for s in frontier]
        scanned += batch
        found = _scan(batch, workers, cache["files"], names)
        frontier = found - keep
        keep |= found
    # Saved assessments: the compact store, plus legacy files not yet in it.
    blobs, refs = _cas_files(store)
    legacy = [
        p
        for p in (data / "derived/oil_market/objects").glob("*.json")
        if not store.has(p.stem)
    ]
    legacy += [
        p for p in (data / "derived/oil_market").glob("*.json") if len(p.stem) == 64
    ]
    protection = storage_protection(root)
    skip = {
        energy.resolve(),
        (data / "energy/raw").resolve(),
        (data / "raw").resolve(),
        (data / "derived/oil_market/objects").resolve(),
        store.directory.resolve(),
        (root / "state/oil_market_history_cache").resolve(),
    } | protection[0]
    others = []
    for top in (data, root / "state", root / "reports"):
        for dirpath, dirnames, files in os.walk(top):
            here = Path(dirpath).resolve()
            dirnames[:] = [d for d in dirnames if (here / d).resolve() not in skip]
            others += [
                here / f
                for f in files
                if not f.startswith("catalog.sqlite3")
                and f != "ledger.sqlite3"
                and not f.startswith(Path(TOKEN_CACHE).name)
                and not is_protected(here / f, protection)
            ]
    keep |= _scan_immutable(
        list(blobs.values()) + list(refs.values()), workers, cache["immutable"], names
    )
    keep |= database_tokens(store, names)
    rest = legacy + others
    keep |= _scan(rest, workers, cache["files"], names)
    _save_token_cache(root, cache, set(map(str, scanned + rest)))
    return names, keep


def current_history_fingerprints(root):
    """History fingerprints the assessment history cache may still need: every series of the latest published energy
    generation (fundamentals.duckdb; an unchanged history keeps its former object SHA-256), plus whatever the former
    current.json pointer lists while it exists."""
    current = set()
    from backend.markets.energy.catalog import Catalog, NotPublished

    catalog = Catalog(root)
    if catalog.exists():
        try:
            with catalog.at() as view:
                current |= view.history_fingerprints()
        except NotPublished:
            pass
    pointer = root / "data/energy/current.json"
    try:
        series = {
            s.get("sha256") for s in json.loads(pointer.read_bytes()).get("series", [])
        }
    except (OSError, ValueError):
        return current
    legacy = set(_tokens(pointer))
    for sha in legacy - series:  # inventory index and trade shards list further series
        legacy |= set(_tokens(root / "data/energy/objects" / f"{sha}.json"))
    return current | legacy


def plan(root=ROOT, workers=6, classes=CLASSES):
    root = Path(root)
    store = Store(root)
    now = time.time()
    cutoff = now - GRACE_HOURS * 3600
    report = dict(
        kind="storage_gc",
        mode="report-only",
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        grace_hours=GRACE_HOURS,
        classes={},
    )
    candidates = {}
    if "energy_objects" in classes:
        energy = root / "data/energy/objects"
        stats = _listing(energy, ".json")
        names, keep = energy_references(root, store, workers)
        drop = sorted(s for s in names - keep if stats[s].st_mtime < cutoff)
        candidates["energy_objects"] = [energy / f"{s}.json" for s in drop]
        report["classes"]["energy_objects"] = dict(
            files=len(names),
            referenced=len(keep),
            candidates=len(drop),
            candidate_bytes=sum(stats[s].st_size for s in drop),
            total_bytes=sum(s.st_size for s in stats.values()),
        )
    if "legacy_assessment" in classes:
        output = root / "data/derived/oil_market"
        files = list((output / "objects").glob("*.json")) + [
            p for p in output.glob("*.json") if len(p.stem) == 64
        ]
        from backend.analytics.assessment.history import legacy_history

        history = {e["assessment_id"]: e.get("sha256") for e in legacy_history(root)}
        drop, pending = [], 0
        for path in files:
            sha = path.stem if path.parent.name == "objects" else history.get(path.stem)
            if sha and store.has(sha):
                drop.append(path)
            else:
                pending += 1
        candidates["legacy_assessment"] = drop
        report["classes"]["legacy_assessment"] = dict(
            files=len(files),
            candidates=len(drop),
            not_migrated=pending,
            candidate_bytes=sum(p.stat().st_size for p in drop),
            note="Candidates are byte-identical in the compact store; validate before deleting.",
        )
    if "cas_orphans" in classes:
        blobs, refs = _cas_files(store)
        used = set()
        for sha in refs:
            used |= store.references(sha)
        drop = [
            p for s, p in blobs.items() if s not in used and p.stat().st_mtime < cutoff
        ]
        candidates["cas_orphans"] = drop
        report["classes"]["cas_orphans"] = dict(
            blobs=len(blobs),
            objects=len(refs),
            candidates=len(drop),
            candidate_bytes=sum(p.stat().st_size for p in drop),
            store_bytes=sum(
                p.stat().st_size for p in list(blobs.values()) + list(refs.values())
            ),
        )
    if "history_cache" in classes:
        cache = root / "state/oil_market_history_cache"
        try:
            index = json.loads((cache / "index.json").read_bytes())
        except (OSError, ValueError):
            index = {}
        current = current_history_fingerprints(root)
        keep = {v["file"] for k, v in index.items() if k in current} | {"index.json"}
        drop = (
            [
                Path(e.path)
                for e in os.scandir(cache)
                if e.is_file() and e.name not in keep
            ]
            if cache.exists()
            else []
        )
        candidates["history_cache"] = drop
        report["classes"]["history_cache"] = dict(
            entries=len(index),
            candidates=len(drop),
            candidate_bytes=sum(p.stat().st_size for p in drop),
        )
    trade = root / "reports/petroleum_trade_slice_cleanup.json"
    if trade.exists():
        report["petroleum_trade_slices"] = json.loads(trade.read_text())
        report["petroleum_trade_slices"].pop("slices", None)
    # Defence in depth: no class may ever propose a storage database file or anything in a storage directory.
    protection = storage_protection(root)
    for name, paths in candidates.items():
        kept = [p for p in paths if not is_protected(p, protection)]
        if len(kept) != len(paths):
            report["classes"][name]["protected_skipped"] = len(paths) - len(kept)
            candidates[name] = kept
    report["reclaimable_bytes"] = sum(
        c.get("candidate_bytes", 0) for c in report["classes"].values()
    )
    return report, candidates


def assessment_running():
    """True while an assessment/prepare.py process runs. Matches the script being executed, not
    scheduler command lines that merely name it (e.g. sync_daily.py --stage=assessment/prepare.py)."""
    out = subprocess.run(
        ["ps", "-axo", "pid=,args="], capture_output=True, text=True
    ).stdout
    for line in out.splitlines():
        args = line.split()[1:]
        if (
            len(args) >= 2
            and "python" in Path(args[0]).name
            and (
                args[1].endswith("assessment/prepare.py")
                or args[1:3] == ["-m", "backend.analytics.assessment.prepare"]
            )
        ):
            return True
    return False


def apply(root, report, candidates, classes, *, wait_for_assessments=True):
    """Delete only the approved classes, under the publication locks, logging every file."""
    root = Path(root)
    log = (
        root
        / "reports/storage"
        / f"gc_deleted_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    )
    log.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        # Never wait for a running assessment while holding the locks: that would block the
        # production energy sync. Take the locks only when no assessment is running, otherwise
        # release them and retry.
        while True:
            for lock in (
                root / "state/energy.lock",
                root / "data/derived/oil_market/.publish.lock",
            ):
                lock.parent.mkdir(parents=True, exist_ok=True)
                handle = stack.enter_context(lock.open("a"))
                fcntl.flock(handle, fcntl.LOCK_EX)
            if not (wait_for_assessments and assessment_running()):
                break
            stack.close()
            time.sleep(30)
        # Re-plan under the locks so nothing referenced since the first pass is deleted.
        fresh, fresh_candidates = plan(root, workers=2, classes=classes)
        deleted = {}
        protection = storage_protection(root)
        with log.open("a") as out:
            for name in classes:
                approved = set(map(str, candidates.get(name, []))) & set(
                    map(str, fresh_candidates.get(name, []))
                )
                count = size = 0
                for path in sorted(approved):
                    if is_protected(path, protection):
                        continue  # storage databases are never deleted, whatever a caller passes in
                    try:
                        st = os.stat(path)
                        os.unlink(path)
                    except FileNotFoundError:
                        continue
                    out.write(
                        json.dumps(
                            dict(
                                cls=name,
                                path=path,
                                bytes=st.st_size,
                                mtime=int(st.st_mtime),
                            )
                        )
                        + "\n"
                    )
                    count += 1
                    size += st.st_size
                deleted[name] = dict(files=count, bytes=size)
            if "history_cache" in classes:
                cache = root / "state/oil_market_history_cache"
                index = json.loads((cache / "index.json").read_bytes())
                index = {k: v for k, v in index.items() if (cache / v["file"]).exists()}
                (cache / "index.json").write_text(json.dumps(index, sort_keys=True))
    report.update(
        mode="applied", deleted=deleted, deletion_log=str(log.relative_to(root))
    )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--class", dest="classes", action="append", choices=CLASSES)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete the named classes (requires --class)",
    )
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args(argv)
    classes = tuple(args.classes or CLASSES)
    if args.apply and not args.classes:
        parser.error("--apply requires at least one explicit --class")
    report, candidates = plan(ROOT, args.workers, classes)
    if args.apply:
        report = apply(ROOT, report, candidates, classes)
    out = ROOT / "reports/storage"
    out.mkdir(parents=True, exist_ok=True)
    (out / "gc_latest.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
