"""Gamma / GEX dashboard routes of the options API (/api/options/gamma-*).

Same contract as options/api.py: validate parameters, call OptionsAnalytics (gamma_service.py,
gamma_history_service.py), select and pivot fields, and attach snapshot, coverage and scenario
metadata. No formula lives here: every number comes from options.analytics. See docs/options-api.md
(Gamma / GEX routes).

Every response carries ``quality`` (snapshot time, OI / gamma / exposure coverage, contracts and
option expiries included, ``complete``, ``warnings``) and, wherever a signed figure is returned,
``scenario`` (``id`` plus ``positioning: 'inferred_not_observed'``).
"""

from .analytics import dealer_scenarios as ds
from .analytics import gamma as g
from .analytics import gamma_history as h
from .analytics import gamma_profile as gp
from .api_common import ApiError, _in_range
from .gamma_history_routes import (
    CALENDAR_NOTE as CALENDAR_NOTE,
    HEATMAP_DEFAULT_DAYS as HEATMAP_DEFAULT_DAYS,
    HEATMAP_LOW_COVERAGE as HEATMAP_LOW_COVERAGE,
    HEATMAP_MAX_DAYS as HEATMAP_MAX_DAYS,
    OI_COVERAGE_DAYS as OI_COVERAGE_DAYS,
    OI_COVERAGE_MAX_DAYS as OI_COVERAGE_MAX_DAYS,
    OI_DEFINITIONS as OI_DEFINITIONS,
    OI_GAMMA_UNITS as OI_GAMMA_UNITS,
    OI_SIDES as OI_SIDES,
    OI_SOURCE as OI_SOURCE,
    OI_TOP_DEFAULT as OI_TOP_DEFAULT,
    OI_TOP_MAX as OI_TOP_MAX,
    SERIES_POINT_FIELDS as SERIES_POINT_FIELDS,
    WALL_FIELDS as WALL_FIELDS,
    WALL_MOVES as WALL_MOVES,
    gamma_calendar as gamma_calendar,
    gamma_flip_history as gamma_flip_history,
    gamma_heatmap as gamma_heatmap,
    gamma_oi_changes as gamma_oi_changes,
    gamma_oi_coverage as gamma_oi_coverage,
    gamma_series as gamma_series,
    gamma_snapshot_heatmap as gamma_snapshot_heatmap,
    gamma_walls as gamma_walls,
)
from .gamma_route_common import (
    MAX_RANK as MAX_RANK,
    MAX_SERIES_WARNINGS as MAX_SERIES_WARNINGS,
    MAX_STALE_SESSIONS as MAX_STALE_SESSIONS,
    POSITIONING as POSITIONING,
    POSITIONING_NOTE as POSITIONING_NOTE,
    SCOPES as SCOPES,
    SERIES_LABELS as SERIES_LABELS,
    SESSION_ROLLOVER_HOUR_ET as SESSION_ROLLOVER_HOUR_ET,
    _sessions_between as _sessions_between,
    rank_short as rank_short,
    scenario_meta as scenario_meta,
)
from .gamma_route_common import (
    _compare,
    _contract,
    _engine_errors,
    _expiries_included,
    _expiry_info,
    _future_info,
    _missing_contracts,
    _missing_expiries,
    _no_data,
    _one_future,
    _option_expiry,
    _quality,
    _requested_at,
    _resolution_warnings,
    _run,
    _scope,
    _selection,
    _series_head,
    _snapshot,
    _symbol,
    _tracked,
)

TERM_DEPTH = 6
MAX_PROFILE_POINTS = 2001

# Per-strike measures (gamma.strike_profile): call_/put_/combined sums.
STRIKE_FIELDS = (
    "call_open_interest",
    "put_open_interest",
    "open_interest",
    "call_gamma_oi",
    "put_gamma_oi",
    "gamma_oi",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "call_delta_oi",
    "put_delta_oi",
    "delta_oi",
    "delta_notional",
)
TOTAL_FIELDS = STRIKE_FIELDS + (
    "call_gamma_share",
    "put_gamma_share",
    "call_put_gamma_ratio",
    "share_within_2pct",
    "share_within_5pct",
)
COMPARE_FIELDS = (
    "open_interest",
    "gamma_oi",
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "delta_oi",
)
CONTRACT_MEASURES = (
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "gamma_oi",
    "delta_oi",
    "delta_notional",
)


