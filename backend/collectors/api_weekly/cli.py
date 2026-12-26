"""Manual entry of API weekly inventory changes.

    python -m backend.collectors.api_weekly.cli add 2026-11-06 crude=+7.0m gasoline=+13k distillate=+2.7m cushing=+237k \\
        --source "Example trade publication" --url https://example.com/report --retrieved 2026-11-10T22:10Z --released 2026-11-10T16:30-05:00
    python -m backend.collectors.api_weekly.cli add 2026-11-13 crude=-1.0m --kind consensus --source "Example survey"
    python -m backend.collectors.api_weekly.cli add 2026-11-06 crude=6963k --source "Example licensed report" --primary
    python -m backend.collectors.api_weekly.cli import figures.csv            # all rows or none; re-importing is harmless
    python -m backend.collectors.api_weekly.cli show [--limit 8]              # status, sources and EIA comparison per week
    python -m backend.collectors.api_weekly.cli reject 42 --reason "copied next week's placeholder"
    python -m backend.collectors.api_weekly.cli sync                          # re-reconcile; events/sync.py (scheduler) does the same
    python -m backend.collectors.api_weekly.cli news                          # candidates parsed from news Hermes already received
    python -m backend.collectors.api_weekly.cli approve 209fbd8f              # record one candidate (article id prefix) as a secondary source
    python -m backend.collectors.api_weekly.cli dismiss 10fbabeb --reason "initial figure, corrected later"

Values: weekly change, + build / - draw: -1.2m, +450k, "draw 1.2m", 182,000bbl. A bare number needs --units.
Times need an offset (Z or -05:00); --retrieved defaults to now.

CSV columns: week_ending, metric, value, source (required); kind, units, source_kind, source_url, released_at,
retrieved_at, note (optional). One metric per row; rows of the same week/source/kind are recorded together.
"""

import argparse
import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import sys

from backend.analytics.events.store import EventError, EventStore, default_path, iso
from backend.common.common import ROOT

from . import service

REQUIRED = ("week_ending", "metric", "value", "source")
OPTIONAL = (
    "kind",
    "units",
    "source_kind",
    "source_url",
    "released_at",
    "retrieved_at",
    "note",
)
GROUP = (
    "week_ending",
    "kind",
    "units",
    "source",
    "source_kind",
    "source_url",
    "released_at",
    "retrieved_at",
    "note",
)


def _store():
    return EventStore(os.environ.get("EVENTS_DB") or default_path())


def read_csv(path):
    """Entries for service.record from a CSV file; raises EventError listing every bad row."""
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        header = [h.strip() for h in reader.fieldnames or []]
        missing = [c for c in REQUIRED if c not in header]
        unknown = [c for c in header if c not in REQUIRED + OPTIONAL]
        if missing or unknown:
            raise EventError(
                400,
                f"CSV columns: missing {missing or 'none'}, unknown {unknown or 'none'}",
            )
        entries, errors = {}, []
        for number, row in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if not any(row.values()):
                continue
            blank = [c for c in REQUIRED if not row.get(c)]
            if blank:
                errors.append(f"line {number}: empty {', '.join(blank)}")
                continue
            key = tuple(row.get(c, "") for c in GROUP)
            entry = entries.setdefault(
                key, dict({c: row.get(c) or None for c in GROUP}, values={}, lines=[])
            )
            if row["metric"] in entry["values"]:
                errors.append(
                    f"line {number}: {row['metric']} repeated for the same week, source and kind"
                )
                continue
            entry["values"][row["metric"]] = row["value"]
            entry["lines"].append(number)
    if errors:
        raise EventError(400, "nothing was saved: " + "; ".join(errors))
    out = []
    for entry in entries.values():
        entry.pop("lines")
        out.append(entry)
    return out


def _fmt(value, digits=3):
    return "—" if value is None else f"{value:+.{digits}f}"


