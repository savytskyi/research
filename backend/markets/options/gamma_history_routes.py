"""Gamma history, calendar and open-interest API routes."""

from datetime import date, datetime, timedelta, timezone

from .analytics import dealer_scenarios as ds
from .analytics import gamma as g
from .analytics import gamma_calendar as gc
from .analytics import gamma_history as h
from .analytics import gamma_profile as gp
from .analytics import gamma_snapshot_heatmap as gsh
from .analytics import gamma_store as store
from .analytics import oi_changes as oc
from .analytics.gamma_history_service import HEATMAP_METRICS
from .analytics.service import COMPARISONS
from .api_common import ApiError
from .expiration import cutoff_label
from .gamma_route_common import (
    POSITIONING,
    POSITIONING_NOTE,
    _compare,
    _contract,
    _engine_errors,
    _expiries_included,
    _expiry_info,
    _future_info,
    _missing_expiries,
    _no_data,
    _one_future,
    _option_expiry,
    _quality,
    _range,
    _requested_at,
    _resolution_warnings,
    _run,
    _scope,
    _selection,
    _series_head,
    _series_quality,
    _sessions_between,
    _snapshot,
    _symbol,
    _with_missing_expiries,
    rank_short,
    scenario_meta,
)
from .pipeline import windows_on

HEATMAP_DEFAULT_DAYS = {"daily": 90, "snapshot": 14}


HEATMAP_MAX_DAYS = {"daily": 365, "snapshot": 31}


WALL_FIELDS = (
    "future_price",
    "call_wall",
    "put_wall",
    "gross_wall",
    "largest_gross_gamma_strike",
    "top_strikes",
    "top_strikes_share",
    "coverage",
)


WALL_MOVES = {
    "call_wall": "largest_call_gamma_strike",
    "put_wall": "largest_put_gamma_strike",
    "largest_gross_gamma_strike": "largest_gross_gamma_strike",
}


SERIES_POINT_FIELDS = (
    "snapshot_run_id",
    "trading_date",
    "captured_at",
    "contract",
    "future_con_id",
    "contract_rank",
    "contract_rank_label",
    "future_price",
    "open_interest",
    "gross_gamma_exposure",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "signed_gex_proxy",
    "delta_oi",
    "delta_notional",
    "largest_gross_gamma_strike",
    "signed_gex_ratio",
    "gamma_regime",
    "roll_event",
    "old_contract",
    "new_contract",
    "rank_change",
    "change_from_previous",
    "coverage",
)


OI_TOP_DEFAULT, OI_TOP_MAX = 10, 50

OI_COVERAGE_DAYS, OI_COVERAGE_MAX_DAYS = 10, 60


def _history_params(a, p):
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    start, end = _range(p)
    granularity = p.text("granularity", "daily", choices=("daily", "snapshot"))
    return dict(
        symbol=symbol,
        future=future,
        rank=rank,
        start=start,
        end=end,
        scope=scope,
        granularity=granularity,
    )


def _history_base(args, s):
    rank = args["rank"]
    return dict(
        symbol=args["symbol"],
        view=s["view"],
        future=args["future"],
        rank=rank,
        rank_label=rank_short(rank) if rank else None,
        range=dict(start=args["start"], end=args["end"]),
        granularity=args["granularity"],
        status=s["status"],
        reason=None
        if s["status"] == "ok"
        else "no snapshot of the selection in the range",
        roll_markers=s["rolls"],
        scenario=scenario_meta(),
    )


@_engine_errors
def gamma_flip_history(a, p):
    """Gamma flip proxy (signed-GEX zero level of the static-IV profile) through time."""
    args = _history_params(a, p)
    f = a.gamma_flip_history(**args)
    points = [
        dict(
            {
                k: pt.get(k)
                for k in (
                    "snapshot_run_id",
                    "trading_date",
                    "captured_at",
                    "contract",
                    "contract_rank",
                    "future_price",
                    "roll_event",
                    "old_contract",
                    "new_contract",
                    "signed_gex_ratio",
                    "gamma_regime",
                    "profile_status",
                    "coverage",
                )
            },
            gamma_flip_proxy=pt["signed_gex_zero_level"],
            distance_to_gamma_flip=pt["distance_to_zero_level"],
            distance_to_gamma_flip_pct=pt["distance_to_zero_level_pct"],
            gamma_flip_crossings=pt["signed_gex_zero_levels"],
            signed_gex_at_current=pt["signed_gex_proxy"],
            signed_gex_at_current_model=pt["signed_gex_at_current_model"],
            gamma_flip_change=pt["zero_level_change"],
        )
        for pt in f["points"]
    ]
    _with_missing_expiries(a, args["symbol"], points)
    return dict(
        _history_base(args, f),
        axis=f["axis"],
        points=points,
        quality=_series_quality(points),
        units=dict(g.UNITS, **gp.UNITS),
        definitions=dict(
            f["definitions"],
            gamma_flip_proxy=gp.DEFINITIONS["signed_gex_zero_level"],
            signed_gex_at_current="observed signed GEX proxy (IBKR gamma) at the snapshot price",
            signed_gex_at_current_model="static-IV model value at the snapshot price",
        ),
    )