@_engine_errors
def gamma_strikes(a, p):
    """Per strike of one future (one option expiry or all expiries summed) at one snapshot."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    expiry, trading_class = _option_expiry(a, p, future)
    lo, hi = p.number("strike_min"), p.number("strike_max")
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        requested=dict(future=future, rank=rank, expiry=expiry or "all"),
        scenario=scenario_meta(),
        units=g.UNITS,
        definitions=g.DEFINITIONS,
    )
    empty = dict(
        future=None,
        option_expiry=_expiry_info(expiry, None),
        future_price=None,
        totals=None,
        strikes=[],
    )
    if run is None:
        return _no_data(base, reason, None, **empty)
    prof = a.gamma_profile(
        symbol,
        run_id=run["run_id"],
        scope=scope,
        scenarios=[g.DEFAULT_SCENARIO],
        with_contracts=expiry is not None,
        **_selection(future, rank, expiry, trading_class),
    )
    if prof["status"] != "ok":
        return _no_data(base, prof["reason"], prof["snapshot"], **empty)
    fut, summary, expiries = _one_future(prof, expiry)
    # Raw per-option gamma exists for one expiry only: summing it across expiries has no meaning.
    raw = {(r["strike"], r["right"]): r for r in summary.get("option_rows", [])}
    strikes = []
    for s in _in_range(summary["strikes"], lo, hi):
        call, put = raw.get((s["strike"], "C")), raw.get((s["strike"], "P"))
        strikes.append(
            dict(
                strike=s["strike"],
                moneyness=s["moneyness"],
                moneyness_pct=s["distance_pct"],
                contracts=s["contracts"],
                with_exposure=s["with_exposure"],
                complete=s["with_exposure"] == s["contracts"],
                call_gamma=call["raw_gamma"] if call else None,
                put_gamma=put["raw_gamma"] if put else None,
                call_gamma_source=call["gamma_source"] if call else None,
                put_gamma_source=put["gamma_source"] if put else None,
                **{k: s[k] for k in STRIKE_FIELDS},
            )
        )
    coverage = g.coverage(summary)
    return dict(
        base,
        status="ok",
        reason=None,
        future=_future_info(fut),
        option_expiry=_expiry_info(expiry, summary.get("trading_class")),
        future_price=summary["future_price"],
        multiplier=summary.get("multiplier"),
        totals={k: summary[k] for k in TOTAL_FIELDS},
        quality=_quality(
            prof["snapshot"],
            coverage,
            contracts=[fut["future"]],
            expiries=_expiries_included([dict(fut, option_expiries=expiries)]),
            parts=[
                (
                    f"{fut['future']} {e['option_expiry']} {e['trading_class']}",
                    g.coverage(e),
                )
                for e in expiries
            ],
            missing_expiries=[]
            if expiry
            else _missing_expiries(a, symbol, run, [fut["future"]]),
        ),
        strikes=strikes,
    )


@_engine_errors
def gamma_compare(a, p):
    """Strike profile now and at previous / 1W / 1M / custom, on the SAME actual contract."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    expiry, trading_class = _option_expiry(a, p, future)
    lo, hi = p.number("strike_min"), p.number("strike_max")
    c, custom = _compare(
        a, p, symbol, scope, future, rank, expiry, trading_class, with_strikes=True
    )
    base = dict(
        symbol=symbol,
        requested=dict(future=future, rank=rank, expiry=expiry or "all"),
        fields=list(COMPARE_FIELDS),
        scenario=scenario_meta(),
        units=g.UNITS,
        definitions=g.DEFINITIONS,
    )
    current_run = (c.get("current") or {}).get("snapshot")
    if c["status"] != "ok":
        return _no_data(
            base,
            c["reason"],
            current_run,
            option_expiry=_expiry_info(expiry, None),
            series=[],
        )
    sel = c["selection"]
    prof = a.gamma_profile(
        symbol,
        run_id=current_run["run_id"],
        scope=scope,
        scenarios=[g.DEFAULT_SCENARIO],
        **_selection(sel["future_con_id"], None, expiry, trading_class),
    )
    fut, summary, expiries = _one_future(prof, expiry)
    option_expiry = _expiry_info(expiry, summary.get("trading_class"))
    head = dict(contract=sel["contract"], option_expiry=option_expiry)
    series = [
        dict(
            _series_head("current", None, custom, **head),
            requested_at=_requested_at(p),
            contract_rank=sel["contract_rank_at_current"],
            future_price=summary["future_price"],
            coverage=g.coverage(summary),
            points=[
                dict(
                    strike=s["strike"],
                    moneyness_pct=s["distance_pct"],
                    **{k: s[k] for k in COMPARE_FIELDS},
                )
                for s in _in_range(summary["strikes"], lo, hi)
            ],
        )
    ]
    series[0]["snapshot"], series[0]["actual_date"] = (
        _snapshot(current_run),
        current_run["trading_date"],
    )
    parts = [("current", series[0]["coverage"])]
    for key, entry in c["comparisons"].items():
        rows = _in_range(entry["strikes"] or [], lo, hi)
        then = entry["summary"]
        series.append(
            dict(
                _series_head(key, entry["resolution"], custom, **head),
                contract_rank=entry.get("contract_rank_at_base"),
                future_price=then["future_price"] if then else None,
                coverage=g.coverage(then),
                summary_changes={
                    k: entry["changes"][k] for k in COMPARE_FIELDS + ("future_price",)
                }
                if entry["changes"]
                else None,
                # a strike only in the current snapshot has no base value; one only in the base keeps its value
                points=[
                    dict(
                        strike=r["strike"],
                        **{k: r[f"{k}_base"] for k in COMPARE_FIELDS},
                    )
                    for r in rows
                    if r["presence"] != "current_only"
                ],
                changes=[
                    dict(
                        strike=r["strike"],
                        presence=r["presence"],
                        comparison_coverage={
                            k: r["comparison_coverage"][k] for k in COMPARE_FIELDS
                        },
                        **{f"{k}_change": r[f"{k}_change"] for k in COMPARE_FIELDS},
                    )
                    for r in rows
                ],
            )
        )
        if then:
            parts.append((key, series[-1]["coverage"]))
    return dict(
        base,
        status="ok",
        reason=None,
        future=_future_info(fut),
        option_expiry=option_expiry,
        series=series,
        quality=_quality(
            current_run,
            g.coverage(summary),
            contracts=[fut["future"]],
            expiries=_expiries_included([dict(fut, option_expiries=expiries)]),
            parts=parts,
            warnings=_resolution_warnings(current_run, c["comparisons"]),
            missing_expiries=[]
            if expiry
            else _missing_expiries(a, symbol, current_run, [fut["future"]]),
        ),
    )


