"""Read-only inputs for Global Supply & Demand Intelligence.

* EIA STEO releases (data/derived/steo): one selected release for the balance, every release for world-total history
  and revision statistics.
* OPEC MOMR prepared reports (data/derived/opec), checksum-verified like the /api/opec loader.
* EIA International and JODI monthly series from the energy catalog (fundamentals.duckdb; formerly
  data/energy/catalog.sqlite3).

Point in time: STEO uses its verified workbook availability. OPEC uses edition-specific publication or retrieval evidence.
Catalog observations count only once their local availability is established: neither EIA International nor JODI
supplies historical publication times, so local capture is the earliest moment the value is known to have existed.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from backend.collectors.opec.build import forecast_revisions
from backend.collectors.opec.publication import (
    previous_month,
    read_report,
    select_reports,
)
from backend.collectors.steo.publication import (
    verified_editions,
    edition_entries,
    eligible,
)
from backend.markets.energy.db import catalog_database
from backend.storage.path_io import atomic_write_bytes

STEO_DIR = "data/derived/steo"
OPEC_DIR = "data/derived/opec"
CACHE_DIR = "data/derived/supply_demand"
WORLD_CODES = ("papr_world", "patc_world")
WORLD_CACHE_VERSION = 4


class InputError(Exception):
    pass


class AmbiguousSteoEdition(InputError):
    pass


def month(period):
    return period[:7]


# STEO ------------------------------------------------------------------------------------------------------------
def historical_points(points):
    """Keep only published historical values for the individual STEO series."""
    return (
        point
        for point in points
        if point.get("status") == "historical" and point.get("value") is not None
    )


def _steo_archive(root, as_of):
    path = Path(root) / STEO_DIR / "index.json"
    if not path.exists():
        raise InputError(
            "STEO archive not prepared (run python -m backend.collectors.steo.sync)"
        )
    content = path.read_bytes()
    now = datetime.now(timezone.utc)
    cutoff = min(as_of, now) if as_of is not None else now
    index = json.loads(content)
    entries = [
        entry
        for entry in edition_entries(index)
        if entry.get("released") and entry.get("file") and eligible(entry, cutoff)
    ]
    return (
        entries,
        hashlib.sha256(content).hexdigest(),
        index.get("edition_conflicts", []),
        cutoff,
    )


def steo_replay_index(root):
    # Replay needs every boundary, including the ones that withhold a result.
    entries, digest, conflicts, _ = _steo_archive(root, None)
    return entries, digest, conflicts


def steo_index(root, as_of=None, *, all_editions=False):
    entries, digest, conflicts, cutoff = _steo_archive(root, as_of)
    items, problem = verified_editions(entries, cutoff, conflicts, history=all_editions)
    if problem:
        raise AmbiguousSteoEdition(problem)
    return items, digest


def read_steo_release(root, item):
    """One release, checksum-verified when the index records a checksum."""
    content = (Path(root) / STEO_DIR / item["file"]).read_bytes()
    if item.get("sha256") and hashlib.sha256(content).hexdigest() != item["sha256"]:
        raise InputError(f"STEO release {item['vintage']} failed its checksum")
    return json.loads(content)


def steo_release(root, item):
    release = read_steo_release(root, item)
    curves = {}
    for code, points in (release.get("curves") or {}).items():
        curves[code] = [
            dict(
                period=p["period"],
                value=float(p["value"]),
                status=p.get("status"),
                previous=p.get("previous"),
                previous_status=p.get("previous_status"),
            )
            for p in points
            if p.get("value") is not None
        ]
    return dict(
        vintage=item["vintage"],
        released=item["released"],
        publication=item["publication"],
        source=release.get("source"),
        series=release.get("series") or {},
        curves=curves,
        table_notes=release.get("table_notes") or {},
        coverage_notes=release.get("coverage_notes") or [],
        previous_vintage=release.get("previous_vintage"),
    )


def steo_edition_stamps(root, items):
    """Track edition files independently of the index, including in-place repairs."""
    directory = Path(root) / STEO_DIR
    stamps = []
    for item in items:
        try:
            stat = (directory / item["file"]).stat()
        except OSError:
            stamps.append(None)
        else:
            stamps.append(
                [
                    stat.st_dev,
                    stat.st_ino,
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                ]
            )
    return stamps


def steo_cache_key(root, items, digest):
    return dict(
        index_sha256=digest,
        editions=[
            [
                row["file"],
                row.get("sha256"),
                row["vintage"],
                row["released"],
                row.get("publication"),
            ]
            for row in items
        ],
        stamps=steo_edition_stamps(root, items),
    )


def cached_steo_rows(cache, key, field):
    """Treat incomplete, corrupt or obsolete extractions as misses."""
    try:
        cached = json.loads(cache.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(cached, dict) or None in key["stamps"]:
        return None
    if not all(cached.get(k) == v for k, v in key.items()):
        return None
    rows = cached.get(field)
    if (
        not isinstance(rows, list)
        or cached.get("rows_sha256")
        != hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    ):
        return None
    return rows


def cache_steo_rows(root, items, cache, key, field, rows):
    # A concurrent restore must not associate results with unverified bytes.
    if None in key["stamps"] or steo_edition_stamps(root, items) != key["stamps"]:
        return
    checksum = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    try:
        atomic_write_bytes(
            cache, json.dumps({**key, field: rows, "rows_sha256": checksum}).encode()
        )
    except OSError:
        pass  # The extraction cache is optional.


def steo_world_history(root, items, digest):
    """Return reported world history per edition and coverage of the eligible editions."""

    cache = Path(root) / CACHE_DIR / "steo_world.json"
    key = dict(version=WORLD_CACHE_VERSION, **steo_cache_key(root, items, digest))
    excluded = []
    releases = cached_steo_rows(cache, key, "releases")
    if releases is None or len(releases) != len(items):
        releases = []
        for item in items:
            try:
                releases.append(_world_release(root, item))
                continue
            except FileNotFoundError:
                reason = "file missing"
            except InputError:
                reason = "checksum validation failed"
            except OSError:
                reason = "file unreadable"
            except (ValueError, TypeError, KeyError, AttributeError):
                reason = "invalid prepared data"
            excluded.append(
                dict(vintage=item["vintage"], file=item["file"], reason=reason)
            )
        if not excluded:
            cache_steo_rows(root, items, cache, key, "releases", releases)
    return releases, dict(
        eligible_editions=len(items),
        included_editions=len(releases),
        excluded_editions=excluded,
    )


def _world_release(root, item):
    release = read_steo_release(root, item)
    row = {key: item[key] for key in ("vintage", "released", "file")}
    for code in WORLD_CODES:
        row[code] = {
            p["period"]: float(p["value"])
            for p in historical_points((release.get("curves") or {}).get(code, []))
        }
        meta = (release.get("series") or {}).get(code) or {}
        row[f"{code}_unit"] = meta.get("unit")
        row[f"{code}_context"] = meta.get("context")
        row[f"{code}_frequency"] = meta.get("frequency")
    return row


# OPEC ------------------------------------------------------------------------------------------------------------
def opec_report(root, as_of=None):
    """(report, index) for the newest eligible prepared MOMR, or (None, reason)."""
    directory = Path(root) / OPEC_DIR
    try:
        index = json.loads((directory / "index.json").read_text())
    except (OSError, ValueError):
        return (
            None,
            "OPEC preparation unavailable (run python -m backend.collectors.opec.sync)",
        )
    excluded = {}
    if as_of is None:
        items = {v["vintage"]: v for v in index.get("vintages", [])}
        excluded = index.get("acquisition_conflicts", {})
        if excluded and max(excluded) >= max(items, default=""):
            return None, excluded[max(excluded)]
    else:
        items, excluded = select_reports(index, as_of, require_active=True)
    if not items:
        reasons = "; ".join(f"{month}: {reason}" for month, reason in excluded.items())
        return None, "No eligible OPEC MOMR edition" + (
            f" ({reasons})" if reasons else ""
        )
    item = items[max(items)]
    try:
        report = read_report(directory, item)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return None, f"OPEC edition excluded: {error}"
    if as_of is not None:
        month = previous_month(item["vintage"])
        baseline = items.get(month)
        previous = None
        if baseline:
            try:
                previous = read_report(directory, baseline)
            except (OSError, ValueError, KeyError, TypeError) as error:
                excluded[month] = str(error)
        else:
            excluded.setdefault(month, "no archived edition for the comparison")
        report["forecasts"] = forecast_revisions(report, previous)
        report["previous_vintage"] = month if previous else None
        report["previous_sha256"] = baseline["source_sha256"] if previous else None
    return dict(
        report=report,
        exclusions=excluded,
        limitations=index.get("limitations") or [],
        failures=index.get("failures") or [],
        poll_status=index.get("poll_status"),
        licensing=index.get("licensing"),
    ), None


# Energy catalog ---------------------------------------------------------------------------------------------------
class Catalog:
    """Energy-catalog reads; each call opens one short read connection (joining the request's read, see
    supply_demand.api.handle, so a request reads one committed snapshot)."""

    def __init__(self, root):
        self.db = catalog_database(root)
        if self.db is None:
            raise InputError("energy catalog unavailable")

    def close(self):
        """Nothing is held between calls."""

    def series(self, source, *, metric, products, frequency="monthly"):
        marks = ",".join("?" * len(products))
        # Every series has exactly one dataset_series row; rowid order = insertion order (the former SQLite scan order).
        with self.db.read() as con:
            rows = con.execute(
                f"""SELECT s.id, s.source_series_id, s.country, s.region, s.product, s.metric, s.unit
                FROM dataset_series ds JOIN series s ON s.id=ds.series_id
                WHERE ds.source=? AND s.source=? AND s.metric=? AND s.frequency=? AND s.product IN ({marks}) ORDER BY s.rowid""",
                (source, source, metric, frequency, *products),
            ).fetchall()
        return [dict(r) for r in rows]

    def values(self, ids, since, as_of=None):
        """{series_id: {YYYY-MM: (value, available_at)}} from `since` (YYYY-MM), numeric values only."""
        out = {i: {} for i in ids}
        with self.db.read() as con:
            # Filter each table by series_id alone (its index); a join of observations and revisions scans every revision.
            if as_of is None:
                pointers = con.execute(
                    "SELECT revision_id FROM observations WHERE series_id = ANY(?::VARCHAR[]) AND period >= ?",
                    (list(ids), since),
                ).fetchall()
                rows = (
                    con.execute(
                        """SELECT series_id, period, value, available_at, 0 AS is_deleted FROM observation_revision_availability
                    WHERE series_id = ANY(?::VARCHAR[]) AND id = ANY(?::BIGINT[]) ORDER BY series_id, period""",
                        (list(ids), [r[0] for r in pointers]),
                    ).fetchall()
                    if pointers
                    else []
                )
            else:
                rows = con.execute(
                    """SELECT series_id, period, value, available_at, is_deleted FROM observation_revision_availability
                    WHERE series_id = ANY(?::VARCHAR[]) AND period >= ? AND CAST(available_at AS TIMESTAMPTZ) <= ?
                    ORDER BY series_id, period, id""",
                    (list(ids), since, as_of),
                ).fetchall()
        for r in rows:  # with as_of the last revision recorded by then wins
            key = month(r["period"])
            if r["is_deleted"] or r["value"] is None:
                out[r["series_id"]].pop(key, None)
            else:
                out[r["series_id"]][key] = (float(r["value"]), r["available_at"])
        return out