@_engine_errors
def gamma_series(a, p):
    """Contract view (one actual future) or rank view (rolling, with roll markers) of gamma metrics."""
    args = _history_params(a, p)
    s = a.gamma_series(**args)
    points = []
    for pt in s["points"]:
        point = {k: pt.get(k) for k in SERIES_POINT_FIELDS}
        point.update(
            call_wall=pt["call_gamma_wall"],
            put_wall=pt["put_gamma_wall"],
            gross_wall=pt["gross_gamma_wall"],
            gamma_flip_proxy=pt.get("signed_gex_zero_level"),
            distance_to_gamma_flip=pt.get("distance_to_zero_level"),
            distance_to_gamma_flip_pct=pt.get("distance_to_zero_level_pct"),
        )
        points.append(point)
    _with_missing_expiries(a, args["symbol"], points)
    return dict(
        _history_base(args, s),
        points=points,
        quality=_series_quality(points),
        units=s["units"],
        definitions=s["definitions"],
    )


@_engine_errors
def gamma_heatmap(a, p):
    """dates x strikes of one actual future (one option expiry or all summed); pivoted server-side."""
    symbol, scope = _symbol(p), _scope(p)
    future, _ = _contract(
        a, p, rank_allowed=False
    )  # a rolling rank would mix price axes of different contracts
    expiry, trading_class = _option_expiry(a, p, future)
    metric = p.text("metric", "gross_gamma_exposure", choices=HEATMAP_METRICS)
    granularity = p.text("granularity", "daily", choices=("daily", "snapshot"))
    start, end = _range(p)
    if end is None:
        latest, _ = a.gamma_snapshot(symbol, scope=scope)
        anchor = latest["trading_date"] if latest else date.today().isoformat()
    else:
        anchor = end
    if start is None:
        start = (
            date.fromisoformat(anchor)
            - timedelta(days=HEATMAP_DEFAULT_DAYS[granularity])
        ).isoformat()
    if start > anchor:
        raise ApiError(400, "start must not be after end")
    if (date.fromisoformat(anchor) - date.fromisoformat(start)).days > HEATMAP_MAX_DAYS[
        granularity
    ]:
        raise ApiError(
            400,
            f"{granularity} gamma heatmap range is limited to {HEATMAP_MAX_DAYS[granularity]} days",
        )
    hm = a.gamma_heatmap(
        symbol,
        future=future,
        expiry=expiry,
        trading_class=trading_class,
        metrics=[metric],
        start=start,
        end=end,
        granularity=granularity,
        scope=scope,
        strike_min=p.number("strike_min"),
        strike_max=p.number("strike_max"),
    )
    values = hm["layers"][metric]
    present = [v for line in values for v in line if v is not None]
    field = metric.removesuffix("_change")
    contract = a.future(future)["local_symbol"]
    columns = _with_missing_expiries(
        a, symbol, [dict(c, contract=contract) for c in hm["x"]], enabled=expiry is None
    )
    return dict(
        symbol=symbol,
        status=hm["status"],
        reason=None if hm["status"] == "ok" else "no snapshot in the range",
        future=contract,
        option_expiry=_expiry_info(expiry, trading_class),
        metric=metric,
        granularity=granularity,
        range=dict(start=start, end=end),
        unit=g.UNITS.get(field)
        or g.UNITS[field.removeprefix("call_").removeprefix("put_")],
        dates=[
            c["trading_date"] if granularity == "daily" else c["captured_at"]
            for c in hm["x"]
        ],
        columns=columns,
        strikes=hm["y"],
        values=values,
        value_range=dict(min=min(present), max=max(present)) if present else None,
        change=metric.endswith("_change"),
        scenario=scenario_meta() if "signed" in metric else None,
        quality=_series_quality(columns),
    )


HEATMAP_LOW_COVERAGE = 0.9


def _expected_windows(schedule, day):
    """Collection windows of the CURRENT schedule on ``day``; none before the cadence's ``since`` date, so days
    collected under an earlier schedule are not shown as missed slots."""
    if not schedule:
        return []
    since = (schedule.get("cadence") or {}).get("since")
    return [] if since and str(day) < since else windows_on(schedule, day)


