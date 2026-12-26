"""Migrate legacy Oil Market assessments into the compact store, then validate everything.

Migration never deletes or modifies legacy files. For every saved assessment snapshot and every
legacy frozen object it stores the exact bytes in the compact store and immediately re-reads
them through a fresh store, requiring a byte-identical, checksum-verified reconstruction.

Validation then checks, for every saved assessment:
  * the snapshot and every assessment object it references resolve from the compact store alone;
  * verdicts, confidence, reasons, evidence, forecasts and change logs are identical to the
    legacy snapshot (when the legacy file still exists);
  * every energy/pricing/STEO/OPEC input it references still exists with its checksum;
  * point-in-time inputs: each voting energy series (plus a deterministic audit sample) is
    rebuilt from the energy catalog's revisions (dataset energy.catalog) and compared with the frozen series object, both at
    the object's own marker (exact) and at the assessment's database marker (no future data);
  * the signal ledger holds one row set per assessment, in history order.

Usage:  python -m backend.analytics.assessment.migrate migrate [--workers 8 --large-workers 2]
        python -m backend.analytics.assessment.migrate validate
"""

import argparse
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from backend.analytics.assessment.storage import Store  # noqa: E402
import backend.storage as storage  # noqa: E402
from backend.common.paths import ROOT

LARGE = 100_000_000
VERDICT_FIELDS = (
    "as_of",
    "methodology_version",
    "overall",
    "market_confirmation",
    "forecast_analysis",
    "changes",
    "errors",
    "limitations",
    "rules",
    "supplemental",
    "previous_assessment_id",
    "evidence_id",
)


def _now():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _migrate_one(task):
    root, path, expected = task
    try:
        content = Path(path).read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        if expected and sha != expected:
            return dict(
                path=path,
                ok=False,
                error=f"legacy checksum {sha} != recorded {expected}",
            )
        store = Store(root)
        existed = store.has(sha)
        store.put_bytes(content, verify=False)
        store.flush()
        rebuilt = Store(root, cache_size=0).get_bytes(
            sha, legacy=os.devnull
        )  # compact store only
        if rebuilt != content:
            return dict(path=path, ok=False, error="reconstruction differs")
        return dict(path=path, sha256=sha, bytes=len(content), ok=True, existed=existed)
    except Exception as exc:  # report every failure; never stop half-way silently
        return dict(path=path, ok=False, error=f"{type(exc).__name__}: {exc}")


def migrate(root=ROOT, workers=8, large_workers=2):
    root = Path(root)
    output = root / "data/derived/oil_market"
    from backend.analytics.assessment.history import legacy_history

    history = legacy_history(root)
    tasks = []
    for entry in history:
        legacy = output / f"{entry['assessment_id']}.json"
        if legacy.exists():
            tasks.append((str(root), str(legacy), entry.get("sha256")))
    for item in os.scandir(output / "objects"):
        if item.name.endswith(".json") and len(item.name) == 69:
            tasks.append((str(root), item.path, item.name[:64]))
    sizes = {t[1]: os.path.getsize(t[1]) for t in tasks}
    small = sorted((t for t in tasks if sizes[t[1]] < LARGE), key=lambda t: sizes[t[1]])
    large = sorted(
        (t for t in tasks if sizes[t[1]] >= LARGE), key=lambda t: -sizes[t[1]]
    )
    print(
        f"MIGRATE {len(tasks)} legacy files ({sum(sizes.values()) / 1e9:.1f} GB): {len(small)} small, {len(large)} large",
        flush=True,
    )
    results, started = [], time.time()
    for batch, count in ((small, workers), (large, large_workers)):
        with ProcessPoolExecutor(count) as pool:
            for i, result in enumerate(
                pool.map(_migrate_one, batch, chunksize=8 if count == workers else 1)
            ):
                results.append(result)
                if not result["ok"]:
                    print(f"FAILED {result['path']}: {result['error']}", flush=True)
                if len(results) % 2000 == 0 or batch is large:
                    print(
                        f"MIGRATE {len(results)}/{len(tasks)} {time.time() - started:.0f}s",
                        flush=True,
                    )
    failures = [r for r in results if not r["ok"]]
    report = dict(
        kind="migration",
        finished_at=_now(),
        legacy_files=len(tasks),
        legacy_bytes=sum(sizes.values()),
        migrated=sum(r["ok"] for r in results),
        already_present=sum(r.get("existed", False) for r in results),
        failures=failures,
        compact_store_bytes=_tree_bytes(output / "cas"),
        seconds=round(time.time() - started),
    )
    _write_report(root, report)
    return report


