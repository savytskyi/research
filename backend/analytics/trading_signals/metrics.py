"""Metric snapshot: the named observations every signal rule reads.

Each metric is selected from an existing engine's output; nothing here re-derives a statistic those engines already
compute. Two quantities are new because no engine publishes them:
the z-score of the weekly managed-money net change (and of the prior four-week change), and the own-history percentile
of the CL 25-delta risk reversal. Both are plain distributions over the stored series, documented with the catalog.

A metric is a dict:

    id, label, unit, cadence (daily | weekly | monthly), groups (evidence groups), provider, source,
    value (None when missing), missing (reason), period (observation date, ISO), available_at (instant the value was
    published, when known), stale_after (instant after which the value is stale), source_status (the engine's own
    freshness label), vintage, flags (quality notes), detail (small dict of context)

``extract_*`` functions are pure (engine output -> metrics) so they can be tested on fixtures. ``capture`` calls the
engines; one failing engine leaves its metrics missing with the reason and never blocks the others.
"""

import math
import statistics
from datetime import date, datetime, time, timedelta, timezone

from backend.common.stats import midpoint_percentile

STALE_STATUSES = ("stale", "archival", "overdue", "unavailable")
STOCKS = ("crude", "cushing", "gasoline", "distillate", "jet")
STOCK_GROUP = dict(
    crude="us_crude_stocks",
    cushing="cushing_stocks",
    gasoline="us_gasoline_stocks",
    distillate="us_distillate_stocks",
    jet="us_jet_stocks",
    oecd="oecd_stocks",
)
DEMAND_FLOWS = ("gasoline_demand", "distillate_demand", "jet_demand")
MATRIX_ROWS = (
    "cushing_vs_cl1_cl2",
    "crude_vs_cl1_cl2",
    "crude_vs_cl1_cl6",
    "crude_trend_vs_cl1_cl2",
    "inventory_outcome_vs_cl1_cl2",
)
SPREAD_GROUP = dict(
    cl1_cl2="cl_prompt_spread",
    cl1_cl6="cl_6m_spread",
    ho_crack="ho_crack",
    rb_crack="rb_crack",
)
MATRIX_GROUPS = dict(
    cushing_vs_cl1_cl2=["cushing_stocks", "cl_prompt_spread"],
    crude_vs_cl1_cl2=["us_crude_stocks", "cl_prompt_spread"],
    crude_vs_cl1_cl6=["us_crude_stocks", "cl_6m_spread"],
    crude_trend_vs_cl1_cl2=["us_crude_stocks", "cl_prompt_spread"],
    inventory_outcome_vs_cl1_cl2=[
        "us_crude_stocks",
        "cushing_stocks",
        "us_gasoline_stocks",
        "us_distillate_stocks",
        "oecd_stocks",
        "cl_prompt_spread",
    ],
)
TIGHTNESS_GROUPS = [
    "us_crude_stocks",
    "cushing_stocks",
    "us_gasoline_stocks",
    "us_distillate_stocks",
    "oecd_stocks",
]
LISTED_STALE_DAYS, SPOT_STALE_DAYS = (
    4,
    10,
)  # market_structure freshness rules
WEEKLY_STALE_DAYS = 14  # WPSR period end + release lag + one missed release
CFTC_STALE_DAYS = 10  # backend.analytics.risk_intel.positioning: stale after 10 days
VOL_STALE_DAYS = 4
STEO_STALE_DAYS = 45  # config/supply_demand.json steo_stale_days
POSITIONING_WINDOW_YEARS, POSITIONING_MIN_CHANGES = 3, 52
RR_MIN_HISTORY, RR_WINDOW_DAYS = 60, 365


def _def(id_, label, unit, cadence, provider, groups):
    return dict(
        id=id_,
        label=label,
        unit=unit,
        cadence=cadence,
        provider=provider,
        groups=list(groups),
    )


