"""Publish the volatility curve and its bounded history as JSON for the local viewer.

options.duckdb (analytics_runs / volatility_points / ...) stays the system of record; this file is a rebuildable
view, like the other data/derived/* generations read by the Vite API.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.common.common import atomic_write_json

from ..values import iso
from .pipeline import METHOD_VERSION, parse_time
from .quality import INVALID
from .trading import build_metrics

SCHEMA_VERSION = (
    2  # 2: trading metrics (``metrics``; RV, skew and IV - RV on latest contracts)
)
INDEX_ID = "wti_futures_iv"
INDEX_NAME = "WTI Futures Implied Volatility"


def default_path(root, symbol):
    return Path(root) / "data/derived/options" / f"volatility_{symbol.lower()}.json"


def _forward_by_far(forwards):
    return {f["far_con_id"]: f for f in forwards or []}


def contract_row(point, forward):
    usable_forward = forward is not None and forward["quality"] != INVALID
    return dict(
        contract=point["future_local_symbol"],
        conId=point["future_con_id"],
        rank=point["tenor_rank"],
        expiry=point["future_expiry"],
        optionClass=point["option_trading_class"],
        optionExpiry=point["option_expiry"],
        expiresAt=point["expires_at"],
        timestamp=point["as_of"],
        dte=point["dte"],
        futurePrice=point["future_price"],
        futureBid=point["future_bid"],
        futureAsk=point["future_ask"],
        futurePriceSource=point["future_price_source"],
        impliedVolatility=point["implied_volatility"],
        atmVolatility=point["atm_volatility"],
        variance=point["variance"] if point["quality"] != INVALID else None,
        forwardVolatility=forward["forward_volatility"] if usable_forward else None,
        forwardVariance=forward["forward_variance"] if forward else None,
        forwardFrom=(forward["near_local_symbol"] or "now") if forward else None,
        forwardStatus=forward["status"] if forward else None,
        forwardQuality=forward["quality"] if forward else None,
        k0=point["k0"],
        strikesUsed=point["strikes_used"],
        strikesQuoted=point["strikes_quoted"],
        strikesRetrieved=point["strikes_retrieved"],
        strikesListed=point["strikes_listed"],
        putShare=point["put_share"],
        callShare=point["call_share"],
        rate=point["rate"],
        rateSource=point["rate_source"],
        quality=point["quality"],
        flags=point["flags"],
    )


def compact_row(point, forward):
    row = contract_row(point, forward)
    return {
        k: row[k]
        for k in (
            "contract",
            "rank",
            "dte",
            "futurePrice",
            "impliedVolatility",
            "atmVolatility",
            "forwardVolatility",
            "forwardFrom",
            "quality",
        )
    }


def history_runs(runs, intraday_days):
    """Every run in the latest ``intraday_days``; before that, the last run of each trading date.

    A recalculated snapshot (``--from-run``) supersedes earlier calculations of the same snapshot.
    """
    latest_for_snapshot = {
        r["snapshot_run_id"]: r["id"] for r in runs if r["snapshot_run_id"] is not None
    }
    runs = [
        r
        for r in runs
        if r["snapshot_run_id"] is None
        or latest_for_snapshot[r["snapshot_run_id"]] == r["id"]
    ]
    if not runs:
        return []
    latest = parse_time(runs[-1]["as_of"])
    cutoff = latest - timedelta(days=intraday_days)
    daily, recent = {}, []
    for run in runs:
        if parse_time(run["as_of"]) >= cutoff:
            recent.append((run, "intraday"))
        else:
            daily[run["trading_date"]] = run
    return [(run, "daily") for run in daily.values()] + recent


def build(vstore, symbol, settings, now=None, root=None):
    """``root`` locates the futures settlement history and OVX for the trading metrics (none: no RV/OVX)."""
    now = now or datetime.now(timezone.utc)
    publish = settings.get("publish", {})
    runs = [
        r
        for r in vstore.runs(
            symbol, since=iso(now - timedelta(days=publish.get("history_days", 365)))
        )
        if r["as_of"]
    ]
    selected = history_runs(runs, publish.get("intraday_days", 3))
    points, forwards = (
        vstore.points(r["id"] for r, _ in selected),
        vstore.forwards(r["id"] for r, _ in selected),
    )
    history = []
    for run, granularity in selected:
        by_far = _forward_by_far(forwards.get(run["id"]))
        history.append(
            dict(
                runId=run["id"],
                timestamp=run["as_of"],
                tradingDate=run["trading_date"],
                granularity=granularity,
                contracts=[
                    compact_row(p, by_far.get(p["future_con_id"]))
                    for p in points.get(run["id"], [])
                ],
            )
        )
    latest, latest_run = None, selected[-1][0] if selected else None
    metrics, extra = build_metrics(
        vstore,
        symbol,
        settings,
        root,
        latest_run,
        points.get(latest_run["id"], []) if latest_run else [],
        [r["id"] for r, _ in selected],
    )
    if latest_run:
        run = latest_run
        by_far = _forward_by_far(forwards.get(run["id"]))
        latest = dict(
            runId=run["id"],
            snapshotRunId=run["snapshot_run_id"],
            timestamp=run["as_of"],
            tradingDate=run["trading_date"],
            calculatedAt=run["calculated_at"],
            status=run["status"],
            contracts=[
                dict(
                    contract_row(p, by_far.get(p["future_con_id"])),
                    **extra.get(p["future_con_id"], {}),
                )
                for p in points.get(run["id"], [])
            ],
        )
    attempt = vstore.last_attempt(symbol)
    return dict(
        schemaVersion=SCHEMA_VERSION,
        id=INDEX_ID,
        name=INDEX_NAME,
        underlying=symbol,
        methodVersion=METHOD_VERSION,
        generatedAt=iso(now),
        lastAttempt=attempt
        and dict(
            runId=attempt["id"],
            status=attempt["status"],
            calculatedAt=attempt["calculated_at"],
            error=attempt["error"],
        ),
        latest=latest,
        history=history,
        metrics=metrics,
    )


def publish(vstore, symbol, settings, root, now=None):
    path = default_path(root, symbol)
    atomic_write_json(build(vstore, symbol, settings, now, root), path)
    return path
