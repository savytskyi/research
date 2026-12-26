"""HTTP API for options analytics: request validation and frontend-shaped responses.

frontend/server/options/optionsAnalytics.ts runs ``python -m backend.markets.options.api <endpoint> '<json params>'`` for
each /api/options/<endpoint> request and relays the one JSON envelope printed here:
{"ok": true, "data": {...}} or {"ok": false, "status": 400 | 404, "error": "..."}.

Every number comes from options.analytics (OptionsAnalytics). This module only validates
parameters, selects fields, and attaches snapshot metadata (resolved snapshot, completeness,
warnings). See docs/options-api.md.
"""

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

from .analytics import AnalyticsSettings, OptionsAnalytics, snapshots
from .expiration import futures_last_trade
from .analytics import chain_analytics, formulas, iv_term, oi_changes, queries, trading
from .analytics.session import Session
from .analytics.service import COMPARISONS, HEATMAP_METRICS, RANKINGS, SIDES
from .api_common import ApiError, Params, _in_range
from .gamma_api import GAMMA_ENDPOINTS
from .pipeline import last_completed_window, last_pipeline_state, schedule_settings
from .rates import rate_provider
from .store import OptionsStore, default_path, exists as store_exists
from .volatility.metrics import constant_maturity
from .volatility.skew import wing_iv
from .config import read_config
from backend.common.volatility import ovx_unavailable
from backend.common.paths import ROOT
from backend.storage import LockTimeout

SMILE_MODES = ("otm", "calls", "puts", "both")
X_MODES = ("strike", "moneyness")
SERIES_LABELS = {
    "current": "Current",
    "prior": "Prior snapshot",
    "previous": "Previous day",
    "1w": "1W",
    "1m": "1M",
}
MAX_COMPARE = 6
IV_DETAIL = ("model_iv", "bid_iv", "ask_iv", "open_interest", "volume")
MOVER_METRICS = (
    "oi_increase",
    "oi_decrease",
    "volume",
    "volume_spike",
    "iv_increase",
    "iv_decrease",
    "gross_gamma",
)
MOVER_LABELS = {
    "oi_increase": "Largest OI additions",
    "oi_decrease": "Largest OI reductions",
    "oi": "Highest OI",
    "volume": "Highest volume",
    "volume_spike": "Largest volume spike",
    "iv_increase": "Largest IV increases",
    "iv_decrease": "Largest IV decreases",
    "gross_gamma": "Largest gamma concentrations",
    "signed_gex_abs": "Largest |signed GEX proxy|",
}
HEATMAP_DEFAULT_DAYS = {"daily": 180, "snapshot": 14}
HEATMAP_MAX_DAYS = {"daily": 730, "snapshot": 31}
HEATMAP_UNITS = {
    "oi": "contracts",
    "oi_change": "contracts",
    "volume": "contracts",
    "volume_spike": "ratio",
    "iv": "decimal",
    "iv_change": "decimal",
    "gamma_oi": "futures_delta_per_usd",
    "gross_gamma_exposure": "usd_per_1pct",
    "signed_gex_proxy": "usd_per_1pct",
}
SIDE_PREFIXES = (("call", "call_"), ("put", "put_"), ("total", ""))
VOLUME_NOTE = (
    "Volume is cumulative per session: the baseline uses, for each prior trading date, the snapshot taken "
    "at the same time before the session close as the current one (dates without one are skipped)."
)
OI_NOTE = (
    "OI changes use the same contracts and feed from an earlier exchange OI session."
)


def gex_definitions(settings):
    return dict(
        gamma="Change in option delta per one quoted price unit of the future",
        gamma_oi="Gamma x open interest (futures delta change per quoted price unit)",
        gross_gamma_exposure=f"|gamma| x OI x point value x F^2 x {settings.gex_move} "
        f"(USD change of futures delta-notional for a {settings.gex_move:.0%} move; every option "
        f"counts positively, no positioning claim)",
        signed_gex_proxy="+gross for calls, -gross for puts. A sign convention that assumes customers are net long "
        "puts and short calls. Open interest does not show who is long or short: this is NOT "
        "dealer gamma.",
        gex_move=settings.gex_move,
    )


def _expiry(a, p):
    future = p.text("future", required=True, pattern=r"[A-Za-z0-9]{1,16}")
    expiry = p.text(
        "expiry", required=True, pattern=r"\d{8}|\d{4}-\d{2}-\d{2}"
    ).replace("-", "")
    trading_class = p.text("class", pattern=r"[A-Za-z0-9]{1,12}")
    try:
        resolved = a.expiry(future, expiry, trading_class)
        symbol = p.text("symbol", pattern=r"[A-Z]{1,6}")
        if symbol is not None and symbol != resolved["symbol"]:
            raise ApiError(404, "Expiry does not belong to the requested product")
        return resolved
    except LookupError as error:
        raise ApiError(400 if "ambiguous" in str(error) else 404, str(error)) from None


def _resolution(resolution, **extra):
    """A snapshot resolution with the resolved snapshot's completeness ratios."""
    snap = resolution["snapshot"]
    return dict(
        resolution,
        snapshot=snap and dict(snap, completeness=snapshots.completeness(snap)),
        **extra,
    )


