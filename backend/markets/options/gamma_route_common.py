"""Shared gamma request validation, snapshot selection and response metadata."""

from datetime import date, datetime, timedelta, timezone
from functools import wraps

from backend.markets.pricing import cme_calendar

from .analytics import gamma as g
from .analytics import gamma_history as h
from .analytics.service import COMPARISONS
from .api_common import ApiError
from .expiration import futures_last_trade
from .values import trading_date

SCOPES = ("full", "any")


MAX_RANK = 12


SERIES_LABELS = {"current": "Current", "previous": "Previous", "1w": "1W", "1m": "1M"}


POSITIONING = "inferred_not_observed"


SESSION_ROLLOVER_HOUR_ET = 18  # CME Globex: the next trading date starts at 18:00 ET


MAX_STALE_SESSIONS = (
    1  # a latest snapshot more than one trading session behind is stale
)


POSITIONING_NOTE = (
    "Open interest does not show who is long or short. The sign of every signed gamma figure comes "
    "from the scenario assumption: positioning is inferred, not observed."
)


def _engine_errors(route):
    """Engine validation errors as HTTP errors: unknown future / expiry 404, ambiguous or invalid 400."""

    @wraps(route)
    def wrapper(a, p):
        try:
            result = route(a, p)
        except LookupError as error:
            raise ApiError(
                400 if "ambiguous" in str(error) else 404, str(error)
            ) from None
        except ValueError as error:
            raise ApiError(400, str(error)) from None
        quality = result.get("quality") if isinstance(result, dict) else None
        if (
            quality
            and quality.get("snapshot")
            and p.text("run") is None
            and p.text("as_of") is None
        ):
            _add_freshness(a, quality)
        return result

    return wrapper


def _now():
    return datetime.now(timezone.utc)


def _sessions_between(earlier, later):
    """CME sessions after ``earlier`` up to and including ``later`` (ISO dates): weekends and CME holidays
    (pricing/cme_calendar.py, no settlement) are not sessions, so a snapshot from the day before a holiday is
    not stale on the holiday."""
    day, end, count = date.fromisoformat(earlier), date.fromisoformat(later), 0
    while day < end:
        day += timedelta(days=1)
        count += cme_calendar.is_session(day)
    return count


def _add_freshness(a, quality):
    """Latest-snapshot requests only (no ``run`` / ``as_of``): how old the snapshot is against the current
    trading session, and which of its option expiries have already expired. Both go to ``alerts``, shown
    unfolded: totals, walls and zero-gamma of a stale snapshot or of expired options describe no live position."""
    snap, now = quality["snapshot"], _now()
    current = trading_date(now, SESSION_ROLLOVER_HOUR_ET)
    captured = datetime.fromisoformat(snap["captured_at"].replace("Z", "+00:00"))
    behind = _sessions_between(snap["trading_date"], current)
    expired = []
    for row in a.db.execute(
        "SELECT f.local_symbol AS contract, f.symbol, e.expiry AS option_expiry, e.trading_class "
        "FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
        "JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
        "WHERE s.run_id = ? AND s.usable = 1 AND e.expiry <= ? ORDER BY e.expiry, f.local_symbol",
        (snap["run_id"], trading_date(now).replace("-", "")),
    ):
        item = dict(row)
        cutoff = futures_last_trade(
            item.pop("symbol"), item["trading_class"], item["option_expiry"]
        )
        if cutoff is not None and cutoff <= now:
            expired.append(item)
    quality["freshness"] = dict(
        as_of=now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        current_trading_date=current,
        snapshot_trading_date=snap["trading_date"],
        age_hours=round((now - captured).total_seconds() / 3600, 1),
        sessions_behind=behind,
        stale=behind > MAX_STALE_SESSIONS,
        expired_expiries=expired,
    )
    alerts = []
    if behind > MAX_STALE_SESSIONS:
        alerts.append(
            f"Stale snapshot: latest usable snapshot is from trading date {snap['trading_date']} "
            f"({behind} sessions before {current}, captured {quality['freshness']['age_hours']:.0f} h ago); "
            f"no newer usable snapshot exists - check the options collection"
        )
    if expired:
        names = ", ".join(
            f"{e['contract']} {e['option_expiry']} {e['trading_class']}"
            for e in expired
        )
        alerts.append(
            f"{len(expired)} option expir{'y has' if len(expired) == 1 else 'ies have'} already expired "
            f"and still count in this snapshot: {names}"
        )
    quality["alerts"] = alerts + quality.get("alerts", [])


