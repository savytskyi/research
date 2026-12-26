"""JSON API for the Inventory Intelligence screen and the Market Pulse adapter.

frontend/server/research/inventoryIntel.ts runs ``python -m backend.analytics.inventory_intel.api <endpoint> '<json params>'`` and relays the one
envelope printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.
Everything is computed from stored observations at request time; nothing is written except rebuildable STEO
extraction caches under data/derived/inventory_intel/ and state/inventory_intel/.

Endpoints: overview, seasonal (metric, window, year), signals (compact, for Market Pulse), formulas,
jodi_basket (product, window, end: the fixed-country JODI basket on Market Pulse),
us_detail (US petroleum inventory detail charts on Market Pulse),
wti_big_four (WTI spot vs Big Four inventories scatter on Market Pulse),
china_balance (China crude imports, production, refinery processing and the implied stock change model residual).
regional_products (US / Singapore / ARA weekly product inventories by category on Market Pulse).
eu_crude (EU-27 crude oil inventories from Eurostat member-state stocks, seasonal; every window in one response).
eu_crude_breakdown (EU-27 crude: commercial vs EU emergency stocks, changes, reconciliation and reading).
regional_crude (US, EU-27, Japan and China crude stocks against their own seasonal history; never summed).
build_draw (inventory build/draw seasonality on /seasonality: the dataset index, or one dataset with dataset=<id>).
global_stocks (EIA STEO world implied stock change split into observed OECD stocks and the unobserved residual).
Common parameters: as_of (ISO date or instant: point-in-time view), window (seasonal years, 5 | 10 | 15).
"""

from dataclasses import replace
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys

from backend.markets.energy import inventories
from backend.markets.pricing.spot_prices import spot_values

from . import (
    analysis,
    build_draw,
    china_balance,
    eu_crude,
    eu_crude_breakdown,
    global_stocks,
    regional_crude,
    regional_products,
    us_detail,
    wti_big_four,
)
from .data import (
    Catalog,
    CatalogUnavailable,
    Events,
    Obs,
    catalog_snapshot,
    steo_series,
    weekly_series,
)
from .seasonal import SeasonalSeries
from backend.common.paths import ROOT

CONFIG = "config/inventory_intel.json"
ENDPOINTS = (
    "overview",
    "seasonal",
    "signals",
    "formulas",
    "jodi_basket",
    "us_detail",
    "wti_big_four",
    "china_balance",
    "regional_products",
    "eu_crude",
    "eu_crude_breakdown",
    "regional_crude",
    "build_draw",
    "global_stocks",
)
TOTAL_CRUDE = "total_crude"


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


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


def _window(params, cfg):
    raw = params.get("window")
    if raw in (None, ""):
        return cfg["seasonal"]["default_window"]
    try:
        value = int(raw)
    except ValueError:
        raise ApiError("window must be an integer")
    if value not in cfg["seasonal"]["windows"]:
        raise ApiError(
            f"window must be one of {', '.join(map(str, cfg['seasonal']['windows']))}"
        )
    return value


def _weekly_unit(spec):
    if spec.get("unit_kind") == "percent":
        return "%"
    if spec.get("unit_kind") == "rate":
        return "kb/d"
    return "days" if spec.get("group") == "cover" else "kb"