@_engine_errors
def gamma_contracts(a, p):
    """One row per futures contract at one snapshot, ordered by rank, with walls and the gamma flip proxy."""
    symbol, scope = _symbol(p), _scope(p)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        scenario=scenario_meta(),
        units=dict(g.UNITS, **gp.UNITS),
        definitions=dict(
            g.DEFINITIONS, gamma_flip_proxy=gp.DEFINITIONS["signed_gex_zero_level"]
        ),
    )
    if run is None:
        return _no_data(base, reason, None, total=None, contracts=[])
    prof = a.gamma_profile(
        symbol, run_id=run["run_id"], scope=scope, scenarios=[g.DEFAULT_SCENARIO]
    )
    if prof["status"] != "ok":
        return _no_data(
            base, prof["reason"], prof["snapshot"], total=None, contracts=[]
        )
    term = a.gamma_term_structure(
        symbol, run_id=prof["snapshot"]["run_id"], scope=scope
    )
    flips = {r["future_con_id"]: r for r in term["rows"]}
    rows = []
    for fut in prof["futures"]:
        s, t = fut["all_expiries"], flips.get(fut["future_con_id"], {})
        price, gross = s["future_price"], s["gross_gamma_exposure"]
        rows.append(
            dict(
                _future_info(fut),
                future_price=price,
                open_interest=s["open_interest"],
                futures_open_interest=(t.get("normalized") or {}).get(
                    "futures_open_interest"
                ),
                **{k: s[k] for k in CONTRACT_MEASURES},
                share_of_total_gross=t.get("share_of_total_gross"),
                largest_gross_gamma_strike=s["largest_gross_gamma_strike"],
                call_wall=h.wall_point(s["call_gamma_wall"], price, gross),
                put_wall=h.wall_point(s["put_gamma_wall"], price, gross),
                gross_wall=h.wall_point(s["gross_gamma_wall"], price, gross),
                gamma_flip_proxy=t.get("signed_gex_zero_level"),
                distance_to_gamma_flip=t.get("distance_to_zero_level"),
                distance_to_gamma_flip_pct=t.get("distance_to_zero_level_pct"),
                gamma_flip_crossings=t.get("signed_gex_zero_levels", []),
                gamma_flip_status=t.get("profile_status"),
                signed_gex_ratio=t.get("signed_gex_ratio"),
                gamma_regime=t.get("gamma_regime"),
                option_expiries=[
                    dict(e, expiry_kind=h.expiry_kind(e["trading_class"]))
                    for e in fut["option_expiries"]
                ],
                coverage=g.coverage(s),
            )
        )
    total = prof["total"]
    present = [r["contract"] for r in rows]
    missing, notes = _missing_contracts(a, symbol, prof["snapshot"], present)
    for row in rows:
        row.update(status="ok", reason=None)
    empty = dict.fromkeys(rows[0].keys() - set(missing[0]) if missing else ())
    rows += [
        dict(
            empty,
            **m,
            status="no_data",
            reason="no options of this contract in the snapshot",
            contract_rank_label=g.rank_label(m["contract_rank"]),
            gamma_flip_crossings=[],
            option_expiries=[],
        )
        for m in missing
    ]
    rows.sort(key=lambda r: (r["contract_rank"] is None, r["contract_rank"] or 0))
    return dict(
        base,
        status="ok",
        reason=None,
        total=dict(
            {k: total[k] for k in CONTRACT_MEASURES},
            open_interest=total["open_interest"],
            coverage=g.coverage(total),
        ),
        quality=_quality(
            prof["snapshot"],
            g.coverage(total),
            contracts=present,
            expiries=_expiries_included(prof["futures"]),
            parts=[(r["contract"], r["coverage"]) for r in rows if r["status"] == "ok"],
            missing=missing,
            missing_expiries=_missing_expiries(a, symbol, run, present),
            warnings=notes,
        ),
        contracts=rows,
    )