def _warnings(resolutions):
    """Missing comparisons, and comparisons that are not strictly earlier than current (a target at or
    after the current snapshot, e.g. while replaying with as_of): their changes are zero or reversed."""
    out = []
    current = (resolutions.get("current") or {}).get("snapshot")
    for name, r in resolutions.items():
        snap = r["snapshot"]
        if r["status"] != "ok":
            requested = r.get("requested_date") or r.get("requested_at")
            out.append(
                f"{name}: {r['reason']}"
                + (f" (requested {requested})" if requested else "")
            )
        elif name != "current" and current and snap["run_id"] == current["run_id"]:
            out.append(
                f"{name}: resolves to the current snapshot ({snap['captured_at']})"
            )
        elif (
            name != "current"
            and current
            and snap["captured_at"] > current["captured_at"]
        ):
            out.append(
                f"{name}: resolved snapshot {snap['captured_at']} is after the current snapshot "
                f"{current['captured_at']}"
            )
    return out


def _compare_key(target):
    return target if target in COMPARISONS else "custom"


def freshness(a, exp, as_of, now=None, symbol=None, schedule=None):
    """How current the expiry's data is: its latest completed snapshot (regardless of ``as_of``) and age;
    ``stale`` = a scheduled snapshot was due since then (the latest predates the most recent completed schedule
    window, config ``pipeline.windows``), so nights and weekends are not stale; how many completed snapshots
    exist (1 = no history to compare with yet); and the last scheduled sync attempt
    (state/options_pipeline_<SYMBOL>.json, which also records connection failures that leave no run row)."""
    now = now or datetime.now(timezone.utc)
    product = symbol or exp.get("symbol") or "CL"
    settings = schedule or (getattr(a, "schedule", None) if product == "CL" else None)
    expected = last_completed_window(
        settings or schedule_settings(getattr(a, "config", {}), product), now
    )
    cutoff = futures_last_trade(product, exp.get("trading_class"), exp["expiry"])
    if expected and cutoff and snapshots.utc_timestamp(cutoff) <= expected["start"]:
        expected = None
    latest = snapshots.latest_snapshot(a.db, exp["id"])
    count = a.db.execute(
        "SELECT COUNT(*) FROM option_expiry_snapshots WHERE expiry_id = ? AND usable = 1",
        (exp["id"],),
    ).fetchone()[0]
    age = None
    if latest:
        age = (
            now - datetime.fromisoformat(latest["captured_at"].replace("Z", "+00:00"))
        ).total_seconds() / 3600
    state = last_pipeline_state(getattr(a, "root", ROOT), product) or {}
    return dict(
        latest_captured_at=latest and latest["captured_at"],
        latest_trading_date=latest and latest["trading_date"],
        age_hours=None if age is None else round(age, 2),
        expected_window=expected,
        expired=cutoff is not None and cutoff <= now,
        stale=latest is None
        or bool(expected and latest["captured_at"] < expected["start"]),
        replay=as_of is not None,
        snapshots=count,
        history=count > 1,
        last_attempt=state.get("last_attempt"),
        last_success=state.get("last_success"),
    )


# Catalog -------------------------------------------------------------------------------------
def futures(a, p):
    symbol = p.text("symbol", a.settings.symbol, pattern=r"[A-Z]{1,6}")
    spec = getattr(a, "config", {}).get("underlyings", {}).get(symbol, {})
    response = a.futures(symbol, on=p.day("on"))
    return dict(
        response,
        **{key: spec[key] for key in ("price_unit", "exercise_styles") if key in spec},
    )


def expiries(a, p):
    future = p.text("future", required=True, pattern=r"[A-Za-z0-9]{1,16}")
    try:
        return a.expiries(future, on=p.day("on"))
    except LookupError as error:
        raise ApiError(404, str(error)) from None


def snapshot_list(a, p):
    exp = _expiry(a, p)
    cursor = p.text(
        "cursor", pattern=r"[0-9T:.\-Z]+\|-?\d+"
    )  # run ids < 0: recovered history
    cutoff = p.moment("as_of")
    page = a.snapshot_list(
        exp,
        as_of=cutoff,
        start=p.day("start"),
        end=p.day("end"),
        limit=p.integer("limit", 100, 1, 1000),
        before=cursor.split("|") if cursor else None,
        include_unusable=p.flag("include_incomplete"),
    )
    presets = a.snapshots(exp, cutoff)["snapshots"]
    return dict(
        status="ok" if page["snapshots"] else "no_data",
        expiry=page["expiry"],
        presets={k: _resolution(r) for k, r in presets.items()},
        snapshots=page["snapshots"],
        history=page["history"],
        next_cursor="|".join(map(str, page["next_before"]))
        if page["next_before"]
        else None,
    )