def _catalog():
    out = []
    for m in STOCKS:
        g = [STOCK_GROUP[m]]
        out += [
            _def(
                f"inv.{m}.level",
                f"{m} stocks: level",
                "kb",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.change",
                f"{m} stocks: weekly change",
                "kb",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.change_z",
                f"{m} stocks: weekly change vs same-season changes (z)",
                "z",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.change_vs_norm",
                f"{m} stocks: change minus 5-year same-week average change",
                "kb",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.level_pct",
                f"{m} stocks: same-season percentile",
                "percentile",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.vs_avg_pct",
                f"{m} stocks: % vs 5-year seasonal average",
                "%",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.below_range5",
                f"{m} stocks: below the 5-year same-week minimum",
                "bool",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.above_range5",
                f"{m} stocks: above the 5-year same-week maximum",
                "bool",
                "weekly",
                "inventory_intel",
                g,
            ),
            _def(
                f"inv.{m}.trend_z",
                f"{m} stocks: 4-week change vs same-season (z)",
                "z",
                "weekly",
                "inventory_intel",
                g,
            ),
        ]
    for m in ("crude", "cushing", "gasoline", "distillate"):
        out.append(
            _def(
                f"inv.{m}.consensus_surprise",
                f"{m} stocks: actual − recorded consensus",
                "mb",
                "weekly",
                "inventory_intel",
                [STOCK_GROUP[m]],
            )
        )
    out += [
        _def(
            "inv.oecd.level_pct",
            "OECD commercial stocks: same-season percentile",
            "percentile",
            "monthly",
            "inventory_intel",
            ["oecd_stocks"],
        ),
        _def(
            "inv.oecd.trend_z",
            "OECD commercial stocks: 3-month change vs same-season (z)",
            "z",
            "monthly",
            "inventory_intel",
            ["oecd_stocks"],
        ),
        _def(
            "inv.tightness.outcome",
            "Inventory Intelligence tightness outcome",
            "label",
            "weekly",
            "inventory_intel",
            TIGHTNESS_GROUPS,
        ),
    ]
    for f in DEMAND_FLOWS:
        out.append(
            _def(
                f"inv.flow.{f}.vs_season_pct",
                f"{f.replace('_', ' ')}: 4-week average vs same-season 4-week average",
                "%",
                "weekly",
                "inventory_intel",
                [f"us_{f}"],
            )
        )
    out.append(
        _def(
            "inv.flow.utilization.avg4_vs_season",
            "Refinery utilization: 4-week average vs season",
            "pp",
            "weekly",
            "inventory_intel",
            ["us_refining"],
        )
    )
    sd = [
        (
            "sd.balance.change",
            "Implied balance: 3-month average change (negative = tightening)",
            "kb/d",
            "steo_world_balance",
        ),
        (
            "sd.balance.avg3",
            "Implied balance: last 3 reported months average",
            "kb/d",
            "steo_world_balance",
        ),
        (
            "sd.balance.uncertainty",
            "Implied balance: typical revision of the last 3 months",
            "kb/d",
            "steo_world_balance",
        ),
        (
            "sd.balance.revision_avg3",
            "STEO revision to the recent balance vs the previous release",
            "kb/d",
            "steo_world_balance",
        ),
        ("sd.supply.mom", "World supply m/m (STEO)", "kb/d", "steo_world_supply"),
        (
            "sd.supply.recent_estimate",
            "Latest STEO supply month is an EIA estimate",
            "bool",
            "steo_world_supply",
        ),
        ("sd.demand.mom", "World demand m/m (STEO)", "kb/d", "steo_world_demand"),
        ("sd.demand.yoy", "World demand y/y (STEO)", "kb/d", "steo_world_demand"),
        (
            "sd.demand.seasonal_dev",
            "World demand m/m minus its same-month median of 5 years",
            "kb/d",
            "steo_world_demand",
        ),
        ("sd.demand.oecd_yoy", "OECD demand y/y (STEO)", "kb/d", "steo_world_demand"),
        (
            "sd.demand.non_oecd_yoy",
            "Non-OECD demand y/y (STEO)",
            "kb/d",
            "steo_world_demand",
        ),
        (
            "sd.country.largest_drop",
            "Largest STEO country production change down, m/m",
            "kb/d",
            "steo_country_supply",
        ),
        (
            "sd.country.largest_drop_pct",
            "That country's m/m move: magnitude percentile of its own history",
            "percentile",
            "steo_country_supply",
        ),
        (
            "sd.country.largest_rise",
            "Largest STEO country production change up, m/m",
            "kb/d",
            "steo_country_supply",
        ),
        (
            "sd.country.largest_rise_pct",
            "That country's m/m move: magnitude percentile of its own history",
            "percentile",
            "steo_country_supply",
        ),
    ]
    out += [
        _def(i, label, unit, "monthly", "supply_demand", [g])
        for i, label, unit, g in sd
    ]
    for s in ("cl1_cl2", "cl1_cl6"):
        g = [SPREAD_GROUP[s]]
        name = "CL1 − CL2" if s == "cl1_cl2" else "CL1 − CL6"
        out += [
            _def(
                f"ms.{s}.value",
                f"{name}: level (positive = backwardation)",
                "USD/bbl",
                "daily",
                "market_structure",
                g,
            ),
            _def(
                f"ms.{s}.weekly_change",
                f"{name}: weekly change (same contracts)",
                "USD/bbl",
                "daily",
                "market_structure",
                g,
            ),
            _def(
                f"ms.{s}.weekly_z",
                f"{name}: weekly change / sd of historical weekly changes",
                "z",
                "daily",
                "market_structure",
                g,
            ),
        ]
    out += [
        _def(
            "ms.cl1_cl2.pct",
            "CL1 − CL2: percentile (own or labelled reference history)",
            "percentile",
            "daily",
            "market_structure",
            ["cl_prompt_spread"],
        ),
        _def(
            "ms.structure.reading",
            "Market Structure listed-curve reading",
            "label",
            "daily",
            "market_structure",
            ["cl_prompt_spread"],
        ),
    ]
    for s in ("ho_crack", "rb_crack"):
        name = "Heating oil crack" if s == "ho_crack" else "Gasoline crack"
        out += [
            _def(
                f"ms.{s}.value",
                f"{name}: level",
                "USD/bbl",
                "daily",
                "market_structure",
                [SPREAD_GROUP[s]],
            ),
            _def(
                f"ms.{s}.weekly_z",
                f"{name}: weekly change z",
                "z",
                "daily",
                "market_structure",
                [SPREAD_GROUP[s]],
            ),
            _def(
                f"ms.{s}.season_pct",
                f"{name}: same-season percentile",
                "percentile",
                "daily",
                "market_structure",
                [SPREAD_GROUP[s]],
            ),
        ]
    for r in MATRIX_ROWS:
        out += [
            _def(
                f"ms.matrix.{r}.agreement",
                f"Confirmation matrix {r}: agreement",
                "label",
                "weekly",
                "market_structure",
                MATRIX_GROUPS[r],
            ),
            _def(
                f"ms.matrix.{r}.strength",
                f"Confirmation matrix {r}: strength",
                "label",
                "weekly",
                "market_structure",
                MATRIX_GROUPS[r],
            ),
        ]
    pos = [
        ("pos.mm_net", "Managed-money net (long − short)", "contracts"),
        ("pos.mm_net_pct3y", "Managed-money net: 3-year percentile", "percentile"),
        (
            "pos.mm_long_pct3y",
            "Managed-money gross long: 3-year percentile",
            "percentile",
        ),
        (
            "pos.mm_short_pct3y",
            "Managed-money gross short: 3-year percentile",
            "percentile",
        ),
        ("pos.mm_net_change_w1", "Managed-money net: weekly change", "contracts"),
        (
            "pos.mm_net_change_z",
            "Managed-money net: weekly change z (3-year weekly changes)",
            "z",
        ),
        (
            "pos.mm_prior4_change",
            "Managed-money net: change over the four weeks before the latest week",
            "contracts",
        ),
        (
            "pos.mm_prior4_z",
            "Managed-money net: prior four-week change z (3-year four-week changes)",
            "z",
        ),
    ]
    out += [
        _def(i, label, unit, "weekly", "positioning", ["mm_positioning"])
        for i, label, unit in pos
    ]
    out += [
        _def(
            "vol.cl_atm30",
            "CL 30-day constant-maturity ATM IV",
            "vol pts",
            "daily",
            "volatility",
            ["cl_implied_vol"],
        ),
        _def(
            "vol.cl_atm30_pct1y",
            "CL 30-day ATM IV: 1-year percentile (own history)",
            "percentile",
            "daily",
            "volatility",
            ["cl_implied_vol"],
        ),
        _def(
            "vol.cl_rr25",
            "CL 25-delta risk reversal (call IV − put IV)",
            "vol pts",
            "daily",
            "volatility",
            ["cl_skew"],
        ),
        _def(
            "vol.cl_rr25_pct",
            "CL 25-delta risk reversal: percentile of its own history",
            "percentile",
            "daily",
            "volatility",
            ["cl_skew"],
        ),
        _def(
            "vol.ovx",
            "Cboe OVX (USO ETF options; proxy, not CL IV)",
            "vol pts",
            "daily",
            "volatility",
            ["ovx"],
        ),
        _def(
            "vol.ovx_pct1y",
            "OVX: 1-year percentile (proxy)",
            "percentile",
            "daily",
            "volatility",
            ["ovx"],
        ),
    ]
    return {m["id"]: m for m in out}