def _pivot(block, measures):
    """{measure: {total, components[], others}} -> one row per component holding every measure
    (components keep the same order in every measure)."""
    first = block[measures[0]]["components"]
    rows = []
    for i, comp in enumerate(first):
        row = {
            k: v
            for k, v in comp.items()
            if k not in ("value", "share_of_total", "share_of_absolute")
        }
        row["measures"] = {
            m: {
                k: block[m]["components"][i][k]
                for k in ("value", "share_of_total", "share_of_absolute")
            }
            for m in measures
        }
        rows.append(row)
    others = (
        {m: block[m]["others"] for m in measures}
        if block[measures[0]]["others"]
        else None
    )
    return rows, {m: block[m]["total"] for m in measures}, others


@_engine_errors
def gamma_contributions(a, p):
    """Total exposure decomposed by actual futures contract: value and share of each measure."""
    symbol, scope = _symbol(p), _scope(p)
    top = p.integer("top", None, 1, MAX_RANK)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        measures=list(h.CONTRIBUTION_MEASURES),
        scenario=scenario_meta(),
        units=dict(
            g.UNITS,
            share_of_total=h.NORMALIZED_UNITS["share_of_total"],
            share_of_absolute=h.NORMALIZED_UNITS["share_of_absolute"],
        ),
    )
    if run is None:
        return _no_data(base, reason, None, totals=None, contracts=[], others=None)
    c = a.gamma_contributions(symbol, run_id=run["run_id"], scope=scope, top=top)
    if c["status"] != "ok":
        return _no_data(
            base, c["reason"], c["snapshot"], totals=None, contracts=[], others=None
        )
    rows, totals, others = _pivot(c["by_future"], h.CONTRIBUTION_MEASURES)
    for row in rows:
        rank, contract = row["contract_rank"], row.pop("future")
        row.update(
            contract=contract,
            rank_label=rank_short(rank),
            label=f"{rank_short(rank)} · {contract}",
            coverage=c["coverage"]["by_future"].get(contract),
        )
    expiries = [
        dict(
            contract=f,
            option_expiry=e["option_expiry"],
            trading_class=e["trading_class"],
            expiry_kind=e["expiry_kind"],
        )
        for f, block in c["by_expiry"].items()
        for e in block[h.CONTRIBUTION_MEASURES[0]]["components"]
    ]
    present = list(c["coverage"]["by_future"])
    missing, notes = _missing_contracts(a, symbol, c["snapshot"], present)
    return dict(
        base,
        status="ok",
        reason=None,
        totals=totals,
        contracts=rows,
        others=others,
        quality=_quality(
            c["snapshot"],
            c["coverage"]["total"],
            contracts=present,
            expiries=expiries,
            parts=[(r["contract"], r["coverage"]) for r in rows],
            missing=missing,
            missing_expiries=_missing_expiries(a, symbol, run, present),
            warnings=notes,
        ),
    )