class Inputs:
    """Series loaded once per request, from one catalog snapshot."""

    def __init__(self, root, cfg, as_of, *, provenance="reconstructed"):
        self.root, self.cfg, self.as_of = Path(root), cfg, as_of
        self.events = Events(root)
        try:
            self.catalog = Catalog(root, provenance=provenance)
        except CatalogUnavailable as error:
            raise ApiError(f"energy catalog unavailable: {error}", 503)
        self.cache, self.problems, self.series_cache = {}, {}, {}

    def close(self):
        self.catalog.close()

    def series(self, source, sid):
        key = (source, sid)
        if key not in self.series_cache:
            self.series_cache[key] = self.catalog.series(
                source, sid, self.events, self.as_of
            )
        return self.series_cache[key]

    def metric(self, metric):
        key = metric["id"]
        if key not in self.cache:
            if metric["source"] == "STEO":
                data, problem = steo_series(
                    self.root, metric["steo_series"], self.as_of
                )
            else:
                data = self.series(metric["source"], metric["source_series_id"])
                target = _weekly_unit(metric)
                data = weekly_series(data, target)
                problem = (
                    None
                    if data
                    else f"weekly series {metric['source_series_id']} missing or incompatible with {target}"
                )
            if data and (breaks := metric.get("definition_breaks")):
                data = replace(data, breaks=data.breaks + [dict(b) for b in breaks])
            self.cache[key], self.problems[key] = data, problem
        return self.cache[key]

    def regional(self, sid, source="EIA"):
        """One regional-products series; EIA shares the us_detail cache, other sources carry their published_at."""
        if source == "EIA":
            return self.eia(f"us_detail:{sid}", sid)
        key = f"regional:{source}:{sid}"
        if key not in self.cache:
            self.cache[key] = self.catalog.series(
                source, sid, self.events, self.as_of, release_from_metadata=True
            )
        return self.cache[key]

    def eia(self, key, sid, target=None):
        if key not in self.cache:
            data = self.series("EIA", sid)
            self.cache[key] = weekly_series(data, target) if target else data
        return self.cache[key]


def _metric_by_id(cfg, mid):
    for m in cfg["metrics"]:
        if m["id"] == mid:
            return m
    raise ApiError(f"unknown metric: {mid}", 404)


def overview(inputs, window, now, *, include_cover=True):
    cfg = inputs.cfg
    by_id, surprise = {}, []
    metrics = [m for m in cfg["metrics"] if include_cover or m["group"] != "cover"]
    for metric in metrics:
        data = inputs.metric(metric)
        if data is None:
            by_id[metric["id"]] = dict(
                id=metric["id"],
                label=metric["label"],
                group=metric["group"],
                scope=metric["scope"],
                why=metric["why"],
                link=metric.get("link"),
                available=False,
                reason=inputs.problems.get(metric["id"]),
            )
            continue
        by_id[metric["id"]] = analysis.metric_summary(metric, data, cfg, window, now)
        table = analysis.surprises(
            metric,
            data,
            cfg,
            inputs.events,
            window,
            as_of=inputs.as_of,
            strict=inputs.catalog.provenance == "strict",
        )
        if table:
            surprise.append(table)
    flows = {}
    for flow in cfg["flows"]:
        data = inputs.eia(flow["id"], flow["source_series_id"], _weekly_unit(flow))
        flows[flow["id"]] = (
            analysis.flow_summary(flow, data, cfg, window, now)
            if data
            else dict(
                id=flow["id"],
                label=flow["label"],
                available=False,
                reason=f"series {flow['source_series_id']} not in the energy catalog",
            )
        )
    imports, exports = flows.get("imports"), flows.get("exports")
    if (
        imports
        and exports
        and imports.get("available")
        and exports.get("available")
        and imports["period"] == exports["period"]
    ):
        flows["net_imports"] = dict(
            id="net_imports",
            label="Net crude imports (imports − exports)",
            available=True,
            unit=imports["unit"],
            period=imports["period"],
            value=imports["value"] - exports["value"],
            change=imports["change"] - exports["change"]
            if imports["change"] is not None and exports["change"] is not None
            else None,
            avg4=imports["avg4"] - exports["avg4"]
            if imports["avg4"] is not None and exports["avg4"] is not None
            else None,
            effect="Derived from the two series above for the same week; positive adds to US crude stocks.",
            link="/eia/imports",
            derived=True,
        )
    series = {k: inputs.cache.get(k) for k in ("crude", "spr")}
    series.update(
        {
            k: inputs.cache.get(k)
            for k in cfg["crude_balance"]["inflows"] + cfg["crude_balance"]["outflows"]
        }
    )
    series[TOTAL_CRUDE] = inputs.eia(
        TOTAL_CRUDE, cfg["crude_balance"]["total_stocks_series_id"], "kb"
    )
    th = cfg["thresholds"]
    notes = analysis.interpretation(by_id, flows, th)
    tight = analysis.tightness(by_id, th)
    later = {
        k: m["vintage"].get("later_vintage")
        for k, m in by_id.items()
        if m.get("available") and m["vintage"].get("later_vintage")
    }
    quality = []
    if inputs.as_of and later:
        quality.append(
            "Reconstructed view: some periods were first captured after the requested date, so their earliest stored "
            f"value is used ({', '.join(f'{k}: {v}' for k, v in later.items())}). Values may include later revisions."
        )
    for key, item in inputs.cache.items():
        if item and item.vintage.get("excluded"):
            quality.append(
                f"{key}: {item.vintage['excluded']} observations excluded because availability was unverified at the cutoff."
            )
    for m in by_id.values():
        for b in m.get("breaks") or []:
            quality.append(
                f"{m['label']}: definition break at {b['period']} ({b['reason']}); earlier history is excluded."
            )
    if not any(t["consensus_recorded"] for t in surprise):
        quality.append(
            "No analyst consensus is recorded in the events database for these WPSR releases; surprise tables show "
            "change vs the previous week and a labelled model baseline instead."
        )
    if not inputs.events.available:
        quality.append(
            "Events database unavailable: WPSR release times follow the publication rule; no consensus or first-release values."
        )
    return dict(
        generated_at=analysis.as_of_label(datetime.now(timezone.utc)),
        as_of=analysis.as_of_label(now),
        point_in_time=inputs.as_of is not None,
        provenance=inputs.catalog.provenance if inputs.as_of else "current",
        window=window,
        windows=cfg["seasonal"]["windows"],
        metrics=[by_id[m["id"]] for m in metrics],
        unavailable=cfg.get("unavailable", []),
        surprises=surprise,
        interpretation=notes,
        tightness=tight,
        flows=list(flows.values()),
        crude_balance=analysis.crude_balance(series, cfg),
        quality=quality,
    )