def rank_short(rank):
    if rank is None:
        return "Expired"
    return {1: "Front", 2: "2nd", 3: "3rd"}.get(rank, f"{rank}th")


def scenario_meta(name=g.DEFAULT_SCENARIO):
    info = g.scenario_info(g.SCENARIOS[name])
    return dict(
        id=info["name"],
        **info,
        positioning=POSITIONING,
        positioning_observed=False,
        note=POSITIONING_NOTE,
    )


def _symbol(p):
    return p.text("symbol", "CL", pattern=r"[A-Z]{1,6}")


def _scope(p):
    return p.text("scope", "full", choices=SCOPES)


def _contract(a, p, *, rank_allowed=True):
    """(future, rank): an actual contract (local symbol or conId) or a rank at the snapshot (1 = front)."""
    future = p.text("future", pattern=r"[A-Za-z0-9]{1,16}")
    if not rank_allowed and p.text("rank") is not None:
        raise ApiError(
            400, "rank is not accepted here: pass future (an actual contract)"
        )
    rank = p.integer("rank", None, 1, MAX_RANK) if rank_allowed else None
    if future is not None and rank is not None:
        raise ApiError(400, "pass future (an actual contract) or rank, not both")
    if future is None and rank is None:
        raise ApiError(
            400, "future or rank is required" if rank_allowed else "future is required"
        )
    if future is not None:
        a.future(future)  # LookupError -> 404
    return future, rank


def _option_expiry(a, p, future):
    """(expiry YYYYMMDD or None = all expiries, trading class). Checked against an actual contract."""
    expiry = p.text("expiry", pattern=r"all|\d{8}|\d{4}-\d{2}-\d{2}")
    trading_class = p.text("class", pattern=r"[A-Za-z0-9]{1,12}")
    if expiry in (None, "all"):
        if trading_class is not None:
            raise ApiError(400, "class applies to one option expiry")
        return None, None
    expiry = expiry.replace("-", "")
    if future is not None:
        trading_class = a.expiry(future, expiry, trading_class)[
            "trading_class"
        ]  # unknown 404, ambiguous 400
    return expiry, trading_class


def _run(a, p, symbol, scope):
    """(snapshot run, reason): ``run`` (a snapshot run id) or the latest in-scope run at/before ``as_of``.
    Resolved once per request and passed on, so every part of a response reads the same snapshot."""
    run_id = p.integer(
        "run", None, -(10**9), 10**9
    )  # run ids < 0: recovered history (history_recovery)
    if run_id is not None and p.text("as_of") is not None:
        raise ApiError(400, "pass run or as_of, not both")
    return a.gamma_snapshot(symbol, run_id=run_id, as_of=p.moment("as_of"), scope=scope)


def _requested_at(p):
    run_id = p.text("run")
    return f"run {run_id}" if run_id else p.moment("as_of") or "latest"


def _missing_expiries(a, symbol, run, contracts):
    """Expiries of ``contracts`` the snapshot should hold but has no data for (failed / not captured):
    an 'all expiries' total without them understates the contract."""
    if run is None or not contracts:
        return []
    return [
        dict(
            contract=e["future"],
            option_expiry=e["option_expiry"],
            trading_class=e["trading_class"],
            expiry_kind=h.expiry_kind(e["trading_class"]),
            option_contracts=e["contracts"],
        )
        for e in a.gamma_missing_expiries(symbol, run["run_id"], contracts)
    ]


def _missing_expiry_warnings(missing):
    by_contract = {}
    for e in missing:
        by_contract.setdefault(e["contract"], []).append(
            f"{e['option_expiry']} {e['trading_class']}"
        )
    return [
        f"{c}: no data in the snapshot for option expiries {', '.join(v)}; all-expiry totals exclude them"
        for c, v in by_contract.items()
    ]


def _range(p):
    start, end = p.day("start"), p.day("end")
    if start and end and start > end:
        raise ApiError(400, "start must not be after end")
    return start, end


def _selection(future, rank, expiry, trading_class):
    return dict(
        futures=[future] if future is not None else None,
        ranks=[rank] if rank is not None else None,
        expiries=[expiry] if expiry else None,
        trading_classes=[trading_class] if trading_class else None,
    )


def _one_future(profile, expiry):
    """(future, summary, expiries) of a one-future gamma_profile: the expiry's summary or all_expiries."""
    fut = profile["futures"][0]
    if expiry is None:
        return fut, fut["all_expiries"], fut["expiries"]
    if len(fut["expiries"]) > 1:
        raise ApiError(
            400,
            f"Expiry {expiry} on {fut['future']} is ambiguous; trading classes: "
            + ", ".join(e["trading_class"] for e in fut["expiries"]),
        )
    return fut, fut["expiries"][0], fut["expiries"]