@_engine_errors
def gamma_snapshot_heatmap(a, p):
    """Snapshot time x strike gamma and OI of one future (or the rolling front), over the last N CME sessions:
    every full-chain snapshot at its capture time, its futures quotes, OI changes by OI session, the gamma change
    split vs the previous snapshot, levels and the ±1σ implied move (options/analytics/gamma_snapshot_heatmap.py)."""
    symbol, scope = _symbol(p), _scope(p)
    future = p.text("future", "front", pattern=r"front|[A-Za-z0-9]{1,16}")
    con_id = (
        None if future == "front" else a.future(future)["con_id"]
    )  # LookupError -> 404
    expiry, trading_class = _option_expiry(a, p, None if con_id is None else future)
    if expiry and con_id is None:
        raise ApiError(400, "an option expiry belongs to one contract: pass future")
    expiry_id = a.expiry(future, expiry, trading_class)["id"] if expiry else None
    iv_expiry = p.text("iv_expiry", pattern=r"\d{8}")
    iv_class = p.text("iv_class", pattern=r"[A-Za-z0-9]{1,12}")
    iv_expiry_id = (
        a.expiry(future, iv_expiry, iv_class)["id"]
        if iv_expiry and con_id is not None
        else None
    )
    days = p.integer("days", 5, 1, 20)
    if days not in gsh.DAY_CHOICES:
        raise ApiError(400, f"days must be one of {gsh.DAY_CHOICES}")
    unit = p.text("unit", "usd_1pct", choices=("usd_1pct", "futures_1usd"))
    range_pct = p.number("range_pct")
    range_pct = 20.0 if range_pct is None else range_pct
    if not 1 <= range_pct <= 80:
        raise ApiError(400, "range_pct must be between 1 and 80")
    lo, hi = p.number("strike_min"), p.number("strike_max")
    if lo is not None and hi is not None and lo > hi:
        raise ApiError(400, "strike_min must not exceed strike_max")
    schedule = getattr(a, "schedule", None)
    from .slot_status import classify_all
    from .sync_history import evidence

    attempts, running = evidence(getattr(a, "root", None))
    now = getattr(a, "now", None) or datetime.now(timezone.utc)

    def windows(
        day,
    ):  # each expected slot with its state (options/slot_status.py): never 'missed' while open
        return classify_all(
            a.db, symbol, _expected_windows(schedule, day), now, attempts, running
        )

    t = gsh.heatmap(
        a.db,
        symbol,
        settings=a.gamma_settings(),
        atm_band=a.settings.smile_atm_band,
        future_con_id=con_id,
        expiry_id=expiry_id,
        iv_expiry_id=iv_expiry_id,
        end=p.day("end"),
        days=days,
        range_pct=range_pct,
        strike_min=lo,
        strike_max=hi,
        unit=unit,
        scope=scope,
        windows_on=windows,
    )
    quotes = gsh.price_quotes(
        a.db, [(c["run_id"], c["future_con_id"]) for c in t["columns"]]
    )
    session_contract = {
        s["trading_date"]: t["columns"][s["columns"][-1]]
        for s in t["sessions"]
        if s["columns"]
    }
    bars = gsh.session_ranges(
        a.db, [(c["future_con_id"], day) for day, c in session_contract.items()]
    )
    for s in t["sessions"]:
        c = session_contract.get(s["trading_date"])
        bar = bars.get((c["future_con_id"], s["trading_date"])) if c else None
        s["price_range"] = (
            dict(
                bar,
                contract=c["contract"],
                source="IBKR daily TRADES bar, full Globex session",
            )
            if bar
            else None
        )
    warnings = []
    for c in t["columns"]:
        c["quotes"] = quotes.get((c["run_id"], c["future_con_id"]), [])
        cov = c["coverage"]["exposure_coverage"]
        if cov is not None and cov < HEATMAP_LOW_COVERAGE:
            warnings.append(
                f"{c['contract']} snapshot {c['first_captured_at'][:16]}Z: gamma exposure for only "
                f"{cov:.0%} of contracts (missing values are left out, never zero)"
            )
    rolls = [c for c in t["columns"] if c["roll"]]
    if rolls:
        warnings.append(
            "Contract roll: "
            + ", ".join(
                f"{c['contract']} from {c['first_captured_at'][:10]}" for c in rolls
            )
            + ". Strikes on either side belong to different futures; nothing is differenced across it."
        )
    empty = [
        s["trading_date"] for s in t["sessions"] if s["session"] and not s["columns"]
    ]
    if empty:
        warnings.append(
            f"{len(empty)} session(s) without a full-chain snapshot: {', '.join(empty)} (left blank)"
        )
    cadence = (schedule or {}).get("cadence")
    return dict(
        t,
        future=future,
        option_expiry=_expiry_info(expiry, trading_class),
        schedule=dict(
            timezone=(schedule or {}).get("timezone", "America/New_York"),
            interval_hours=cadence.get("interval_hours")
            if cadence and cadence.get("enabled")
            else None,
            windows=list((schedule or {}).get("windows", ())),
            since=cadence.get("since") if cadence else None,
        ),
        oi_source=OI_SOURCE,
        scenario=scenario_meta(),
        warnings=warnings,
    )