CATALOG = _catalog()


# Helpers ----------------------------------------------------------------------------------------------------------
def _iso(dt):
    return (
        dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if dt
        else None
    )


def end_of_day(day, days=0):
    """Instant at the end of ``day`` + ``days`` (UTC), as ISO."""
    d = date.fromisoformat(str(day)[:10]) + timedelta(days=days)
    return _iso(datetime.combine(d, time(23, 59, 59), timezone.utc))


def month_end(period):
    y, m = int(period[:4]), int(period[5:7])
    return (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).isoformat()


def _finite(x):
    return (
        x
        if isinstance(x, bool)
        or (isinstance(x, (int, float)) and math.isfinite(x))
        or isinstance(x, str)
        else None
    )


def metric(
    id_,
    value,
    *,
    period=None,
    available_at=None,
    stale_after=None,
    source_status="current",
    source=None,
    vintage=None,
    flags=(),
    detail=None,
    missing=None,
):
    base = CATALOG[id_]
    value = _finite(value)
    if value is None and missing is None:
        missing = "not reported by the source engine"
    return dict(
        base,
        value=value,
        missing=None if value is not None else missing,
        period=period,
        available_at=available_at,
        stale_after=stale_after,
        source_status=source_status,
        source=source,
        vintage=vintage,
        flags=list(flags),
        detail=detail or {},
    )


def missing_all(prefix_provider, reason):
    return [
        metric(i, None, missing=reason, source_status="unavailable")
        for i, m in CATALOG.items()
        if m["provider"] == prefix_provider
    ]


def replay_provider_diagnostics(info):
    """Expose the release error already recorded in replay provenance."""
    error = (info.get("vintage") or {}).get("error")
    if error is not None:
        return dict(info, status="unavailable", error=error)
    return info


def _get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