def _tree_bytes(path):
    total = 0
    for dirpath, _, files in os.walk(path):
        for name in files:
            total += os.path.getsize(os.path.join(dirpath, name))
    return total


def _write_report(root, report):
    directory = Path(root) / "reports/assessment_storage"
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{report['kind']}_{report['finished_at']}.json"
    (directory / name).write_text(json.dumps(report, indent=2, sort_keys=True))
    (directory / f"{report['kind']}_latest.json").write_text(
        json.dumps(report, indent=2, sort_keys=True)
    )
    print(f"REPORT reports/assessment_storage/{name}", flush=True)


# ---- point-in-time reconstruction ----------------------------------------------------------
class Catalog:
    """Read-only revision access to the energy catalog (dataset ``energy.catalog``, routed by config/storage.json;
    formerly data/energy/catalog.sqlite3). Each query opens a short read connection."""

    def __init__(self, root):
        self.storage = storage.for_root(root)
        self.database = self.storage.route("energy.catalog")
        self._markers = {}

    def _rows(self, sql, args):
        with self.storage.read(self.database) as con:
            return con.execute(sql, list(args)).fetchall()

    def marker_at(self, published_at):
        """Last revision of the prefix known by the publication time (legacy assessments)."""
        if published_at not in self._markers:
            self._markers[published_at] = self._rows(
                """SELECT COALESCE(
                       MIN(id) FILTER (WHERE available_at IS NULL
                           OR CAST(available_at AS TIMESTAMPTZ) > CAST(? AS TIMESTAMPTZ)) - 1,
                       MAX(id), 0)
                   FROM observation_revision_availability WHERE id > 0""",
                (published_at,),
            )[0][0]
        return self._markers[published_at]

    def series_at(self, series_id, marker):
        """{period: (revision_id, value)} exactly as a publication at ``marker`` would have seen it."""
        state = {}
        for period, rid, value, deleted in self._rows(
            "SELECT period,id,value,is_deleted FROM observation_revisions WHERE series_id=? AND id<=? ORDER BY period,id",
            (series_id, marker),
        ):
            state[period] = None if deleted else (rid, value)
        return {p: v for p, v in state.items() if v is not None}


_generations = {}


def published_generations(root):
    """Published energy generations in fundamentals.duckdb (energy/generation.py), read once per validation."""
    key = str(root)
    if key not in _generations:
        from backend.markets.energy.catalog import Catalog

        catalog = Catalog(root)
        if not catalog.exists():
            _generations[key] = set()
        else:
            with catalog.db.read() as con:
                _generations[key] = {
                    r[0]
                    for r in con.con.execute(
                        "SELECT generation FROM energy_publications WHERE status = 'published'"
                    ).fetchall()
                }
    return _generations[key]


def _object_points(payload):
    return {
        p["date"]: (p.get("revision_id"), p.get("value"))
        for p in payload.get("points", [])
    }


def _read_input(root, ref):
    base = {"energy": Path(root) / "data/energy"}.get(
        ref["directory"], Path(root) / "data/derived" / ref["directory"]
    )
    content = (base / ref["file"]).read_bytes()
    if hashlib.sha256(content).hexdigest() != ref["sha256"]:
        raise ValueError("checksum mismatch")
    return content