CALENDAR_NOTE = (
    "Modeled from one snapshot: open interest and implied volatility are frozen (or IV shifted in "
    "parallel), only time and the hypothetical futures price change. Not a forecast of price, IV, OI or "
    "dealer flows; signed surfaces assume a dealer side that open interest does not show."
)


@_engine_errors
def gamma_calendar(a, p):
    """Calendarized gamma exposure: today's option book repriced (Black-76, frozen OI and IV) at each future
    calendar date x hypothetical futures price; calls and puts kept apart so the sign scenario is the reader's
    choice (options/analytics/gamma_calendar.py)."""
    symbol, scope = _symbol(p), _scope(p)
    future = p.text("future", "all", pattern=r"all|[A-Za-z0-9]{1,16}")
    fut = None if future == "all" else a.future(future)  # LookupError -> 404
    kind = p.text("kind", "all", choices=gc.KINDS)
    expiry, trading_class = _option_expiry(a, p, None if fut is None else future)
    if expiry and kind != "all":
        raise ApiError(400, "pass kind or one expiry, not both")
    horizon = p.integer("days", 30, 1, 90)
    if horizon not in gc.HORIZONS:
        raise ApiError(400, f"days must be one of {gc.HORIZONS}")
    lo, hi = p.number("price_min"), p.number("price_max")
    range_pct = p.number("range_pct")
    iv_shift = p.number("iv_shift")
    settings = gc.CalendarSettings(
        horizon_days=horizon,
        range_pct=20.0 if range_pct is None else range_pct,
        price_min=lo,
        price_max=hi,
        step=p.number("step"),
        iv_shift=0.0 if iv_shift is None else iv_shift,
        unit=p.text("unit", "usd_1pct", choices=gc.UNITS_CHOICES),
    )
    if settings.iv_shift not in gc.IV_SHIFTS:
        raise ApiError(400, f"iv_shift must be one of {gc.IV_SHIFTS} vol points")
    compare = p.text("compare", "none", choices=("none", "previous")) == "previous"
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        method_version=gc.METHOD_VERSION,
        hypothetical=True,
        positioning=POSITIONING,
        positioning_observed=False,
        note=CALENDAR_NOTE,
        requested=dict(
            future=future,
            kind=kind,
            expiry=_expiry_info(expiry, trading_class),
            days=horizon,
            range_pct=settings.range_pct,
            price_min=lo,
            price_max=hi,
            step=settings.step,
            iv_shift=settings.iv_shift,
            unit=settings.unit,
            compare=compare,
        ),
        scenarios=[
            dict(
                id=s.id,
                name=s.name,
                label=s.label,
                description=s.description,
                call_weight=s.call_weight,
                put_weight=s.put_weight,
            )
            for s in ds.SCENARIOS
        ],
        units=gc.UNITS,
        definitions=gc.DEFINITIONS,
        assumptions=gc.ASSUMPTIONS,
    )
    if run is None:
        return _no_data(base, reason, None)
    out = a.gamma_calendar(
        symbol,
        run,
        future=fut["con_id"] if fut else None,
        kind=kind,
        expiry=expiry,
        trading_class=trading_class,
        settings=settings,
        compare=compare,
        scope=scope,
    )
    if out["status"] != "ok":
        return _no_data(base, out["reason"], run)
    book, axis_id, refs = out["book"], out["axis_con_id"], out["book"].references
    contracts = book.contracts
    futures = []
    for con_id in sorted(
        {int(c) for c in book.future},
        key=lambda c: (out["ranks"].get(c) is None, out["ranks"].get(c) or 0),
    ):
        meta = contracts.get(con_id, {})
        ltd = meta.get("future_expiry")
        futures.append(
            dict(
                contract=meta.get("contract"),
                future_con_id=con_id,
                contract_rank=out["ranks"].get(con_id),
                reference_price=gc._sig(refs[con_id], 7),
                ratio_to_axis=gc._sig(refs[con_id] / refs[axis_id], 7),
                last_trade_date=f"{ltd[:4]}-{ltd[4:6]}-{ltd[6:8]}" if ltd else None,
                axis=con_id == axis_id,
            )
        )
    dates = {c["date"] for c in out["columns"]}
    futures_expiring = [
        dict(contract=x["contract"], date=x["last_trade_date"])
        for x in futures
        if x["last_trade_date"] in dates
    ]
    at_reference = gc.reference_comparison(
        book, axis_id, out["reference_line"][0], settings.unit
    )
    excluded = {
        k: dict(rows=v["rows"], observed_gross=gc._sig(v["observed_gross"]))
        for k, v in book.excluded.items()
    }
    warnings = []
    for k, v in excluded.items():
        if v["observed_gross"]:
            warnings.append(
                f"{v['rows']} option rows with gamma left out of the model ({k.replace('_', ' ')})"
            )
    if (
        at_reference["model_to_observed"] is not None
        and abs(at_reference["model_to_observed"] - 1) > 0.05
    ):
        warnings.append(
            f"model gamma at the reference differs from the observed IBKR gamma by "
            f"{(at_reference['model_to_observed'] - 1) * 100:+.1f}%: check IV and timestamps"
        )
    if fut is None and len(futures) > 1:
        warnings.append(
            "Several futures: each moves by the same % as "
            + futures[0]["contract"]
            + " (front-equivalent price axis); calendar spreads are scaled, not modeled."
        )
    if out["columns"][-1]["live_contracts"] == 0:
        empty = next(c["date"] for c in out["columns"] if c["live_contracts"] == 0)
        warnings.append(
            f"No live options of the selection from {empty}: every option in it expires before then."
        )
    missing = _missing_expiries(a, symbol, run, [x["contract"] for x in futures])
    quality = _quality(run, None, warnings=warnings, missing_expiries=missing)
    quality["complete"] = not missing
    quality["excluded"] = excluded
    quality["zero_oi_rows"] = book.zero_oi_rows
    comparison = out.get("comparison")
    surface_keys = (
        "reference_price",
        "rows",
        "step",
        "range",
        "columns",
        "expiries",
        "current",
        "calls",
        "puts",
        "dominant",
        "reference_line",
        "flips",
        "implied_move",
        "peaks",
        "expiry_steps",
    )
    return dict(
        base,
        status="ok",
        reason=None,
        snapshot=_snapshot(run),
        axis=next(x for x in futures if x["axis"]),
        futures=futures,
        futures_expiring=futures_expiring,
        levels=gc.calendar_levels(book.rows, refs, axis_id, contracts),
        at_reference=at_reference,
        model=dict(
            pricing="black76",
            iv="each option's observed IV (IBKR model, else mid, else tick 24), "
            "frozen"
            + (
                f", shifted {settings.iv_shift:+g} vol points"
                if settings.iv_shift
                else ""
            ),
            iv_shift=settings.iv_shift,
            oi="frozen at the snapshot",
            rate=out["rate"].rate,
            rate_source=out["rate"].source,
            rate_fallback=out["rate"].fallback,
            discounting=out["model"].discounting,
            move=out["model"].move,
            unit=settings.unit,
            eval_time=f"{settings.eval_time} {settings.eval_timezone}",
            option_expiry_cutoff=cutoff_label(
                gc.parse_time(expiry["cutoff"]) for expiry in out["expiries"]
            ),
            subsamples=settings.subsamples,
            day_count="ACT/365 calendar time",
        ),
        previous_snapshot=_snapshot(out["previous_snapshot"])
        if out.get("previous_snapshot")
        else None,
        comparison=comparison,
        comparison_reason=out.get("comparison_reason"),
        quality=quality,
        **{k: out[k] for k in surface_keys},
    )