def _future_info(fut):
    rank = fut["contract_rank_at_snapshot"]
    return dict(
        contract=fut["future"],
        future_con_id=fut["future_con_id"],
        future_expiry=fut["future_expiry"],
        contract_rank=rank,
        contract_rank_label=fut["contract_rank_label"],
        rank_label=rank_short(rank),
        label=f"{rank_short(rank)} · {fut['future']}",
    )


def _expiry_info(expiry, trading_class):
    if expiry is None:
        return dict(selection="all", expiry=None, trading_class=None, expiry_kind=None)
    return dict(
        selection="one",
        expiry=expiry,
        trading_class=trading_class,
        expiry_kind=h.expiry_kind(trading_class),
    )


def _expiries_included(futures):
    return [
        dict(
            contract=x["future"],
            option_expiry=e["option_expiry"],
            trading_class=e["trading_class"],
            expiry_kind=h.expiry_kind(e["trading_class"]),
        )
        for x in futures
        for e in x["option_expiries"]
    ]


def _snapshot(run):
    if run is None:
        return None
    return dict(
        {
            k: run[k]
            for k in (
                "run_id",
                "trading_date",
                "captured_at",
                "first_captured_at",
                "run_status",
            )
        },
        full_chain=run["scope"]["full_chain"],
        filters=run["scope"]["filters"],
    )


def _coverage_warning(label, cov):
    return (
        f"{label}: gamma exposure from {cov['with_exposure']} of {cov['contracts']} option contracts "
        f"(OI on {cov['with_oi']}, gamma on {cov['with_gamma']}); totals are partial"
    )


def _tracked(a, run):
    """(is_tracked(futures catalog row), warning): the futures the snapshot's OWN collection run selected. A run
    that recorded no selection falls back to the latest run's selection, and the warning says so."""
    selected = a.gamma_tracked_futures(run["run_id"])
    if selected is None:
        return (lambda f: f["tracked"]), (
            f"snapshot run {run['run_id']} recorded no futures selection: missing "
            f"contracts are judged by the latest collection run's selection"
        )
    return (lambda f: f["con_id"] in selected), None


def _missing_contracts(a, symbol, run, present):
    """(missing, notes): futures the snapshot's run selected that are live on the snapshot date but have no
    options in the snapshot (e.g. every expiry failed). A curve total without them is not the whole curve."""
    if run is None:
        return [], []
    is_tracked, note = _tracked(a, run)
    curve = a.futures(symbol, on=run["trading_date"])["futures"]
    missing = [
        dict(
            contract=f["local_symbol"],
            future_con_id=f["con_id"],
            contract_rank=f["position"],
            rank_label=rank_short(f["position"]),
            label=f"{rank_short(f['position'])} · {f['local_symbol']}",
        )
        for f in curve
        if is_tracked(f)
        and f["position"] is not None
        and f["local_symbol"] not in set(present)
    ]
    return missing, [note] if note else []


def _quality(
    run,
    coverage,
    *,
    contracts=(),
    expiries=(),
    parts=(),
    warnings=(),
    missing=(),
    missing_expiries=(),
):
    """Snapshot time and coverage of a one-snapshot response. ``parts`` = [(label, coverage)] checked
    one by one (per contract / expiry), so a partial component is named, not hidden in a total.
    ``missing`` = tracked contracts absent from the snapshot (see _missing_contracts);
    ``missing_expiries`` = expiries of included contracts without data (see _missing_expiries)."""
    out = list(warnings)
    alerts = []  # coverage gaps that change the totals: shown unfolded, not as a collapsed note
    if missing:
        alerts.append(
            "no options in the snapshot for "
            + ", ".join(m["label"] for m in missing)
            + ": curve totals exclude them"
        )
    alerts += _missing_expiry_warnings(missing_expiries)
    if run is not None:
        if run["run_status"] != "ok":
            out.append(
                f"snapshot run {run['run_id']} finished with status {run['run_status']}"
            )
        if not run["scope"]["full_chain"]:
            out.append(
                f"snapshot run {run['run_id']} is a narrowed run, not a full chain: "
                f"{run['scope']['filters'] or 'fewer contracts requested than qualified'}"
            )
    partial = [
        _coverage_warning(label, c) for label, c in parts if c and not c["complete"]
    ]
    if coverage and not coverage["complete"] and not partial:
        partial.append(_coverage_warning("selection", coverage))
    return dict(
        snapshot_timestamp=run["captured_at"] if run else None,
        snapshot=_snapshot(run),
        coverage=coverage,
        complete=bool(coverage and coverage["complete"])
        and not missing
        and not missing_expiries,
        contracts_included=list(contracts),
        missing_contracts=list(missing),
        expiries_included=list(expiries),
        missing_expiries=list(missing_expiries),
        alerts=alerts,
        warnings=alerts + out + partial,
    )


