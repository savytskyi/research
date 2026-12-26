"""JSON API for the Market Structure & Spread Intelligence screen and the Market Pulse adapter.

frontend/server/research/marketStructure.ts runs ``python -m backend.analytics.market_structure.api <endpoint> '<json params>'`` and relays the one
envelope printed here: {"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.
Everything is computed at request time from published pricing artifacts and the fundamentals engines; nothing is written.

Endpoints: overview, spread (id, basis), signals (compact, for Market Pulse), definitions, calendar (WTI and Brent
M1 − M2/M6/M12 IBKR historical daily bar-close spreads, pricing/build.py BAR_SPREADS).
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from . import analysis, stats
from .data import (
    Pricing,
    PricingUnavailable,
    WeeklyHistory,
    inventory_overview,
    supply_demand_signals,
)
from backend.common.paths import ROOT
from backend.markets.instruments import FUTURES

CONFIG = "config/market_structure.json"
ENDPOINTS = ("overview", "spread", "signals", "definitions", "calendar")
BASES = ("listed", "spot", "archival")


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_config(root=ROOT):
    config = json.loads((Path(root) / CONFIG).read_text())
    for product, presentation in config["contracts"].items():
        spec = FUTURES.get(product)
        if spec:
            presentation.update(
                size=spec.multiplier,
                size_unit=spec.quote_unit.rsplit("/", 1)[-1] + "s",
                quote=spec.quote_unit,
                tick=spec.tick_size,
            )
    return config


class Inputs:
    def __init__(self, root, cfg, now):
        self.root, self.cfg, self.now = Path(root), cfg, now
        try:
            self.pricing = Pricing(root)
        except PricingUnavailable as error:
            raise ApiError(str(error), 503)
        self.dashboard = self.pricing.contracts()
        self.series = {}
        for spread in cfg["spreads"]:
            self.series[spread["id"]] = [
                analysis.load_series(self.pricing, self.dashboard, spread, item)
                for item in spread["bases"]
            ]

    def reference(self, spread):
        ref = spread.get("reference")
        if not ref:
            return None
        found = next((s for s in self.series[spread["id"]] if s.ref == ref), None)
        if found:
            return found
        return analysis.load_series(
            self.pricing, self.dashboard, spread, dict(basis="archival", ref=ref)
        )

    def rows(self):
        today = self.now.date()
        out = {}
        for spread in self.cfg["spreads"]:
            reference = self.reference(spread)
            out[spread["id"]] = [
                analysis.spread_stats(
                    spread, s, reference, self.dashboard, self.cfg, today, self.now
                )
                for s in self.series[spread["id"]]
            ]
        return out


def _spread_meta(spread):
    return {
        k: spread.get(k)
        for k in ("id", "label", "group", "unit", "meaning", "gap", "lot", "reference")
    }


def overview(
    root, cfg, now, *, inputs=None, fundamentals=None, history=None, memo=None
):
    inputs = inputs if inputs is not None else Inputs(root, cfg, now)
    rows = inputs.rows()
    curve = analysis.curve_view(inputs.dashboard, cfg, now)
    interp = analysis.interpretation(rows, curve, cfg)
    spot = inputs.pricing.series("wti_spot")
    check = analysis.spot_check(spot[1] if spot else None, inputs.dashboard)
    if check:
        interp["notes"].append(check)
    problems = []
    if fundamentals is None:
        fundamentals = (inventory_overview(root), supply_demand_signals(root))
    (inventory, inventory_problem), (sd, supply_problem) = fundamentals
    problems.extend(
        problem for problem in (inventory_problem, supply_problem) if problem
    )
    history = history if history is not None else WeeklyHistory(root)
    if history.problem:
        problems.append(history.problem)
    try:
        matrix = analysis.comparisons(
            cfg,
            rows,
            inputs.series,
            inventory,
            sd,
            history,
            now.date(),
            spot_warning=check["text"] if check else None,
            memo=memo,
        )
    finally:
        history.close()
    spreads = []
    for spread in cfg["spreads"]:
        primary = analysis.primary(rows[spread["id"]])
        spreads.append(
            dict(
                **_spread_meta(spread),
                primary=primary["basis"] if primary else None,
                rows=rows[spread["id"]],
            )
        )
    sources = [
        dict(
            id="contracts",
            label="Listed futures (IBKR via contract dashboard)",
            status=curve.get("status") or "unavailable",
            latest=(inputs.dashboard or {}).get("latest", {})
            and inputs.dashboard["latest"]["trading_date"],
            detail=curve.get("limitation"),
            link="/pricing",
        ),
        dict(
            id="eia_spot",
            label="EIA spot prices",
            status=_spot_status(rows),
            latest=_latest(rows, "spot"),
            detail=None,
            link="/pricing",
        ),
        dict(
            id="eia_archival",
            label="EIA archival futures ranks",
            status="archival",
            latest=inputs.pricing.index.get("archivalCutoff"),
            detail="Discontinued by EIA; used for historical distributions only.",
            link="/pricing",
        ),
    ]
    return dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        as_of=now.isoformat(),
        spreads=spreads,
        curve=curve,
        interpretation=interp,
        matrix=matrix,
        matrix_summary=analysis.matrix_summary(matrix),
        sources=sources,
        problems=problems,
        gaps=analysis.coverage_gaps(cfg, rows, curve, bar_entries(inputs.pricing)),
        caveat=analysis.CAVEAT,
        contracts=cfg["contracts"],
        documentation="docs/oil-research.md",
    )


def bar_entries(pricing):
    """Index entries (no points) of the published bar-close calendar spreads, in BAR_SPREADS order; missing ones skipped."""
    from backend.markets.pricing.build import BAR_SPREADS, bar_series_id

    return [
        pricing.entries[sid]
        for sid in (bar_series_id(p, n) for p, n in BAR_SPREADS)
        if sid in pricing.entries
    ]


BAR_FIELDS = (
    "date",
    "value",
    "legs",
    "localSymbols",
    "conIds",
    "expirations",
    "roll",
    "rolledFrom",
    "reason",
)


def calendar(root):
    """WTI (CL) and Brent (NYMEX BZ) M1 − M2/M6/M12 from IBKR historical daily TRADES closes, as published by pricing/build.py.
    Each series keeps its own sessions: nothing is filled, interpolated, aligned or joined with settlements or ICE Brent.
    A series that is not published or has no proven session is listed with its reason."""
    from backend.markets.pricing.build import BAR_SPREADS, bar_series_id

    pricing = Pricing(root)
    series = []
    for product, far in BAR_SPREADS:
        sid = bar_series_id(product, far)
        payload = pricing.payload(sid)
        if not payload:
            series.append(
                dict(
                    id=sid,
                    product=product,
                    ranks=far,
                    label=f"{product}1 − {product}{far}",
                    status="unavailable",
                    firstDate=None,
                    latestDate=None,
                    sessions=0,
                    reason=f"{sid} is not published in data/derived/pricing",
                    note=None,
                    points=[],
                )
            )
            continue
        points = [
            {k: p.get(k) for k in BAR_FIELDS}
            | {"m1": p.get("m1"), "far": p.get(f"m{far}")}
            for p in payload["points"]
        ]
        series.append(
            dict(
                id=sid,
                product=product,
                ranks=far,
                label=f"{product}1 − {product}{far}",
                status=payload.get("status"),
                firstDate=payload.get("firstDate"),
                latestDate=payload.get("latestDate"),
                sessions=sum(1 for p in points if p["value"] is not None),
                reason=payload.get("reason"),
                note=payload.get("note"),
                points=points,
            )
        )
    return dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        unit="USD/barrel",
        basis="historical_bar",
        source="IBKR historical daily bars (TRADES close, full Globex session)",
        series=series,
        note="IBKR historical daily TRADES closes, not exchange settlements. Brent is NYMEX BZ (last day financial); ICE "
        "Brent is not collected and is never merged in. Positive = M1 above Mn (backwardation).",
    )


def _latest(rows, basis):
    dates = [
        r["current"]["date"]
        for rs in rows.values()
        for r in rs
        if r["basis"] == basis and r.get("current")
    ]
    return max(dates) if dates else None


def _spot_status(rows):
    states = [
        r["freshness"]["status"]
        for rs in rows.values()
        for r in rs
        if r["basis"] == "spot" and r.get("current")
    ]
    return (
        "unavailable" if not states else "current" if "current" in states else "stale"
    )


def spread_detail(root, cfg, now, spread_id, basis):
    spread = next((s for s in cfg["spreads"] if s["id"] == spread_id), None)
    if not spread:
        raise ApiError(f"unknown spread: {spread_id}", 404)
    inputs = Inputs(root, cfg, now)
    series = inputs.series[spread_id]
    if basis:
        if basis not in BASES:
            raise ApiError(f"basis must be one of {', '.join(BASES)}")
        chosen = next((s for s in series if s.basis == basis), None)
        if not chosen:
            raise ApiError(f"{spread_id} has no {basis} basis", 404)
    else:
        # Distributions default to the basis with the longest history; the reading basis can be chosen explicitly.
        chosen = max(
            series,
            key=lambda s: len(stats.valid([p for p in s.points if not p.get("live")])),
        )
    row = analysis.spread_stats(
        spread, chosen, inputs.reference(spread), inputs.dashboard, cfg, now.date(), now
    )
    st = cfg["statistics"]
    settled = [p for p in chosen.points if not p.get("live")]
    end = row["current"]["date"] if row.get("current") else now.date().isoformat()
    distributions = {}
    for label in st["distribution_windows"]:
        years = None if label == "full" else int(label[:-1])
        values = stats.window(settled, end, years)
        distributions[label] = dict(
            summary=stats.describe(values),
            histogram=stats.histogram(values, st["histogram_bins"]),
            start=next(
                (
                    p["date"]
                    for p in stats.valid(settled)
                    if years is None
                    or stats.day(p["date"])
                    > stats.day(end) - timedelta(days=round(365.25 * years))
                ),
                None,
            ),
            end=end,
        )
    valid = stats.valid(chosen.points)
    step = max(1, len(valid) // 2500)
    history = valid[::-step][::-1]
    month = stats.day(end).month
    seasonal = stats.seasonality(settled)
    current_month = next((m for m in seasonal if m["month"] == month), None)
    return dict(
        spread=_spread_meta(spread),
        basis=chosen.basis,
        bases=[s.basis for s in series],
        row=row,
        distributions=distributions,
        seasonality=seasonal,
        seasonal_position=dict(
            month=month,
            percentile=stats.percentile(
                row["current"]["value"],
                [
                    p["value"]
                    for p in stats.valid(settled)
                    if stats.day(p["date"]).month == month
                ],
                20,
            )
            if row.get("current")
            else None,
            stats=current_month,
        ),
        history=[
            dict(
                date=p["date"],
                value=p["value"],
                legs=p.get("legs"),
                roll=p.get("roll"),
                live=p.get("live", False),
            )
            for p in history
        ],
        downsampled=step > 1,
        note="Distributions and seasonality use this basis only (final settlements for listed contracts); other bases "
        "are separate series and are never joined to it.",
    )


def signals(root, cfg, now):
    """Compact reading for Market Pulse."""
    return project_signals(overview(root, cfg, now))


def project_signals(full):
    reading = full["interpretation"]["reading"]
    matrix = full["matrix"]
    return dict(
        as_of=full["as_of"],
        link="/market-structure",
        reading=reading,
        summary=full["matrix_summary"],
        backwardation=full["interpretation"]["backwardation"],
        front=full["interpretation"]["front"],
        divergences=[
            dict(
                id=r["id"],
                title=r["title"],
                strength=r["strength"],
                fundamental=r["fundamental"]["text"],
                market=r["market"]["text"],
            )
            for r in matrix
            if r["agreement"] == "disagree"
        ],
        confirmations=[
            dict(id=r["id"], title=r["title"], strength=r["strength"])
            for r in matrix
            if r["agreement"] == "agree"
        ],
        listed=dict(
            status=full["curve"].get("status"),
            sessions=full["curve"].get("sessions"),
            limitation=full["curve"].get("limitation"),
        ),
        caveat=full["caveat"],
    )


def definitions(cfg):
    return dict(
        spreads=[_spread_meta(s) | dict(bases=s["bases"]) for s in cfg["spreads"]],
        contracts=cfg["contracts"],
        statistics=cfg["statistics"],
        interpretation=cfg["interpretation"],
        comparison_rules=cfg["comparison_rules"],
        comparisons=cfg["comparisons"],
        construction=analysis.CONSTRUCTION,
        caveat=analysis.CAVEAT,
        strength_rule=analysis.strength.__doc__,
        structure_rule=analysis.structure_reading.__doc__,
        documentation="docs/oil-research.md",
    )


def handle(endpoint, params, root=ROOT, now=None):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"market-structure endpoint not found: {endpoint}", 404)
    unknown = set(params) - {"id", "basis"}
    if unknown:
        raise ApiError(f"unknown parameter: {sorted(unknown)[0]}")
    cfg = load_config(root)
    now = now or datetime.now(timezone.utc)
    if endpoint == "definitions":
        return definitions(cfg)
    if endpoint == "overview":
        return overview(root, cfg, now)
    if endpoint == "signals":
        return signals(root, cfg, now)
    if endpoint == "calendar":
        return calendar(root)
    return spread_detail(
        root, cfg, now, str(params.get("id") or "cl1_cl2"), params.get("basis") or None
    )


def main(argv):
    endpoint = argv[1] if len(argv) > 1 else "overview"
    try:
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        if not isinstance(params, dict):
            raise ApiError("parameters must be a JSON object")
        envelope = dict(ok=True, data=handle(endpoint, params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    except json.JSONDecodeError:
        envelope = dict(ok=False, status=400, error="parameters must be a JSON object")
    sys.stdout.write(json.dumps(envelope, allow_nan=False, default=str))


if __name__ == "__main__":
    main(sys.argv)