# Inventory Intelligence (backend.analytics.inventory_intel.api overview) ------------------------------------------------------------
def extract_inventory(ov, accepted_consensus=("pre_release",)):
    out = []
    by_id = {m["id"]: m for m in ov.get("metrics", [])}
    for mid in STOCKS:
        m = by_id.get(mid)
        ids = [
            i
            for i in CATALOG
            if i.startswith(f"inv.{mid}.") and not i.endswith("consensus_surprise")
        ]
        if not m or not m.get("available"):
            reason = (m or {}).get(
                "reason"
            ) or f"{mid} not in the Inventory Intelligence overview"
            out += [
                metric(i, None, missing=reason, source_status="unavailable")
                for i in ids
            ]
            continue
        latest, fresh = m["latest"], m.get("freshness") or {}
        common = dict(
            period=latest["period"],
            available_at=latest.get("released_at"),
            stale_after=end_of_day(latest["period"], WEEKLY_STALE_DAYS),
            source_status=fresh.get("status", "current"),
            source=f"EIA WPSR {m.get('source_series_id')}",
            vintage=dict(
                basis=_get(m, "vintage", "basis"), released_at=latest.get("released_at")
            ),
        )
        sc, tr, lvl, pct, rng = (
            m.get("seasonal_change") or {},
            m.get("trend") or {},
            m.get("seasonal_level") or {},
            m.get("percentile") or {},
            m.get("range5") or {},
        )
        out += [
            metric(f"inv.{mid}.level", latest["value"], **common),
            metric(
                f"inv.{mid}.change",
                m.get("change"),
                missing=m.get("previous_reason"),
                **common,
            ),
            metric(
                f"inv.{mid}.change_z",
                sc.get("z"),
                missing=sc.get("reason") or "no same-season change sample",
                detail=dict(
                    norm=sc.get("norm"),
                    sample_n=sc.get("sample_n"),
                    years=sc.get("years"),
                ),
                **common,
            ),
            metric(
                f"inv.{mid}.change_vs_norm",
                sc.get("deviation"),
                missing=sc.get("reason"),
                **common,
            ),
            metric(
                f"inv.{mid}.level_pct",
                pct.get("percentile"),
                missing=pct.get("reason"),
                detail=dict(n=pct.get("n"), basis=pct.get("basis")),
                **common,
            ),
            metric(
                f"inv.{mid}.vs_avg_pct",
                lvl.get("deviation_pct"),
                missing=lvl.get("reason"),
                **common,
            ),
            metric(
                f"inv.{mid}.below_range5",
                rng.get("below_range") if rng.get("available") else None,
                missing=rng.get("reason"),
                detail=dict(minimum=rng.get("minimum"), maximum=rng.get("maximum")),
                **common,
            ),
            metric(
                f"inv.{mid}.above_range5",
                rng.get("above_range") if rng.get("available") else None,
                missing=rng.get("reason"),
                **common,
            ),
            metric(
                f"inv.{mid}.trend_z",
                tr.get("z"),
                missing=tr.get("reason") or "no same-season trend sample",
                detail=dict(
                    change=tr.get("change"),
                    norm=tr.get("norm"),
                    periods=tr.get("periods"),
                ),
                **common,
            ),
        ]
    tables = {t["metric"]: t for t in ov.get("surprises", [])}
    for mid in ("crude", "cushing", "gasoline", "distillate"):
        t, m = tables.get(mid), by_id.get(mid)
        row = (t or {}).get("rows", [])[-1] if (t or {}).get("rows") else None
        if not row:
            out.append(
                metric(
                    f"inv.{mid}.consensus_surprise",
                    None,
                    missing="no WPSR surprise table",
                    source_status="unavailable",
                )
            )
            continue
        common = dict(
            period=row["period"],
            available_at=row.get("released_at"),
            stale_after=end_of_day(row["period"], WEEKLY_STALE_DAYS),
            source_status=_get(m, "freshness", "status") or "current",
            source="EIA WPSR vs events database consensus",
        )
        c = row.get("consensus")
        if not c:
            out.append(
                metric(
                    f"inv.{mid}.consensus_surprise",
                    None,
                    missing=row.get("consensus_reason") or "no consensus recorded",
                    **common,
                )
            )
        elif c.get("quality") not in accepted_consensus:
            out.append(
                metric(
                    f"inv.{mid}.consensus_surprise",
                    None,
                    missing=f"consensus quality {c.get('quality')!r} is not accepted "
                    f"(accepted: {', '.join(accepted_consensus)}); a backfilled figure is not a genuine pre-release expectation",
                    **common,
                )
            )
        else:
            out.append(
                metric(
                    f"inv.{mid}.consensus_surprise",
                    c.get("surprise"),
                    detail=dict(
                        consensus=c.get("value"),
                        source=c.get("source"),
                        quality=c.get("quality"),
                        entered_at=c.get("entered_at"),
                        actual=row.get("actual"),
                        first_release=row.get("first_release"),
                    ),
                    **common,
                )
            )
    oecd = by_id.get("oecd")
    if oecd and oecd.get("available"):
        latest, fresh = oecd["latest"], oecd.get("freshness") or {}
        common = dict(
            period=latest["period"],
            available_at=latest.get("released_at"),
            stale_after=end_of_day(
                month_end(latest["period"]), fresh.get("limit_days") or 120
            ),
            source_status=fresh.get("status", "current"),
            source="EIA STEO (stitched history)",
            vintage=dict(newest_release=_get(oecd, "vintage", "newest_release")),
        )
        out += [
            metric(
                "inv.oecd.level_pct",
                _get(oecd, "percentile", "percentile"),
                missing=_get(oecd, "percentile", "reason"),
                **common,
            ),
            metric(
                "inv.oecd.trend_z",
                _get(oecd, "trend", "z"),
                missing=_get(oecd, "trend", "reason"),
                **common,
            ),
        ]
    else:
        out += [
            metric(
                i, None, missing="OECD stocks unavailable", source_status="unavailable"
            )
            for i in ("inv.oecd.level_pct", "inv.oecd.trend_z")
        ]
    t = ov.get("tightness") or {}
    weekly = [
        m
        for m in ov.get("metrics", [])
        if m.get("available") and m.get("frequency") == "weekly"
    ]
    period = max((m["latest"]["period"] for m in weekly), default=None)
    stale = any(
        (m.get("freshness") or {}).get("status") == "stale"
        for m in weekly
        if m["id"] in ("crude", "cushing", "gasoline", "distillate")
    )
    out.append(
        metric(
            "inv.tightness.outcome",
            t.get("outcome") if t.get("outcome") != "unknown" else None,
            missing=t.get("explanation")
            if t.get("outcome") == "unknown"
            else "no tightness panel",
            period=period,
            stale_after=end_of_day(period, WEEKLY_STALE_DAYS) if period else None,
            source_status="stale" if stale else "current",
            source="Inventory Intelligence tightness panel",
            detail=dict(weights=t.get("weights"), counts=t.get("counts")),
        )
    )
    flows = {f["id"]: f for f in ov.get("flows", [])}
    for fid in DEMAND_FLOWS + ("utilization",):
        f = flows.get(fid)
        mid = (
            f"inv.flow.{fid}.vs_season_pct"
            if fid != "utilization"
            else "inv.flow.utilization.avg4_vs_season"
        )
        if not f or not f.get("available"):
            out.append(
                metric(
                    mid,
                    None,
                    missing=(f or {}).get("reason") or f"{fid} flow unavailable",
                    source_status="unavailable",
                )
            )
            continue
        if fid == "utilization":
            value = f.get("avg4_vs_season")
        else:
            value = (
                (f["avg4_vs_season"] / f["seasonal_avg4"] * 100)
                if f.get("avg4_vs_season") is not None and f.get("seasonal_avg4")
                else None
            )
        fresh = f.get("freshness") or {}
        out.append(
            metric(
                mid,
                value,
                missing="no same-season 4-week average",
                period=f["period"],
                stale_after=end_of_day(f["period"], WEEKLY_STALE_DAYS),
                source_status=fresh.get("status", "current"),
                source=f"EIA WPSR {f.get('source_series_id')}",
                detail=dict(avg4=f.get("avg4"), seasonal_avg4=f.get("seasonal_avg4")),
            )
        )
    return out


