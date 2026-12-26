# fmt: off
"""python -m backend.storage <command> [--root DIR]

  status      databases, sizes, active writers, slot usage
  routes      dataset routing table
  migrate     apply pending schema migrations to every database
  reconcile   mark interrupted runs and refresh source status from database checkpoints
  datasets    list tabular datasets
  export      write CSV (or --format parquet) exports of datasets (--dir DIR; default: their legacy paths)
  read        print datasets as CSV (--path data/clean/eia/x.csv ...; several paths: JSON {path: csv text})
  stamps      JSON {path: change token} for dataset or file paths (web-server cache keys)
  list        JSON [root-relative dataset paths] under --prefix (e.g. data/clean/eia/), snapshots only
  run-log     collector run log rows as JSON (--source/--dataset filter; [] when system.sqlite does not exist)
  select      batched dataset selections for the web server: JSON requests on stdin, JSON results on stdout
              (projection, equality filters, latest-per-group, digest check; see storage/select.py)
  init        mark --dir as the database directory (refuses the internal system disk unless --allow-internal-disk)
  locations   resolved paths, file sizes and disk space (filesystem metadata only)
  check       deployment/health check of the storage configuration (exit 1 on problems; JSON report)
  backup      consistent backup of every database (+ layout, settings, manifests) into a new directory below --dir or the configured backup directory
  verify      verify a backup directory (--dir) against its manifest
  restore     verify and restore the backup --dir into the new, empty directory --target
  integrity   read-only database integrity audit (--publish adds the summary to application health)
  monitor     one system sample (disk I/O, memory, space, database sizes; --coverage adds dataset/checkpoint
              progress) as a structured log event (storage/monitor.py); started by the scheduler
"""
# fmt: on

import argparse
import json
import signal
import sys

from backend.common.process_group import exit_on_term

from . import registry, system
from .engine import StorageError, for_root
from .locks import LockTimeout


def _run_log(st, sources, datasets_):
    return system.run_log(st, sources, datasets_)


def _read_texts(st, paths):
    from backend.storage.path_io import read_data_bytes

    texts = {}
    for raw in paths:
        path = st.root / raw
        try:
            texts[raw] = read_data_bytes(path).decode("utf-8")
        except FileNotFoundError:
            texts[raw] = None
    return texts


def _serve(st):
    """Serial, read-only dataset operations on a private stdio pipe."""
    from backend.common.redaction import redact_sensitive_text

    for line in sys.stdin:
        request_id = None
        try:
            request = json.loads(line)
            request_id = request["id"]
            args = request["args"]
            op = request["op"]
            if op == "read":
                result = _read_texts(st, args["paths"])
            elif op == "list":
                result = registry.snapshot_paths(
                    st, args["prefix"].lstrip("/"), args.get("databases") or None
                )
            elif op == "select":
                from .select import run as select

                result = select(st, args["requests"])
            else:
                raise ValueError("Unknown storage read operation")
            answer = dict(id=request_id, ok=True, result=result)
            del result
        except Exception as exc:
            detail = redact_sensitive_text(
                f"{type(exc).__name__}: {exc}", include_environment=True
            )
            print(f"storage.serve: {detail}", file=sys.stderr, flush=True)
            answer = dict(id=request_id, ok=False, error=detail)
            if isinstance(exc, LockTimeout):
                answer["kind"] = "busy"
        json.dump(answer, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        print(flush=True)
        del answer


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m backend.storage")
    parser.add_argument(
        "command",
        choices=[
            "status",
            "routes",
            "migrate",
            "reconcile",
            "datasets",
            "export",
            "run-log",
            "read",
            "stamps",
            "list",
            "select",
            "init",
            "check",
            "locations",
            "backup",
            "verify",
            "restore",
            "monitor",
            "integrity",
            "serve",
        ],
    )
    parser.add_argument(
        "--root",
        default=None,
        help="application root (default: this checkout / SR_STORAGE_ROOT)",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish the integrity report to application state",
    )
    parser.add_argument("--database", default=None)
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--dataset", action="append", default=[])
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="root-relative or absolute data path",
    )
    parser.add_argument("--prefix", default=None)
    parser.add_argument(
        "--list-database",
        action="append",
        default=[],
        help="Restrict list to these databases. Repeat to name more than one.",
    )
    parser.add_argument("--format", default="csv", choices=["csv", "parquet"])
    parser.add_argument("--dir", default=None)
    parser.add_argument("--target", default=None)
    parser.add_argument(
        "--copy-fallback",
        action="store_true",
        help="backup: accepted for compatibility (default)",
    )
    parser.add_argument(
        "--clone-only",
        action="store_true",
        help="backup: refuse to copy where clones are unsupported",
    )
    parser.add_argument("--allow-internal-disk", action="store_true")
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="migrate: skip the pre-migration backup of production databases",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="monitor: include dataset/checkpoint coverage",
    )
    args = parser.parse_args(argv)
    if args.publish and (args.command != "integrity" or args.database):
        parser.error("--publish requires an audit of every database")
    if args.command == "init":
        from . import deployment

        print(
            json.dumps(
                deployment.init_dir(args.dir, allow_internal=args.allow_internal_disk),
                indent=2,
            )
        )
        return
    st = for_root(args.root)
    try:
        return _dispatch(st, args)
    except (
        StorageError
    ) as exc:  # e.g. the external disk is not mounted: one clear line, exit 3
        print(f"storage: {exc}", file=sys.stderr)
        raise SystemExit(3)