# Smile ---------------------------------------------------------------------------------------
def smile(a, p):
    exp = _expiry(a, p)
    as_of = p.moment("as_of")
    mode = p.text("mode", "otm", choices=SMILE_MODES)
    x_mode = p.text("x", "strike", choices=X_MODES)
    compare = [
        p.target("compare", value=c)
        for c in p.items("compare", ["previous", "1w", "1m"])
    ]
    if "current" in compare or len(compare) > MAX_COMPARE:
        raise ApiError(
            400,
            f"compare takes up to {MAX_COMPARE} of prior, previous, 1w, 1m, dates or datetimes",
        )
    series, seen = [], {}
    for key in ["current"] + list(dict.fromkeys(compare)):
        s = a.smile(exp, key, as_of)
        info = s["expiry"]
        r = _resolution(s["snapshot"])
        run_id = (r["snapshot"] or {}).get("run_id")
        series.append(
            dict(
                key=key,
                label=SERIES_LABELS.get(key, key),
                status=s["status"],
                requested_date=r["requested_date"],
                requested_at=r["requested_at"],
                reason=r["reason"],
                snapshot=r["snapshot"],
                duplicate_of=seen.get(run_id),
                future_price=s["future_price"],
                atm_iv=s["atm_iv"],
                curves=_smile_curves(s, mode, x_mode),
            )
        )
        if run_id is not None:
            seen.setdefault(run_id, key)
    return dict(
        status=series[0]["status"],
        expiry=info,
        mode=mode,
        x_mode=x_mode,
        x_label="Strike" if x_mode == "strike" else "Moneyness (K/F - 1, %)",
        atm_band=a.settings.smile_atm_band,
        series=series,
        warnings=_warnings({s["key"]: s for s in series}),
    )


def _smile_curves(s, mode, x_mode):
    def x(point):
        return point["strike"] if x_mode == "strike" else point["moneyness_pct"]

    def right(points):
        return [
            dict(
                x=x(q),
                strike=q["strike"],
                moneyness_pct=q["moneyness_pct"],
                iv=q["iv"],
                iv_source=q["iv_source"],
                quoted=q["quoted"],
                **{k: q[k] for k in IV_DETAIL},
            )
            for q in points
        ]

    if mode == "otm":
        # `contracts`: the call/put the OTM point was built from, with their IV candidates, OI and volume.
        return {
            "otm": [
                dict(
                    x=x(q),
                    strike=q["strike"],
                    moneyness_pct=q["moneyness_pct"],
                    iv=q["iv"],
                    source_right=q["source_right"],
                    quoted=any(v["quoted"] for v in q["raw"].values()),
                    contracts=[
                        dict(
                            right=k,
                            iv=q["call_iv" if k == "C" else "put_iv"],
                            iv_source=v["iv_source"],
                            **{f: v[f] for f in IV_DETAIL},
                        )
                        for k, v in sorted(q["raw"].items())
                    ],
                )
                for q in s["points"]
            ]
        }
    curves = {"calls": right(s["call_points"]), "puts": right(s["put_points"])}
    return curves if mode == "both" else {mode: curves[mode]}


# Strike-level endpoints ----------------------------------------------------------------------
def _expiry_session(a, exp):
    symbol = exp["symbol"]
    if symbol == a.settings.symbol or not hasattr(a, "config"):
        return a
    settings = AnalyticsSettings.from_config(a.config, symbol)
    return OptionsAnalytics(a.db, settings, refresh=False, rates=a.rates)


def _strike_data(a, p, compare_default="previous"):
    exp = _expiry(a, p)
    a = _expiry_session(a, exp)
    compare = p.target("compare", compare_default) if compare_default else None
    data = a.strikes(
        exp, p.moment("as_of"), compare=None if compare in COMPARISONS else compare
    )
    resolutions = {"current": _resolution(data["snapshots"]["current"])}
    key = None
    if compare:
        key = _compare_key(compare)
        resolutions["comparison"] = _resolution(data["snapshots"][key], key=key)
    rows = _in_range(data["strikes"], p.number("strike_min"), p.number("strike_max"))
    meta = dict(
        status=data["status"],
        expiry=data["expiry"],
        future_price=data["future_price"],
        snapshots=resolutions,
        warnings=_warnings(resolutions),
    )
    return data, rows, key, meta


def open_interest(a, p):
    data, rows, k, meta = _strike_data(a, p)
    out = []
    for r in rows:
        row = dict(strike=r["strike"], moneyness_pct=r["moneyness_pct"])
        for side, prefix in SIDE_PREFIXES:
            row.update(
                {
                    f"{side}_oi": r[f"{prefix}open_interest"],
                    f"{side}_oi_compare": r[f"{prefix}open_interest_{k}"],
                    f"{side}_oi_change": r[f"{prefix}oi_change_{k}"],
                    f"{side}_oi_change_pct": r[f"{prefix}oi_change_pct_{k}"],
                    f"{side}_oi_change_flag": r[f"{prefix}oi_change_flag_{k}"],
                }
            )
        out.append(row)
    return dict(
        meta,
        comparison_issue=data.get("oi_issues", {}).get(k),
        notes=[OI_NOTE],
        strikes=out,
    )


