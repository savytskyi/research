"""Event reactions: collect IBKR bars, compute reactions, run studies.

    python -m backend.analytics.events.reactions.cli fetch                     # discover contracts, fetch missing bars, compute
    python -m backend.analytics.events.reactions.cli fetch --dry-run           # plan only: what would be requested
    python -m backend.analytics.events.reactions.cli fetch --max-requests 120  # stop after a request budget (resume next run)
    python -m backend.analytics.events.reactions.cli fetch --retry empty       # re-request keys IBKR answered with no data
    python -m backend.analytics.events.reactions.cli compute                   # offline: reactions from cached bars only
    python -m backend.analytics.events.reactions.cli status
    python -m backend.analytics.events.reactions.cli study --conditions "crude.actual<=-5" --horizon t+5
    python -m backend.analytics.events.reactions.cli study --metric crude --z-bucket le_-1 --instrument cl_m1_m2

fetch needs TWS / IB Gateway (live account, config/options.json + .env, client id from
config/event_reactions.json). Every completed request is cached in the bar cache tables of fundamentals.duckdb (formerly data/event_reactions/bars.sqlite3)
and never repeated; requests are paced under IBKR's historical-data limits.
"""

import argparse
from datetime import date, datetime, timedelta, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import sys

from backend.common.common import atomic_write_json

from . import ROOT, load_config
from .bars import BarCache, Pacer, iso
from .compute import INSTRUMENTS
from .history import HistoryGateway, discover, fetch, plan
from .sessions import NEW_YORK
from .store import candidate_events, compute_all
from .study import ALL_HORIZONS, StudyError, Z_BUCKETS, run_study
from ..store import EventError, EventStore, default_path


def open_stores(root, db_path=None):
    cfg = load_config(root)
    events = EventStore(db_path or os.environ.get("EVENTS_DB") or default_path(root))
    cache = BarCache(Path(root) / cfg["bars_db"])
    return cfg, events, cache


def since_arg(text):
    return (
        datetime.combine(date.fromisoformat(text), datetime.min.time(), timezone.utc)
        if text
        else None
    )


def cmd_fetch(args, root, gateway_factory=None, now=None):
    now = now or datetime.now(timezone.utc)
    cfg, events, cache = open_stores(root, args.db)
    lock_path = Path(root) / "state/event_reactions_fetch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    report = dict(job="event_bars", started_at=iso(now), status="running")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"Another event-bar fetch is running ({lock_path}); exiting.")
            return 75
        try:
            rows = candidate_events(
                events.db, cfg, now, args.type, since_arg(args.since)
            )
            if gateway_factory is None:
                from backend.markets.options.config import load_config as options_config

                ibkr = options_config(Path(root))["ibkr"]
                gateway_factory = lambda: HistoryGateway(
                    {**ibkr, "client_id": cfg["ibkr"]["client_id"]}
                )  # noqa: E731
            gateway = gateway_factory()
            try:
                gateway.connect()
                report["account_mode"] = gateway.account_mode
                report["discovered"] = discover(gateway, cache, cfg["products"], now)
                requests, skipped = plan(
                    rows,
                    cache.catalog(),
                    cfg,
                    cache,
                    now,
                    retry=tuple(args.retry or ()),
                )
                report.update(
                    events=len(rows),
                    planned=len(requests),
                    skipped=len(skipped),
                    skipped_reasons=_reasons(skipped),
                )
                print(
                    f"{len(rows)} events in window, {len(requests)} bar requests needed, {len(skipped)} events skipped"
                )
                for reason, count in report["skipped_reasons"].items():
                    print(f"  skipped {count:>4}  {reason}")
                if args.dry_run:
                    for r in requests[:40]:
                        print(
                            f"  would request {r['label']} ({r['bar_size']}, {r['duration']} ending {iso(r['end'])})"
                        )
                    report["status"] = "dry_run"
                    return 0
                pacer = Pacer(**cfg["pacing"])
                eta = (
                    len(requests)
                    / max(1, cfg["pacing"]["max_requests"])
                    * cfg["pacing"]["window_seconds"]
                    / 60
                )
                print(
                    f"Pacing: at most {cfg['pacing']['max_requests']} requests per {cfg['pacing']['window_seconds']} s "
                    f"(about {eta:.0f} min for this plan)"
                )
                report["fetch"] = fetch(
                    gateway,
                    cache,
                    requests,
                    pacer,
                    attempts=cfg["pacing"].get("max_attempts", 3),
                    max_requests=args.max_requests,
                    progress=_progress if not args.quiet else None,
                )
            finally:
                gateway.close()
            report["reactions"] = compute_all(
                events.db,
                cache,
                cfg,
                datetime.now(timezone.utc),
                event_type=args.type,
                since=since_arg(args.since),
            )
            f = report["fetch"]
            report["status"] = "partial" if f["errors"] or f["stopped"] else "ok"
            print(
                f"\nFetched {f['ok']} ok, {f['empty']} empty, {f['not_entitled']} not entitled, {f['errors']} errors; "
                f"{f['pacing_violations']} pacing violations; paced {f['paced_seconds']} s"
            )
            if f["stopped"]:
                print(f"Stopped: {f['stopped']}")
            print(
                "Reactions: "
                + ", ".join(f"{k} {v}" for k, v in sorted(report["reactions"].items()))
            )
            return 0
        except Exception as exc:  # recorded in state for the dashboard; the cache keeps what was fetched
            report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            print(f"Error: {report['error']}")
            return 1
        finally:
            report["finished_at"] = iso(datetime.now(timezone.utc))
            if report["status"] != "dry_run":
                atomic_write_json(report, Path(root) / "state/event_reactions.json")
            events.close()
            cache.close()