@_engine_errors
def gamma_walls(a, p):
    """Call / put / gross walls and top-N gamma strikes now and at previous / 1W / 1M / custom."""
    symbol, scope = _symbol(p), _scope(p)
    future, rank = _contract(a, p)
    expiry, trading_class = _option_expiry(a, p, future)
    top = p.integer("top", 5, 1, 20)
    c, custom = _compare(
        a, p, symbol, scope, future, rank, expiry, trading_class, with_strikes=False
    )
    base = dict(
        symbol=symbol,
        requested=dict(future=future, rank=rank, expiry=expiry or "all"),
        top=top,
        units=g.UNITS,
        definitions=dict(
            g.DEFINITIONS,
            call_wall="strike with the largest call gross gamma exposure (ties -> lower strike)",
            put_wall="strike with the largest put gross gamma exposure (ties -> lower strike)",
            gross_wall="strike with the largest call + put gross gamma exposure",
        ),
    )
    current_run = (c.get("current") or {}).get("snapshot")
    if c["status"] != "ok":
        return _no_data(base, c["reason"], current_run, current=None, comparisons=[])
    sel = c["selection"]
    settings = a.gamma_settings(top_n=top)
    info = {}

    def walls(run_id):
        prof = a.gamma_profile(
            symbol,
            run_id=run_id,
            scope=scope,
            settings=settings,
            scenarios=[],
            **_selection(sel["future_con_id"], None, expiry, trading_class),
        )
        if prof["status"] != "ok":
            return dict.fromkeys(WALL_FIELDS)
        fut, s, expiries = _one_future(prof, expiry)
        info.setdefault("fut", fut)
        info.setdefault("expiries", expiries)
        info.setdefault("trading_class", s.get("trading_class"))
        price, gross = s["future_price"], s["gross_gamma_exposure"]
        return dict(
            future_price=price,
            call_wall=h.wall_point(s["call_gamma_wall"], price, gross),
            put_wall=h.wall_point(s["put_gamma_wall"], price, gross),
            gross_wall=h.wall_point(s["gross_gamma_wall"], price, gross),
            largest_gross_gamma_strike=s["largest_gross_gamma_strike"],
            top_strikes=s["top_strikes"],
            top_strikes_share=s["top_strikes_share"],
            coverage=g.coverage(s),
        )

    current = dict(
        _series_head("current", None, custom, contract=sel["contract"]),
        requested_at=_requested_at(p),
        contract_rank=sel["contract_rank_at_current"],
        **walls(current_run["run_id"]),
    )
    if (
        "fut" not in info
    ):  # e.g. an explicit trading class that the current snapshot does not hold
        return _no_data(
            base,
            "the current snapshot holds nothing of the selection",
            current_run,
            current=None,
            comparisons=[],
        )
    current["snapshot"], current["actual_date"] = (
        _snapshot(current_run),
        current_run["trading_date"],
    )
    comparisons = []
    for key, entry in c["comparisons"].items():
        snap = entry["resolution"]["snapshot"]
        changes = entry["changes"]
        comparisons.append(
            dict(
                _series_head(
                    key, entry["resolution"], custom, contract=sel["contract"]
                ),
                contract_rank=entry.get("contract_rank_at_base"),
                **(walls(snap["run_id"]) if snap else dict.fromkeys(WALL_FIELDS)),
                moves={w: changes[f] for w, f in WALL_MOVES.items()}
                if changes
                else None,
            )
        )
    fut = info["fut"]
    parts = [("current", current["coverage"])] + [
        (x["key"], x["coverage"]) for x in comparisons if x["coverage"]
    ]
    return dict(
        base,
        status="ok",
        reason=None,
        future=_future_info(fut),
        option_expiry=_expiry_info(expiry, info["trading_class"]),
        current=current,
        comparisons=comparisons,
        quality=_quality(
            current_run,
            current["coverage"],
            contracts=[fut["future"]],
            expiries=_expiries_included([dict(fut, option_expiries=info["expiries"])]),
            parts=parts,
            warnings=_resolution_warnings(current_run, c["comparisons"]),
            missing_expiries=[]
            if expiry
            else _missing_expiries(a, symbol, current_run, [fut["future"]]),
        ),
    )