# Supply & Demand Intelligence (backend.analytics.supply_demand.api overview) --------------------------------------------------------
def extract_supply_demand(ov):
    rel = ov.get("release") or {}
    released = rel.get("released")
    steo = next((s for s in ov.get("sources", []) if s.get("id") == "steo"), {})
    common = dict(
        available_at=(rel.get("publication") or {}).get("available_at"),
        stale_after=end_of_day(released, STEO_STALE_DAYS) if released else None,
        source_status="stale" if steo.get("status") == "stale" else "current",
        source=f"EIA STEO {rel.get('vintage')}",
        vintage=dict(steo=rel.get("vintage"), released=released),
    )
    bal = ov.get("balance") or {}
    sw, dw = _get(ov, "supply", "world") or {}, _get(ov, "demand", "world") or {}

    def observation(row):
        period = row.get("period")
        return dict(common, period=f"{period}-01" if period else None)

    def estimate(row):
        return ["recent month is an EIA estimate"] if row.get("recent_estimate") else []

    balance_obs = observation(bal)
    supply_obs, demand_obs = observation(sw), observation(dw)
    sig = {s["id"]: s for s in ov.get("signals", [])}
    blocs = {b["id"]: b for b in _get(ov, "demand", "blocs") or []}
    out = []
    if bal.get("available"):
        detail = dict(
            last3=bal.get("last3"),
            prior3=bal.get("prior3"),
            prior_avg3=bal.get("prior_avg3"),
            direction=bal.get("direction"),
            state=bal.get("state"),
            margin=bal.get("direction_margin"),
        )
        out += [
            metric(
                "sd.balance.change",
                bal.get("change"),
                detail=detail,
                flags=estimate(bal),
                **balance_obs,
            ),
            metric(
                "sd.balance.avg3", bal.get("avg3"), flags=estimate(bal), **balance_obs
            ),
            metric(
                "sd.balance.uncertainty",
                bal.get("uncertainty_avg3"),
                missing="no archived revision history",
                **balance_obs,
            ),
        ]
    else:
        reason = bal.get("reason") or "balance unavailable"
        out += [
            metric(i, None, missing=reason, **balance_obs)
            for i in ("sd.balance.change", "sd.balance.avg3", "sd.balance.uncertainty")
        ]
    rev = sig.get("balance:revision")
    out.append(
        metric(
            "sd.balance.revision_avg3",
            rev["change"] if rev else None,
            missing="no paired historical balance in the prior release for the comparison window",
            detail=dict(detail=rev.get("detail")) if rev else None,
            **observation(rev or {}),
        )
    )
    out += [
        metric(
            "sd.supply.mom",
            sw.get("mom"),
            missing=sw.get("reason"),
            flags=estimate(sw),
            detail=dict(percentile=sw.get("mom_percentile")),
            **supply_obs,
        ),
        metric(
            "sd.supply.recent_estimate",
            sw.get("recent_estimate"),
            missing=sw.get("reason"),
            **supply_obs,
        ),
        metric(
            "sd.demand.mom",
            dw.get("mom"),
            missing=dw.get("reason"),
            flags=estimate(dw),
            **demand_obs,
        ),
        metric(
            "sd.demand.yoy",
            dw.get("yoy"),
            missing=dw.get("reason"),
            flags=estimate(dw),
            **demand_obs,
        ),
        metric(
            "sd.demand.seasonal_dev",
            _get(dw, "seasonal", "deviation"),
            missing=_get(dw, "seasonal", "basis"),
            flags=estimate(dw),
            **demand_obs,
        ),
        metric(
            "sd.demand.oecd_yoy",
            _get(blocs, "oecd", "yoy"),
            missing="no matching historical OECD demand for the year-over-year comparison",
            **observation(blocs.get("oecd") or {}),
        ),
        metric(
            "sd.demand.non_oecd_yoy",
            _get(blocs, "non_oecd", "yoy"),
            missing="no matching historical non-OECD demand for the year-over-year comparison",
            **observation(blocs.get("non_oecd") or {}),
        ),
    ]
    rows = [
        r
        for r in _get(ov, "contributions", "steo", "rows") or []
        if r.get("mom") is not None
    ]
    for kind, pick in (("drop", min), ("rise", max)):
        cands = [r for r in rows if (r["mom"] < 0 if kind == "drop" else r["mom"] > 0)]
        if not cands:
            out += [
                metric(
                    f"sd.country.largest_{kind}",
                    None,
                    missing=f"no STEO country moved {'down' if kind == 'drop' else 'up'}",
                    **common,
                ),
                metric(
                    f"sd.country.largest_{kind}_pct",
                    None,
                    missing="no country move",
                    **common,
                ),
            ]
            continue
        r = pick(cands, key=lambda r: (r["mom"], r["iso2"]))
        detail = dict(
            country=r["country"],
            iso2=r["iso2"],
            previous=(r["value"] - r["mom"]) if r.get("value") is not None else None,
            current=r.get("value"),
            baseline="previous month in the same STEO release (no-change baseline)",
            sample=r.get("sample"),
            sample_start=r.get("sample_start"),
            share_of_world=r.get("mom_share"),
        )
        out += [
            metric(
                f"sd.country.largest_{kind}",
                r["mom"],
                detail=detail,
                flags=estimate(sw),
                **observation(r),
            ),
            metric(
                f"sd.country.largest_{kind}_pct",
                r.get("percentile"),
                missing=f"fewer than 12 prior moves for {r['country']}",
                detail=dict(country=r["country"]),
                **observation(r),
            ),
        ]
    return out


# Market Structure (backend.analytics.market_structure.api overview) -----------------------------------------------------------------
def _primary_row(spread):
    rows = spread.get("rows") or []
    return next((r for r in rows if r["basis"] == spread.get("primary")), None)


ARCHIVAL_FLAG = (
    "EIA archival rank basis (research reconstruction), not listed settlements"
)


