"""Admin CLI for the event database. Same rules as the dashboard form.

    python -m backend.analytics.events.cli upcoming                         # next releases + consensus entered so far
    python -m backend.analytics.events.cli expect next crude=-1.8m gasoline=+0.4m distillate=-0.7m --source "Example survey"
    python -m backend.analytics.events.cli expect eia_wpsr:2026-10-09 refinery=+0.3 jet=   # empty value clears (before release only)
    python -m backend.analytics.events.cli show latest                      # expected / actual / surprise of the last release
    python -m backend.analytics.events.cli history crude --limit 12         # one metric across releases
    python -m backend.analytics.events.cli expect eia_wpsr:2026-09-25 crude=-2.1m --backfill --source "notes"   # never-entered, after release

Event references: an id (eia_wpsr:2026-10-09), 'next' (soonest unreleased) or 'latest' (newest released).
Values are in the metric's units; m/k suffixes are accepted for barrels (crude -1.8m == -1800k).
"""

import argparse
import sys

from . import api
from .store import EventError


def _resolve(ref, event_type):
    if ref in ("next", "latest"):
        action, key = (
            ("upcoming", "events") if ref == "next" else ("historical", "events")
        )
        rows = api.run(action, {"type": event_type, "limit": 1})[key]
        if not rows:
            raise EventError(
                404,
                f"no {ref} {event_type} event; run python -m backend.analytics.events.sync",
            )
        return rows[0]["id"]
    return ref


def _num(value, digits=3, signed=True):
    return (
        "—"
        if value is None
        else f"{value:{'+' if signed else ''},.{digits}f}".rstrip("0").rstrip(".")
    )


def _print_event(body):
    print(f"{body['title']} · {body['reference_period']} · {body['display_status']}")
    print(
        f"  scheduled {body['scheduled_at']} ({body['schedule_basis']})"
        + (
            f" · released {body['released_at']} ({body['released_basis']})"
            if body["status"] == "released"
            else ""
        )
    )
    print(
        f"  {'metric':<28}{'units':<21}{'expected':>11}{'actual':>11}{'surprise':>11}{'z':>7}"
        f"{'prev (orig)':>13}{'prev (rev)':>12}"
    )
    for m in body["metrics"]:
        signed = m["basis"] == "change"
        expected = (
            "n/a" if m["expected"] is None else _num(m["expected"], signed=signed)
        )
        flag = "*" if m["expected_quality"] == "backfilled" else ""
        print(
            f"  {m['label']:<28}{m['units'] + (' Δ' if m['basis'] == 'change' else ''):<21}{expected + flag:>11}"
            f"{_num(m['actual'], signed=signed):>11}{_num(m['surprise_abs']):>11}{_num(m['surprise_z'], 2):>7}"
            f"{_num(m['previous'], signed=signed):>13}{_num(m['revised_previous'], signed=signed):>12}"
        )
    if any(m["expected_quality"] == "backfilled" for m in body["metrics"]):
        print("  * consensus recorded after the release (backfilled)")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m backend.analytics.events.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--type", default="eia_wpsr")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("upcoming")
    expect = sub.add_parser("expect")
    expect.add_argument("event")
    expect.add_argument("values", nargs="+", help="metric=value, e.g. crude=-1.8m")
    expect.add_argument("--source")
    expect.add_argument("--note")
    expect.add_argument(
        "--backfill",
        action="store_true",
        help="record a never-entered consensus after the release",
    )
    show = sub.add_parser("show")
    show.add_argument("event")
    history = sub.add_parser("history")
    history.add_argument("metric")
    history.add_argument("--limit", type=int, default=12)
    args = parser.parse_args(argv)
    try:
        if args.command == "upcoming":
            for body in api.run("upcoming", {"type": args.type})["events"]:
                consensus = ", ".join(
                    f"{m['metric']} {_num(m['expected'])}"
                    for m in body["metrics"]
                    if m["expected"] is not None
                )
                print(
                    f"{body['id']:<24} {body['scheduled_at']}  {body['display_status']:<9} {consensus or 'no consensus entered'}"
                )
        elif args.command == "expect":
            values = {}
            for item in args.values:
                name, sep, value = item.partition("=")
                if not sep:
                    raise EventError(400, f"expected metric=value, got {item!r}")
                values[name.strip()] = value.strip()
            body = api.run(
                "expect",
                dict(
                    id=_resolve(args.event, args.type),
                    values=values,
                    source=args.source,
                    note=args.note,
                    backfill=args.backfill,
                ),
            )
            _print_event(body)
        elif args.command == "show":
            _print_event(api.run("event", {"id": _resolve(args.event, args.type)}))
        elif args.command == "history":
            body = api.run(
                "historical",
                {"type": args.type, "metric": args.metric, "limit": args.limit},
            )
            print(
                f"{'week ending':<13}{'expected':>11}{'actual':>11}{'surprise':>11}{'z':>7}{'move z':>8}"
            )
            for r in body["rows"]:
                print(
                    f"{r['reference_period']:<13}{'n/a' if r['expected'] is None else _num(r['expected']):>11}"
                    f"{_num(r['actual']):>11}{_num(r['surprise_abs']):>11}{_num(r['surprise_z'], 2):>7}{_num(r['move_z'], 2):>8}"
                )
    except EventError as error:
        print(f"error ({error.status}): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