@_engine_errors
def gamma_expiry_contributions(a, p):
    """One future's exposure decomposed by its real option expiries."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        requested=dict(future=future, rank=rank),
        measures=list(h.CONTRIBUTION_MEASURES),
        scenario=scenario_meta(),
        units=dict(
            g.UNITS,
            share_of_total=h.NORMALIZED_UNITS["share_of_total"],
            share_of_absolute=h.NORMALIZED_UNITS["share_of_absolute"],
        ),
    )
    empty = dict(future=None, totals=None, expiries=[], others=None)
    if run is None:
        return _no_data(base, reason, None, **empty)
    c = a.gamma_contributions(symbol, run_id=run["run_id"], scope=scope)
    if c["status"] != "ok":
        return _no_data(base, c["reason"], c["snapshot"], **empty)
    if future is not None:
        contract = a.future(future)["local_symbol"]
    else:
        contract = next(
            (k for k, v in c["by_expiry"].items() if v["contract_rank"] == rank), None
        )
    block = c["by_expiry"].get(contract)
    if block is None:
        what = contract or f"rank {rank}"
        return _no_data(
            base, f"{what} has no options in this snapshot", c["snapshot"], **empty
        )
    rows, totals, others = _pivot(block, h.CONTRIBUTION_MEASURES)
    for row in rows:
        row["coverage"] = block["coverage"].get(row["expiry_id"])
    rank = block["contract_rank"]
    return dict(
        base,
        status="ok",
        reason=None,
        future=dict(
            contract=contract,
            future_con_id=block["future_con_id"],
            contract_rank=rank,
            rank_label=rank_short(rank),
            label=f"{rank_short(rank)} · {contract}",
        ),
        totals=totals,
        expiries=rows,
        others=others,
        quality=_quality(
            c["snapshot"],
            c["coverage"]["by_future"].get(contract),
            contracts=[contract],
            expiries=[
                dict(
                    contract=contract,
                    option_expiry=r["option_expiry"],
                    trading_class=r["trading_class"],
                    expiry_kind=r["expiry_kind"],
                )
                for r in rows
            ],
            parts=[(f"{contract} {r['label']}", r["coverage"]) for r in rows],
            missing_expiries=_missing_expiries(a, symbol, run, [contract]),
        ),
    )


@_engine_errors
def gamma_term(a, p):
    """Front .. Nth contract at one snapshot. Every rank up to ``depth`` gets a slot; a contract with
    no options in the snapshot is status 'no_data' with NULL measures, never 0."""
    symbol, scope = _symbol(p), _scope(p)
    depth = p.integer("depth", TERM_DEPTH, 1, MAX_RANK)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        depth=depth,
        measures=list(h.TERM_MEASURES),
        scenario=scenario_meta(),
        units=dict(g.UNITS, **h.NORMALIZED_UNITS),
    )
    if run is None:
        return _no_data(base, reason, None, total=None, rows=[])
    term = a.gamma_term_structure(symbol, run_id=run["run_id"], scope=scope)
    if term["status"] != "ok":
        return _no_data(base, term["reason"], term["snapshot"], total=None, rows=[])
    by_rank = {
        r["contract_rank"]: r for r in term["rows"] if r["contract_rank"] is not None
    }
    # The curve on the snapshot date names the contract at a rank even when it has no options collected.
    curve = {
        f["position"]: f
        for f in a.futures(symbol, on=term["snapshot"]["trading_date"])["futures"]
        if f["position"] is not None
    }
    is_tracked, note = _tracked(a, term["snapshot"])
    slots = []
    for rank in range(1, depth + 1):
        r, listed = by_rank.get(rank), curve.get(rank)
        if r is None and not (listed and is_tracked(listed)):
            continue  # not collected by design (outside the collector's months): absent, not missing
        contract = r["contract"] if r else listed["local_symbol"]
        slot = dict(
            contract_rank=rank,
            rank_label=rank_short(rank),
            contract_rank_label=g.rank_label(rank),
            contract=contract,
            label=f"{rank_short(rank)} · {contract}",
            status="ok" if r else "no_data",
            reason=None if r else "no options of this contract in the snapshot",
        )
        keys = (
            "future_con_id",
            "future_expiry",
            "future_price",
            *h.TERM_MEASURES,
            "share_of_total_gross",
            "cumulative_share_of_total_gross",
            "signed_gex_ratio",
            "gamma_regime",
            "normalized",
            "option_expiries",
            "coverage",
        )
        slot.update({k: (r or {}).get(k) for k in keys})
        slot["future_con_id"] = slot["future_con_id"] or (listed and listed["con_id"])
        slot.update(
            gamma_flip_proxy=(r or {}).get("signed_gex_zero_level"),
            distance_to_gamma_flip=(r or {}).get("distance_to_zero_level"),
            distance_to_gamma_flip_pct=(r or {}).get("distance_to_zero_level_pct"),
        )
        slots.append(slot)
    omitted = [
        r["contract"]
        for r in term["rows"]
        if r["contract_rank"] is None or r["contract_rank"] > depth
    ]
    present = [s for s in slots if s["status"] == "ok"]
    return dict(
        base,
        status="ok",
        reason=None,
        total=term["total"],
        rows=slots,
        omitted_contracts=omitted,
        quality=_quality(
            term["snapshot"],
            term["total"]["coverage"],
            contracts=[s["contract"] for s in present],
            expiries=_expiries_included(
                [
                    dict(future=s["contract"], option_expiries=s["option_expiries"])
                    for s in present
                ]
            ),
            parts=[(s["contract"], s["coverage"]) for s in present],
            missing=[
                {
                    k: s[k]
                    for k in (
                        "contract",
                        "future_con_id",
                        "contract_rank",
                        "rank_label",
                        "label",
                    )
                }
                for s in slots
                if s["status"] != "ok"
            ],
            missing_expiries=_missing_expiries(
                a, symbol, run, [s["contract"] for s in present]
            ),
            warnings=[note] if note else [],
        ),
    )


@_engine_errors
def gamma_price_profile(a, p):
    """static-IV gamma profile of one future over hypothetical futures prices, signed by a scenario."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    expiry, trading_class = _option_expiry(a, p, future)
    scenario = p.text("scenario", g.DEFAULT_SCENARIO, choices=tuple(g.SCENARIOS))
    weights = g.side_weights(g.SCENARIOS[scenario])
    grid = p.text("grid", choices=gp.GRID_MODES)
    range_, step = p.number("range"), p.number("step")
    if any(v is not None and not v > 0 for v in (range_, step)):
        raise ApiError(400, "range and step must be positive")
    settings = a.profile_settings(
        grid=grid,
        **{
            f"{k}_{'pct' if (grid or a.settings.profile_grid) == 'pct' else 'abs'}": v
            for k, v in (("range", range_), ("step", step))
        },
    )
    span, width = (
        (settings.range_pct, settings.step_pct)
        if settings.grid == "pct"
        else (settings.range_abs, settings.step_abs)
    )
    if 2 * round(span / width) + 1 > MAX_PROFILE_POINTS:
        raise ApiError(
            400,
            f"the price grid is limited to {MAX_PROFILE_POINTS} points: widen step or narrow range",
        )
    sel = _selection(future, rank, expiry, trading_class)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        requested=dict(future=future, rank=rank, expiry=expiry or "all"),
        scenario=scenario_meta(scenario),
        units=gp.UNITS,
        definitions=gp.DEFINITIONS,
    )
    empty = dict(
        future=None,
        option_expiry=_expiry_info(expiry, None),
        future_price=None,
        points=[],
        zero_crossings=[],
        nearest_zero_crossing=None,
        gross_gamma_max=None,
    )
    if run is None:
        return _no_data(base, reason, None, **empty)
    prof = a.gamma_price_profile(
        symbol, run_id=run["run_id"], scope=scope, settings=settings, **sel
    )
    if prof["status"] != "ok":
        return _no_data(base, prof["reason"], prof["snapshot"], **empty)
    fut = prof["futures"][0]
    run = prof["snapshot"]
    observed = a.gamma_profile(
        symbol,
        run_id=run["run_id"],
        scope=scope,
        scenarios=[scenario],
        with_strikes=False,
        **sel,
    )
    ofut, summary, expiries = _one_future(observed, expiry)
    curve = gp.scenario_profile(fut, *weights, settings.grid)
    peak = (fut["gross_gamma_peaks"] or {}).get("global_max")
    excluded = prof["total"]["excluded"]
    meta = prof["meta"]
    model_warnings = [
        f"{v['rows']} option rows excluded from the price profile: {reason}"
        for reason, v in excluded.items()
    ]
    return dict(
        base,
        status="ok",
        reason=None,
        future=_future_info(ofut),
        option_expiry=_expiry_info(expiry, summary.get("trading_class")),
        future_price=fut["reference_price"],
        axis="price",
        grid=meta["grid"],
        label=meta["label"],
        iv_model=meta["iv_model"],
        pricing_model=meta["pricing_model"],
        option_expiry_cutoff=meta["option_expiry_cutoff"],
        rate=meta["rate"],
        points=curve["points"],
        at_current=curve["at_current"],
        zero_crossings=curve["zero_crossings"],
        nearest_zero_crossing=curve["nearest_zero_crossing"],
        gross_gamma_max=peak,
        gross_gamma_zones=(fut["gross_gamma_peaks"] or {}).get("zones", []),
        model_check=dict(
            model_to_observed_gross=fut["model_to_observed_gross"],
            observed_at_current=fut["observed_at_current"],
        ),
        profile_coverage=dict(fut["coverage"], excluded=excluded),
        quality=_quality(
            run,
            g.coverage(summary),
            contracts=[ofut["future"]],
            expiries=_expiries_included([dict(ofut, option_expiries=expiries)]),
            parts=[
                (
                    f"{ofut['future']} {e['option_expiry']} {e['trading_class']}",
                    g.coverage(e),
                )
                for e in expiries
            ],
            warnings=model_warnings,
            missing_expiries=[]
            if expiry
            else _missing_expiries(a, symbol, run, [ofut["future"]]),
        ),
    )