MAX_SERIES_WARNINGS = 10


def _with_missing_expiries(a, symbol, points, enabled=True):
    """Each point / column gets ``missing_expiries`` of its own snapshot run and contract."""
    for p in points:
        run = dict(run_id=p.get("snapshot_run_id") or p.get("run_id"))
        p["missing_expiries"] = (
            _missing_expiries(a, symbol, run, [p["contract"]])
            if enabled and p.get("contract")
            else []
        )
    return points


def _series_quality(points, label=lambda p: p["trading_date"]):
    """Coverage of a time series: every point keeps its own ``coverage`` and ``missing_expiries``; partial
    points are counted and the first MAX_SERIES_WARNINGS named."""

    def problems(p):
        cov = p.get("coverage")
        out = (
            []
            if cov and cov["complete"]
            else [
                _coverage_warning(label(p), cov)
                if cov
                else f"{label(p)}: no coverage information"
            ]
        )
        return out + [
            f"{label(p)} {w}"
            for w in _missing_expiry_warnings(p.get("missing_expiries") or [])
        ]

    partial = [(p, problems(p)) for p in points]
    partial = [(p, w) for p, w in partial if w]
    warnings = [w for _, ws in partial for w in ws]
    if len(warnings) > MAX_SERIES_WARNINGS:
        warnings = warnings[:MAX_SERIES_WARNINGS] + [
            f"... and {len(warnings) - MAX_SERIES_WARNINGS} more"
        ]
    contracts = list(dict.fromkeys(p["contract"] for p in points if p.get("contract")))
    return dict(
        points=len(points),
        incomplete_points=len(partial),
        complete=bool(points) and not partial,
        first_snapshot=points[0]["captured_at"] if points else None,
        last_snapshot=points[-1]["captured_at"] if points else None,
        contracts_included=contracts,
        warnings=warnings,
    )


def _no_data(base, reason, run=None, **empty):
    return dict(
        base, status="no_data", reason=reason, quality=_quality(run, None), **empty
    )


def _compare_targets(p):
    """compare = previous,1w,1m and at most one custom date / datetime (reported as key 'custom')."""
    presets, custom = [], None
    for item in p.items("compare", list(COMPARISONS)):
        if item in COMPARISONS:
            presets.append(item)
        elif custom is not None:
            raise ApiError(400, "compare takes at most one custom date or datetime")
        else:
            custom = p.target("compare", value=item)
    return presets, custom


def _compare(a, p, symbol, scope, future, rank, expiry, trading_class, *, with_strikes):
    """gamma_compare on the request's current snapshot (the same run every other route reads)."""
    presets, custom = _compare_targets(p)
    run, reason = _run(a, p, symbol, scope)
    if run is None:
        return dict(
            status="no_data", reason=reason, current=None, comparisons={}
        ), custom
    c = a.gamma_compare(
        symbol,
        level="expiry" if expiry else "future",
        future=future,
        rank=rank,
        expiry=expiry,
        trading_class=trading_class,
        compare=presets,
        custom=custom,
        run_id=run["run_id"],
        scope=scope,
        with_strikes=with_strikes,
    )
    return c, custom


def _series_head(key, resolution, custom, **extra):
    snap = resolution["snapshot"] if resolution else None
    return dict(
        key=key,
        label=SERIES_LABELS.get(key, custom),
        status=resolution["status"] if resolution else "ok",
        requested_date=resolution and resolution["requested_date"],
        requested_at=resolution and resolution["requested_at"],
        reason=resolution and resolution["reason"],
        snapshot=_snapshot(snap),
        actual_date=snap["trading_date"] if snap else None,
        **extra,
    )


def _resolution_warnings(current_run, comparisons):
    out = []
    for key, entry in comparisons.items():
        res = entry["resolution"]
        requested = res["requested_date"] or res["requested_at"]
        if res["status"] != "ok":
            out.append(
                f"{key}: {res['reason']}"
                + (f" (requested {requested})" if requested else "")
            )
        elif res["snapshot"]["run_id"] == current_run["run_id"]:
            out.append(
                f"{key}: resolves to the current snapshot ({current_run['captured_at']}); changes are zero"
            )
    return out
