"""Trading metrics for the published volatility view: RV, IV - RV, IV rank/percentile, skew, vol-of-vol, OVX.

Inputs are all stored: volatility runs/points (options.duckdb), skew rows (volatility_skew, backfilled here
for published runs calculated before skew existed), the canonical CL futures settlement history
(pricing.contracts.settlement_history) and retained Cboe OVX history. Formulas live
in metrics.py and skew.py; this module selects inputs and shapes the JSON.
"""

import logging

from backend.common.volatility import MARKET_OPTIONS_IV, ovx_unavailable

from . import compass as compass_
from . import metrics as m
from . import settlements as backfill
from .quality import INVALID
from .metrics_settings import MetricsSettings as MetricsSettings
from .settlements import local_symbol as local_symbol, settlement_series
from .skew import METHOD_VERSION as SKEW_METHOD, skew

log = logging.getLogger("options.volatility")
METRICS_VERSION = "vol-metrics-1"
SKEW_FIELDS = (
    "put_iv",
    "call_iv",
    "atm_iv",
    "risk_reversal",
    "butterfly",
    "put_status",
    "call_status",
    "status",
)
CONVENTIONS = dict(
    realized=f"Same-contract daily settlement log returns; sample SD x sqrt({m.TRADING_DAYS_PER_YEAR}) x 100. "
    "Uses settlements before the IV trading date (known while it traded); needs consecutive CME sessions.",
    implied="Annualized over calendar time (ACT/365). ATM IV = Black-76 IV of own midpoints at the futures price.",
    constant_maturity="30-day IV interpolated linearly in total variance (sigma^2 * t) between the bracketing expiries.",
    rank="IV rank = (IV - min) / (max - min) x 100; IV percentile = share of daily values below the current one "
    "(ties count half, current included). Daily value = last calculation of each trading date.",
    skew="25-delta Black-76 forward delta, OTM options only, IV interpolated linearly in delta (no extrapolation). "
    "RR = IV(25d call) - IV(25d put): negative = puts richer. Fly = (IV(25d call) + IV(25d put)) / 2 - ATM IV.",
    vol_of_vol="SD of daily log changes of the 30-day ATM IV (and of the 30-day model-free IV) x sqrt(252) x 100; "
    '"points" = SD of daily changes in vol points.',
)


# Inputs -------------------------------------------------------------------------------------------


def daily_runs(runs):
    """Last calculation of each trading date; a recalculated snapshot supersedes earlier calculations."""
    latest_for_snapshot = {
        r["snapshot_run_id"]: r["id"] for r in runs if r["snapshot_run_id"] is not None
    }
    daily = {}
    for run in runs:
        if (
            run["as_of"]
            and run["trading_date"]
            and (
                run["snapshot_run_id"] is None
                or latest_for_snapshot[run["snapshot_run_id"]] == run["id"]
            )
        ):
            daily[run["trading_date"]] = run
    return [daily[d] for d in sorted(daily)]


def ensure_skew(vstore, run_ids, policy):
    """Skew rows of the current method for ``run_ids``; missing ones are calculated and stored."""
    run_ids = list(run_ids)
    have = vstore.skews(run_ids, SKEW_METHOD)
    missing = [r for r in run_ids if r not in have]
    if missing:
        for run_id, points in vstore.points(missing).items():
            vstore.save_skew(run_id, skew_rows(points, policy))
        have = vstore.skews(run_ids, SKEW_METHOD)
    return have


def skew_rows(points, policy):
    return [
        dict(
            skew(p, policy),
            future_con_id=p["future_con_id"],
            future_local_symbol=p["future_local_symbol"],
        )
        for p in points
    ]


# Shaping --------------------------------------------------------------------------------------------
def usable(point, key):
    return None if point is None or point["quality"] == INVALID else point[key]


def focus_point(points, min_dte):
    """The CL contract the overview is about: the first curve contract whose options have >= min_dte days."""
    return next(
        (p for p in points if p["dte"] is not None and p["dte"] >= min_dte), None
    )


def constant_maturity(points, settings, key):
    return m.constant_maturity(
        [(p["dte"], usable(p, key)) for p in points],
        settings.constant_maturity_days,
        min_dte=settings.constant_maturity_min_dte_days,
        max_flat_days=settings.constant_maturity_max_flat_days,
    )


