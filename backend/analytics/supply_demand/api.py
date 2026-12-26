"""JSON API for the Global Supply & Demand screen and the Market Pulse adapter.

frontend/server/research/supplyDemand.ts runs ``python -m backend.analytics.supply_demand.api <endpoint> '<json params>'`` and relays the one
envelope printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.
Everything is computed from stored releases and observations at request time; nothing is written except a rebuildable
STEO extraction cache under data/derived/supply_demand/.

Endpoints: overview, country (iso2), signals (compact, for Market Pulse), formulas.
Common parameter: as_of (ISO date or instant: point-in-time view).
"""

import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from backend.common.paths import ROOT
from backend.markets.energy.db import catalog_snapshot
from backend.markets.energy.units import convert

from . import analysis
from .analysis import Release, add_months
from .data import (
    AmbiguousSteoEdition,
    Catalog,
    InputError,
    opec_report,
    steo_index,
    steo_release,
    steo_world_history,
)

CONFIG = "config/supply_demand.json"
ENDPOINTS = ("overview", "country", "signals", "formulas")
ISO2 = re.compile(r"^[A-Z]{2}$")
LINK = "/supply-demand"


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class NoReportedSupply(ApiError):
    """The selected archived release contains no reported world supply."""


class UnverifiedSteoEdition(ApiError):
    """The selected issue has an unresolved publisher edition at the cutoff."""


def load_config(root=ROOT):
    return json.loads((Path(root) / CONFIG).read_text())


def _as_of(params):
    raw = params.get("as_of")
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        raise ApiError("as_of must be an ISO date or timestamp")
    if len(str(raw)) == 10:  # a date means the end of that day (UTC)
        value = value.replace(hour=23, minute=59, second=59, microsecond=999999)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _month_end_age(period, now):
    y, m = int(period[:4]), int(period[5:7])
    end = date(y + (m == 12), m % 12 + 1, 1)
    return (now.date() - end).days