OI_SIDES = ("all", "calls", "puts")


OI_GAMMA_UNITS = dict(
    usd_1pct="USD of delta notional per 1% move of the option's own underlying future (|Γ|·OI·mult·F²·0.01)",
    futures_1usd="equivalent futures contracts of delta per +1 USD/bbl move of the option's own underlying future "
    "(|Γ|·OI·option multiplier / futures multiplier)",
)


OI_SOURCE = dict(
    provider="Interactive Brokers TWS market data, generic tick 101 (option call / put open interest, ticks 27 / 28)",
    exchange="NYMEX (CME Group) exchange-reported open interest",
    publication=(
        "Published once per trading day for the prior session: it does not move intraday. Stored snapshots "
        "confirm it (three full-chain snapshots on 2026-10-29: 8,962 of 9,258 contracts identical, 2 "
        "different, the rest missing on one side)."
    ),
    volume=(
        "Volume is the current session's cumulative volume at the capture time (intraday, partial). It is not "
        "the trading that produced the OI change, which happened in the session(s) before the current trading date."
    ),
)


OI_DEFINITIONS = dict(
    oi_change="current OI − base OI of the SAME option contract (IBKR conId); contracts on one side only have none",
    added="sum of positive OI changes (contracts)",
    removed="sum of negative OI changes, as a positive amount",
    expired_oi="base OI of contracts whose series last trading cutoff passed before the current snapshot: ended "
    "by expiration (exercise, assignment or abandonment), not by closing trades",
    no_base_oi="current OI of contracts absent from the base snapshot (new listing, or not collected then): not counted as added",
    negative_change=(
        "OI left the contract: positions closed by both sides, or exercised / assigned (LO is American "
        "style). It is not a bearish signal, not customer liquidation and not a dealer position."
    ),
    gex="gross gamma exposure |Γ|·OI·scale of one snapshot: every call and put counts positively; no positioning claim",
    gex_change="current − base gross gamma exposure of the SAME contract (gamma-comparable contracts only)",
    gex_change_oi="OI-driven part: (OI now − OI base) · |Γ now| · scale now (Greeks and F held at today's values)",
    gex_change_reprice=(
        "repricing part: OI base · (|Γ now|·scale now − |Γ base|·scale base): gamma and the futures "
        "price moved; gex_change_oi + gex_change_reprice = gex_change exactly"
    ),
    signed_gex_proxy=(
        "calls +, puts −: a positioning ASSUMPTION (dealers long calls, short puts), not observed "
        "dealer gamma. OI does not show who is long or short."
    ),
    gamma_status=(
        "ok = both sides have gamma from the same computation (IBKR model / bid-ask mean), the same multipliers "
        "and underlying, and (USD) a futures price; otherwise gamma_missing, gamma_source_mismatch, "
        "spec_mismatch, price_missing or spec_missing: the OI change is kept, the gamma change is not"
    ),
    expired_gex="base gross gamma of contracts that expired before the current snapshot: not a decrease",
    no_base_gex="current gross gamma of contracts without a base observation: not an increase",
)