DEALER_SCENARIO_NOTE = (
    "Hypothetical scenarios, not actual dealer gamma or real futures orders: open interest does not "
    "show who is long or short. Hedge estimates hold inventory fixed and omit existing hedges and other positions."
)
MAX_DEALER_MOVE = 20.0


@_engine_errors
def gamma_dealer_scenarios(a, p):
    """Scenarios A (dealers long calls, short puts) and B (short calls, long puts) of one future: net modeled
    dealer gamma, dealer GEX by strike, hedging regime, and the futures hedge change for +/- move USD/bbl."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    expiry, trading_class = _option_expiry(a, p, future)
    move = p.number("move")
    move = ds.DEFAULT_MOVE if move is None else move
    if not 0 < move <= MAX_DEALER_MOVE:
        raise ApiError(400, f"move must be in (0, {MAX_DEALER_MOVE:g}] price units")
    iv_shift, elapsed_days = p.number("iv_shift"), p.number("elapsed_days")
    if symbol != "CL" and (iv_shift is not None or elapsed_days is not None):
        raise ApiError(400, "IV and time scenarios are available for CL")
    iv_shift = ds.DEFAULT_IV_SHIFT if iv_shift is None else iv_shift
    elapsed_days = ds.DEFAULT_ELAPSED_DAYS if elapsed_days is None else elapsed_days
    if abs(iv_shift) > ds.MAX_IV_SHIFT:
        raise ApiError(
            400, f"iv_shift must be between ±{ds.MAX_IV_SHIFT:g} volatility points"
        )
    if not 0 <= elapsed_days <= ds.MAX_ELAPSED_DAYS:
        raise ApiError(
            400, f"elapsed_days must be between 0 and {ds.MAX_ELAPSED_DAYS:g}"
        )
    shock = (iv_shift, elapsed_days) if symbol == "CL" else None
    run, reason = _run(a, p, symbol, scope)
    requested = dict(future=future, rank=rank, expiry=expiry or "all", move=move)
    if shock is not None:
        requested.update(iv_shift=iv_shift, elapsed_days=elapsed_days)
    base = dict(
        symbol=symbol,
        requested=requested,
        hypothetical=True,
        positioning=POSITIONING,
        positioning_observed=False,
        note=DEALER_SCENARIO_NOTE,
        reference=dict(scenario=scenario_meta(), equals_scenario="A"),
        units=ds.UNITS,
        definitions=ds.DEFINITIONS,
    )
    empty = dict(
        future=None,
        option_expiry=_expiry_info(expiry, None),
        future_price=None,
        scenarios=[],
    )
    if run is None:
        return _no_data(base, reason, None, **empty)
    sel = _selection(future, rank, expiry, trading_class)
    prof = a.gamma_profile(
        symbol,
        run_id=run["run_id"],
        scope=scope,
        scenarios=[g.DEFAULT_SCENARIO],
        with_strikes=False,
        **sel,
    )
    if prof["status"] != "ok":
        return _no_data(base, prof["reason"], prof["snapshot"], **empty)
    fut, summary, expiries = _one_future(prof, expiry)
    run = prof["snapshot"]
    out = a.gamma_dealer_scenarios(
        symbol,
        run,
        fut["future_con_id"],
        expiries=[expiry] if expiry else None,
        trading_classes=[trading_class] if trading_class else None,
        move=move,
        sensitivity_shock=shock,
    )
    warnings = []
    if out.get("futures_multiplier_source") == "option_multiplier":
        warnings.append(
            "futures multiplier missing from the catalog: the option multiplier is used (one option "
            "exercises into one future)"
        )
    if out.get("static_iv"):
        excluded = out["static_iv"]["excluded"]
        # Rows without OI or gamma carry no exposure in either estimate; only excluded rows WITH gamma matter.
        warnings += [
            f"{v['rows']} option rows with gamma excluded from the Black-76 check: {k}"
            for k, v in excluded.items()
            if v["observed_gross"]
        ]
    short = out.get("short_dated_gamma_share")
    if short is not None and short >= 0.25:
        warnings.append(
            f"{short * 100:.0f}% of the gamma sits in options expiring within "
            f"{ds.SHORT_DATED_DAYS:g} days: the local estimate can differ a lot from the Black-76 check"
        )
    reference = dict(
        base["reference"],
        signed_gex_proxy=summary.get("signed_gex_proxy"),
        gross_gamma_exposure=summary.get("gross_gamma_exposure"),
    )
    if out["status"] != "ok":
        return dict(
            base,
            **empty,
            status="no_data",
            reason=out["reason"],
            reference=reference,
            quality=_quality(run, g.coverage(summary)),
        )
    return dict(
        base,
        status="ok",
        reason=None,
        reference=reference,
        future=_future_info(fut),
        option_expiry=_expiry_info(expiry, summary.get("trading_class")),
        future_price=summary["future_price"],
        **{
            k: out[k]
            for k in (
                "futures_multiplier",
                "futures_multiplier_source",
                "option_multipliers",
                "moves",
                "neutral_ratio",
                "pricing_model",
                "iv_model",
                "rate",
                "method_version",
                "gross_gamma_futures",
                "gross_gamma_exposure",
                "call_gamma_futures",
                "put_gamma_futures",
                "short_dated_gamma_share",
                "static_iv",
                "delta_sensitivity",
                "scenarios",
            )
        },
        quality=_quality(
            run,
            g.coverage(summary),
            contracts=[fut["future"]],
            expiries=_expiries_included([dict(fut, option_expiries=expiries)]),
            parts=[
                (
                    f"{fut['future']} {e['option_expiry']} {e['trading_class']}",
                    g.coverage(e),
                )
                for e in expiries
            ],
            warnings=warnings,
            missing_expiries=[]
            if expiry
            else _missing_expiries(a, symbol, run, [fut["future"]]),
        ),
    )


GAMMA_ENDPOINTS = {
    "gamma-calendar": gamma_calendar,
    "gamma-snapshot-heatmap": gamma_snapshot_heatmap,
    "gamma-dealer-scenarios": gamma_dealer_scenarios,
    "gamma-oi-changes": gamma_oi_changes,
    "gamma-oi-coverage": gamma_oi_coverage,
    "gamma-strikes": gamma_strikes,
    "gamma-compare": gamma_compare,
    "gamma-contracts": gamma_contracts,
    "gamma-contributions": gamma_contributions,
    "gamma-expiry-contributions": gamma_expiry_contributions,
    "gamma-term": gamma_term,
    "gamma-profile": gamma_price_profile,
    "gamma-flip-history": gamma_flip_history,
    "gamma-series": gamma_series,
    "gamma-heatmap": gamma_heatmap,
    "gamma-walls": gamma_walls,
}