def _dispatch(st, args):
    if args.command == "serve":
        # A cancelled Node read should unwind DuckDB and snapshot contexts before exit.
        if __name__ == "__main__":
            signal.signal(signal.SIGTERM, exit_on_term)
        return _serve(st)
    if args.command == "select":
        from . import select

        json.dump(
            select.run(st, json.load(sys.stdin)), sys.stdout, separators=(",", ":")
        )
        return
    if args.command == "integrity":
        from .integrity import audit

        report = audit(st, [args.database] if args.database else None)
        if args.publish:
            from backend.common.common import atomic_write_json

            atomic_write_json(report, st.root / "state/data_integrity.json")
        print(json.dumps(report, default=str))
        return int(report["incomplete"] or bool(report["flagged"]))
    if args.command == "monitor":
        from . import monitor

        record = monitor.sample(st, with_coverage=args.coverage)
        print(
            json.dumps(
                {k: record[k] for k in ("disks", "memory", "space")}, default=str
            )
        )
        return
    if args.command == "locations":
        from . import deployment

        print(json.dumps(deployment.locations(st)))
        return
    if args.command == "check":
        from . import deployment

        report = deployment.check(st)
        print(json.dumps(report, indent=2, default=str))
        raise SystemExit(0 if report["ok"] else 1)
    if args.command in ("backup", "verify", "restore"):
        from . import backup

        if args.command != "backup" and not args.dir:
            raise SystemExit(f"{args.command} needs --dir")
        if args.command == "backup":
            if args.dir is None and st.settings.readonly:
                raise StorageError(
                    "pass --dir to back up read-only storage to a separate destination"
                )
            dest = backup.default_dir(st) if args.dir is None else args.dir
            if args.dir is None and not dest.is_dir():
                raise StorageError(f"backup destination {dest} does not exist")
            path = backup.create(st, dest, copy_fallback=not args.clone_only)
            report = backup.verify(path)
            print(json.dumps({"backup": str(path), **report}, indent=2))
        elif args.command == "verify":
            report = backup.verify(args.dir)
            print(json.dumps(report, indent=2))
        else:
            if not args.target:
                raise SystemExit("restore needs --target (a new, empty directory)")
            report = backup.restore(st, args.dir, args.target)
            print(
                json.dumps(
                    {
                        "restored": args.target,
                        **report,
                        "use": f"SR_STORAGE_DIR={args.target}",
                    },
                    indent=2,
                )
            )
        raise SystemExit(0 if report["ok"] else 1)
    if args.command in ("read", "stamps"):
        from backend.storage import path_io

        paths = [p if p.startswith("/") else str(st.root / p) for p in args.path]
        if args.command == "stamps":
            print(
                json.dumps(
                    {raw: path_io.data_stamp(p) for raw, p in zip(args.path, paths)}
                )
            )
            return
        texts = _read_texts(st, args.path)
        if len(paths) == 1:
            if texts[args.path[0]] is None:
                print(f"not stored: {args.path[0]}", file=sys.stderr)
                raise SystemExit(2)
            sys.stdout.write(texts[args.path[0]])
        else:
            print(json.dumps(texts))
        return
    if args.command == "list":
        prefix = (args.prefix or "").lstrip("/")
        out = registry.snapshot_paths(
            st,
            prefix,
            args.list_database or ([args.database] if args.database else None),
        )
        print(json.dumps(out))
        return
    if args.command == "status":
        out = st.status()
    elif args.command == "routes":
        out = {
            "databases": {n: str(d.path) for n, d in st.databases.items()},
            "lock_dir": str(st.settings.lock_dir),
            "routes": st.settings.routes,
            "path_routes": st.settings.path_routes,
        }
    elif args.command == "migrate":
        names = [args.database] if args.database else sorted(st.databases)
        from . import backup

        result = backup.protected_migrate(
            st,
            names,
            args.dir,
            log=lambda m: print(m, file=sys.stderr),
            skip_backup=args.no_backup,
        )
        out = dict(
            result,
            versions={n: len(d.schema_versions()) for n, d in st.databases.items()},
        )
    elif args.command == "reconcile":
        out = system.reconcile(st)
    elif args.command == "datasets":
        from . import datasets

        out = datasets.listing(st, args.database)
    elif args.command == "run-log":
        out = _run_log(st, args.source, args.dataset)
        print(json.dumps(out, default=str))
        return
    else:
        from . import datasets

        out = {
            "exported": datasets.export_all(
                st, args.database, fmt=args.format, directory=args.dir
            )
        }
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