def skew_block(row, quality=None):
    """Stored skew for one contract. ``quality`` is the IV point's grade: an invalid curve publishes no skew
    (its smile is not trustworthy either); a degraded one keeps the values with ``quality`` saying so."""
    if not row:
        return dict(
            status="not_calculated",
            putIv=None,
            callIv=None,
            atmIv=None,
            riskReversal=None,
            butterfly=None,
            quality=quality,
        )
    if quality == INVALID:
        return dict(
            status="invalid_point",
            putStatus=row["put_status"],
            callStatus=row["call_status"],
            putIv=None,
            callIv=None,
            atmIv=None,
            riskReversal=None,
            butterfly=None,
            targetDelta=row["target_delta"],
            quality=quality,
        )
    return dict(
        status=row["status"],
        putStatus=row["put_status"],
        callStatus=row["call_status"],
        putIv=row["put_iv"],
        callIv=row["call_iv"],
        atmIv=row["atm_iv"],
        riskReversal=row["risk_reversal"],
        butterfly=row["butterfly"],
        targetDelta=row["target_delta"],
        quality=quality,
        brackets=dict(
            put=(row["diagnostics"] or {}).get("put_bracket"),
            call=(row["diagnostics"] or {}).get("call_bracket"),
        ),
    )


def rv_block(result, filled=()):
    block = {
        k: result.get(k)
        for k in (
            "value",
            "status",
            "window",
            "observations",
            "required",
            "start",
            "end",
            "expected",
        )
        if k in result
    }
    if result.get(
        "start"
    ):  # settlements in the window that came from verified IBKR daily bars
        block["backfilled"] = sum(result["start"] <= d <= result["end"] for d in filled)
    return block


def contract_metrics(point, series, trading_date, settings, skew_row, filled=None):
    """Per-contract additions to the latest curve: RV set, IV - RV20 and skew."""
    filled = (filled or {}).get(point["future_local_symbol"], ())
    realized = m.realized_set(
        series.get(point["future_local_symbol"], []),
        settings.rv_windows,
        as_of=trading_date,
    )
    reference = realized.get(f"rv{settings.reference_rv}") or m.realized_volatility(
        series.get(point["future_local_symbol"], []),
        settings.reference_rv,
        as_of=trading_date,
    )
    spread, ratio = m.iv_minus_rv(usable(point, "atm_volatility"), reference["value"])
    return dict(
        realized={k: rv_block(v, filled) for k, v in realized.items()},
        ivRvSpread=spread,
        ivRvRatio=ratio,
        skew=skew_block(skew_row, point["quality"]),
    )


def daily_row(run, points, series, settings, ovx, skews):
    focus = focus_point(points, settings.focus_min_dte_days)
    atm = usable(focus, "atm_volatility")
    rv = m.realized_volatility(
        series.get(focus["future_local_symbol"], []) if focus else [],
        settings.reference_rv,
        as_of=run["trading_date"],
    )
    spread, _ = m.iv_minus_rv(atm, rv["value"])
    skew_row = (
        (skews.get(run["id"]) or {}).get(focus["future_con_id"])
        if focus and focus["quality"] != INVALID
        else None
    )
    return dict(
        tradingDate=run["trading_date"],
        timestamp=run["as_of"],
        runId=run["id"],
        contract=focus and focus["future_local_symbol"],
        atmIv=atm,
        vixStyleIv=usable(focus, "implied_volatility"),
        rv=rv["value"],
        rvStatus=rv["status"],
        ivRvSpread=spread,
        atmIv30d=constant_maturity(points, settings, "atm_volatility")["value"],
        vixStyle30d=constant_maturity(points, settings, "implied_volatility")["value"],
        riskReversal=skew_row and skew_row["risk_reversal"],
        butterfly=skew_row and skew_row["butterfly"],
        ovx=ovx.get(run["trading_date"]),
    )


