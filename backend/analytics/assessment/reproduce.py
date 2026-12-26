"""References of a saved assessment to evidence the energy generation already holds, and their reproduction.

An assessment pins one published energy generation of fundamentals.duckdb (assessment/data.py ``catalog``): its
series metadata, history fingerprints, sync status and per-source revision cutoffs never change once published
(energy/catalog.py). Evidence that is a function of that generation is therefore not copied into the assessment
store; it is referenced by generation plus the SHA-256 of its canonical JSON, and rebuilt and verified on demand:

``energy-db-catalog``  the series metadata / source status of the audited series (formerly frozen ~105k rows each)
``energy-db-set``      the energy inputs of the assessment: {series id: energy-db reference} for the ids listed in
                       the assessment store (``ids_sha256``); formerly one copied reference per series in the manifest
``assessment-audit``   the per-series audit rows (assessment/audit.py ``rows_of``)
``energy-db``          one series history at the generation's revision cutoff (energy/catalog.py ``reproduce``)

Rebuilding a reference re-reads the generation; any difference from the recorded SHA-256 raises ValueError.
"""

import hashlib
import json

STATUS_FIELDS = (
    "sync_status",
    "upstream_fetch_status",
    "normalization_status",
    "cached_fallback",
    "gie_status",
    "last_success_at",
    "last_upstream_success_at",
    "quality",
    "provenance",
)


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def catalog_part(catalog, part, audited):
    """The value of catalog part ``part`` for the audited series (the exact former frozen object)."""
    if part == "series_meta":
        return [{k: v for k, v in s.items() if k not in STATUS_FIELDS} for s in audited]
    if part == "source_status":
        return dict(
            published_at=catalog.get("published_at"),
            source_health=catalog.get("source_health"),
            sync_runs=catalog.get("sync_runs"),
            series=[
                dict(id=s["id"], **{k: s[k] for k in STATUS_FIELDS if k in s})
                for s in audited
            ],
        )
    raise ValueError(f"Unknown catalog part {part!r}")


def catalog_part_ref(catalog, part, audited):
    generation = catalog.get("generation")
    return dict(
        directory="energy-db-catalog",
        file=f"energy-db-catalog/{generation}/{part}",
        generation=generation,
        part=part,
        selection="assessment.audit.relevant",
        count=len(audited),
        sha256=_digest(catalog_part(catalog, part, audited)),
    )


def rebuild_catalog_part(root, ref):
    from backend.analytics.assessment.audit import relevant
    from backend.analytics.assessment.data import catalog as read_catalog

    catalog = read_catalog(root, ref["generation"])
    audited = sorted(
        (s for s in catalog["series"] if relevant(s)), key=lambda s: s["id"]
    )
    value = catalog_part(catalog, ref["part"], audited)
    if _digest(value) != ref["sha256"]:
        raise ValueError(
            f"catalog {ref['part']} of generation {ref['generation']} does not reproduce {ref['sha256']}"
        )
    return value


def energy_input_set(root, catalog, input_objects):
    """{ids, ref}: the energy-db inputs of the pinned generation among ``input_objects``, as one set reference."""
    from backend.analytics.assessment.storage import shared

    generation = catalog.get("generation")
    refs = {
        k: v
        for k, v in input_objects.items()
        if isinstance(v, dict)
        and v.get("directory") == "energy-db"
        and v.get("generation") == generation
        and v.get("series_id") == k
    }
    ids = sorted(refs)
    ids_sha = shared(root).put_value(ids)
    return dict(
        ids=set(ids),
        ref=dict(
            directory="energy-db-set",
            file=f"energy-db-set/{generation}/inputs",
            generation=generation,
            count=len(ids),
            ids_sha256=ids_sha,
            sha256=_digest(refs),
        ),
    )


def _reference(view, item):
    return dict(
        directory="energy-db",
        file=f"energy-db/{view.generation}/{item['id']}",
        series_id=item["id"],
        generation=view.generation,
        revision_cutoff=view.cutoff(item["source"]),
        sha256=item["sha256"],
    )


def set_ids(root, ref):
    from backend.analytics.assessment.storage import shared

    return shared(root).get_value(ref["ids_sha256"])


def rebuild_energy_set(root, ref, ids=None):
    """{series id: energy-db reference} of an ``energy-db-set`` reference, verified against its SHA-256. ``ids``:
    the member ids when the set does not list them itself (the audit's source set: the verified audit rows)."""
    from backend.markets.energy.catalog import Catalog

    ids = ids if ids is not None else set_ids(root, ref)
    wanted = set(ids)
    with Catalog(root).at(ref["generation"]) as view:
        refs = {
            item["id"]: _reference(view, item)
            for item in view.items()
            if item["id"] in wanted
        }
    if _digest(refs) != ref["sha256"]:
        raise ValueError(
            f"energy input set of generation {ref['generation']} does not reproduce {ref['sha256']}"
        )
    return refs


def input_reference(root, manifest, series_id):
    """The saved input reference of ``series_id`` in an assessment manifest (None when it is not an input)."""
    ref = (manifest.get("input_objects") or {}).get(series_id)
    if ref is not None:
        return ref
    energy = manifest.get("energy_inputs")
    if not energy or series_id not in set(set_ids(root, energy)):
        return None
    from backend.markets.energy.catalog import Catalog

    with Catalog(root).at(energy["generation"]) as view:
        return _reference(view, view.item(series_id))