class Inputs:
    """Everything one request needs, read once."""

    def __init__(self, root, cfg, as_of, *, heavy=False):
        self.root, self.cfg, self.as_of = Path(root), cfg, as_of
        self.warnings = []
        try:
            items, digest = steo_index(root, as_of, all_editions=True)
        except AmbiguousSteoEdition as error:
            raise UnverifiedSteoEdition(str(error), 503)
        except InputError as error:
            raise ApiError(str(error), 503)
        if not items:
            raise ApiError("no STEO release was published by the requested date", 404)
        try:
            raw = steo_release(root, items[-1])
            # Prepared prior values must not bypass an excluded comparison issue.
            if raw["previous_vintage"] and raw["previous_vintage"] not in {
                i["vintage"] for i in items
            }:
                raw["previous_vintage"] = None
                for points in raw["curves"].values():
                    for point in points:
                        point.update(previous=None, previous_status=None)
            self.release = Release(raw)
        except (InputError, OSError, ValueError) as error:
            raise ApiError(f"STEO release unreadable: {error}", 503)
        if self.release.history_end is None:
            raise NoReportedSupply(
                f"STEO {items[-1]['vintage']} holds no reported world supply", 503
            )
        self.world_history, self.steo_history_coverage = steo_world_history(
            root, items, digest
        )
        coverage = self.steo_history_coverage
        if excluded := coverage["excluded_editions"]:
            editions = ", ".join(f"{row['file']} ({row['reason']})" for row in excluded)
            self.warnings.append(
                f"STEO history uses {coverage['included_editions']} of "
                f"{coverage['eligible_editions']} eligible editions. "
                f"Historical comparisons and revision statistics may be incomplete. "
                f"Excluded editions are {editions}."
            )
        self.opec, self.opec_problem = opec_report(root, as_of)
        if self.opec:
            self.warnings.extend(
                f"OPEC MOMR {month} excluded: {reason}."
                for month, reason in self.opec["exclusions"].items()
            )
        self.eia_series, self.eia_values, self.jodi = [], {}, {}
        self.catalog_problem = None
        try:
            catalog = Catalog(root)
        except InputError as error:
            self.catalog_problem = str(error)
            return
        try:
            with catalog_snapshot(root, heavy=heavy):
                self._load_catalog(catalog)
        finally:
            catalog.close()

    def _rates(self, catalog, series, since):
        values = catalog.values([s["id"] for s in series], since, self.as_of)
        for row in series:
            sid = row["id"]
            try:
                values[sid] = {
                    period: (convert(value, row["unit"], "kb/d").value, at)
                    for period, (value, at) in values[sid].items()
                }
            except (ValueError, TypeError):
                self.warnings.append(
                    f"Excluded {row['source_series_id']} with incompatible rate units {row['unit']}."
                )
                values[sid] = {}
        return values

    def _load_catalog(self, catalog):
        th = self.cfg["thresholds"]
        since = add_months(self.release.history_end, -12 * (th["history_years"] + 1))
        self.eia_series = catalog.series(
            "EIA International",
            metric="production",
            products=("total_liquids", "crude_and_condensate"),
        )
        self.eia_values = self._rates(catalog, self.eia_series, since)
        countries = {p["iso2"] for p in self.cfg["steo"]["producers"]}
        jodi = [
            s
            for s in catalog.series("JODI", metric="production", products=("crude",))
            + catalog.series("JODI", metric="exports", products=("crude",))
            if s["country"] in countries
        ]
        values = self._rates(catalog, jodi, add_months(self.release.history_end, -36))
        self.jodi = {(s["metric"], s["country"]): values[s["id"]] for s in jodi}

    def eia(self, definition):
        """(country series, world series id) for an EIA International definition."""
        world_sid = self.cfg["eia_international"]["definitions"][definition]["world"]
        series = [s for s in self.eia_series if s["product"] == definition]
        world = next(
            (s["id"] for s in series if s["source_series_id"] == world_sid), None
        )
        return series, world

    def eia_crude_by_country(self):
        series, _ = self.eia("crude_and_condensate")
        return {
            s["country"]: self.eia_values.get(s["id"]) or {}
            for s in series
            if s["country"]
        }


def freshness(inputs, now):
    th, out = inputs.cfg["thresholds"], []
    r = inputs.release
    age = (now.date() - date.fromisoformat(r.released)).days
    out.append(
        dict(
            id="steo",
            label="EIA STEO",
            latest=r.vintage,
            released=r.released,
            observation=r.history_end,
            age_days=age,
            status="stale" if age > th["steo_stale_days"] else "ok",
            link="/eia/global-balance",
        )
    )
    series, world = inputs.eia("total_liquids")
    wv = inputs.eia_values.get(world) or {}
    if wv:
        latest = max(wv)
        age = _month_end_age(latest, now)
        out.append(
            dict(
                id="eia_international",
                label="EIA International",
                latest=latest,
                observation=latest,
                age_days=age,
                status="stale" if age > th["eia_international_stale_days"] else "ok",
                link="/eia-international",
            )
        )
    else:
        out.append(
            dict(
                id="eia_international",
                label="EIA International",
                status="unavailable",
                detail=inputs.catalog_problem or "world series not stored",
            )
        )
    if inputs.opec:
        rep = inputs.opec["report"]
        age = (now.date() - date.fromisoformat(rep["released"][:10])).days
        out.append(
            dict(
                id="opec",
                label="OPEC MOMR",
                latest=rep["vintage"],
                released=rep["released"],
                age_days=age,
                status="stale" if age > th["opec_stale_days"] else "ok",
                link="/opec",
                detail="; ".join(
                    f.get("error", "") for f in inputs.opec["failures"][:2]
                )
                or None,
            )
        )
    else:
        out.append(
            dict(
                id="opec",
                label="OPEC MOMR",
                status="unavailable",
                detail=inputs.opec_problem,
                link="/opec",
            )
        )
    jodi_latest = max((max(v) for v in inputs.jodi.values() if v), default=None)
    if jodi_latest:
        age = _month_end_age(jodi_latest, now)
        out.append(
            dict(
                id="jodi",
                label="JODI",
                latest=jodi_latest,
                observation=jodi_latest,
                age_days=age,
                status="stale" if age > th["jodi_stale_days"] else "ok",
                link="/jodi",
            )
        )
    else:
        out.append(
            dict(
                id="jodi",
                label="JODI",
                status="unavailable",
                detail=inputs.catalog_problem or "no JODI crude series stored",
            )
        )
    return out