def build_metrics(
    vstore,
    symbol,
    volatility_settings,
    root,
    latest_run,
    latest_points,
    published_run_ids,
):
    """(metrics block, {future con id: per-contract additions}) for the published JSON."""
    settings = MetricsSettings.from_config(volatility_settings)
    runs = daily_runs(vstore.runs(symbol))
    # Skew for every daily run (the compass ranks the whole history), not only the published ones.
    skews = ensure_skew(
        vstore,
        set(published_run_ids)
        | {r["id"] for r in runs}
        | ({latest_run["id"]} if latest_run else set()),
        settings.skew,
    )
    series = {}
    if root is not None:
        try:
            series = settlement_series(root, settings.settlement_product)
        except (
            OSError,
            ValueError,
            KeyError,
        ) as exc:  # a broken pricing export must not hide the IV curve
            log.error("Settlement history unavailable for realized volatility: %s", exc)
    # Verified IBKR daily-bar settlements fill sessions the canonical history lacks (canonical always wins).
    series, filled = backfill.merge(
        series, backfill.stored(vstore.db, settings.settlement_product)
    )
    ovx_status = ovx_unavailable() if settings.ovx else dict(status="disabled")
    summaries = vstore.point_summaries(r["id"] for r in runs)
    daily = [
        daily_row(r, summaries.get(r["id"], []), series, settings, {}, skews)
        for r in runs
    ]
    try:
        compass = compass_.build(runs, summaries, skews, settings.compass)
    except Exception as exc:  # the compass is an addition: it must never hide the IV curve and existing metrics
        log.exception("IV/RR compass failed")
        compass = dict(
            methodVersion=compass_.METHOD_VERSION,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
    if latest_run is None:
        return dict(
            methodVersion=METRICS_VERSION,
            volatilityCategory=MARKET_OPTIONS_IV,
            status="no_data",
            daily=daily,
            ovx=ovx_status,
            compass=compass,
        ), {}
    trading_date = latest_run["trading_date"]
    per_contract = {
        p["future_con_id"]: contract_metrics(
            p,
            series,
            trading_date,
            settings,
            (skews.get(latest_run["id"]) or {}).get(p["future_con_id"]),
            filled,
        )
        for p in latest_points
    }
    focus = focus_point(latest_points, settings.focus_min_dte_days)
    cm = {
        key: constant_maturity(latest_points, settings, col)
        for key, col in (
            ("atmIv", "atm_volatility"),
            ("vixStyleIv", "implied_volatility"),
        )
    }
    # Rank/percentile/vol-of-vol use the 30-day constant-maturity ATM IV: one roll-free daily series.
    history = [(row["tradingDate"], row["atmIv30d"]) for row in daily]
    if (
        not daily or daily[-1]["runId"] != latest_run["id"]
    ):  # latest is not a daily run (e.g. superseded order)
        history = [h for h in history if h[0] != trading_date] + [
            (trading_date, cm["atmIv"]["value"])
        ]
    ranks = [
        dict(
            id=w["id"],
            label=w.get("label", w["id"]),
            **m.rank_and_percentile(
                history,
                as_of=trading_date,
                days=w.get("days"),
                min_observations=w.get("min_observations", 1),
            ),
        )
        for w in settings.rank_windows
    ]
    vov = m.vol_of_vol(history, settings.vol_of_vol_window, as_of=trading_date)
    custom = [(row["tradingDate"], row["vixStyle30d"]) for row in daily]
    if not daily or daily[-1]["runId"] != latest_run["id"]:
        custom = [h for h in custom if h[0] != trading_date] + [
            (trading_date, cm["vixStyleIv"]["value"])
        ]
    vov_custom = m.vol_of_vol(custom, settings.vol_of_vol_window, as_of=trading_date)
    overview = None
    if focus is not None:
        extra = per_contract[focus["future_con_id"]]
        overview = dict(
            contract=focus["future_local_symbol"],
            conId=focus["future_con_id"],
            optionExpiry=focus["option_expiry"],
            dte=focus["dte"],
            quality=focus["quality"],
            atmIv=usable(focus, "atm_volatility"),
            vixStyleIv=usable(focus, "implied_volatility"),
            rvReference=settings.reference_rv,
            **extra,
        )
    return dict(
        methodVersion=METRICS_VERSION,
        volatilityCategory=MARKET_OPTIONS_IV,
        skewMethodVersion=SKEW_METHOD,
        status="ok",
        tradingDate=trading_date,
        focusRule=f"First curve contract whose options have at least {settings.focus_min_dte_days:g} days to expiry",
        overview=overview,
        constantMaturity=dict(days=settings.constant_maturity_days, **cm),
        ivRank=dict(series="atmIv30d", windows=ranks),
        volOfVol=dict(
            series="atmIv30d", **vov, vixStyle=dict(series="vixStyle30d", **vov_custom)
        ),
        settlements=dict(
            product=settings.settlement_product,
            contracts=len(series),
            latestDate=max((s[-1][0] for s in series.values() if s), default=None),
            backfilledSessions=sum(len(v) for v in filled.values()),
            backfill=backfill.latest_status(vstore.db, settings.settlement_product),
        ),
        ovx=ovx_status,
        conventions=CONVENTIONS,
        daily=daily,
        compass=compass,
    ), per_contract