def _seasonal_metric(cfg, mid):
    """A stock metric, or a weekly EIA flow (refinery utilization, imports, ...) for its seasonal chart only."""
    for flow in cfg["flows"]:
        if flow["id"] == mid:
            return dict(flow, source="EIA", scope=flow["label"])
    return _metric_by_id(cfg, mid)


def seasonal(inputs, metric_id, window, year):
    cfg = inputs.cfg
    metric = _seasonal_metric(cfg, metric_id)
    data = inputs.metric(metric)
    if data is None or not data.points:
        raise ApiError(inputs.problems.get(metric_id) or "no stored observations", 404)
    s = analysis.seasonal(data, cfg)
    latest_year = s.dates[-1].year
    first_year = s.dates[0].year
    if year is None:
        year = latest_year
    if not first_year < year <= latest_year:
        raise ApiError(f"year must be within {first_year + 1}..{latest_year}")
    rows, short = s.chart(year, window, cfg["seasonal"]["quantile_min_years"])
    return dict(
        metric=metric_id,
        label=metric["label"],
        scope=metric["scope"],
        unit=data.unit,
        frequency=data.frequency,
        year=year,
        window=window,
        windows=cfg["seasonal"]["windows"],
        years=list(range(year - window, year)),
        years_available=list(range(first_year + 1, latest_year + 1)),
        quantiles=window >= cfg["seasonal"]["quantile_min_years"],
        slots_without_full_history=short,
        excluded_before=s.excluded_before,
        history_start=s.dates[0].isoformat(),
        latest=s.dates[-1].isoformat(),
        alignment=(
            "Each week is matched to the week ending nearest the same calendar date in each prior year "
            f"(± {cfg['seasonal']['align_tolerance_days']} days)."
            if data.frequency == "weekly"
            else "Each month is compared with the same calendar month."
        ),
        bands=(
            "Bands use the same period in each of the prior years only; a slot without all "
            f"{window} years shows no band."
        ),
        source_url=data.source_url,
        series_key=data.key,
        vintage=data.vintage,
        rows=rows,
    )