def overview(inputs, now):
    cfg, release = inputs.cfg, inputs.release
    supply_hist = analysis.stitched_world(
        inputs.world_history, cfg["steo"]["world_supply"]
    )
    demand_hist = analysis.stitched_world(
        inputs.world_history, cfg["steo"]["world_demand"]
    )
    supply = analysis.world_summary("supply", release, supply_hist, cfg)
    demand = analysis.world_summary("demand", release, demand_hist, cfg)
    revisions = analysis.revision_stats(inputs.world_history, release, cfg)
    bal = analysis.balance(release, cfg, revisions)
    waterfalls = {
        f"{kind}_{basis}": analysis.waterfall(kind, release, cfg, basis)
        for kind in ("supply", "demand")
        for basis in ("mom", "yoy")
    }
    steo_rows = analysis.steo_countries(release, cfg)
    eia = {}
    for definition, meta in cfg["eia_international"]["definitions"].items():
        series, world = inputs.eia(definition)
        eia[definition] = (
            analysis.eia_international_countries(series, inputs.eia_values, world, cfg)
            if world
            else dict(
                available=False,
                reason=inputs.catalog_problem
                or f"{meta['world']} not in the energy catalog",
            )
        )
        eia[definition]["label"] = meta["label"]
    grp = analysis.groups(release, cfg)
    spare = analysis.spare_capacity(release, cfg)
    momr = (
        analysis.opec_momr(inputs.opec, cfg)
        if inputs.opec
        else dict(available=False, reason=inputs.opec_problem)
    )
    _, world_tl = inputs.eia("total_liquids")
    sig = analysis.signals(cfg, supply, demand, bal, steo_rows, eia, spare, momr)
    warnings = list(inputs.warnings) + grp["warnings"]
    for wf in waterfalls.values():
        warnings += [w for w in wf.get("warnings", []) if w not in warnings]
    if inputs.catalog_problem:
        warnings.append(
            f"Energy catalog unavailable ({inputs.catalog_problem}): EIA International and JODI comparisons are missing."
        )
    if inputs.as_of is not None:
        warnings.append(
            "Point-in-time view: STEO and OPEC editions with evidence of availability by the cutoff are used; EIA International and JODI values "
            "count from when they were recorded locally, which can be later than their publication."
        )
    return dict(
        generated_at=_label(datetime.now(timezone.utc)),
        as_of=_label(now),
        point_in_time=inputs.as_of is not None,
        release=dict(
            vintage=release.vintage,
            released=release.released,
            publication=release.raw.get("publication"),
            history_end=release.history_end,
            source=release.raw.get("source"),
        ),
        reading=analysis.reading(
            supply, demand, bal, waterfalls["supply_mom"], waterfalls["demand_mom"]
        ),
        supply=dict(
            world=supply, regions=analysis.blocks(release, cfg, "supply"), groups=grp
        ),
        demand=dict(world=demand, blocs=analysis.blocks(release, cfg, "demand")),
        balance=bal,
        waterfalls=waterfalls,
        contributions=dict(
            steo=dict(
                available=bool(steo_rows),
                rows=steo_rows,
                period=release.history_end,
                label="EIA STEO · total liquids",
                note="Countries itemized in STEO tables 3b-3c; contributions are "
                "shares of the STEO world change in the same release.",
            ),
            eia_international=eia,
        ),
        opec=dict(
            groups=grp,
            spare_capacity=spare,
            momr=momr,
            exports=analysis.production_vs_exports(inputs.jodi, cfg),
            exports_note="JODI crude exports are what the reporter declares leaving the country. Exports below production "
            "reflect domestic refining, power burn and stock changes; they are a different quantity, and a "
            "production change does not imply an equal export change in the same month.",
        ),
        agreement=dict(
            world_supply=analysis.world_supply_agreement(
                release, cfg, inputs.eia_values.get(world_tl) or {}
            ),
            world_demand=analysis.world_demand_agreement(release, cfg, inputs.opec),
            crude=analysis.crude_agreement(
                cfg, release, inputs.eia_crude_by_country(), inputs.jodi, inputs.opec
            ),
            definitions=cfg["comparisons"]["crude_sources"],
            not_compared=cfg["comparisons"]["not_compared"],
        ),
        signals=sig,
        sources=freshness(inputs, now),
        steo_history_coverage=inputs.steo_history_coverage,
        warnings=warnings,
        caveat=analysis.CAVEAT,
    )