def _reasons(skipped):
    counts = {}
    for _, reason in skipped:
        key = reason.split(":")[0]
        counts[key] = counts.get(key, 0) + 1
    return counts


def _progress(done, total, request, status, bars):
    print(
        f"  [{done}/{total}] {request['label']}: {status}"
        + (f" ({bars} bars)" if bars else ""),
        flush=True,
    )


def cmd_compute(args, root, now=None):
    cfg, events, cache = open_stores(root, args.db)
    try:
        counts = compute_all(
            events.db,
            cache,
            cfg,
            now or datetime.now(timezone.utc),
            event_type=args.type,
            since=since_arg(args.since),
        )
        print(
            "Reactions: "
            + (
                ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
                or "no events in window"
            )
        )
        return 0
    finally:
        events.close()
        cache.close()


def cmd_status(args, root):
    cfg, events, cache = open_stores(root, args.db)
    try:
        s = cache.summary()
        print(f"Bar cache: {s['contracts']} contracts, {s['bars']:,} bars")
        for key, n in sorted(s["requests"].items()):
            print(f"  {key:<24}{n:>6}")
        for e in s["errors"][:10]:
            print(
                f"  ! {e['con_id']} {e['bar_size']} {e['session']} {e['status']} x{e['attempts']}: {e['error']}"
            )
        print("\nReactions (instrument / status / events):")
        for r in events.db.execute(
            "SELECT instrument, status, COUNT(*) n, MIN(anchor_at) a, MAX(anchor_at) b "
            "FROM event_reactions GROUP BY instrument, status ORDER BY instrument, status"
        ):
            print(
                f"  {r['instrument']:<10} {r['status']:<14}{r['n']:>5}  {r['a'][:10]} .. {r['b'][:10]}"
            )
        timing_review(events, cache, cfg)
        return 0
    finally:
        events.close()
        cache.close()


def timing_review(events, cache, cfg):
    """Events without a volume burst at T0, with the busiest CL M1+M2 minute within 3 hours: a candidate for a
    schedule_overrides entry in config/events.json (confirm against EIA before adding one)."""
    floor = cfg["reaction"].get("timing_min_volume_ratio", 1.5)
    rows = events.db.execute(
        "SELECT event_id, anchor_at, timing_ratio, legs FROM event_reactions WHERE instrument='cl_m1' "
        "AND status='ok' AND timing_ratio < ? ORDER BY anchor_at",
        (floor,),
    ).fetchall()
    if not rows:
        return
    print(
        f"\nEvent-time review (volume ratio < {floor:g}; busiest CL M1+M2 minute within 3 h):"
    )
    for r in rows:
        anchor = datetime.fromisoformat(r["anchor_at"].replace("Z", "+00:00"))
        volume = {}
        for leg in json.loads(r["legs"]):
            if leg["role"] in ("m1", "m2"):
                for start, _, v in cache.intraday(
                    leg["con_id"],
                    cfg["bars"]["intraday_size"],
                    cfg["bars"]["what_to_show"],
                    anchor - timedelta(hours=3),
                    anchor + timedelta(hours=3),
                ):
                    volume[start] = volume.get(start, 0.0) + v
        peak = max(volume, key=volume.get) if volume else None
        at_ny = lambda t: t.astimezone(NEW_YORK).strftime("%a %Y-%m-%d %H:%M ET")  # noqa: E731
        print(
            f"  {r['event_id']}  T0 {at_ny(anchor)}  ratio {r['timing_ratio']:.2f}"
            + (
                f"  busiest minute {at_ny(peak)} ({volume[peak]:,.0f} lots)"
                if peak
                else ""
            )
        )