def volume(a, p):
    data, rows, _, meta = _strike_data(a, p, compare_default=None)
    out = []
    for r in rows:
        row = dict(strike=r["strike"], moneyness_pct=r["moneyness_pct"])
        for side, prefix in SIDE_PREFIXES:
            row.update(
                {
                    f"{side}_volume": r[f"{prefix}volume"],
                    f"{side}_volume_avg": r[f"{prefix}volume_baseline_mean"],
                    f"{side}_volume_avg_count": r[f"{prefix}volume_baseline_count"],
                    f"{side}_volume_spike": r[f"{prefix}volume_spike"],
                    f"{side}_volume_spike_flag": r[f"{prefix}volume_spike_flag"],
                    f"{side}_volume_oi": r[f"{prefix}volume_oi"],
                }
            )
        out.append(row)
    return dict(meta, baseline=data["baseline"], notes=[VOLUME_NOTE], strikes=out)


def gamma_exposure(a, p):
    data, rows, k, meta = _strike_data(a, p)
    out = []
    for r in rows:
        row = dict(
            strike=r["strike"],
            moneyness_pct=r["moneyness_pct"],
            call_gamma=r["call_gamma"],
            put_gamma=r["put_gamma"],
            comparison_coverage=r["comparison_coverage"].get(k),
        )
        for side, prefix in SIDE_PREFIXES:
            for field in ("gamma_oi", "gross_gamma_exposure", "signed_gex_proxy"):
                row.update(
                    {
                        f"{side}_{field}": r[f"{prefix}{field}"],
                        f"{side}_{field}_compare": r[f"{prefix}{field}_{k}"],
                        f"{side}_{field}_change": r[f"{prefix}{field}_change_{k}"],
                    }
                )
        out.append(row)
    return dict(
        meta,
        multiplier=data["expiry"]["multiplier"],
        definitions=gex_definitions(a.settings),
        strikes=out,
    )


# Chain ---------------------------------------------------------------------------------------
CHAIN_FIELDS = (
    "strike",
    "right",
    "local_symbol",
    "moneyness_pct",
    "open_interest",
    "volume",
    "volume_oi",
    "iv",
    "iv_source",
    "bid",
    "ask",
    "last",
    "midpoint",
    "multiplier",
    "price_magnifier",
    "currency",
    "market_data_type",
    "captured_at",
    "last_tick_at",
    "status",
    "delta",
    "gamma",
    "theta",
    "vega",
    "gamma_oi",
    "gross_gamma_exposure",
    "signed_gex_proxy",
)


def chain(a, p):
    """Every contract of the current snapshot with OI/IV changes against previous, 1W and 1M."""
    exp = _expiry(a, p)
    lo, hi = p.number("strike_min"), p.number("strike_max")
    cutoff = p.moment("as_of")
    data = _expiry_session(a, exp).chain(exp, cutoff)
    capture_freshness = freshness(a, exp, cutoff)
    resolutions = {k: _resolution(r, key=k) for k, r in data["snapshots"].items()}
    rows = []
    for r in _in_range(data["contracts"], lo, hi):
        row = {k: r[k] for k in CHAIN_FIELDS}
        row.update(
            volume_avg=r["volume_baseline_mean"],
            volume_avg_count=r["volume_baseline_count"],
            volume_spike=r["volume_spike"],
            volume_spike_flag=r["volume_spike_flag"],
            volume_change_matched=r["volume_change_matched"],
        )
        for c in COMPARISONS:
            row.update(
                {
                    f"oi_change_{c}": r[f"oi_change_{c}"],
                    f"oi_change_flag_{c}": r[f"oi_change_flag_{c}"],
                    f"iv_change_vol_points_{c}": r[f"iv_change_vol_points_{c}"],
                }
            )
        rows.append(row)
    snapshot = resolutions["current"]["snapshot"]
    oi_session = oi_changes.oi_session(a.db, snapshot) if snapshot else None
    analytics = None
    if exp.get("symbol") != "CL":
        if isinstance(a.db, Session):
            a.db.release()
        analytics = chain_analytics.stored_chain(
            exp,
            _in_range(data["contracts"], lo, hi),
            resolutions["current"]["snapshot"],
            a.rates,
        )
    return dict(
        status=data["status"],
        expiry=data["expiry"],
        snapshots=resolutions,
        warnings=_warnings(resolutions),
        baseline=data["baseline"],
        definitions=gex_definitions(a.settings),
        notes=[OI_NOTE, VOLUME_NOTE],
        freshness=capture_freshness,
        oi_trading_date=oi_session,
        quote_age_limit_seconds=chain_analytics.POLICY.max_quote_age_seconds,
        contracts=rows,
        analytics=analytics,
    )


# Movers --------------------------------------------------------------------------------------
def movers(a, p):
    exp = _expiry(a, p)
    as_of = p.moment("as_of")
    side = p.text("side", "combined", choices=SIDES)
    against = p.text("against", "previous", choices=COMPARISONS)
    metrics = p.items("metrics", list(MOVER_METRICS), choices=tuple(RANKINGS))
    limit = p.integer("limit", 10, 1, 50)
    data = a.strikes(exp, as_of) if side == "combined" else a.chain(exp, as_of)
    resolutions = {
        "current": _resolution(data["snapshots"]["current"]),
        "comparison": _resolution(data["snapshots"][against], key=against),
    }
    short_history = data["baseline"]["snapshots"] < a.settings.volume_min_periods
    rankings = {}
    for metric in metrics:
        ranked = a.movers(exp, metric, side, against=against, limit=limit, data=data)
        # Why a ranking is empty: missing comparison snapshot / too short volume history / nothing qualifies.
        status = (
            "ok"
            if ranked["rows"]
            else "no_data"
            if data["status"] != "ok"
            else "no_comparison"
            if "{against}" in RANKINGS[metric][0]
            and resolutions["comparison"]["status"] != "ok"
            else "insufficient_history"
            if metric == "volume_spike" and short_history
            else "empty"
        )
        rankings[metric] = dict(
            label=MOVER_LABELS[metric],
            field=RANKINGS[metric][0].format(against=against),
            status=status,
            rows=[_mover_row(r, against, side) for r in ranked["rows"]],
        )
    return dict(
        status=data["status"],
        expiry=data["expiry"],
        side=side,
        against=against,
        snapshots=resolutions,
        warnings=_warnings(resolutions),
        rankings=rankings,
    )