def extract_market_structure(ov, calendar_basis="listed"):
    """``calendar_basis`` is 'listed' for live evaluations; historical research passes 'archival' (EIA contract ranks,
    the only CL calendar-spread history before listed collection), and every such metric carries ARCHIVAL_FLAG."""
    spreads = {s["id"]: s for s in ov.get("spreads", [])}
    out = []
    for sid in ("cl1_cl2", "cl1_cl6", "ho_crack", "rb_crack"):
        s = spreads.get(sid) or {}
        # Calendar spreads use the listed basis only (a tradable contract spread); cracks use the engine's reading basis.
        row = (
            next((r for r in s.get("rows") or [] if r["basis"] == calendar_basis), None)
            if sid.startswith("cl")
            else _primary_row(s)
        )
        ids = [i for i in CATALOG if i.startswith(f"ms.{sid}.")]
        if not row or not row.get("available") or not row.get("current"):
            reason = (row or {}).get(
                "reason"
            ) or f"{sid}: no {calendar_basis} or reading basis available"
            out += [
                metric(i, None, missing=reason, source_status="unavailable")
                for i in ids
            ]
            continue
        cur, fresh = row["current"], row.get("freshness") or {}
        days = SPOT_STALE_DAYS if row["basis"] == "spot" else LISTED_STALE_DAYS
        common = dict(
            period=cur["date"],
            available_at=cur.get("observed_at"),
            stale_after=end_of_day(cur["date"], days),
            source_status=fresh.get("status", "current"),
            source=f"{row.get('basis_label')} ({row['ref']})",
            vintage=dict(basis=row["basis"], legs=cur.get("legs"), date=cur["date"]),
        )
        bflags = [ARCHIVAL_FLAG] if row["basis"] == "archival" else []
        wz = row.get("weekly_z") or {}
        zflags = bflags + (
            [f"weekly z scaled by {wz['basis']}"]
            if wz.get("basis") and wz["basis"] != "own history"
            else []
        )
        changes = row.get("changes") or {}
        weekly = changes.get("weekly_same_contracts") or changes.get("weekly") or {}
        for i in ids:
            key = i.split(".")[-1]
            if key == "value":
                out.append(metric(i, cur["value"], flags=bflags, **common))
            elif key == "weekly_change":
                out.append(
                    metric(
                        i,
                        weekly.get("value"),
                        missing=weekly.get("reason"),
                        flags=bflags,
                        detail=dict(
                            baseline=weekly.get("baseline_date"),
                            legs=weekly.get("legs"),
                        ),
                        **common,
                    )
                )
            elif key == "weekly_z":
                out.append(
                    metric(
                        i,
                        wz.get("value"),
                        missing=wz.get("reason"),
                        flags=zflags,
                        detail=dict(basis=wz.get("basis"), n=wz.get("n")),
                        **common,
                    )
                )
            elif key == "pct":
                bp = row.get("best_percentile") or {}
                out.append(
                    metric(
                        i,
                        bp.get("value"),
                        missing="no percentile history on this basis",
                        flags=bflags
                        + (
                            ["cross-basis reference percentile"]
                            if bp.get("cross_basis")
                            else []
                        ),
                        detail=dict(basis=bp.get("basis"), n=bp.get("n")),
                        **common,
                    )
                )
            elif key == "season_pct":
                sp = row.get("seasonal_percentile") or {}
                out.append(
                    metric(
                        i,
                        sp.get("value"),
                        missing="no same-season sample",
                        flags=bflags,
                        detail=dict(n=sp.get("n")),
                        **common,
                    )
                )
    reading = _get(ov, "interpretation", "reading") or {}
    cl = spreads.get("cl1_cl2") or {}
    listed = (
        next((r for r in cl.get("rows") or [] if r["basis"] == "listed"), None) or {}
    )
    date_ = _get(listed, "current", "date")
    out.append(
        metric(
            "ms.structure.reading",
            reading.get("reading")
            if reading.get("reading") not in (None, "unknown")
            else None,
            missing=reading.get("reason") or "no listed reading",
            period=date_,
            stale_after=end_of_day(date_, LISTED_STALE_DAYS) if date_ else None,
            source_status=_get(listed, "freshness", "status") or "unavailable",
            source="Market Structure reading",
        )
    )
    matrix = {r["id"]: r for r in ov.get("matrix", [])}
    for rid in MATRIX_ROWS:
        r = matrix.get(rid)
        if not r:
            out += [
                metric(
                    f"ms.matrix.{rid}.{k}",
                    None,
                    missing="row not in the confirmation matrix",
                    source_status="unavailable",
                )
                for k in ("agreement", "strength")
            ]
            continue
        f, m = r.get("fundamental") or {}, r.get("market") or {}
        stale = (
            "stale"
            if "stale" in (f.get("freshness"), m.get("freshness"))
            else "current"
        )
        period = f.get("period")
        detail = dict(
            title=r.get("title"),
            fundamental=f.get("text"),
            fundamental_period=f.get("period"),
            market=m.get("text"),
            market_date=m.get("date"),
            history=_get(r, "history", "support"),
        )
        flags = ["cross-basis spread percentile"] if m.get("cross_basis") else []
        for k in ("agreement", "strength"):
            value = (
                r.get(k) if r.get(k) not in ("unavailable", "insufficient") else None
            )
            out.append(
                metric(
                    f"ms.matrix.{rid}.{k}",
                    value,
                    missing=r.get("reason") or f"{rid}: one side unavailable",
                    period=period,
                    available_at=f.get("observed_at"),
                    stale_after=end_of_day(period, WEEKLY_STALE_DAYS)
                    if period
                    else None,
                    source_status=stale,
                    source="Market Structure confirmation matrix",
                    flags=flags,
                    detail=detail,
                )
            )
    return out


# Positioning (backend.analytics.risk_intel.positioning) -----------------------------------------------------------------------------
def _zscore(x, sample):
    if x is None or len(sample) < POSITIONING_MIN_CHANGES:
        return None
    sd = statistics.stdev(sample)
    return (x - statistics.mean(sample)) / sd if sd > 0 else None


def positioning_changes(rows):
    """Weekly and prior-4-week managed-money net changes with z-scores against the trailing 3 years.

    Only reports exactly 7 (or 28) days apart are differenced; the samples exclude the latest change."""
    if len(rows) < 2:
        return dict(w1=None, w1_z=None, prior4=None, prior4_z=None, n1=0, n4=0)
    from backend.common.cot import adjacent

    days = [date.fromisoformat(r["date"]) for r in rows]
    start = days[-1] - timedelta(days=round(365.25 * POSITIONING_WINDOW_YEARS))
    w1 = [
        (days[i], rows[i]["net"] - rows[i - 1]["net"])
        for i in range(1, len(rows))
        if adjacent(days[i - 1], days[i])
    ]
    w4 = [
        (days[i], rows[i]["net"] - rows[i - 4]["net"])
        for i in range(4, len(rows))
        if adjacent(days[i - 4], days[i], 4)
    ]
    latest = w1[-1][1] if w1 and w1[-1][0] == days[-1] else None
    prior4 = (
        next((v for d, v in w4 if d == days[-2]), None)
        if len(days) > 1 and adjacent(days[-2], days[-1])
        else None
    )
    s1 = [v for d, v in w1 if start < d < days[-1]]
    s4 = [v for d, v in w4 if start < d < days[-2]] if len(days) > 1 else []
    return dict(
        w1=latest,
        w1_z=_zscore(latest, s1),
        prior4=prior4,
        prior4_z=_zscore(prior4, s4),
        n1=len(s1),
        n4=len(s4),
    )


def positioning_vintage(rows):
    latest = rows[-1] if rows else {}
    return dict(
        report=latest.get("date"),
        release=latest.get("release"),
        estimated_release_date=latest.get("estimated_release_date"),
        downloaded_at=latest.get("downloaded_at"),
        available_date=latest.get("available_date"),
        revision_first_seen_at=latest.get("revision_first_seen_at"),
    )


