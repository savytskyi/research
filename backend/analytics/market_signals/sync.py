"""Offline sync stage: recompute market signals from committed observations.

Runs after energy/sync.py in every tier. Reads the energy catalog and prepared
pricing files read-only and writes only data/market_signals/, state/market_signals.json
and reports/market_signals_latest.json, so a failure here cannot affect ingestion.

    python -m backend.analytics.market_signals.sync          # incremental (full on first run or config change)
    python -m backend.analytics.market_signals.sync --full   # full historical recomputation
"""

from pathlib import Path
import argparse
from datetime import datetime, timezone
import time
import traceback

from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.analytics.market_signals import config as signal_config
from backend.analytics.market_signals.engine import Engine, write_reports
from backend.analytics.market_signals.store import SignalStore


def sync(root=ROOT, *, full=False, refresh_weekly=False, now=None, path=None):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    started = time.monotonic()
    state_path = root / "state/market_signals.json"
    with locked(root, "market_signals"):
        cfg = signal_config.load(root)
        store = SignalStore(root, path)
        try:
            summary = Engine(root, cfg, store, now=now).run(
                "full" if full else "incremental", refresh_weekly=refresh_weekly
            )
            summary["elapsed_seconds"] = round(time.monotonic() - started, 1)
            top = write_reports(root, store, cfg.scoring, now, summary)
            atomic_write_json(
                dict(
                    status="ok",
                    finished_at=utc_now(),
                    engine_version=signal_config.ENGINE_VERSION,
                    mode=summary["mode"],
                    run_id=summary["run_id"],
                    series_evaluated=summary["series_evaluated"],
                    records_written=summary["records_written"],
                    changes_detected=summary["changes_detected"],
                    disagreements_flagged=summary["disagreements_flagged"],
                    elapsed_seconds=summary["elapsed_seconds"],
                ),
                state_path,
            )
            return summary, top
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
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--full",
        action="store_true",
        help="Rebuild every derived table from the full history",
    )
    mode.add_argument(
        "--refresh-weekly",
        action="store_true",
        help="Recompute weekly seasonal statistics from retained data alongside normal incremental changes",
    )
    args = parser.parse_args()
    try:
        summary, top = sync(full=args.full, refresh_weekly=args.refresh_weekly)
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
    print(
        f"Market signals ({summary['mode']}): {summary['series_evaluated']} series evaluated, "
        f"{summary['records_written']} detail records, {summary['changes_detected']} changes, "
        f"{summary['disagreements_flagged']} disagreements flagged in {summary['elapsed_seconds']} s"
    )
    for item in top[:10]:
        print(f"  {item['rank']:>2}. [{item['tier']}] {item['headline']}")