def country(inputs, iso2):
    cfg, release = inputs.cfg, inputs.release
    producer = next((p for p in cfg["steo"]["producers"] if p["iso2"] == iso2), None)
    eia_ids = {s["product"]: s for s in inputs.eia_series if s["country"] == iso2}
    if producer is None and not eia_ids:
        raise ApiError(f"no supply data for country {iso2}", 404)
    start = add_months(release.history_end, -36)

    def steo(code):
        if not code or not release.has(code):
            return None
        return [
            dict(
                period=p,
                value=round(v["value"], 1),
                status=v["status"],
            )
            for p, v in sorted(release.points[code].items())
            if p >= start
        ]

    def catalog(values):
        return [
            dict(period=p, value=round(v[0], 1))
            for p, v in sorted(values.items())
            if p >= start
        ]

    demand_code = None
    for part in cfg["steo"]["demand_components"]["parts"]:
        for item in (part, part.get("split") or {}):
            if item.get("id", "").upper() == iso2 and len(item["id"]) == 2:
                demand_code = item["code"]
    series = []
    if producer:
        series.append(
            dict(
                id="steo_liquids",
                label="EIA STEO · total liquids",
                points=steo(producer["liquids"]),
            )
        )
        series.append(
            dict(
                id="steo_crude",
                label="EIA STEO · crude",
                points=steo(producer.get("crude")),
            )
        )
    for product, label in (
        ("total_liquids", "EIA International · total liquids"),
        ("crude_and_condensate", "EIA International · crude + condensate"),
    ):
        s = eia_ids.get(product)
        series.append(
            dict(
                id=f"eia_{product}",
                label=label,
                points=catalog(inputs.eia_values.get(s["id"]) or {}) if s else None,
            )
        )
    series.append(
        dict(
            id="jodi_production",
            label="JODI · crude production",
            points=catalog(inputs.jodi.get(("production", iso2)) or {}) or None,
        )
    )
    series.append(
        dict(
            id="jodi_exports",
            label="JODI · crude exports",
            points=catalog(inputs.jodi.get(("exports", iso2)) or {}) or None,
        )
    )
    if inputs.opec and producer and producer.get("momr"):
        for basis in ("secondary", "direct"):
            pts = [
                dict(period=r["period"], value=r["value"])
                for r in inputs.opec["report"].get("production", [])
                if r["country"] == producer["momr"]
                and r["basis"] == basis
                and r.get("quantity") == "crude_production"
                and r.get("value") is not None
            ]
            series.append(
                dict(
                    id=f"opec_{basis}",
                    label=f"OPEC MOMR {inputs.opec['report']['vintage']} · {basis}",
                    points=sorted(pts, key=lambda p: p["period"]) or None,
                )
            )
    series.append(
        dict(id="steo_demand", label="EIA STEO · consumption", points=steo(demand_code))
    )
    steo_row = next(
        (r for r in analysis.steo_countries(release, cfg) if r["iso2"] == iso2), None
    )
    return dict(
        iso2=iso2,
        name=producer["name"] if producer else iso2,
        opec=producer["opec"] if producer else None,
        opecplus=producer.get("opecplus") if producer else None,
        region=producer["region"] if producer else None,
        release=release.vintage,
        contribution=steo_row,
        unit="kb/d",
        series=[s for s in series if s["points"]],
        definitions=cfg["comparisons"]["crude_sources"],
        note="Each line is one source with its own definition and vintage; lines are never joined or averaged.",
    )