def _mover_row(r, against, side):
    contract = side != "combined"
    return dict(
        rank=r["rank"],
        rank_value=r["rank_value"],
        strike=r["strike"],
        right=r.get("right"),
        local_symbol=r.get("local_symbol"),
        moneyness_pct=r["moneyness_pct"],
        open_interest=r["open_interest"],
        oi_compare=r[f"oi_{against}"] if contract else r[f"open_interest_{against}"],
        oi_change=r[f"oi_change_{against}"],
        oi_change_pct=r[f"oi_change_pct_{against}"],
        volume=r["volume"],
        volume_avg=r["volume_baseline_mean"],
        volume_spike=r["volume_spike"],
        iv=r["iv"],
        iv_change_vol_points=r[f"iv_change_vol_points_{against}"],
        gamma_oi=r["gamma_oi"],
        gross_gamma_exposure=r["gross_gamma_exposure"],
        signed_gex_proxy=r["signed_gex_proxy"],
    )


# History -------------------------------------------------------------------------------------
HISTORY_FIELDS = (
    "run_id",
    "trading_date",
    "captured_at",
    "future_price",
    "moneyness",
    "open_interest",
    "volume",
    "iv",
    "iv_source",
    "delta",
    "gamma",
    "theta",
    "vega",
    "gamma_oi",
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "bid",
    "ask",
)


def strike_history(a, p):
    exp = _expiry(a, p)
    strike = p.number("strike", required=True)
    right = p.text("right", required=True, choices=("C", "P"))
    start, end = p.day("start"), p.day("end")
    contract = a.contract(exp, strike, right)
    if contract is None:
        raise ApiError(
            404,
            f"No {right} contract at strike {strike:g} on expiry {exp['expiry']} ({exp['future']})",
        )
    history = a.strike_history(exp, strike, right, start=start, end=end)
    points = [
        dict({k: h[k] for k in HISTORY_FIELDS}, observation_status=h["status"])
        for h in history["history"]
    ]
    expected = len(snapshots.all_snapshots(a.db, exp["id"], start=start, end=end))
    return dict(
        status=history["status"],
        expiry=history["expiry"],
        contract=contract,
        range=dict(start=start, end=end),
        coverage=dict(
            expiry_snapshots=expected,
            observed=len(points),
            missing=max(0, expected - len(points)),
        ),
        definitions=gex_definitions(a.settings),
        points=points,
    )


# Heatmap -------------------------------------------------------------------------------------
def heatmap(a, p):
    exp = _expiry(a, p)
    a = _expiry_session(a, exp)
    metric = p.text("metric", required=True, choices=HEATMAP_METRICS)
    side = p.text("side", "combined", choices=SIDES)
    granularity = p.text("granularity", "daily", choices=("daily", "snapshot"))
    start, end = p.day("start"), p.day("end")
    latest = snapshots.latest_snapshot(a.db, exp["id"])
    anchor = end or (latest["trading_date"] if latest else date.today().isoformat())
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
            f"{granularity} heatmap range is limited to {HEATMAP_MAX_DAYS[granularity]} days",
        )
    h = a.heatmap(
        exp,
        metric,
        side,
        start=start,
        end=end,
        granularity=granularity,
        strike_min=p.number("strike_min"),
        strike_max=p.number("strike_max"),
    )
    present = [v for line in h["values"] for v in line if v is not None]
    return dict(
        status=h["status"],
        expiry=h["expiry"],
        metric=metric,
        side=side,
        granularity=granularity,
        unit=HEATMAP_UNITS[metric],
        range=dict(start=start, end=end),
        dates=[
            c["trading_date"] if granularity == "daily" else c["captured_at"]
            for c in h["x"]
        ],
        columns=h["x"],
        strikes=h["y"],
        values=h["values"],
        value_range=dict(min=min(present), max=max(present)) if present else None,
        definitions=gex_definitions(a.settings)
        if "gamma" in metric or "gex" in metric
        else None,
    )