def signals(inputs, window, now):
    """Compact derived signals for Market Pulse and other consumers."""
    full = overview(inputs, window, now, include_cover=False)
    return project_signals(full, inputs.cfg)


def project_signals(full, cfg):
    t = full["tightness"]
    metrics = [m for m in full["metrics"] if m["group"] != "cover"]
    latest = max(
        (
            m["latest"]["period"]
            for m in metrics
            if m.get("available") and m["frequency"] == "weekly"
        ),
        default=None,
    )
    return dict(
        as_of=full["as_of"],
        latest_weekly_period=latest,
        outcome=t["outcome"],
        explanation=t["explanation"],
        weights=t["weights"],
        counts=t["counts"],
        caveat=t["caveat"],
        link="/inventories",
        methodology=analysis.methodology(cfg["thresholds"]),
        signals=[s for s in t["signals"] if s["direction"] != "unknown"],
        notes=[
            n for n in full["interpretation"] if n["severity"] in ("high", "medium")
        ],
        metrics=[
            dict(
                id=m["id"],
                label=m["label"],
                period=m["latest"]["period"],
                change=m["change"],
                unit=m["unit"],
                classification=m["classification"],
                freshness=m["freshness"]["status"],
            )
            for m in metrics
            if m.get("available")
        ],
    )


def jodi_basket(rows, cfg, product, window, end):
    """Fixed-country JODI basket (energy/inventories.py) with monthly seasonal comparisons of levels and changes.

    The comparison years are the `window` years before the end month's year. Every one of them lies inside the basket
    period, so the current year and the seasonal history share the same countries."""
    try:
        basket = inventories.jodi_basket(rows, product, window, end)
    except ValueError as error:
        raise ApiError(str(error))
    basket.update(
        windows=cfg["seasonal"]["windows"],
        source_url="https://www.jodidata.org/oil/database/data-downloads.aspx",
        scope=(
            "Sum of country-reported JODI end-month closing stocks for a fixed set of reporting countries. "
            "Ownership is not split: depending on the country, it can include government, agency, industry "
            "and refinery stocks. It is not a world total."
        ),
    )
    if not basket["available"]:
        return dict(basket, level=None, change=None, latest=None)
    qmin = cfg["seasonal"]["quantile_min_years"]
    year = int(basket["end"][:4])
    level = SeasonalSeries(
        [Obs(f"{t['period']}-01", t["value"], None) for t in basket["totals"]],
        "monthly",
    )
    changes = [
        Obs(f"{t['period']}-01", t["value"] - prev["value"], None)
        for prev, t in zip(basket["totals"], basket["totals"][1:])
    ]
    change = SeasonalSeries(changes, "monthly")
    level_rows, level_short = level.chart(year, window, qmin)
    change_rows, change_short = change.chart(year, window, qmin)
    last = date.fromisoformat(f"{basket['end']}-01")
    value = basket["totals"][-1]["value"]
    delta = changes[-1].value
    seasonal = level.seasonal_level(last, value, window)
    norm = level.seasonal_change(
        last, delta, window, cfg["seasonal"]["change_sample_min"]["monthly"]
    )
    return dict(
        basket,
        year=year,
        years=list(range(year - window, year)),
        quantiles=window >= qmin,
        level=dict(rows=level_rows, slots_without_full_history=level_short),
        change=dict(rows=change_rows, slots_without_full_history=change_short),
        latest=dict(
            period=basket["end"],
            value=value,
            change=delta,
            seasonal_average=seasonal.get("average"),
            deviation=seasonal.get("deviation"),
            minimum=seasonal.get("minimum"),
            maximum=seasonal.get("maximum"),
            change_norm=norm.get("norm"),
            change_deviation=norm.get("deviation"),
        ),
    )