@_engine_errors
def gamma_oi_changes(a, p):
    """Daily option OI changes of one actual futures contract, contract by contract: top additions and
    reductions, net change by strike (calls / puts) and a per-expiry summary (options/analytics/oi_changes.py)."""
    symbol, scope = _symbol(p), _scope(p)
    future, _ = _contract(a, p, rank_allowed=False)
    expiry, trading_class = _option_expiry(a, p, future)
    side = p.text("side", "all", choices=OI_SIDES)
    limit = p.integer("limit", OI_TOP_DEFAULT, 1, OI_TOP_MAX)
    unit = p.text("unit", "usd_1pct", choices=oc.UNITS)
    sort = p.text("sort", "gamma", choices=oc.SORTS)
    target = p.target("compare", "previous")
    fut = a.future(future)
    run, reason = _run(a, p, symbol, scope)
    base = dict(
        symbol=symbol,
        requested=dict(
            future=fut["local_symbol"],
            expiry=expiry or "all",
            side=side,
            compare=target,
            limit=limit,
            unit=unit,
            sort=sort,
        ),
        future=dict(
            contract=fut["local_symbol"],
            future_con_id=fut["con_id"],
            multiplier=fut.get("multiplier"),
        ),
        option_expiry=_expiry_info(expiry, trading_class),
        source=OI_SOURCE,
        definitions=OI_DEFINITIONS,
        scenario=scenario_meta(),
        positioning=POSITIONING,
        positioning_note=POSITIONING_NOTE,
        units=dict(
            open_interest="contracts",
            volume="contracts",
            oi_change_pct="percent of base OI",
            dte="calendar days",
            gamma="IBKR gamma per option per +1 USD/bbl (multiplier not included)",
            gex=OI_GAMMA_UNITS[unit],
        ),
    )
    empty = dict(
        comparison=None,
        compatibility=None,
        totals=None,
        increases=[],
        decreases=[],
        strikes=[],
        expiries=[],
    )
    if run is None:
        return _no_data(base, reason, None, **empty)
    current = oc.contract_rows(a.db, run["run_id"], fut["con_id"])
    if not current:
        return _no_data(
            base,
            f"{fut['local_symbol']} has no options in snapshot run {run['run_id']}",
            run,
            **empty,
        )
    # Any usable run qualifies as the base (narrowed runs too): the change is per contract, and only contracts
    # present in both snapshots are compared.
    resolution = store.resolve_run(
        a.db, symbol, target, scope="any", current=run, futures=[fut["con_id"]]
    )
    base_run = resolution["snapshot"]
    compatible, why = oc.compatibility(run, base_run)
    oi_sessions = oc.oi_sessions(a.db, [run, base_run])
    if compatible:
        issue = oc.session_comparison(run, base_run, oi_sessions)
        if issue:
            compatible = False
            why = "The base capture must precede the current capture and carry an earlier exchange OI session."
    sessions = (
        _sessions_between(base_run["trading_date"], run["trading_date"])
        if base_run
        else None
    )
    comparison = dict(
        _series_head(
            "custom" if target not in COMPARISONS else target,
            resolution,
            target if target not in COMPARISONS else None,
        ),
        sessions_spanned=sessions,
    )
    compat = dict(
        compatible=compatible,
        reason=why,
        identity="IBKR option conId (same contract, never strike alone)",
        same_trading_date=bool(
            base_run and base_run["trading_date"] == run["trading_date"]
        ),
        sessions_spanned=sessions,
        current_oi_trading_date=oi_sessions[run["run_id"]],
        base_oi_trading_date=oi_sessions[base_run["run_id"]] if base_run else None,
    )
    if not compatible:
        return dict(
            base,
            status="incompatible" if base_run else "no_data",
            reason=why if base_run else (resolution["reason"] or why),
            quality=_quality(run, None, contracts=[fut["local_symbol"]]),
            **dict(empty, comparison=comparison, compatibility=compat),
        )
    rows = oc.match(
        current,
        oc.contract_rows(a.db, base_run["run_id"], fut["con_id"]),
        run,
        unit,
        a.settings.gex_move,
    )
    chosen = oc.select(rows, expiry, trading_class, side)
    warnings = []
    if sessions and sessions > 1:
        warnings.append(
            f"the change spans {sessions} trading sessions ({base_run['trading_date']} → "
            f"{run['trading_date']}): it is not a one-day change"
        )
    if not base_run["scope"]["full_chain"]:
        warnings.append(
            f"the comparison snapshot (run {base_run['run_id']}) is a narrowed run: contracts it did not "
            f"collect have no base and are not counted as OI added"
        )
    totals = oc.summarize(chosen)
    if totals["excluded_source_mismatch"]:
        warnings.append(
            f"{totals['excluded_source_mismatch']} contracts excluded: different IBKR market-data types "
            f"in the two snapshots"
        )
    if totals["gamma_excluded"]:
        warnings.append(
            "gamma change not compared for "
            + ", ".join(
                f"{n} contracts ({why.replace('_', ' ')})"
                for why, n in sorted(totals["gamma_excluded"].items())
            )
            + ": their OI change is kept, their gamma is in neither total"
        )
    return dict(
        base,
        status="ok",
        reason=None,
        comparison=comparison,
        compatibility=compat,
        current=_snapshot(run),
        totals=totals,
        increases=oc.top(chosen, "increase", limit, sort),
        decreases=oc.top(chosen, "decrease", limit, sort),
        strikes=oc.by_strike(chosen),
        expiries=oc.by_expiry(rows, run),
        quality=_quality(run, None, contracts=[fut["local_symbol"]], warnings=warnings),
    )