def cmd_study(args, root):
    cfg, events, cache = open_stores(root, args.db)
    cache.close()
    params = {
        k: v
        for k, v in dict(
            type=args.type,
            instrument=args.instrument,
            horizon=args.horizon,
            measure=args.measure,
            metric=args.metric,
            surprise=args.surprise,
            z_bucket=args.z_bucket,
            surprise_min=args.surprise_min,
            surprise_max=args.surprise_max,
            conditions=args.conditions,
            date_from=args.date_from,
            date_to=args.date_to,
            curve=args.curve,
            inventory=args.inventory,
            timing=args.timing,
            min_days_to_expiry=args.min_days_to_expiry,
        ).items()
        if v is not None
    }
    try:
        result = run_study(events, params, cfg)
    except (StudyError, EventError) as error:
        print(f"Error: {error}")
        return 2
    finally:
        events.close()
    if args.json:
        print(json.dumps(result, indent=1, default=str))
        return 0
    s, b = result["summary"], result["baseline"]
    print(
        f"{result['instrument_label']} at {result['horizon_label']} ({result['unit']}), filters: "
        f"{json.dumps({k: v for k, v in result['query'].items() if v not in (None, 'any', 'all', [], 'up')})}"
    )
    print(
        f"Matched {result['matched']} events (coverage {result['coverage']['first']} .. {result['coverage']['last']})"
    )
    for label, x in (("subset", s), ("baseline", b)):
        if x.get("median") is None:
            print(f"  {label:<9} n={x['n']:<4} statistics withheld ({x['sample']})")
        else:
            print(
                f"  {label:<9} n={x['n']:<4} median {x['median']:+.4f}  mean {x['mean']:+.4f}  win {x['win_rate']:.0f}%  "
                f"t {x['t_stat'] if x['t_stat'] is not None else float('nan'):+.2f}  "
                f"p10 {x['percentiles']['p10']:+.4f}  p90 {x['percentiles']['p90']:+.4f}"
            )
    for w in result["warnings"]:
        print(f"  ! {w}")
    return 0


def main(argv=None, root=ROOT, gateway_factory=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "compute", "status", "study"):
        p = sub.add_parser(name)
        p.add_argument("--db", help="alternative event database")
        p.add_argument(
            "--type", help="event type (default: every enabled type; study: eia_wpsr)"
        )
        if name in ("fetch", "compute"):
            p.add_argument(
                "--since",
                help="first event date YYYY-MM-DD (default: IBKR history window)",
            )
        if name == "fetch":
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--max-requests", type=int)
            p.add_argument(
                "--retry", action="append", choices=("empty", "not_entitled", "daily")
            )
            p.add_argument("--quiet", action="store_true")
        if name == "study":
            p.add_argument("--instrument", choices=tuple(INSTRUMENTS))
            p.add_argument("--horizon", choices=ALL_HORIZONS)
            p.add_argument("--measure", choices=("change", "pct"))
            p.add_argument("--metric")
            p.add_argument("--surprise", choices=("any", "positive", "negative"))
            p.add_argument("--z-bucket", choices=tuple(Z_BUCKETS))
            p.add_argument(
                "--surprise-min", type=float, help="minimum |surprise| in metric units"
            )
            p.add_argument(
                "--surprise-max", type=float, help="maximum |surprise| in metric units"
            )
            p.add_argument("--conditions")
            p.add_argument("--date-from")
            p.add_argument("--date-to")
            p.add_argument("--curve", choices=("any", "backwardation", "contango"))
            p.add_argument("--inventory", choices=("any", "above_5y", "below_5y"))
            p.add_argument("--timing", choices=("all", "verified"))
            p.add_argument("--min-days-to-expiry", type=float)
            p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("ib_async").setLevel(logging.WARNING)
    if args.command == "fetch":
        return cmd_fetch(args, root, gateway_factory)
    if args.command == "compute":
        return cmd_compute(args, root)
    if args.command == "status":
        return cmd_status(args, root)
    if args.type is None:
        args.type = "eia_wpsr"
    return cmd_study(args, root)


if __name__ == "__main__":
    sys.exit(main())