# Overview ------------------------------------------------------------------------------------
SUMMARY_FIELDS = {
    "future_price": "future_price",
    "atm_iv": "atm_iv",
    "call_oi": "call_open_interest",
    "put_oi": "put_open_interest",
    "total_oi": "open_interest",
    "put_call_oi_ratio": "put_call_oi_ratio",
    "call_volume": "call_volume",
    "put_volume": "put_volume",
    "total_volume": "volume",
    "put_call_volume_ratio": "put_call_volume_ratio",
    "gamma_oi": "gamma_oi",
    "gross_gamma_exposure": "gross_gamma_exposure",
    "signed_gex_proxy": "signed_gex_proxy",
    "call_gross_gamma_exposure": "call_gross_gamma_exposure",
    "put_gross_gamma_exposure": "put_gross_gamma_exposure",
}
COVERAGE_FIELDS = {
    "contracts": "contracts",
    "call_oi": "call_open_interest_count",
    "put_oi": "put_open_interest_count",
    "call_volume": "call_volume_count",
    "put_volume": "put_volume_count",
    "gamma": "gross_gamma_exposure_count",
}
TOP_FIELDS = {
    "oi": "open_interest",
    "volume": "volume",
    "gross_gamma": "gross_gamma_exposure",
}


def overview(a, p):
    exp = _expiry(a, p)
    compare = p.target("compare", "previous")
    o = _expiry_session(a, exp).overview(
        exp, p.moment("as_of"), compare, p.integer("top", 5, 1, 20)
    )
    resolutions = {
        "current": _resolution(o["snapshots"]["current"]),
        "comparison": _resolution(
            o["snapshots"]["comparison"], key=_compare_key(compare)
        ),
    }

    def pick(values, fields):
        return {k: values.get(v) for k, v in fields.items()} if values else None

    top = {
        metric: [
            dict(
                rank=r["rank"],
                strike=r["strike"],
                moneyness_pct=r["moneyness_pct"],
                value=r["rank_value"],
                call=r[f"call_{TOP_FIELDS[metric]}"],
                put=r[f"put_{TOP_FIELDS[metric]}"],
                signed_gex_proxy=r["signed_gex_proxy"],
            )
            for r in rows
        ]
        for metric, rows in o["top"].items()
    }
    return dict(
        status=o["status"],
        expiry=o["expiry"],
        dte=o["dte"],
        snapshots=resolutions,
        freshness=freshness(a, exp, p.moment("as_of")),
        warnings=_warnings(resolutions),
        summary=pick(o["totals"], SUMMARY_FIELDS),
        comparison=pick(o["comparison"], SUMMARY_FIELDS),
        changes=pick(o["changes"], SUMMARY_FIELDS),
        comparison_coverage=o.get("comparison_coverage"),
        coverage=pick(o["totals"], COVERAGE_FIELDS),
        top=top,
        definitions=gex_definitions(a.settings),
        notes=[
            "Totals sum the contracts that have a value; coverage gives the counts. Top strikes rank the "
            "call+put sum, which is NULL (unranked) when either side lacks the value."
        ],
    )


IV_TERM_MAX_COMPARE = 4
CL_IV_TERM_NOTE = (
    "ATM implied volatility of CME WTI (CL) futures options, one point per listed option expiry, from our own "
    "Black-76 inversion of filtered bid/ask midpoints. Not OVX: OVX is Cboe's 30-day index on USO ETF options."
)


def iv_term_structure(a, p):
    """ATM IV term structure: latest snapshot run (or ``run``) and up to four comparison snapshots.
    ``compare``: comma list of -N (N CME sessions before the latest trading date), YYYY-MM-DD or run:<id>.
    Run ids may be negative (runs recovered from archived generations, maintenance/history_recovery)."""
    symbol = p.text("symbol", a.settings.symbol, pattern=r"[A-Z]{1,6}")
    run = p.text("run", pattern=r"-?\d{1,9}")
    tokens = None
    if p.text("compare") is not None:
        tokens = [t.strip() for t in p.text("compare").split(",") if t.strip()]
        if len(tokens) > IV_TERM_MAX_COMPARE:
            raise ApiError(400, f"compare: at most {IV_TERM_MAX_COMPARE} snapshots")
        for token in tokens:
            if re.fullmatch(r"-([1-9]|[1-5]\d|60)|run:-?\d{1,9}", token):
                continue
            try:
                if len(token) != 10:
                    raise ValueError(token)
                date.fromisoformat(token)
            except ValueError:
                raise ApiError(
                    400,
                    f"compare: {token!r} must be -N (sessions back, 1..60), YYYY-MM-DD or run:<id>",
                ) from None
        tokens = list(dict.fromkeys(tokens))
    config = getattr(a, "config", None) or read_config()
    settings = iv_term.TermSettings.from_config(config, symbol)
    spec = (
        config.get("volatility", {})
        .get("metrics", {})
        .get("ovx", {"dataset": "ovx_daily", "column": "OVXCLS"})
    )
    ovx_status = (
        ovx_unavailable() if symbol == "CL" and spec else dict(status="disabled")
    )
    try:
        out = iv_term.term_structure(
            a.db,
            a.rates,
            settings,
            symbol=symbol,
            run_id=int(run) if run else None,
            compare=tokens,
        )
    except LookupError as error:
        raise ApiError(404, str(error)) from None
    return dict(
        out,
        note=CL_IV_TERM_NOTE
        if symbol == "CL"
        else (
            f"ATM implied volatility of {symbol} futures options, one point per listed option expiry, "
            "from Black-76 inversion of filtered bid/ask midpoints."
        ),
        ovx_status=ovx_status,
    )