def signals(inputs, now):
    """Compact summary for Market Pulse."""
    return project_signals(overview(inputs, now), inputs.cfg)


def project_signals(full, cfg):
    bal, s, d = full["balance"], full["supply"]["world"], full["demand"]["world"]
    return dict(
        as_of=full["as_of"],
        link=LINK,
        release=full["release"],
        direction=full["reading"]["direction"],
        state=full["reading"]["state"],
        text=full["reading"]["text"],
        balance=dict(
            avg3=bal.get("avg3"),
            prior_avg3=bal.get("prior_avg3"),
            change=bal.get("change"),
            uncertainty=bal.get("uncertainty_avg3"),
            period=bal.get("period"),
        )
        if bal.get("available")
        else None,
        supply=dict(
            period=s.get("period"),
            value=s.get("value"),
            mom=s.get("mom"),
            yoy=s.get("yoy"),
        )
        if s.get("available")
        else None,
        demand=dict(
            period=d.get("period"),
            value=d.get("value"),
            mom=d.get("mom"),
            yoy=d.get("yoy"),
            seasonal_deviation=d["seasonal"]["deviation"],
        )
        if d.get("available")
        else None,
        signals=[x for x in full["signals"] if x["tier"] != "low"][:8],
        sources=full["sources"],
        steo_history_coverage=full["steo_history_coverage"],
        warnings=full["warnings"],
        caveat=full["caveat"],
        methodology=analysis.methodology(cfg["thresholds"]),
    )


def formulas(cfg):
    return dict(
        thresholds=cfg["thresholds"],
        caveat=analysis.CAVEAT,
        documentation="docs/oil-research.md",
        score="score = 100 × min(|change| / magnitude_scale_kbd, 1) × (percentile / 100); a missing percentile counts as 50",
        tiers=dict(
            high=cfg["thresholds"]["tier_high"], medium=cfg["thresholds"]["tier_medium"]
        ),
        not_compared=cfg["comparisons"]["not_compared"],
        methodology=analysis.methodology(cfg["thresholds"]),
    )


def _label(dt):
    return (
        dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def handle(endpoint, params, root=ROOT):
    """One API request; it reads one committed snapshot of the energy catalog (fundamentals.duckdb)."""
    with catalog_snapshot(root):
        return _handle(endpoint, params, root)


def _handle(endpoint, params, root=ROOT):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"supply-demand endpoint not found: {endpoint}", 404)
    cfg = load_config(root)
    if endpoint == "formulas":
        return formulas(cfg)
    as_of = _as_of(params)
    now = as_of or datetime.now(timezone.utc)
    if endpoint == "country":
        iso2 = str(params.get("country") or "").upper()
        if not ISO2.match(iso2):
            raise ApiError("country must be an ISO 3166 alpha-2 code")
    inputs = Inputs(root, cfg, as_of)
    if endpoint == "overview":
        return overview(inputs, now)
    if endpoint == "signals":
        return signals(inputs, now)
    return country(inputs, iso2)


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "overview"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        if not isinstance(params, dict):
            raise json.JSONDecodeError("not an object", "", 0)
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, default=str))


if __name__ == "__main__":
    main(sys.argv)
