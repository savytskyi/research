"""Offline sync stage: capture the metric snapshot, evaluate the signal registry and store the result.

Runs after market_signals/sync.py in every tier. Reads the existing engines' stores read-only and writes only
data/trading_signals/, state/trading_signals.json and reports/trading_signals_latest.json, so a failure here cannot
affect ingestion or any other engine. History is written forward only (see trading_signals/store.py).

    python -m backend.analytics.trading_signals.sync
"""

from pathlib import Path
from datetime import datetime, timezone
import time
import traceback

from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.analytics.trading_signals import engine, metrics, registry
from backend.analytics.trading_signals.store import Store


def sync(root=ROOT, *, now=None, path=None, snapshot=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    started = time.monotonic()
    state_path = root / "state/trading_signals.json"
    with locked(root, "trading_signals"):
        try:
            cfg = registry.load(root)
            snapshot = snapshot or metrics.capture(root, now=now)
            store = Store(root, path)
            try:
                previous = store.previous_states()
                result = engine.evaluate(cfg, snapshot, previous, now)
                eid, stored = store.record(
                    cfg, registry.digest(cfg), snapshot, previous, result
                )
            finally:
                store.close()
            summary = dict(
                status="ok",
                finished_at=utc_now(),
                engine_version=engine.ENGINE_VERSION,
                evaluation_id=eid,
                stored=stored,
                counts=result["summary"]["counts"],
                elapsed_seconds=round(time.monotonic() - started, 1),
                providers={k: v["status"] for k, v in snapshot["providers"].items()},
            )
            atomic_write_json(summary, state_path)
            atomic_write_json(
                dict(
                    summary,
                    results=[
                        dict(
                            id=r["id"],
                            state=r["state"],
                            transition=r["transition"],
                            strength=r["strength"],
                            reasons=r["reasons"],
                        )
                        for r in result["results"]
                    ],
                ),
                root / "reports/trading_signals_latest.json",
            )
            return summary, result
        except Exception as error:
            atomic_write_json(
                dict(
                    status="error",
                    finished_at=utc_now(),
                    detail=f"{type(error).__name__}: {error}",
                ),
                state_path,
            )
            raise


if __name__ == "__main__":
    try:
        summary, result = sync()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
    c = summary["counts"]
    print(
        f"Trading signals: evaluation {summary['evaluation_id']} ({'stored' if summary['stored'] else 'unchanged'}) in "
        f"{summary['elapsed_seconds']} s · {c['active']} active, {c['pending_confirmation']} awaiting confirmation, "
        f"{c['invalidated']} invalidated, {c['expired']} expired, {c['unknown']} unknown, {c['inactive']} inactive"
    )
    for r in result["results"]:
        if (
            r["state"] in ("active", "pending_confirmation", "invalidated")
            or r["transition"]
        ):
            print(
                f"  [{r['state']}] {r['id']}: {r['title']}"
                + (f" ({r['transition']})" if r["transition"] else "")
            )