def show(body):
    print(
        f"Collection: {body['collection']['method']} — {body['collection']['reason']}"
    )
    if body["next_release"]:
        print(
            f"Next API release: week ending {body['next_release']['reference_period']} at {body['next_release']['scheduled_at']}"
            f" ({body['next_release']['schedule_basis']})"
        )
    for week in body["weeks"]:
        eia = week["eia"]["status"] if week["eia"] else "no EIA event"
        print(
            f"\nWeek ending {week['reference_period']} · API {week['display_status']} (scheduled {week['scheduled_at']}) · EIA {eia}"
        )
        print(
            f"  {'metric':<30}{'status':<12}{'API':>9}{'consensus':>11}{'EIA':>9}{'EIA-API':>9}  sources"
        )
        for m in week["metrics"]:
            flag = " (revised)" if m["revised"] else ""
            print(
                f"  {m['label']:<30}{('reported' if m['status'] == 'unverified' else m['status']):<12}{_fmt(m['value']):>9}{_fmt(m['expected']):>11}{_fmt(m['eia_actual']):>9}"
                f"{_fmt(m['difference']):>9}  {', '.join(m['sources']) or '—'}{flag}"
            )
            if m["status"] == "conflict":
                for o in m["observations"]:
                    if o["state"] == "current":
                        print(
                            f"      conflict: #{o['id']} {o['source']} {o['value']:+.3f} ({o['raw_input']})"
                        )
    print("\nAPI vs EIA (first print), all weeks with both:")
    for s in body["summary"]:
        if not s["n"]:
            print(f"  {s['label']:<30}no weeks yet")
            continue
        corr = "—" if s["correlation"] is None else f"{s['correlation']:.2f}"
        excluded = (
            f", {s['n_conflict_excluded']} conflict excluded"
            if s["n_conflict_excluded"]
            else ""
        )
        print(
            f"  {s['label']:<30}n={s['n']} ({s['n_verified']} verified, {s['n_reported']} reported{excluded})  same direction {s['direction_matches']}/{s['n']}"
            f"  mean |EIA-API| {s['mean_abs_difference']:.2f} mb  mean EIA-API {s['mean_difference']:+.2f} mb  corr {corr}"
        )


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m backend.collectors.api_weekly.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("week_ending")
    add.add_argument("values", nargs="+", help="metric=value, e.g. crude=-1.2m")
    add.add_argument("--source", required=True)
    add.add_argument("--kind", choices=service.KINDS, default="actual")
    add.add_argument(
        "--primary",
        action="store_true",
        help="the API bulletin itself (e.g. via a licensed terminal)",
    )
    add.add_argument("--url")
    add.add_argument("--released")
    add.add_argument("--retrieved")
    add.add_argument("--units")
    add.add_argument("--note")
    imp = sub.add_parser("import")
    imp.add_argument("path")
    shw = sub.add_parser("show")
    shw.add_argument("--limit", type=int, default=8)
    rej = sub.add_parser("reject")
    rej.add_argument("id", type=int)
    rej.add_argument("--reason", required=True)
    sub.add_parser("sync")
    sub.add_parser("news")
    for name in ("approve", "dismiss"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "article_id",
            help="Hermes article id or a unique prefix (8+ hex characters)",
        )
        cmd.add_argument("--reason")
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    store = _store()
    try:
        if args.command == "add":
            values = {}
            for item in args.values:
                name, sep, value = item.partition("=")
                if not sep:
                    raise EventError(400, f"expected metric=value, got {item!r}")
                values[name.strip()] = value.strip()
            result = service.record(
                store,
                [
                    dict(
                        week_ending=args.week_ending,
                        values=values,
                        kind=args.kind,
                        source=args.source,
                        source_kind="primary" if args.primary else "secondary",
                        source_url=args.url,
                        released_at=args.released,
                        retrieved_at=args.retrieved,
                        units=args.units,
                        note=args.note,
                    )
                ],
                now,
                "cli",
            )
            _print_result(result)
            service.sync(store, ROOT, now)
        elif args.command == "import":
            result = service.record(store, read_csv(args.path), now, "csv")
            _print_result(result)
            service.sync(store, ROOT, now)
        elif args.command == "reject":
            service.reject(store, args.id, args.reason, now)
            print(f"observation {args.id} rejected at {iso(now)}")
        elif args.command == "sync":
            report = service.sync(store, ROOT, now)
            print(
                f"api_weekly: {report['events']} events, {report['attached']} newly released, {len(report['upcoming'])} upcoming"
            )
            for item in report["anomalies"]:
                print(f"  ! {item}")
            return 0
        elif args.command == "news":
            show_news(service.news_overview(store, now, limit=50))
            return 0
        elif args.command in ("approve", "dismiss"):
            item = service.news_review(
                store, args.article_id, args.command, now, reason=args.reason
            )
            print(
                f"{item['article_id'][:12]} {item['review']}"
                + (
                    f" as observation #{item['observation_id']}"
                    if item["observation_id"]
                    else ""
                )
            )
            service.sync(store, ROOT, now)
        if args.command != "sync":
            show(
                service.overview(
                    store, now, args.limit if args.command == "show" else 4
                )
            )
    except EventError as error:
        print(f"error ({error.status}): {error}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


def show_news(body):
    if not body["available"]:
        print(f"Hermes news unavailable: {body['problem']}")
    for source in body["sources"]:
        print(f"Reads: {source['feed']} — {source['licence']}")
    for item in body["excluded"]:
        print(f"Not read: {item['source']} — {item['reason']}")
    for c in body["candidates"]:
        issue = f"  ! {c['issue']}" if c["issue"] else ""
        print(
            f"  {c['article_id'][:12]}  {c['review']:<9} week {c['week_ending']}  {c['metric']} {c['value']:+.3f}  "
            f'{c["source"]} {c["published_at"]}  "{c["title"]}"{issue}'
        )


def _print_result(result):
    counts = {}
    for item in result["results"]:
        counts[item["outcome"]] = counts.get(item["outcome"], 0) + 1
    print("recorded: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    for item in result["consensus"]:
        print(
            f"  consensus {item['metric']}: {item['outcome']}"
            + (f" ({item['reason']})" if item.get("reason") else "")
        )


if __name__ == "__main__":
    raise SystemExit(main())