def validate(root=ROOT, audit_sample=25):
    from backend.analytics.assessment.ledger import catch_up, connect

    root = Path(root)
    output = root / "data/derived/oil_market"
    from backend.analytics.assessment.history import history as saved_history

    history = saved_history(root)
    store = Store(root)
    catalog = Catalog(root)
    problems, pit = (
        [],
        dict(
            series_checked=0,
            exact_at_object_marker=0,
            no_future_data=0,
            exact_at_assessment_marker=0,
            carried_forward=0,
            mismatches=[],
        ),
    )
    inputs_checked, legacy_compared, energy_cache, pit_cache = 0, 0, {}, {}
    daily_close = {e["as_of"]: e["assessment_id"] for e in history}
    started = time.time()
    for position, entry in enumerate(history):
        aid = entry["assessment_id"]
        sha = entry.get("sha256")
        if not sha or not store.has(sha):
            problems.append(
                dict(assessment_id=aid, problem="snapshot missing from compact store")
            )
            continue
        content = store.get_bytes(sha, legacy=os.devnull)
        saved = json.loads(content)
        legacy = output / f"{aid}.json"
        if legacy.exists():
            old = json.loads(legacy.read_bytes())
            legacy_compared += 1
            diff = [k for k in VERDICT_FIELDS if old.get(k) != saved.get(k)]
            diff += [
                f"dimensions.{name}"
                for name in set(old.get("dimensions", {}))
                | set(saved.get("dimensions", {}))
                if old.get("dimensions", {}).get(name)
                != saved.get("dimensions", {}).get(name)
            ]
            if diff or legacy.read_bytes() != content:
                problems.append(
                    dict(
                        assessment_id=aid,
                        problem="differs from legacy snapshot",
                        fields=diff,
                    )
                )
        manifest_ref = saved.get("input_manifest")
        if not manifest_ref:
            continue
        if not store.has(manifest_ref["sha256"]):
            problems.append(
                dict(assessment_id=aid, problem="manifest missing from compact store")
            )
            continue
        manifest = store.get_value(manifest_ref["sha256"], verify=False)
        refs = manifest.get("input_objects", {})
        for key, ref in refs.items():
            inputs_checked += 1
            if ref["directory"] == "assessment":
                if not store.has(ref["sha256"]):
                    problems.append(
                        dict(
                            assessment_id=aid,
                            input=key,
                            problem="frozen object missing from compact store",
                        )
                    )
            elif ref["directory"] == "energy":
                if not (root / "data/energy" / ref["file"]).exists():
                    problems.append(
                        dict(
                            assessment_id=aid,
                            input=key,
                            problem="energy object missing",
                        )
                    )
            elif ref["directory"] in (
                "energy-db",
                "energy-db-set",
                "energy-db-catalog",
                "assessment-audit",
            ):
                if ref.get("generation") not in published_generations(root):
                    problems.append(
                        dict(
                            assessment_id=aid,
                            input=key,
                            problem="energy generation not published",
                        )
                    )
            else:
                try:
                    _read_input(root, ref)
                except (OSError, ValueError) as exc:
                    problems.append(
                        dict(
                            assessment_id=aid,
                            input=key,
                            problem=f"{ref['directory']} input: {exc}",
                        )
                    )
        # Point-in-time reconstruction of energy inputs.
        marker_info = (saved.get("provenance") or {}).get("energy_marker") or {}
        published = (saved.get("audit") or {}).get("catalog_published_at")
        derived = catalog.marker_at(published) if published else None
        per_source = marker_info.get("revision_watermarks") or {}
        votes = sorted(
            {
                r["id"]
                for d in saved.get("dimensions", {}).values()
                for r in d.get("evidence", [])
                if isinstance(r.get("id"), str)
                and len(r["id"]) == 32
                and refs.get(r["id"], {}).get("directory") in ("energy", "energy-db")
            }
        )
        sample = []
        if daily_close.get(entry["as_of"]) == aid:
            energy_keys = sorted(
                k
                for k, r in refs.items()
                if r["directory"] in ("energy", "energy-db") and len(k) == 32
            )
            step = max(1, len(energy_keys) // audit_sample)
            sample = energy_keys[::step][:audit_sample]
        for sid in dict.fromkeys(votes + sample):
            ref = refs[sid]
            if ref["directory"] == "energy-db":
                # Re-read at the recorded generation and revision cutoff; the history must reproduce the recorded
                # fingerprint exactly (no later revision can change it).
                pit["series_checked"] += 1
                try:
                    from backend.markets.energy.catalog import reproduce

                    reproduce(root, ref)
                    pit["exact_at_object_marker"] += 1
                    pit["exact_at_assessment_marker"] += 1
                    pit["no_future_data"] += 1
                except (LookupError, ValueError) as exc:
                    pit["mismatches"].append(
                        dict(
                            assessment_id=aid,
                            series=sid,
                            generation=ref.get("generation"),
                            revision_cutoff=ref.get("revision_cutoff"),
                            problem=str(exc),
                        )
                    )
                continue
            key = (sid, ref["sha256"])
            if key not in energy_cache:
                payload = json.loads(_read_input(root, ref))
                points = _object_points(payload)
                object_marker = max(
                    (r for r, _ in points.values() if r is not None), default=0
                )
                energy_cache[key] = (
                    points,
                    object_marker,
                    (payload.get("meta") or {}).get("source"),
                )
            points, object_marker, source = energy_cache[key]
            pit["series_checked"] += 1
            if (ref["sha256"], object_marker) not in pit_cache:
                pit_cache[(ref["sha256"], object_marker)] = (
                    catalog.series_at(sid, object_marker) == points
                )
            exact = pit_cache[(ref["sha256"], object_marker)]
            pit["exact_at_object_marker"] += exact
            assessment_marker = (
                per_source.get(source)
                if per_source
                else marker_info.get("revision_watermark") or derived
            )
            future_ok = assessment_marker is None or object_marker <= assessment_marker
            pit["no_future_data"] += future_ok
            if assessment_marker is not None:
                if (ref["sha256"], assessment_marker) not in pit_cache:
                    pit_cache[(ref["sha256"], assessment_marker)] = (
                        catalog.series_at(sid, assessment_marker) == points
                    )
                if pit_cache[(ref["sha256"], assessment_marker)]:
                    pit["exact_at_assessment_marker"] += 1
                elif marker_info.get("basis") == "catalog":
                    pit["mismatches"].append(
                        dict(
                            assessment_id=aid,
                            series=sid,
                            problem="differs at recorded marker",
                        )
                    )
                else:
                    pit["carried_forward"] += (
                        1  # legacy partial publication: object predates the derived marker
                    )
            if not exact or not future_ok:
                pit["mismatches"].append(
                    dict(
                        assessment_id=aid,
                        series=sid,
                        object_marker=object_marker,
                        assessment_marker=assessment_marker,
                        exact=exact,
                        future_ok=future_ok,
                    )
                )
        if (position + 1) % 25 == 0:
            print(
                f"VALIDATE {position + 1}/{len(history)} {time.time() - started:.0f}s problems={len(problems)} pit_mismatches={len(pit['mismatches'])}",
                flush=True,
            )
    added = catch_up(root)
    from backend.analytics.assessment.ledger import DATABASE, SCHEMA

    with connect(root).read(DATABASE) as db:
        missing = db.execute(f"""SELECT a.assessment_id, a.catalog_published_at FROM {SCHEMA}.assessments a
                                 WHERE a.revision_watermark IS NULL AND a.catalog_published_at IS NOT NULL""").fetchall()
    markers = {
        aid: catalog.marker_at(published) for aid, published in missing
    }  # catalog reads outside the write
    with connect(root).write(DATABASE) as db:
        order = [
            r[0]
            for r in db.execute(
                f"SELECT assessment_id FROM {SCHEMA}.assessments ORDER BY seq"
            ).fetchall()
        ]
        derived_markers = 0
        for aid, marker in markers.items():
            db.execute(
                f"UPDATE {SCHEMA}.assessments SET revision_watermark=?, marker_basis='derived: verified revision prefix "
                "at or before catalog_published_at' WHERE assessment_id=?",
                [marker, aid],
            )
            derived_markers += 1
        ledger = dict(
            assessments=len(order),
            in_history_order=order == [e["assessment_id"] for e in history],
            added_now=added,
            derived_markers=derived_markers,
            evidence_rows=db.execute(
                f"SELECT COUNT(*) FROM {SCHEMA}.evidence_signals"
            ).fetchall()[0][0],
            forecast_rows=db.execute(
                f"SELECT COUNT(*) FROM {SCHEMA}.forecasts"
            ).fetchall()[0][0],
        )
    if not ledger["in_history_order"] or ledger["assessments"] != len(history):
        problems.append(dict(problem="ledger does not match history.json"))
    report = dict(
        kind="validation",
        finished_at=_now(),
        assessments=len(history),
        legacy_snapshots_compared=legacy_compared,
        inputs_checked=inputs_checked,
        problems=problems,
        point_in_time=pit,
        ledger=ledger,
        passed=not problems and not pit["mismatches"],
        seconds=round(time.time() - started),
    )
    _write_report(root, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("migrate", "validate"))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--large-workers", type=int, default=2)
    args = parser.parse_args()
    if args.command == "migrate":
        result = migrate(ROOT, args.workers, args.large_workers)
        print(
            json.dumps(
                {k: v for k, v in result.items() if k != "failures"}
                | {"failures": len(result["failures"])},
                indent=2,
            )
        )
        sys.exit(1 if result["failures"] else 0)
    result = validate(ROOT)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k not in ("problems",)}
            | {"problems": result["problems"][:20]},
            indent=2,
            default=str,
        )
    )
    sys.exit(0 if result["passed"] else 1)