def jodi_vintages(root, product, window, end):
    """Verified point-in-time baskets (jodi/vintages.py) for the default crude basket; None for other selections.

    Each vintage is the basket as published in one captured set of source files, so its countries and values can differ
    from today's revised basket. The file is rebuilt by the slow sync tier; a missing file means no vintages yet."""
    from backend.collectors.jodi import vintages

    if (product, window, end) != (vintages.PRODUCT, vintages.WINDOW, None):
        return None
    path = Path(root) / vintages.OUTPUT
    if not path.exists():
        return dict(
            available=False,
            reason="No JODI vintage index has been built (python -m backend.collectors.jodi.vintages).",
            vintages=[],
            unverified_releases=[],
            earliest_verified=None,
        )
    data = json.loads(path.read_text())
    return dict(
        available=True,
        built_at=data["built_at"],
        earliest_verified=data["earliest_verified"],
        policy=data["policy"],
        vintages=data["vintages"],
        unverified_releases=data["unverified_releases"],
    )


def formulas(cfg):
    return dict(
        seasonal=cfg["seasonal"],
        thresholds=cfg["thresholds"],
        tightness_rule=analysis.tightness({}, cfg["thresholds"])["rule"],
        caveat=analysis.CAVEAT,
        documentation="docs/oil-research.md",
        methodology=analysis.methodology(cfg["thresholds"]),
    )


def handle(endpoint, params, root=ROOT):
    """One API request; it reads one committed snapshot of the energy catalog (fundamentals.duckdb)."""
    if endpoint == "global_stocks":
        return _handle(endpoint, params, root)  # Reads only the STEO publication.
    with catalog_snapshot(root):
        return _handle(endpoint, params, root)