def extract_positioning(summary, rows):
    from backend.common.cot import overdue_at

    if summary.get("status") != "ok":
        return missing_all(
            "positioning", summary.get("reason") or "CFTC positioning unavailable"
        )
    d = summary["date"]
    common = dict(
        period=d,
        stale_after=_iso(overdue_at(d))
        if d >= "2026-12-08"
        else end_of_day(d, CFTC_STALE_DAYS),
        source_status="stale" if summary.get("stale") else "current",
        source="CFTC disaggregated futures-only (NYMEX CL)",
        vintage=positioning_vintage(rows),
    )
    pct = {
        k: next((w for w in summary["percentiles"][k] if w["years"] == 3), {})
        for k in ("net", "long", "short")
    }
    ch = positioning_changes(rows)
    why = f"fewer than {POSITIONING_MIN_CHANGES} comparable changes in {POSITIONING_WINDOW_YEARS} years, or a missing weekly report"
    return [
        metric("pos.mm_net", summary.get("net"), **common),
        metric(
            "pos.mm_net_pct3y",
            pct["net"].get("value"),
            missing="fewer than 52 reports in 3 years",
            detail=dict(n=pct["net"].get("n")),
            **common,
        ),
        metric(
            "pos.mm_long_pct3y",
            pct["long"].get("value"),
            missing="insufficient history",
            **common,
        ),
        metric(
            "pos.mm_short_pct3y",
            pct["short"].get("value"),
            missing="insufficient history",
            **common,
        ),
        metric(
            "pos.mm_net_change_w1",
            ch["w1"],
            missing="previous weekly report missing",
            **common,
        ),
        metric(
            "pos.mm_net_change_z",
            ch["w1_z"],
            missing=why,
            detail=dict(n=ch["n1"]),
            **common,
        ),
        metric(
            "pos.mm_prior4_change",
            ch["prior4"],
            missing="reports for the prior four weeks missing",
            **common,
        ),
        metric(
            "pos.mm_prior4_z",
            ch["prior4_z"],
            missing=why,
            detail=dict(n=ch["n4"]),
            **common,
        ),
    ]


def positioning_metrics(visible, p):
    from backend.analytics.risk_intel import positioning as pos

    pct = {
        key: [
            pos.window_percentile(visible, key, y, p["min_history"])
            for y in p["windows_years"]
        ]
        for key in ("net", "long", "short")
    }
    summary = dict(
        status="ok",
        date=visible[-1]["date"],
        stale=False,
        net=visible[-1]["net"],
        percentiles=pct,
    )
    return extract_positioning(summary, visible)


def verified_positioning(root, cutoff):
    """Replay the catalog's validated first-seen bounds, including withdrawals.
    Each boundary is evaluated after all fields at that instant have changed.
    """
    from backend.analytics.risk_intel import api as risk
    from backend.markets.energy.db import Database
    from backend.common.cot import weekly_rows
    from backend.collectors.steo.publication import evidence_instant
    from itertools import groupby

    db = Database(root)
    if not db.exists():
        return []
    with db.read() as con:
        revisions = con.execute(
            """
            SELECT r.period,r.id,r.value,r.is_deleted,r.available_at,s.source_series_id
            FROM observation_revision_availability r JOIN series s ON s.id=r.series_id
            WHERE s.source='CFTC' AND s.source_series_id IN
                ('cl_nymex/managed_money_long','cl_nymex/managed_money_short')
              AND TRY_CAST(r.available_at AS TIMESTAMPTZ)<=?
            ORDER BY CAST(r.available_at AS TIMESTAMPTZ),r.id
        """,
            [cutoff],
        ).fetchall()
    if not revisions:
        return []
    cfg = risk.load_config(root)["positioning"]
    fields = {}
    history = []
    for at, changes in groupby(
        revisions, key=lambda r: evidence_instant(r["available_at"])
    ):
        if at is None:
            continue
        for r in changes:
            key = (r["period"], r["source_series_id"].rsplit("_", 1)[1])
            if key not in fields or fields[key]["id"] < r["id"]:
                fields[key] = r
        rows = []
        for d in sorted({d for d, _ in fields}):
            legs = [fields.get((d, k)) for k in ("long", "short")]
            if any(r is None or r["is_deleted"] or r["value"] is None for r in legs):
                continue
            long, short = (r["value"] for r in legs)
            rows.append(
                dict(
                    date=d,
                    long=long,
                    short=short,
                    net=long - short,
                    revision_first_seen_at=max(
                        evidence_instant(r["available_at"]) for r in legs
                    ).isoformat(),
                )
            )
        stamp = at.isoformat()
        if not rows:
            history.append((stamp, None))
            continue
        visible = weekly_rows(rows, live=True)
        produced = positioning_metrics(visible, cfg)
        for metric in produced:
            metric["available_at"] = stamp
        history.append(
            (
                stamp,
                dict(
                    verified_cot=True,
                    available_at=stamp,
                    metrics=produced,
                    vintage=positioning_vintage(visible),
                ),
            )
        )
    return history


# Volatility (backend.analytics.risk_intel.volatility summary) -----------------------------------------------------------------------
def rank_percentile(values, x):
    return midpoint_percentile(x, values)


def extract_volatility(vol):
    out = []
    trading = vol.get("trading_date")
    if vol.get("status") == "unavailable" or not trading:
        out += [
            metric(
                i,
                None,
                missing=vol.get("reason") or "options volatility artifact unavailable",
                source_status="unavailable",
            )
            for i in (
                "vol.cl_atm30",
                "vol.cl_atm30_pct1y",
                "vol.cl_rr25",
                "vol.cl_rr25_pct",
            )
        ]
    else:
        common = dict(
            period=trading,
            available_at=vol.get("timestamp"),
            stale_after=end_of_day(trading, VOL_STALE_DAYS),
            source_status="stale" if vol.get("stale") else "current",
            source="CL options (options/volatility, IBKR)",
            vintage=dict(trading_date=trading, method=vol.get("method")),
        )
        rank = next(
            (w for w in (_get(vol, "iv_rank", "windows") or []) if w.get("id") == "1y"),
            {},
        )
        out += [
            metric("vol.cl_atm30", _get(vol, "constant_maturity", "atm_iv"), **common),
            metric(
                "vol.cl_atm30_pct1y",
                rank.get("percentile"),
                missing=f"{rank.get('observations')} of {rank.get('required')} observations required for a 1-year percentile"
                if rank
                else "no IV rank published",
                detail=dict(n=rank.get("observations")),
                **common,
            ),
        ]
        daily = [
            (d["date"], d.get("rr"))
            for d in vol.get("daily") or []
            if d.get("rr") is not None and d["date"] <= trading
        ]
        current = next((v for d, v in reversed(daily) if d == trading), None)
        cutoff = (
            date.fromisoformat(trading) - timedelta(days=RR_WINDOW_DAYS)
        ).isoformat()
        history = [v for d, v in daily if cutoff < d <= trading]
        pct = (
            rank_percentile(history, current)
            if current is not None and len(history) >= RR_MIN_HISTORY
            else None
        )
        out += [
            metric(
                "vol.cl_rr25",
                current,
                missing="no risk reversal on the latest trading date",
                **common,
            ),
            metric(
                "vol.cl_rr25_pct",
                pct,
                missing=f"{len(history)} of {RR_MIN_HISTORY} daily observations required",
                detail=dict(n=len(history), window_days=RR_WINDOW_DAYS),
                **common,
            ),
        ]
    ovx = vol.get("ovx") or {}
    if ovx.get("status") != "available":
        out += [
            metric(i, None, missing="OVX unavailable", source_status="unavailable")
            for i in ("vol.ovx", "vol.ovx_pct1y")
        ]
    else:
        common = dict(
            period=ovx["date"],
            stale_after=end_of_day(ovx["date"], VOL_STALE_DAYS),
            source="Cboe OVX (USO ETF options)",
            flags=["proxy: USO ETF options, not CL futures options"],
            vintage=dict(date=ovx["date"]),
        )
        rank = next((r for r in ovx.get("ranks") or [] if r.get("id") == "1y"), {})
        out += [
            metric("vol.ovx", ovx.get("value"), **common),
            metric(
                "vol.ovx_pct1y",
                rank.get("percentile"),
                missing="insufficient OVX history",
                detail=dict(n=rank.get("observations")),
                **common,
            ),
        ]
    return out


