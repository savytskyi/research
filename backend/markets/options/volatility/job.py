"""Volatility job: narrow live snapshot -> model-free IV curve -> persist -> publish.

1. collect the standard monthly option class (LO for CL) on the nearest N(+spare) futures
   through options.collector, so raw quotes land in option_observations like any snapshot;
2. calculate from the stored snapshot (``from_run`` skips step 1 for backfills/recalculation);
3. append analytics_runs / volatility_points / volatility_forwards and republish the JSON view.
"""

import logging

from ..collector import SnapshotCollector
from ..expiration import MONTHLY_CLASS
from ..rates import rate_provider, refresh_sources
from .pipeline import METHOD_VERSION, VolatilitySettings, calculate_curve, log_point
from .publish import publish
from .store import VolatilityStore
from .trading import MetricsSettings, skew_rows

log = logging.getLogger("options.volatility")


def collection_overrides(config, symbol):
    """Chain policy for the volatility snapshot: one standard expiry per future, bounded strikes."""
    spec = config["underlyings"][symbol].get("volatility", {})
    return dict(
        option_trading_classes=[
            spec.get(
                "option_trading_class", MONTHLY_CLASS.get(symbol, MONTHLY_CLASS["CL"])
            )
        ],
        max_expiries_per_future=1,
        max_days_to_expiry=None,
        strike_range_pct=spec.get("strike_range_pct"),
    )


def publish_volatility(options_store, config, symbol, *, root):
    """Republish the volatility JSON from stored results only (no IBKR, no new calculation). The fast tier runs it
    after pricing/sync.py so realized volatility uses the settlement the same run just captured."""
    if "volatility" not in config["underlyings"][symbol]:
        raise ValueError(
            f"{symbol} has no volatility settings (underlyings.{symbol}.volatility in config/options.json)"
        )
    summary = dict(job="publish", symbol=symbol)
    try:
        summary.update(
            status="ok",
            published=str(
                publish(
                    VolatilityStore(options_store),
                    symbol,
                    config.get("volatility", {}),
                    root,
                )
            ),
        )
    except Exception as exc:
        log.error("Publishing volatility JSON failed: %s", exc)
        summary.update(status="failed", publish_error=f"{type(exc).__name__}: {exc}")
    return summary


def run_volatility(
    gateway_factory,
    options_store,
    config,
    symbol,
    *,
    root,
    contracts=None,
    dry_run=False,
    from_run=None,
    rate_refresh=None,
):
    if "volatility" not in config["underlyings"][symbol]:
        raise ValueError(
            f"{symbol} has no volatility settings (underlyings.{symbol}.volatility in config/options.json)"
        )
    settings = VolatilitySettings.from_config(config, symbol, contracts)
    summary = dict(
        job="volatility", symbol=symbol, contracts=settings.contracts, status="running"
    )
    vstore = (
        None if dry_run else VolatilityStore(options_store)
    )  # dry runs have no database
    if vstore is not None:
        # A hard-killed process (SIGKILL, power loss) cannot mark its calculation; the CLI lock
        # guarantees no other calculation of this symbol is live, so old 'running' rows are dead.
        aborted = vstore.abort_unfinished_runs(
            symbol, config.get("volatility", {}).get("stale_run_minutes", 10)
        )
        if aborted:
            log.warning(
                "Marked %s unfinished earlier volatility calculation(s) as failed (aborted)",
                aborted,
            )
    snapshot_run = from_run
    if from_run is None:
        # Spare futures replace a front month whose options already expired (LO expires before CL).
        months = settings.contracts + int(
            config.get("volatility", {}).get("spare_futures", 1)
        )
        snapshot = SnapshotCollector(gateway_factory(), options_store, config).run(
            symbol,
            months=months,
            dry_run=dry_run,
            spec_overrides=collection_overrides(config, symbol),
        )
        summary["snapshot"] = snapshot
        if dry_run:
            summary["status"] = snapshot[
                "status"
            ]  # 'dry_run', or 'failed' when discovery failed
            if snapshot.get("error"):
                summary["error"] = snapshot["error"]
            return summary
        snapshot_run = snapshot.get("run_id")
    run_id = vstore.start_run(
        symbol,
        snapshot_run,
        METHOD_VERSION,
        dict(
            volatility=config.get("volatility", {}),
            underlying=config["underlyings"][symbol].get("volatility", {}),
            contracts=settings.contracts,
        ),
    )
    summary["analytics_run_id"] = run_id
    try:
        if snapshot_run is None or (
            from_run is None and summary["snapshot"]["status"] == "failed"
        ):
            error = (
                summary.get("snapshot", {}).get("error") or "options snapshot failed"
            )
            vstore.finish_run(run_id, "failed", error=f"snapshot: {error}")
            summary.update(status="failed", error=error)
            return summary
        snapshot = vstore.load_snapshot(snapshot_run)
        rates = rate_provider(config.get("volatility", {}).get("rates", {}), root)
        summary["rates_refreshed"] = (
            refresh_sources(rates, rate_refresh) if rate_refresh else []
        )
        curve = calculate_curve(snapshot, settings, rates)
        vstore.save(run_id, curve.points, curve.forwards)
        try:  # derived and secondary: a skew problem must not fail the IV calculation (publish retries it)
            vstore.save_skew(
                run_id,
                skew_rows(
                    curve.points,
                    MetricsSettings.from_config(config.get("volatility")).skew,
                ),
            )
        except Exception as exc:
            log.error("Skew calculation failed: %s: %s", type(exc).__name__, exc)
        result = dict(
            points=len(curve.points),
            excluded=curve.excluded,
            quality={
                q: sum(p["quality"] == q for p in curve.points)
                for q in ("good", "degraded", "invalid")
            },
        )
        vstore.finish_run(
            run_id,
            curve.status,
            as_of=curve.as_of,
            trading_date=snapshot["run"]["trading_date"],
            summary=result,
        )
        forwards = {f["far_con_id"]: f for f in curve.forwards}
        for point in curve.points:
            log_point(point, forwards.get(point["future_con_id"]))
        for item in curve.excluded:
            log.info("excluded %s: %s", item["future"], item["reason"])
        summary.update(
            result,
            status=curve.status,
            as_of=curve.as_of,
            snapshot_run_id=snapshot_run,
            curve=[
                dict(
                    contract=p["future_local_symbol"],
                    dte=p["dte"],
                    future=p["future_price"],
                    iv=p["implied_volatility"],
                    atm=p["atm_volatility"],
                    forward=forwards[p["future_con_id"]]["forward_volatility"],
                    quality=p["quality"],
                )
                for p in curve.points
            ],
        )
        return summary
    except BaseException as exc:
        vstore.finish_run(run_id, "failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:  # results are already stored; a publishing problem must not hide them or the original error
            summary["published"] = str(
                publish(vstore, symbol, config.get("volatility", {}), root)
            )
        except Exception as exc:
            log.error("Publishing volatility JSON failed: %s", exc)
            summary["publish_error"] = f"{type(exc).__name__}: {exc}"