def _handle(endpoint, params, root=ROOT):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"inventory endpoint not found: {endpoint}", 404)
    cfg = load_config(root)
    if endpoint == "formulas":
        return formulas(cfg)
    as_of = _as_of(params)
    provenance = params.get("provenance", "reconstructed")
    if provenance not in ("strict", "reconstructed"):
        raise ApiError("provenance must be strict or reconstructed")
    if provenance == "strict" and as_of is None:
        raise ApiError("strict provenance requires an as_of cutoff")
    if endpoint == "jodi_basket" and as_of is not None:
        raise ApiError(
            "Use the dated JODI vintage entries for historical basket values"
        )
    if endpoint == "china_balance" and as_of is not None and provenance == "strict":
        raise ApiError(
            "Strict China balance requires matching original GACC, NBS and JODI releases",
            422,
        )
    if endpoint == "wti_big_four" and as_of is not None:
        raise ApiError(
            "wti_big_four has no as_of view: every month is already matched point in time"
        )
    if endpoint in ("eu_crude", "eu_crude_breakdown"):
        # Reads the stored Eurostat member-state snapshots, not the energy catalog. Eurostat keeps only the latest dataset
        # version and publishes no per-observation release times, so there is no point-in-time view.
        if as_of is not None:
            raise ApiError(
                f"{endpoint} has no as_of view: Eurostat publishes no release times or vintages for these stocks"
            )
        try:
            result = (
                eu_crude.build(root, cfg)
                if endpoint == "eu_crude"
                else eu_crude_breakdown.build_breakdown(root, cfg)
            )
        except eu_crude.InputError as error:
            raise ApiError(str(error), 503)
        return dict(
            result,
            as_of=analysis.as_of_label(datetime.now(timezone.utc)),
            point_in_time=False,
        )
    if endpoint == "regional_crude":
        # Mixes stores without a common release history (Eurostat, METI, ANRE keep no vintages): no point-in-time view.
        if as_of is not None:
            raise ApiError(
                "regional_crude has no as_of view: Eurostat, METI and ANRE values are stored without vintages"
            )
        inputs = Inputs(root, cfg, None)
        try:
            result = regional_crude.build(root, cfg, inputs)
        except (regional_crude.InputError, eu_crude.InputError) as error:
            raise ApiError(str(error), 503)
        finally:
            inputs.close()
        return dict(
            result,
            as_of=analysis.as_of_label(datetime.now(timezone.utc)),
            point_in_time=False,
        )
    if endpoint == "build_draw":
        # Current values only: JODI and Eurostat are stored without vintages, so there is no as_of view.
        if as_of is not None:
            raise ApiError("build_draw has no as_of view")
        dataset_id = params.get("dataset") or None
        inputs = Inputs(root, cfg, None)
        try:
            if dataset_id is None:
                result = build_draw.build_index(root, cfg, inputs)
            else:
                try:
                    result = build_draw.build_dataset(
                        root, cfg, inputs, dataset_id, datetime.now(timezone.utc).date()
                    )
                except KeyError:
                    raise ApiError(f"unknown or unsupported dataset: {dataset_id}", 404)
        except (build_draw.InputError, eu_crude.InputError) as error:
            raise ApiError(str(error), 503)
        finally:
            inputs.close()
        return dict(result, as_of=analysis.as_of_label(datetime.now(timezone.utc)))
    if endpoint == "global_stocks":
        # Reads the STEO archive only; as_of selects the releases published by then.
        try:
            result = global_stocks.build(root, as_of)
        except global_stocks.InputError as error:
            raise ApiError(str(error), 503)
        return dict(
            result, as_of=analysis.as_of_label(as_of or datetime.now(timezone.utc))
        )
    if endpoint == "china_balance":
        # Reads the collectors' clean files, not the energy catalog: they keep GACC posting dates, NBS release dates
        # and the combined January–February periods.
        try:
            result = china_balance.load(root, cfg["china_balance"], as_of)
        except china_balance.InputError as error:
            raise ApiError(str(error), 503)
        return dict(
            result, as_of=analysis.as_of_label(as_of or datetime.now(timezone.utc))
        )
    now = as_of or datetime.now(timezone.utc)
    window = _window(params, cfg)
    inputs = Inputs(root, cfg, as_of, provenance=provenance)
    try:
        if endpoint == "overview":
            return overview(inputs, window, now)
        if endpoint == "signals":
            return signals(inputs, window, now)
        if endpoint == "us_detail":
            result = us_detail.build(
                lambda sid: inputs.eia(f"us_detail:{sid}", sid), cfg
            )
            return dict(
                result,
                as_of=analysis.as_of_label(now),
                point_in_time=inputs.as_of is not None,
            )
        if endpoint == "regional_products":
            result = regional_products.build(inputs.regional, cfg, now.date())
            return dict(
                result,
                as_of=analysis.as_of_label(now),
                point_in_time=inputs.as_of is not None,
            )
        if endpoint == "wti_big_four":
            result = wti_big_four.build(
                lambda sid: weekly_series(inputs.eia(f"us_detail:{sid}", sid), "kb"),
                spot_values(root, "wti_daily"),
                cfg,
                release_recorded=lambda period: period[:10] in inputs.events.release,
            )
            return dict(result, as_of=analysis.as_of_label(now))
        if endpoint == "jodi_basket":
            product = params.get("product") or "crude"
            end = params.get("end") or None
            if product not in inventories.BASKET_PRODUCTS:
                raise ApiError(
                    f"product must be one of {', '.join(inventories.BASKET_PRODUCTS)}"
                )
            rows = inputs.catalog.jodi_stocks(
                inventories.BASKET_PRODUCTS[product]["codes"]
            )
            return dict(
                jodi_basket(rows, cfg, product, window, end),
                vintages=jodi_vintages(root, product, window, end),
            )
        year = params.get("year")
        try:
            year = int(year) if year not in (None, "") else None
        except ValueError:
            raise ApiError("year must be an integer")
        return seasonal(inputs, params.get("metric") or "crude", window, year)
    finally:
        inputs.close()


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "overview"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, default=str))


if __name__ == "__main__":
    main(sys.argv)
