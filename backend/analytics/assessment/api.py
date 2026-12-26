"""Read API of saved Oil Market assessments for the web server (energy/serve.py operations ``oil_market*``).

Formerly frontend/server/research/oilMarket.ts read history.json and decoded the filesystem store itself. Saved assessments
are now rows of research.duckdb (assessment/history.py, assessment/storage.py), read here through one persistent
worker. Every snapshot and frozen object is rebuilt and verified against its SHA-256; legacy files stay readable.
"""

import hashlib
import json
import re
import threading
from pathlib import Path

ID = re.compile(r"^[a-f0-9]{64}$")
INPUT = re.compile(r"^[a-zA-Z0-9_/-]+$")
DIMENSIONS = ("supply", "demand", "inventories", "physical", "positioning")
LEGACY_METHODS = (
    "oil-evidence-v1",
    "oil-evidence-v2",
    "oil-evidence-v3",
    "oil-evidence-v4",
)


class Unpublished(LookupError):
    pass


class Invalid(ValueError):
    pass


def history(root):
    import duckdb
    import backend.storage as storage
    from backend.analytics.assessment.history import history as saved
    from backend.analytics.assessment.storage import DATABASE

    with storage.for_root(root).read(DATABASE) as con:
        entries = saved(root, con=con)
        try:
            status = dict(
                con.execute(
                    "SELECT assessment_id, availability FROM assessment_ledger.historical_availability"
                ).fetchall()
            )
        except duckdb.CatalogException:
            status = {}  # migration pending or no assessments have been stored
    return [
        dict(
            (k, v)
            for k, v in e.items()
            if k
            in (
                "assessment_id",
                "as_of",
                "direction",
                "confidence",
                "sha256",
                "published_at",
            )
        )
        | {"availability": status.get(e["assessment_id"], "unverified")}
        for e in entries
    ]


_cache_lock = threading.Lock()
_bytes = {}


def head(root, assessment_id=None):
    """{assessment_id, sha256, immutable} of a saved assessment without reading it. ``immutable``: its snapshot is
    in the content-addressed store (verified once, cacheable by sha256); legacy files are verified on every read."""
    from backend.analytics.assessment.storage import shared

    entry = _entry(root, assessment_id)
    sha = entry.get("sha256")
    return dict(
        assessment_id=entry["assessment_id"],
        sha256=sha,
        immutable=bool(sha) and shared(root).has(sha),
    )


def _entry(root, assessment_id):
    from backend.analytics.assessment.history import history as saved

    if assessment_id is not None and not ID.match(str(assessment_id)):
        raise Invalid("Invalid assessment ID")
    entries = saved(root)
    if not entries:
        raise Unpublished(
            "No oil-market assessment has been saved yet: assessment/prepare.py writes the first one "
            "once the energy catalog is published (a generation in fundamentals.duckdb)."
        )
    wanted = assessment_id or entries[-1]["assessment_id"]
    entry = next((e for e in entries if e["assessment_id"] == wanted), None)
    if entry is None:
        raise Invalid("Assessment is not in saved history")
    return entry


def snapshot(root, assessment_id=None):
    """(entry, exact verified snapshot bytes) of a saved assessment (the latest by default)."""
    from backend.analytics.assessment.history import snapshot_bytes
    from backend.analytics.assessment.storage import shared

    entry = _entry(root, assessment_id)
    wanted = entry["assessment_id"]
    sha = entry.get("sha256")
    if sha:
        with _cache_lock:
            cached = _bytes.get(sha)
        if cached is not None:
            return entry, cached
    content = snapshot_bytes(root, entry)
    head = json.loads(content)
    if head.get("assessment_id") != wanted:
        raise ValueError("Assessment ID mismatch")
    if head.get("methodology_version") in LEGACY_METHODS and not entry.get("sha256"):
        raise ValueError("Assessment checksum unavailable")
    if sha and shared(root).has(sha):  # content addressed and verified: immutable
        with _cache_lock:
            while len(_bytes) >= 3:
                _bytes.pop(next(iter(_bytes)))
            _bytes[sha] = content
    return entry, content


_parsed = {}


def value(root, assessment_id=None):
    """The parsed saved assessment (shared: callers must not modify it); the last few are kept, keyed by snapshot."""
    entry, content = snapshot(root, assessment_id)
    key = hashlib.sha256(content).hexdigest()
    with _cache_lock:
        cached = _parsed.get(key)
    if cached is not None:
        return cached
    parsed = json.loads(content)
    with _cache_lock:
        if key not in _parsed:
            while len(_parsed) >= 3:
                _parsed.pop(next(iter(_parsed)))
            _parsed[key] = parsed
        return _parsed[key]


def _object(root, ref):
    """A frozen assessment object: the store (by SHA-256), else the verified legacy file the reference names."""
    from backend.analytics.assessment.storage import shared

    base = (Path(root) / "data/derived/oil_market").resolve()
    path = (base / str(ref.get("file", ""))).resolve()
    if (
        ref.get("directory") != "assessment"
        or not path.is_relative_to(base)
        or path.suffix != ".json"
        or not ID.match(str(ref.get("sha256")))
    ):
        raise Invalid("Invalid assessment object path")
    return json.loads(shared(root).get_bytes(ref["sha256"], legacy=path))


def _verified_file(base, ref):
    base = Path(base).resolve()
    path = (base / ref["file"]).resolve()
    if not path.is_relative_to(base) or path.suffix != ".json":
        raise Invalid("Invalid input path")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != ref["sha256"]:
        raise ValueError("Input checksum mismatch")
    return json.loads(content)