# Capture ----------------------------------------------------------------------------------------------------------
PROVIDERS = (
    "inventory_intel",
    "supply_demand",
    "market_structure",
    "positioning",
    "volatility",
)
POINT_IN_TIME = ("inventory_intel", "supply_demand", "positioning")


def verified_metrics(rows, cutoff):
    """Gate individual metric evidence even inside an eligible provider snapshot."""
    from backend.collectors.steo.publication import evidence_instant

    for row in rows:
        at = evidence_instant(row.get("available_at"))
        if row.get("value") is not None and (at is None or at > cutoff):
            yield metric(
                row["id"],
                None,
                source_status="unavailable",
                missing="Metric availability unverified at cutoff",
            )
        else:
            yield row


def capture(
    root,
    now=None,
    as_of=None,
    accepted_consensus=("pre_release",),
    *,
    provenance="strict",
):
    """Call the existing engines once and return a snapshot. ``as_of`` replays only point-in-time capable providers."""
    from pathlib import Path

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    metrics, providers = [], {}

    def run(name, fn):
        if as_of is not None and name not in POINT_IN_TIME:
            reason = f"{name} has no point-in-time view; a replay never borrows current values"
            metrics.extend(missing_all(name, reason))
            providers[name] = dict(
                status="unavailable", error=reason, point_in_time=False
            )
            return
        try:
            produced, info = fn()
            metrics.extend(produced)
            providers[name] = dict(
                status="ok", point_in_time=name in POINT_IN_TIME, **info
            )
        except (
            Exception
        ) as error:  # one engine failing leaves its metrics missing, never the others
            reason = f"{name} unavailable: {type(error).__name__}: {error}"
            metrics.extend(missing_all(name, reason))
            providers[name] = dict(
                status="unavailable", error=reason, point_in_time=name in POINT_IN_TIME
            )

    params = {"as_of": as_of.isoformat()} if as_of else {}

    def inventory():
        from backend.analytics.inventory_intel import api

        query = dict(params, provenance=provenance) if as_of else params
        ov = api.handle("overview", query, root=root)
        latest = max(
            (
                m["latest"]["period"]
                for m in ov["metrics"]
                if m.get("available") and m["frequency"] == "weekly"
            ),
            default=None,
        )
        return extract_inventory(ov, accepted_consensus), dict(
            vintage=dict(
                latest_weekly_period=latest,
                as_of=ov.get("as_of"),
                provenance=ov.get("provenance"),
                series_coverage={
                    m["id"]: m["vintage"] for m in ov["metrics"] if m.get("vintage")
                },
            )
        )

    def supply_demand():
        from backend.analytics.supply_demand import api

        ov = api.handle("overview", params, root=root)
        return extract_supply_demand(ov), dict(vintage=dict(ov.get("release") or {}))

    def market_structure():
        from backend.analytics.market_structure import api

        ov = api.handle("overview", {}, root=root, now=now)
        listed = next((s for s in ov["sources"] if s["id"] == "contracts"), {})
        return extract_market_structure(ov), dict(
            vintage=dict(
                listed_latest=listed.get("latest"), listed_status=listed.get("status")
            )
        )

    def positioning():
        if as_of is not None:
            history = verified_positioning(root, as_of)
            payload = history[-1][1] if history else None
            if payload is None:
                raise ValueError("no point-in-time view at cutoff")
            return payload["metrics"], dict(vintage=payload["vintage"])
        from backend.analytics.risk_intel import api as risk
        from backend.analytics.risk_intel import positioning as pos

        cfg = risk.load_config(root)
        summary, rows = pos.summary_with_reports(root, cfg, now.date())
        return extract_positioning(summary, rows), dict(
            vintage=positioning_vintage(rows if summary["status"] == "ok" else [])
        )

    def volatility():
        from backend.analytics.risk_intel import api as risk
        from backend.analytics.risk_intel import volatility as v

        cfg = risk.load_config(root)
        cfg = dict(
            cfg, volatility=dict(cfg["volatility"], gamma=False)
        )  # gamma is not a signal input
        summary = v.summary(root, cfg, now)
        return extract_volatility(summary), dict(
            vintage=dict(
                trading_date=summary.get("trading_date"),
                timestamp=summary.get("timestamp"),
                ovx=_get(summary, "ovx", "date"),
            )
        )

    for name, fn in (
        ("inventory_intel", inventory),
        ("supply_demand", supply_demand),
        ("market_structure", market_structure),
        ("positioning", positioning),
        ("volatility", volatility),
    ):
        run(name, fn)
    if as_of is not None and provenance == "strict":
        metrics = list(verified_metrics(metrics, as_of))
    return dict(
        schema=1,
        captured_at=_iso(now),
        as_of=_iso(as_of) if as_of else None,
        mode="replay" if as_of else "live",
        providers=providers,
        metrics={m["id"]: m for m in sorted(metrics, key=lambda m: m["id"])},
    )