def expiry_overview(a, p):
    """Compare expiries from one completed capture, with no interpolation across contracts."""
    symbol = p.text("symbol", a.settings.symbol, pattern=r"[A-Z]{1,6}")
    cutoff = p.moment("as_of")
    run = trading.latest_run(a.db, symbol, cutoff)
    if not run:
        return dict(status="no_data", expiries=[])
    run_id = run["run_id"]
    expiries = [
        dict(row)
        for row in a.db.execute(
            "SELECT e.id AS expiry_id, e.expiry, e.trading_class, f.local_symbol AS future, "
            "e.multiplier, s.future_price, s.trading_date, s.captured_at "
            "FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
            "JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
            "WHERE s.run_id = ? AND s.usable = 1 AND (? IS NULL OR s.captured_at <= ?) "
            "ORDER BY e.expiry, f.local_symbol, e.trading_class",
            (run_id, cutoff, cutoff),
        )
    ]
    pairs = [(row["expiry_id"], run_id) for row in expiries]
    strikes = {}
    for row in queries.strike_rows(a.db, pairs, as_of=cutoff):
        strikes.setdefault(row["expiry_id"], []).append(row)
    totals = {
        row["expiry_id"]: row
        for row in queries.expiry_totals(a.db, pairs, as_of=cutoff)
    }
    expiries = [row for row in expiries if row["expiry_id"] in totals]
    for row in expiries:
        total = totals[row["expiry_id"]]
        if cutoff is not None:
            row["future_price"] = total["future_price"]
        fields = (
            "contracts",
            "call_open_interest",
            "put_open_interest",
            "call_volume",
            "put_volume",
            "call_open_interest_count",
            "put_open_interest_count",
            "call_volume_count",
            "put_volume_count",
        )
        row.update({field: total[field] for field in fields})
        for side in ("call", "put"):
            row[f"{side}_volume_oi"] = formulas.volume_oi_ratio(
                total[f"{side}_paired_volume"], total[f"{side}_paired_oi"]
            )
            row[f"{side}_paired_count"] = total[f"{side}_paired_count"]
        row["put_call_oi_ratio"] = formulas.put_call_ratio(
            total["put_open_interest"], total["call_open_interest"]
        )
        row["put_call_volume_ratio"] = formulas.put_call_ratio(
            total["put_volume"], total["call_volume"]
        )
        row["iv_points"] = []
        forward = row["future_price"]
        row.update(atm_iv=None, atm_strike=None, risk_reversal=None)
        if not forward or forward <= 0:
            continue
        wings = []
        for strike in strikes.get(row["expiry_id"], []):
            value, _ = formulas.smile_point(
                strike["strike"],
                forward,
                strike["call_iv"],
                strike["put_iv"],
                a.settings.smile_atm_band,
            )
            if value is not None:
                row["iv_points"].append(
                    dict(
                        strike=strike["strike"],
                        moneyness_pct=formulas.moneyness_pct(strike["strike"], forward),
                        iv=value,
                    )
                )
            for side, right, otm in (
                ("call", "C", strike["strike"] >= forward),
                ("put", "P", strike["strike"] <= forward),
            ):
                iv, delta = strike[f"{side}_iv"], strike[f"{side}_delta"]
                if otm and iv is not None and delta is not None:
                    wings.append(
                        dict(strike=strike["strike"], right=right, iv=iv, delta=delta)
                    )
        atm = min(
            row["iv_points"],
            key=lambda point: abs(point["moneyness_pct"]),
            default=None,
        )
        if atm and abs(atm["moneyness_pct"]) <= 100 * a.settings.term_atm_window:
            row.update(atm_iv=atm["iv"], atm_strike=atm["strike"])
        call, _, _ = wing_iv(wings, "C", 0.25)
        put, _, _ = wing_iv(wings, "P", 0.25)
        if call is not None and put is not None:
            row["risk_reversal"] = 100 * (call - put)
    return dict(
        status="ok" if expiries else "no_data",
        run_id=run_id,
        expiries=expiries,
        price_unit=getattr(a, "config", {})
        .get("underlyings", {})
        .get(symbol, {})
        .get("price_unit"),
    )


def commodity_atm(a, p):
    """One current 30-day ATM IV per commodity, using the existing expiry overview's IBKR model IV."""
    requested = p.text(
        "symbols", required=True, pattern=r"[A-Z0-9]{1,6}(?:,[A-Z0-9]{1,6}){0,10}"
    ).split(",")
    values = {}
    for symbol in dict.fromkeys(requested):
        if symbol not in a.config.get("underlyings", {}):
            continue
        a.settings = AnalyticsSettings.from_config(a.config, symbol)
        rows = expiry_overview(a, Params({"symbol": symbol}))["expiries"]
        points = {}
        captures = []
        for row in rows:
            if row["atm_iv"] is None:
                continue
            expiry = date.fromisoformat(row["expiry"])
            dte = (expiry - date.fromisoformat(row["trading_date"])).days
            if dte < 1:
                continue
            points.setdefault(dte, row["atm_iv"] * 100)
            captures.append(row["captured_at"])
        term = constant_maturity(list(points.items()), 30, min_dte=1, max_flat_days=5)
        if term["status"] == "ok":
            flags = ", ".join(term.get("flags", []))
            method = "IBKR model ATM IV, 30 days" + (
                f" ({flags.replace('_', ' ')})" if flags else ""
            )
            values[symbol] = dict(value=term["value"], at=max(captures), method=method)
    return dict(values=values)