def input_payload(root, assessment_id, series_id, saved=None):
    """A saved input of an assessment (same answers as the former oilMarket.ts loadOilMarketInput)."""
    from backend.analytics.assessment import reproduce

    if not ID.match(str(assessment_id)):
        raise Invalid("Invalid assessment ID")
    if not isinstance(series_id, str) or not INPUT.match(series_id):
        raise Invalid("Invalid input ID")
    saved = saved or value(root, assessment_id)
    hashes, objects, manifest = (
        saved.get("input_hashes") or {},
        saved.get("input_objects") or {},
        {},
    )
    if saved.get("input_manifest"):
        manifest = _object(root, saved["input_manifest"])
        if series_id == "manifest":
            return manifest
        hashes, objects = (
            manifest.get("input_hashes") or {},
            manifest.get("input_objects") or {},
        )
    ref = reproduce.input_reference(
        root, dict(manifest, input_objects=objects), series_id
    )
    digest = hashes.get(series_id) or (ref or {}).get("sha256")
    if not digest or not ID.match(digest):
        raise Invalid("Input not present in saved assessment")
    if ref is None and re.fullmatch(r"[a-f0-9]{32}", series_id):
        ref = dict(directory="energy", file=f"objects/{digest}.json", sha256=digest)
    if ref is None and re.fullmatch(
        r"pricing/[a-z0-9_]+", series_id
    ):  # legacy v1 snapshots: hashes only
        ref = dict(
            directory="pricing",
            file=f"{series_id[len('pricing/') :]}-{digest}.json",
            sha256=digest,
        )
    if ref is None and series_id in ("steo", "opec"):
        index = json.loads(
            (Path(root) / "data/derived" / series_id / "index.json").read_text()
        )
        entries = (
            index.get("editions", index["vintages"])
            if series_id == "steo"
            else index["vintages"]
        )
        vintage = next((v for v in entries if v["sha256"] == digest), None)
        if vintage:
            ref = dict(directory=series_id, file=vintage["file"], sha256=digest)
    if not ref or ref.get("sha256") != digest:
        raise Invalid("Invalid input reference")
    directory = ref.get("directory")
    if directory == "assessment":
        payload = _object(root, ref)
    elif directory == "energy-db":
        from backend.markets.energy.catalog import reproduce as energy_reproduce

        payload = energy_reproduce(root, ref)
    elif directory == "energy-db-catalog":
        payload = reproduce.rebuild_catalog_part(root, ref)
    elif directory == "energy-db-set":
        payload = reproduce.rebuild_energy_set(root, ref)
    elif directory in ("energy", "pricing", "steo", "opec"):
        base = Path(root) / (
            "data/energy" if directory == "energy" else f"data/derived/{directory}"
        )
        payload = _verified_file(base, ref)
    else:
        raise Invalid("Invalid input reference")
    if isinstance(payload, dict) and payload.get("meta"):
        row = next(
            (
                r
                for d in (saved.get("dimensions") or {}).values()
                for r in d.get("evidence", [])
                if r.get("id") == series_id
            ),
            None,
        )
        if row:
            payload = dict(
                payload,
                meta=dict(
                    payload["meta"],
                    sync_status=row.get("sync_status"),
                    last_success_at=row.get("last_success_at"),
                    last_upstream_success_at=row.get("last_upstream_success_at"),
                ),
            )
    return payload


def evidence(root, assessment_id, dimension, offset=0, query=""):
    if dimension not in DIMENSIONS:
        raise Invalid("Invalid dimension")
    saved = value(root, assessment_id)
    rows = (saved.get("dimensions") or {}).get(dimension, {}).get("additional_evidence")
    if rows is None:
        rows = input_payload(root, assessment_id, f"detail/{dimension}", saved=saved)
    q = str(query or "").lower()[:200]
    if q:
        rows = [
            r
            for r in rows
            if any(
                q in str(r.get(k) or "").lower()
                for k in ("title", "source", "country", "product", "scope")
            )
        ]
    start = offset if isinstance(offset, int) and offset >= 0 else 0
    return dict(total=len(rows), rows=rows[start : start + 25])


def labels(root):
    saved = value(root)
    series, dimensions = {}, {}
    for name, dimension in (saved.get("dimensions") or {}).items():
        summary = {k: v for k, v in dimension.items() if k != "evidence"}
        dimensions[name] = {
            k: summary[k]
            for k in (
                "direction",
                "state",
                "confidence",
                "regime",
                "regime_label",
                "kind",
            )
            if k in summary
        }
        if summary.get("kind") == "market_state":
            continue
        for row in dimension.get("evidence") or []:
            key = row.get("source_series_id")
            if not key or key in series:
                continue
            series[key] = dict(
                dimension=name,
                direction=row.get("direction") or "neutral",
                eligible=bool(row.get("eligible")),
                role=row.get("role") or "vote",
                reason=row.get("reason") or "",
                title=row.get("title") or row.get("id"),
            )
    return dict(
        assessment_id=saved.get("assessment_id"),
        as_of=saved.get("as_of"),
        methodology_version=saved.get("methodology_version"),
        dimensions=dimensions,
        series=series,
    )


def audit(root):
    """The data audit summary of the latest assessment (formerly reports/oil_market_data_audit.json)."""
    return value(root).get("audit")
