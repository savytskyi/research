"""Historical reconstruction of signal evaluations for research (never written to the live history).

Each research day D is evaluated at 23:59:59 UTC (after the CL settlement at 14:30 New York and the OVX close) with the
unchanged registry and ``engine.evaluate``. Strict snapshots require eligible inventory or STEO evidence and an
independent availability timestamp for each metric. The additional sources below describe reconstructed runs:

  inventory_intel   Inventory Intelligence ``overview`` replayed with ``as_of`` = each WPSR release instant (events
                    database schedule from 2010, the Wednesday 10:30 ET rule before). Release timing is point in time;
                    values are the catalog's current vintage (first-release values are stored for two weeks only).
  supply_demand     Supply & Demand ``overview`` replayed at verified STEO workbook availability.
  positioning       CFTC reports with their estimated release date; reports delayed by the government
                    shutdowns listed in CFTC_DELAYS only become available after the catch-up. Values: the current file.
  volatility        eligible OVX closes up to D, ranked with options.volatility.metrics.rank_and_percentile over the
                    configured 1-year window. CL options IV and skew: unavailable (no history before October 2026).
  market_structure  CL1 − CL2 from EIA archival contract ranks (to 2024-04-05) with a same-contracts weekly change across
                    rolls from the inferred CL expiry calendar; HO and RB cracks on the EIA spot basis the live engine
                    reads; statistics by market_structure.analysis.spread_stats on the series truncated at D. CL1 − CL6,
                    the listed-curve reading and the confirmation matrix have no point-in-time history: missing.

Provider outputs are cached per release (data/trading_signals/research_cache) and keyed by a fingerprint of their
source files, so a rebuild only replays what changed.
"""

import gzip
import hashlib
import json
import os
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from backend.analytics.supply_demand.data import (
    InputError,
    steo_edition_stamps,
    steo_replay_index,
)
from backend.collectors.steo.publication import edition_boundaries, evidence_instant
from backend.common.common import atomic_write_bytes
from backend.markets.energy.db import catalog_snapshot

from . import engine, metrics
from .engine import eval_instant

START = "2005-01-03"
CACHE_DIR = "data/trading_signals/research_cache"
CACHE_VERSION = 5
UNAVAILABLE = dict(
    cl_options="CL options IV and skew: the options store holds daily history only from 2026-10-13",
    cl1_cl6="CL1 − CL6: no sixth-contract history before listed IBKR collection (2026-10-09); EIA archival ranks stop at contract 4",
    reading="Market Structure listed-curve reading: computed from listed settlements only (no point-in-time history)",
    matrix="Confirmation matrix: built from listed spreads and live engines (no point-in-time history)",
)