def option_scan(a, p):
    symbol = p.text("symbol", "CL", choices=trading.PRODUCTS)
    minimum = p.integer("min_dte", 7, 0, 365)
    maximum = p.integer("max_dte", 60, minimum, 365)
    target = p.integer("delta_target", 25, 1, 100) / 100
    tolerance = p.integer("delta_band", 5, 1, 100) / 100
    return trading.scan(
        a.db,
        symbol,
        p.moment("as_of"),
        p.text("right", "P", choices=("C", "P")),
        target,
        tolerance,
        minimum,
        maximum,
    )


def trading_volatility(a, p):
    symbol = p.text("symbol", "CL", choices=trading.PRODUCTS)
    cutoff = p.moment("as_of")
    capture = trading.latest_run(a.db, symbol, cutoff)
    return (
        dict(status="no_data")
        if capture is None
        else dict(
            status="ok",
            captured_at=capture["captured_at"],
            **trading.model_iv_history(a.db, symbol, capture, cutoff, a.settings),
        )
    )


def trading_rv(a, p):
    expiry = _expiry(a, p)
    capture = snapshots.resolve(a.db, expiry["id"], "current", as_of=p.moment("as_of"))[
        "snapshot"
    ]
    if capture is None:
        return dict(status="no_data")
    product = expiry["symbol"]
    if product not in trading.PRODUCTS:
        raise ApiError(400, "Unsupported futures product")
    # Release the options read lease before opening the independent futures database.
    if isinstance(a.db, Session):
        a.db.release()
    return dict(
        status="ok",
        captured_at=capture["captured_at"],
        trading_date=capture["trading_date"],
        realized=trading.realized(
            getattr(a, "root", ROOT),
            product,
            expiry["underlying_con_id"],
            capture["trading_date"],
        ),
    )


ENDPOINTS = {
    "futures": futures,
    "expiries": expiries,
    "snapshots": snapshot_list,
    "smile": smile,
    "oi": open_interest,
    "volume": volume,
    "gex": gamma_exposure,
    "chain": chain,
    "movers": movers,
    "strike-history": strike_history,
    "heatmap": heatmap,
    "overview": overview,
    "option-scan": option_scan,
    "trading-volatility": trading_volatility,
    "trading-rv": trading_rv,
    "iv-term-structure": iv_term_structure,
    "expiry-overview": expiry_overview,
    "commodity-atm": commodity_atm,
    **GAMMA_ENDPOINTS,
}


def handle(analytics, endpoint, params):
    if endpoint not in ENDPOINTS:
        raise ApiError(404, f"Unknown options endpoint: {endpoint}")
    return ENDPOINTS[endpoint](analytics, Params(params))


def run(endpoint, params, db_path=None):
    """One request over options.duckdb: reads share one read-only connection (shared lock); the snapshot catalog and
    gamma caches the request materializes are written in short separate transactions on the ``derived`` commit
    channel, so they never invalidate the web server's response cache (options/analytics/session.py). Nothing is
    held after the request. ``unavailable`` when nothing was collected yet.
    ``db_path`` / OPTIONS_DB: a legacy path naming the storage root (options/store.py)."""
    if endpoint not in ENDPOINTS:
        raise ApiError(404, f"Unknown options endpoint: {endpoint}")
    p = Params(params)
    path = Path(db_path or os.environ.get("OPTIONS_DB") or default_path(ROOT))
    if not store_exists(path):
        return dict(
            status="unavailable",
            detail="No options database yet. Run python -m scripts.sync_options with a live "
            "TWS / IB Gateway session.",
        )
    config = read_config()
    store = OptionsStore(path)
    db = Session(store)
    try:
        rates = rate_provider(config["volatility"]["rates"], store.root)
        if endpoint in {"iv-term-structure", "chain"} or endpoint.startswith("gamma-"):
            rates = rates.snapshot()
        analytics = OptionsAnalytics(
            db,
            AnalyticsSettings.from_config(
                config, p.text("symbol", pattern=r"[A-Z]{1,6}")
            ),
            rates=rates,
        )
        analytics.schedule = schedule_settings(config)
        analytics.config = config
        analytics.root = (
            ROOT  # slot states read the options sync history (options/slot_status.py)
        )
        analytics.store = store
        return ENDPOINTS[endpoint](analytics, p)
    except LockTimeout as error:
        raise ApiError(503, "Options storage is busy. Retry shortly.") from error
    finally:
        db.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            raise ApiError(
                400,
                "usage: python -m backend.markets.options.api <endpoint> [json params]",
            )
        try:
            params = json.loads(argv[1]) if len(argv) > 1 else {}
        except json.JSONDecodeError:
            raise ApiError(400, "parameters must be JSON") from None
        envelope = dict(ok=True, data=run(argv[0], params))
    except ApiError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    sys.stdout.write(json.dumps(envelope, separators=(",", ":"), default=str))


if __name__ == "__main__":
    main()
