"""Inspect and run signal studies: python -m backend.analytics.quantlab.signals --help"""

import argparse
import gzip
import json
from pathlib import Path
import sys
import time

from backend.analytics.events.reactions.study import StudyError
from backend.common.common import ROOT, canonical_json_bytes, utc_now
from backend.storage.path_io import atomic_write_bytes

from .. import saved
from . import coverage, engine, extensions, research, workspace
from .history import History
from .model import RECONSTRUCTED, STRICT
from ..strategies import store, templates
from .registry import public_registry
from .sources import ALIASES
from .timeline import nanoseconds

REPORTS = "reports/quantlab/signals"
CACHE = "state/quantlab_cache"


def history_for(root, raw, cache):
    availability = raw.get("availability", STRICT)
    if availability not in (STRICT, RECONSTRUCTED):
        raise StudyError("Choose strict or reconstructed availability")
    now = nanoseconds(utc_now())
    try:
        as_of = min(nanoseconds(raw["as_of"]), now) if raw.get("as_of") else now
    except (TypeError, ValueError, AttributeError) as error:
        raise StudyError("Invalid as_of") from error
    return History(root, availability=availability, as_of=as_of, cache=cache)


def run_study(registry, root, raw, *, cache=None, save=False):
    """Run one configuration. Timings stay outside the reproducible result."""
    if not isinstance(raw, dict):
        raise StudyError("A study is a JSON object")
    started = time.perf_counter()
    result = engine.run(registry, history_for(root, raw, cache), raw)
    report = dict(
        result,
        created_at=utc_now(),
        code_revision=saved.code_revision(),
        elapsed_seconds=round(time.perf_counter() - started, 3),
    )
    if save:
        name = f"{result['config_sha256'][:16]}-{result['result_sha256'][:16]}.json.gz"
        atomic_write_bytes(
            Path(root) / REPORTS / name,
            gzip.compress(canonical_json_bytes(report), mtime=0),
        )
        report["saved_as"] = f"{REPORTS}/{name}"
    return report


def _progress(done, total, label):
    """One JSON line per step on stderr, which the web service reads."""
    line = json.dumps(dict(progress=dict(done=done, total=total, label=label)))
    print(line, file=sys.stderr, flush=True)


def _arguments(argv):
    parser = argparse.ArgumentParser(
        prog="python -m backend.analytics.quantlab.signals"
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, help="Folder for derived trade bars")
    parser.add_argument("--extension", action="append", default=[], metavar="ID=PATH")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog", help="List signals and outcomes")
    listing = commands.add_parser("coverage", help="Measure the stored history")
    listing.add_argument("instruments", nargs="*")
    listing.add_argument("--from", dest="start", default="2010-01-01")
    listing.add_argument("--availability", default=STRICT)
    study = commands.add_parser(
        "run", help="Run a study from a JSON file, or - for stdin"
    )
    study.add_argument("config")
    study.add_argument("--save", action="store_true")
    page = commands.add_parser(
        "research", help="Research one signal with baselines and uncertainty"
    )
    page.add_argument("config")
    page.add_argument("--fresh", action="store_true", help="Ignore a cached result")
    test = commands.add_parser("backtest", help="Backtest a strategy and keep the run")
    test.add_argument("config")
    window = commands.add_parser("bars", help="Price bars around one instant")
    window.add_argument("config")
    commands.add_parser("instruments", help="List instruments with stored prices")
    now = commands.add_parser("current", help="Evaluate conditions at the present")
    now.add_argument("config")
    return parser.parse_args(argv)


def _execute(args):
    cache = args.cache or args.root / CACHE
    specs = [tuple(item.split("=", 1)) for item in args.extension]
    registry = extensions.load(public_registry(), specs)
    if args.command == "catalog":
        return dict(registry.describe(), templates=list(templates.TEMPLATES))
    if args.command == "coverage":
        history = history_for(args.root, dict(availability=args.availability), cache)
        start = nanoseconds(args.start)
        return coverage.summary(
            history, args.instruments or list(ALIASES), start, history.as_of
        )
    if args.command == "instruments":
        return workspace.instruments(args.root)
    text = sys.stdin.read() if args.config == "-" else Path(args.config).read_text()
    raw = json.loads(text)
    if args.command != "run" and not isinstance(raw, dict):
        raise StudyError("A request is a JSON object")
    if args.command == "research":
        raw = workspace.cutoff(raw)
        history = history_for(args.root, raw, cache)
        return workspace.run(
            registry, history, raw, specs=specs, progress=_progress, fresh=args.fresh
        )
    if args.command == "backtest":
        raw = dict(raw, strategy=workspace.cutoff(raw.get("strategy")))
        if not isinstance(raw["strategy"], dict):
            raise StudyError("A backtest needs a strategy")
        history = history_for(args.root, raw["strategy"], cache)
        return store.run(registry, history, raw, _progress)
    if args.command == "bars":
        return research.bars_around(history_for(args.root, raw, cache), raw)
    if args.command == "current":
        return engine.current(registry, history_for(args.root, raw, cache), raw)
    return run_study(registry, args.root, raw, cache=cache, save=args.save)


def main(argv=None):
    args = _arguments(argv)
    try:
        result = dict(ok=True, data=_execute(args))
    except (StudyError, json.JSONDecodeError) as error:
        result = dict(ok=False, status=400, error=str(error))
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