def weekdays(start, end):
    d, out = date.fromisoformat(start), []
    stop = date.fromisoformat(end)
    while d <= stop:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _fingerprint(*parts):
    return hashlib.sha256(
        json.dumps([CACHE_VERSION, *parts], sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def _file_stamp(path):
    try:
        s = Path(path).stat()
        return f"{s.st_size}:{int(s.st_mtime)}"
    except OSError:
        return None


class Cache:
    """{key: payload} per provider, gzip JSON, invalidated when the provider fingerprint changes."""

    def __init__(self, root, name, fingerprint):
        self.path = Path(root) / CACHE_DIR / f"{name}.json.gz"
        self.fingerprint = fingerprint
        try:
            body = json.loads(gzip.decompress(self.path.read_bytes()))
            self.items = body["items"] if body.get("fingerprint") == fingerprint else {}
        except (OSError, ValueError, KeyError, EOFError, AttributeError):
            self.items = {}

    def save(self):
        body = dict(fingerprint=self.fingerprint, items=self.items)
        atomic_write_bytes(self.path, gzip.compress(json.dumps(body).encode()))


def _failed(provider, released, error, vintage):
    """A release the engine refuses to replay: its provider is unavailable until the next release, with the reason."""
    reason = f"{provider} replay failed for this release: {error}"
    return dict(
        available_at=released,
        metrics=metrics.missing_all(provider, reason),
        vintage=dict(vintage, error=str(error)),
    )


# Inventory Intelligence (weekly, per WPSR release) ------------------------------------------------------------------
def wpsr_releases(root, start, end, *, provenance="reconstructed"):
    """[(period, release instant ISO)] for every WPSR week from ``start`` − 1 year released by the end of ``end``."""
    from backend.analytics.inventory_intel.data import Catalog, Events

    if provenance == "strict":
        from backend.analytics.asof.wpsr_archive import (
            levels,
            levels_by_code,
            SERIES,
            STOCKS,
        )
        from backend.analytics.inventory_intel.data import NEW_YORK, inventory_series
        from backend.analytics.inventory_intel.api import CONFIG, load_config
        from backend.markets.energy.db import Database

        first, last = eval_instant(start), eval_instant(end)
        releases = []
        cfg = load_config(root) if (Path(root) / CONFIG).exists() else load_config()
        codes = [sid for source, sid in inventory_series(cfg) if source == "EIA"]
        with Database(root).read() as con:
            other = sorted(set(codes).intersection(STOCKS) - {SERIES})
            issues = [(r["period"], r["publication_date"]) for r in levels(con)]
            issues.extend(
                (period, published)
                for rows in levels_by_code(con, other).values()
                for period, published, _ in rows
            )
            for period, published in issues:
                available = datetime.combine(
                    date.fromisoformat(published) + timedelta(days=1),
                    time.min,
                    NEW_YORK,
                )
                if available > last:
                    continue
                releases.append((available, period))
            # A validated local correction can change strict inventory between
            # publisher editions, and can be the only available evidence.
            receipts = con.execute(
                """
                SELECT DISTINCT r.available_at, r.period
                FROM observation_revision_availability r JOIN series s ON s.id=r.series_id
                WHERE s.source='EIA' AND s.frequency='weekly' AND r.available_at IS NOT NULL
                  AND s.source_series_id=ANY(?::VARCHAR[])
                  AND TRY_CAST(r.available_at AS TIMESTAMPTZ) <= ?
            """,
                [codes, last],
            ).fetchall()
        events = Events(root)
        for row in receipts:
            at = max(
                engine.parse_instant(row["available_at"]),
                engine.parse_instant(events.released_at(row["period"])),
            )
            if at <= last:
                releases.append((at, row["period"]))
        # A first-release metric may be attached after the parent event.
        for (period, _), metric in events.metrics.items():
            at = evidence_instant(metric.get("actual_attached_at"))
            seen = evidence_instant(metric.get("first_seen_at"))
            if at and seen and metric.get("actual_quality") == "first_release":
                boundary = max(
                    at, seen, engine.parse_instant(events.released_at(period))
                )
                if boundary <= last:
                    releases.append((boundary, period))
        by_time = {}
        newest = ""
        for at, period in sorted(releases):
            newest = max(newest, period)
            by_time[at] = newest
        carry = max((at for at in by_time if at <= first), default=None)
        return [
            (period, at.astimezone(timezone.utc).isoformat())
            for at, period in by_time.items()
            if at == carry or at > first
        ]

    events = Events(root)
    catalog = Catalog(root)
    try:
        crude = catalog.series("EIA", "WCESTUS1", events)
    finally:
        catalog.close()
    floor = (date.fromisoformat(start) - timedelta(days=366)).isoformat()
    out = [
        (p.period, events.released_at(p.period))
        for p in crude.points
        if p.period >= floor
    ]
    return [(p, r) for p, r in out if engine.parse_instant(r) <= eval_instant(end)]


def _inventory_one(args):
    root, period, released, provenance = args
    from backend.analytics.inventory_intel import api

    with catalog_snapshot(root, heavy=True):
        ov = api.handle(
            "overview", {"as_of": released, "provenance": provenance}, root=Path(root)
        )
    return released, dict(
        available_at=released,
        metrics=metrics.extract_inventory(ov),
        vintage=dict(
            wpsr_period=period,
            released_at=released,
            provenance=ov.get("provenance"),
            series_coverage={
                m["id"]: m["vintage"] for m in ov["metrics"] if m.get("vintage")
            },
        ),
    )


def _catalog_fingerprint(root):
    from backend.analytics.asof.wpsr_archive import STOCKS, levels_by_code
    from .store import dataset_read

    with dataset_read(root, "energy.catalog") as db:
        # A restored catalog can have identical revision IDs but different values or cutoff evidence.
        revisions = db.execute("""
            SELECT count(*), bit_xor(hash(r.id, r.series_id, s.source_series_id, s.unit,
                r.period, r.available_at, r.is_deleted, r.value, r.metadata))
            FROM observation_revision_availability r JOIN series s ON s.id = r.series_id
            WHERE s.source = 'EIA' AND s.frequency = 'weekly'
        """).fetchone()
        # Catalog.series uses original editions only for stock series.
        return revisions, levels_by_code(db, list(STOCKS))


def _inventory_releases(releases, conflicts, end, entries=()):
    """Reevaluate inventory at STEO conflict transitions between WPSR releases."""
    by_time = {}
    for period, stamp in releases:
        at = engine.parse_instant(stamp)
        by_time[at] = max(period, by_time.get(at, ""))
    weekly = sorted(by_time)
    last = eval_instant(end)
    boundaries = {at for _, at, _, _ in edition_boundaries(entries)}
    boundaries.update(
        evidence_instant(row.get(field))
        for row in conflicts
        for field in ("edition_conflict_at", "resolved_at")
    )
    for at in boundaries:
        if at is None or at > last or at in by_time:
            continue
        index = bisect_right(weekly, at) - 1
        if index >= 0:
            by_time[at] = by_time[weekly[index]]
    return [(period, at.isoformat()) for at, period in sorted(by_time.items())]


def inventory_history(
    root, start, end, workers, log=print, *, provenance="reconstructed"
):
    from backend.analytics.inventory_intel.data import (
        events_database,
        wpsr_events_stamp,
    )
    from backend.analytics.inventory_intel.api import CONFIG

    config = Path(root) / CONFIG
    try:
        entries, steo_digest, conflicts = steo_replay_index(root)
    except InputError:
        entries, steo_digest, conflicts = [], None, []
    stamps = steo_edition_stamps(root, entries)
    fp = _fingerprint(
        "inventory",
        "wpsr-catalog-availability-v5",
        stamps,
        provenance,
        _catalog_fingerprint(root),
        wpsr_events_stamp(events_database(root)),
        hashlib.sha256(config.read_bytes()).hexdigest() if config.exists() else None,
        steo_digest,
    )
    cache = Cache(root, f"inventory-{provenance}", fp)
    releases = _inventory_releases(
        wpsr_releases(root, start, end, provenance=provenance), conflicts, end, entries
    )
    todo = [
        (str(root), period, stamp, provenance)
        for period, stamp in releases
        if stamp not in cache.items or cache.items[stamp]["vintage"].get("error")
    ]
    if todo:
        log(
            f"  inventory: replaying {len(todo)} of {len(releases)} cutoffs ({workers} workers)"
        )
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for stamp, payload in pool.map(_inventory_one, todo, chunksize=4):
                cache.items[stamp] = payload
        if steo_digest is not None and (
            steo_replay_index(root)[1] != steo_digest
            or steo_edition_stamps(root, entries) != stamps
        ):
            raise InputError(
                "STEO archive changed during inventory replay; rebuild from the current archive"
            )
        cache.save()
    return [(stamp, cache.items[stamp]) for _, stamp in releases]


# Supply & Demand (monthly, per STEO release) ------------------------------------------------------------------------
def steo_releases(entries, start, end, conflicts=()):
    """Eligible replay cutoffs, including the last edition available at the first evaluation."""
    first, last = eval_instant(start), eval_instant(end)
    cutoffs = {}
    for vintage, at, _, ordered in edition_boundaries(entries):
        # Even unresolved boundaries must trigger a replay so a prior value
        # cannot carry through the period when the active workbook is unknown.
        cutoffs[at] = ordered[-1] if ordered else {"vintage": vintage}
    for conflict in conflicts:
        for field in ("edition_conflict_at", "resolved_at"):
            at = evidence_instant(conflict.get(field))
            if at is None or at > last or at in cutoffs:
                continue
            active = max(
                (boundary for boundary in cutoffs if boundary <= at),
                key=lambda boundary: (cutoffs[boundary]["vintage"], boundary),
                default=None,
            )
            if active is not None:
                cutoffs[at] = cutoffs[active]
    carry = max((at for at in cutoffs if at <= min(first, last)), default=None)
    return [
        (cutoffs[at], at.isoformat())
        for at in sorted(cutoffs)
        if at == carry or first < at <= last
    ]


def _supply_demand_one(args):
    root, vintage, released = args
    from backend.analytics.supply_demand import api

    try:
        with catalog_snapshot(root, heavy=True):
            ov = api.handle("overview", {"as_of": released}, root=Path(root))
    except api.ApiError as error:
        if (
            not isinstance(error, (api.NoReportedSupply, api.UnverifiedSteoEdition))
            and error.status != 404
        ):
            raise
        return _failed("supply_demand", released, error, dict(steo=vintage))
    return dict(
        available_at=released,
        metrics=metrics.extract_supply_demand(ov),
        vintage=dict(
            ov.get("release") or {}, point_in_time_view=ov.get("point_in_time")
        ),
    )


def supply_demand_history(root, start, end, workers, log=print):
    # Keep one cache across replay ranges and notice restored editions even when
    # their index entries stay the same. steo_releases applies the replay cutoff.
    entries, steo_digest, conflicts = steo_replay_index(root)
    edition_stamps = steo_edition_stamps(root, entries)
    config = Path(root) / "config/supply_demand.json"
    fp = _fingerprint(
        "supply_demand",
        6,  # require complete historical revision windows
        steo_digest,
        edition_stamps,
        hashlib.sha256(config.read_bytes()).hexdigest() if config.exists() else None,
    )
    cache = Cache(root, "supply_demand", fp)
    releases = [
        (
            _fingerprint(entry["vintage"], entry.get("file"), released),
            entry["vintage"],
            released,
        )
        for entry, released in steo_releases(entries, start, end, conflicts)
    ]
    todo = [
        (key, (str(root), vintage, released))
        for key, vintage, released in releases
        if key not in cache.items or cache.items[key]["vintage"].get("error")
    ]
    if todo:
        log(f"  supply_demand: replaying {len(todo)} of {len(releases)} STEO releases")
        keys, args = zip(*todo)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for n, (key, payload) in enumerate(
                zip(keys, pool.map(_supply_demand_one, args, chunksize=4), strict=True),
                1,
            ):
                cache.items[key] = payload
                if n % 25 == 0:
                    log(f"    {n}/{len(todo)}")
        current, current_digest, _ = steo_replay_index(root)
        if (
            current_digest != steo_digest
            or steo_edition_stamps(root, current) != edition_stamps
        ):
            raise InputError(
                "STEO archive changed during replay; rebuild from the current archive"
            )
        cache.save()
    return [(released, cache.items[key]) for key, _, released in releases]


# Positioning (weekly, per CFTC report) ------------------------------------------------------------------------------
def cftc_available(row):
    """(release day, note): the estimated calendar release, or the end of a shutdown catch-up."""
    from backend.common.cot import CFTC_DELAYS, START, evidence_day, scheduled

    seen = evidence_day(row)
    if row["date"] >= START.isoformat():
        expected = scheduled(date.fromisoformat(row["date"])).date().isoformat()
        return max(expected, seen, row.get("release") or ""), None
    for d in CFTC_DELAYS:
        if d["observed"][0] <= row["date"] <= d["observed"][1]:
            return max(
                d["available"],
                seen,
                row.get("release") or row.get("estimated_release_date") or "",
            ), d["note"]
    release = row["release"] or row.get("estimated_release_date")
    return max(release, seen) if release else None, None


def positioning_history(root):
    from backend.analytics.risk_intel import api as risk
    from backend.analytics.risk_intel import positioning as pos

    cfg = risk.load_config(root)
    p = cfg["positioning"]
    rows = pos.load_reports(Path(root) / p["dataset"])
    available = [cftc_available(r) for r in rows]
    out = []
    for i in range(1, len(rows)):
        release, delay = available[i]
        if not release or release == "9999-12-31":
            continue
        # Every report published by this release; a delayed backlog is published together, so only its newest counts.
        visible = [r for r, (a, _) in zip(rows, available) if a and a <= release]
        from backend.common.cot import weekly_rows

        visible = weekly_rows(visible, live=True)
        if visible[-1] is not rows[i]:
            continue
        produced = metrics.positioning_metrics(visible, p)
        instant = metrics.end_of_day(release)
        if delay:
            for m in produced:
                m["flags"].append(f"release delayed: {delay}")
        out.append(
            (
                instant,
                dict(
                    available_at=instant,
                    metrics=produced,
                    vintage=dict(
                        metrics.positioning_vintage(visible),
                        reconstructed_available_at=instant,
                        delayed=delay,
                    ),
                ),
            )
        )
    return sorted(out, key=lambda x: x[0])


# Volatility (daily OVX) -----------------------------------------------------------------------------------------------
def ovx_series(_root):
    """No entitled daily OVX input is configured for reconstruction."""
    return []


def volatility_daily(root, days):
    from backend.markets.options.volatility import metrics as vm

    windows = json.loads((Path(root) / "config/options.json").read_text())
    window = _find_rank_window(windows)
    series = ovx_series(root)
    dates = [d for d, _ in series]
    out = {}
    for day in days:
        i = bisect_right(dates, day)
        if i == 0:
            out[day] = metrics.extract_volatility(
                dict(status="unavailable", reason=UNAVAILABLE["cl_options"])
            )
            continue
        d, v = series[i - 1]
        rank = vm.rank_and_percentile(
            series[max(0, i - 400) : i],
            as_of=d,
            days=window["days"],
            min_observations=window["min_observations"],
        )
        vol = dict(
            status="unavailable",
            reason=UNAVAILABLE["cl_options"],
            ovx=dict(
                status="available", date=d, value=v, ranks=[dict(id="1y", **rank)]
            ),
        )
        produced = metrics.extract_volatility(vol)
        for m in produced:
            if m["id"].startswith("vol.ovx"):
                m["available_at"] = metrics.end_of_day(d)
        out[day] = produced
    return out


def _find_rank_window(cfg):
    stack = [cfg]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if "rank_windows" in node:
                return next(w for w in node["rank_windows"] if w["id"] == "1y")
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    raise ValueError("config/options.json has no rank_windows")


# Market structure (daily spreads) -----------------------------------------------------------------------------------
def _spread_rows(args):
    root, days, expiries = args
    from backend.analytics.market_structure import analysis, api
    from backend.analytics.market_structure.data import Pricing
    from backend.markets.pricing.clprices import load_ranks

    cfg = api.load_config(Path(root))
    pricing = Pricing(Path(root))
    spreads = {s["id"]: s for s in cfg["spreads"]}
    ranks = load_ranks(root)
    sources = dict(
        cl1_cl2=("archival", "series:wti_m1_m2"),
        ho_crack=("spot", "series:nyh_diesel_crack"),
        rb_crack=("spot", "series:nyh_gasoline_crack"),
    )
    loaded = {
        sid: pricing.series(ref.split(":", 1)[1]) for sid, (_, ref) in sources.items()
    }
    dates = {sid: [p["date"] for p in points] for sid, (_, points) in loaded.items()}
    out = {}
    for day in days:
        today = date.fromisoformat(day)
        ov = dict(spreads=[], interpretation={}, matrix=[])
        for sid, (basis, ref) in sources.items():
            meta, points = loaded[sid]
            pts = points[: bisect_right(dates[sid], day)]
            last = next((p for p in reversed(pts) if p["value"] is not None), None)
            if last is None:
                ov["spreads"].append(dict(id=sid, primary=basis, rows=[]))
                continue
            current = dict(
                date=last["date"],
                value=last["value"],
                legs=None,
                price_type=basis,
                observed_at=None,
            )
            if basis == "archival":
                current["observed_at"] = analysis.settlement_moment(last["date"])
            series = analysis.Series(
                spreads[sid], basis, ref, points=pts, meta=meta, current=current
            )
            row = analysis.spread_stats(spreads[sid], series, None, None, cfg, today)
            if basis == "archival":
                age = (today - date.fromisoformat(last["date"])).days
                row["freshness"] = dict(
                    status="stale"
                    if age > cfg["statistics"]["freshness_days"]["listed"]
                    else "current",
                    age_days=age,
                    rule="Research reconstruction: settlements stale after the listed-basis limit.",
                )
                _same_contracts(row, ranks, expiries)
            ov["spreads"].append(dict(id=sid, primary=basis, rows=[row]))
        ov["spreads"].append(
            dict(
                id="cl1_cl6",
                rows=[
                    dict(
                        basis="archival", available=False, reason=UNAVAILABLE["cl1_cl6"]
                    )
                ],
            )
        )
        produced = metrics.extract_market_structure(ov, calendar_basis="archival")
        for m in produced:
            if m["id"] == "ms.structure.reading":
                m.update(missing=UNAVAILABLE["reading"], source_status="unavailable")
            elif m["id"].startswith("ms.matrix."):
                m.update(missing=UNAVAILABLE["matrix"], source_status="unavailable")
            elif (
                m["id"].startswith(("ms.ho_crack", "ms.rb_crack"))
                and m["value"] is not None
            ):
                m["available_at"] = metrics.end_of_day(m["period"])
                m["flags"] = m["flags"] + [
                    "EIA spot assessment; EIA publication lag not modelled"
                ]
        out[day] = produced
    return out


def _same_contracts(row, ranks, expiries):
    """Weekly CL1 − CL2 change between the same two contracts: across a roll the baseline is contract 2 − contract 3."""
    weekly = row["changes"]["weekly"]
    base, now = weekly.get("baseline_date"), row["current"]["date"]
    if base is None:
        return
    rolled = any(base <= e < now for e in expiries)
    c1, c2, c3 = (ranks[n].get(base) for n in (1, 2, 3))
    then = (
        (c2 - c3)
        if rolled and c2 is not None and c3 is not None
        else (c1 - c2)
        if not rolled and c1 is not None and c2 is not None
        else None
    )
    value = row["current"]["value"] - then if then is not None else None
    row["changes"]["weekly_same_contracts"] = dict(
        value=value,
        baseline_date=base,
        roll=rolled,
        reason=None if value is not None else "baseline rank missing",
        legs="contract 2 − contract 3 at the baseline (a roll in between)"
        if rolled
        else "same ranks, no roll in between",
    )
    std = row["weekly_z"].get("std")
    row["weekly_z"] = dict(
        row["weekly_z"], value=value / std if std and value is not None else None
    )


def market_structure_daily(root, days, expiries, workers, log=print):
    from backend.analytics.market_structure.data import Pricing  # noqa: F401  (fail early when pricing is unavailable)

    fp = _fingerprint(
        "market_structure",
        _file_stamp(Path(root) / "data/derived/pricing/index.json"),
        _file_stamp(Path(root) / "config/market_structure.json"),
        _fingerprint(*expiries),
    )
    cache = Cache(root, "market_structure", fp)
    todo = [d for d in days if d not in cache.items]
    if todo:
        log(f"  market_structure: {len(todo)} of {len(days)} days ({workers} workers)")
        size = max(50, len(todo) // (workers * 4) + 1)
        chunks = [
            (str(root), todo[i : i + size], expiries) for i in range(0, len(todo), size)
        ]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for part in pool.map(_spread_rows, chunks):
                cache.items.update(part)
        cache.save()
    return {d: cache.items[d] for d in days}


# Assembly -------------------------------------------------------------------------------------------------------------
class Timeline:
    """Latest payload available at an instant, from [(available_at ISO, payload)] sorted by availability."""

    def __init__(self, items):
        boundaries = {}
        for stamp, payload in items:
            at = evidence_instant(stamp)
            if at is None:
                continue
            if at in boundaries and boundaries[at] != payload:
                # A conflict supersedes the older reading until the next boundary.
                boundaries[at] = None
            else:
                boundaries[at] = payload
        self.keys = sorted(boundaries)
        self.payloads = [boundaries[at] for at in self.keys]

    def at(self, instant):
        i = bisect_right(self.keys, instant)
        return self.payloads[i - 1] if i else None


def _provider(name, payload, reason, pit):
    if payload is None:
        return metrics.missing_all(name, reason), dict(
            status="unavailable", error=reason, point_in_time=pit
        )
    info = metrics.replay_provider_diagnostics(
        dict(status="ok", point_in_time=pit, vintage=payload.get("vintage"))
    )
    return [dict(m) for m in payload["metrics"]], info


def snapshot(
    day,
    inventory,
    supply_demand,
    positioning,
    vol_day,
    ms_day,
    *,
    provenance="reconstructed",
):
    instant = eval_instant(day)
    out, providers = [], {}
    for name, timeline, why, pit in (
        (
            "inventory_intel",
            inventory,
            "no WPSR release replayed by this date",
            "verified availability"
            if provenance == "strict"
            else "reconstructed release history",
        ),
        (
            "supply_demand",
            supply_demand,
            "no STEO release archived by this date",
            "release vintages",
        ),
        (
            "positioning",
            positioning,
            "no CFTC report released by this date",
            "estimated release dates; current file",
        ),
    ):
        payload = timeline.at(instant)
        if (
            name == "positioning"
            and provenance == "strict"
            and not (payload or {}).get("verified_cot")
        ):
            produced = metrics.missing_all(name, STRICT_EXCLUSION)
            info = dict(status="unavailable", error=STRICT_EXCLUSION)
        else:
            if name == "positioning" and provenance == "strict":
                pit = "verified catalog first seen"
            produced, info = _provider(name, payload, why, pit)
        out += produced
        providers[name] = info
    out += (
        metrics.missing_all("volatility", STRICT_EXCLUSION)
        if provenance == "strict"
        else vol_day
    )
    providers["volatility"] = dict(
        status="partial",
        point_in_time="OVX closes (never revised)",
        error=UNAVAILABLE["cl_options"],
    )
    out += (
        metrics.missing_all("market_structure", STRICT_EXCLUSION)
        if provenance == "strict"
        else ms_day
    )
    providers["market_structure"] = dict(
        status="partial",
        point_in_time="EIA archival CL ranks and EIA spot cracks",
        error="; ".join(
            (UNAVAILABLE["cl1_cl6"], UNAVAILABLE["reading"], UNAVAILABLE["matrix"])
        ),
    )
    if provenance == "strict":
        for name in ("volatility", "market_structure"):
            providers[name] = dict(status="unavailable", error=STRICT_EXCLUSION)
        out = list(metrics.verified_metrics(out, instant))
    stamp = engine.iso(instant)
    return dict(
        schema=1,
        captured_at=stamp,
        as_of=stamp,
        mode="research",
        provenance=provenance,
        providers=providers,
        metrics={m["id"]: m for m in sorted(out, key=lambda m: m["id"])},
    )


def lifecycle(results):
    return {
        r["id"]: dict(
            state=r["state"],
            activated_at=r["activated_at"],
            active_since=r["active_since"],
        )
        for r in results
    }


STRICT_EXCLUSION = (
    "Strict replay requires verified vintage values and availability at the cutoff."
)


def build_inputs(root, start, end, workers, log=print, *, provenance="reconstructed"):
    from backend.markets.pricing.clprices import ContinuousCL

    root = Path(root)
    days = weekdays(start, end)
    if provenance == "strict":
        from .verified_prices import VerifiedCL, capture

        cl = VerifiedCL(capture(root, start, end), end)
    else:
        cl = ContinuousCL(root)
    log("Reconstructing provider histories")
    inv = Timeline(
        inventory_history(root, start, end, workers, log, provenance=provenance)
    )
    sd = Timeline(supply_demand_history(root, start, end, workers, log))
    if provenance == "strict":
        vol, ms = [], []
        return (
            days,
            cl,
            inv,
            sd,
            Timeline(metrics.verified_positioning(root, eval_instant(end))),
            dict.fromkeys(days, vol),
            dict.fromkeys(days, ms),
        )
    pos = Timeline(positioning_history(root))
    log("  volatility: OVX ranks")
    vol = volatility_daily(root, days)
    ms = market_structure_daily(root, days, cl.expiries, workers, log)
    return days, cl, inv, sd, pos, vol, ms


def run(
    cfg, days, inv, sd, pos, vol, ms, on_day, log=print, *, provenance="reconstructed"
):
    """Evaluate every research day in order, carrying lifecycle states forward. ``on_day(day, snapshot, previous, result)``."""
    previous = {}
    for n, day in enumerate(days, 1):
        snap = snapshot(day, inv, sd, pos, vol[day], ms[day], provenance=provenance)
        result = engine.evaluate(cfg, snap, previous, eval_instant(day))
        on_day(day, snap, previous, result)
        previous = lifecycle(result["results"])
        if n % 1000 == 0:
            log(f"  evaluated {n}/{len(days)} days (through {day})")


def default_workers():
    return max(1, min(8, (os.cpu_count() or 2) - 1))