@_engine_errors
def gamma_oi_coverage(a, p):
    """Daily OI snapshot coverage of one actual future's options: per trading date (latest run of the day) the
    expected, captured and missing contracts and the coverage of each option expiry. Read from what the collector
    recorded; nothing is fetched and missing OI is never counted as zero (oi_changes.coverage)."""
    symbol = _symbol(p)
    future, _ = _contract(a, p, rank_allowed=False)
    days = p.integer("days", OI_COVERAGE_DAYS, 1, OI_COVERAGE_MAX_DAYS)
    fut = a.future(future)
    as_of = p.moment("as_of")
    runs = store.snapshot_runs(a.db, symbol, futures=[fut["con_id"]], as_of=as_of)
    rows = oc.coverage(a.db, runs, fut["con_id"], days)
    return dict(
        symbol=symbol,
        status="ok" if rows else "no_data",
        reason=None
        if rows
        else f"no usable snapshot holds {fut['local_symbol']} options",
        requested=dict(future=fut["local_symbol"], days=days, as_of=as_of or "latest"),
        future=dict(contract=fut["local_symbol"], future_con_id=fut["con_id"]),
        source=OI_SOURCE,
        definitions=dict(
            expected=(
                "contracts IBKR lists for the expiry (declared strikes × 2 rights, or the contracts "
                "requested when more); expiries the catalog knew at the capture and whose series-specific "
                "cut-off had not passed"
            ),
            captured="contracts of the run with an open-interest value",
            missing="expected − captured: "
            "not collected or no OI tick; never zero OI and never closed positions",
            oi_trading_date=(
                "session whose OI the snapshot carries: the CME session before its trading date "
                "(weekends and CME holidays skipped); IBKR OI changes overnight, never within a "
                "trading date"
            ),
            no_snapshot="CME session without a usable snapshot holding this future",
            holiday=(
                "CME holiday: no settlement and no new OI, so no snapshot is expected; the next "
                "session's snapshot carries the OI of the session before the holiday"
            ),
        ),
        days=rows,
    )
