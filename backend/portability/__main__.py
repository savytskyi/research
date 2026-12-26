"""Storage and recovery commands. Settings > Storage & Recovery uses the same functions.

  inventory [--sizes]                      every storage location, its owner and what losing it means
  status                                   backup destination, schedule, history and active job
  health                                   check that all storage is available and usable
  settings                                 saved, environment and default settings (never credentials)
  passphrase                               set or change the recovery passphrase
  admin-password                           set the administrator password of the dashboard
  export [--dir D] [--credentials]         configuration backup
  backup [--dir D] [--skip-same-disk]      full backup, verified
  prune [--dir D] [--keep N]               keep the newest full backups, remove unused file contents
  verify PATH [--quick]                    check a configuration or full backup
  preview PATH [options]                   what a restore would do; changes nothing
  restore PATH [options] [--replace]       restore a configuration or full backup
  discover PATH                            find Research storage on a disk
  adopt PATH [--use PART=DIR] [--replace]  use existing storage without copying it
  plugin-python [BACKUP]                   recreate the Python environment of plugins from the list in a backup
  credentials [--protect] [--env]          report credentials stored without encryption, or encrypt them
  resume                                   validate, then allow collection after a restore

Restore options: --storage-dir DIR (databases), --map data=DIR, --map reports=DIR, --map archive=DIR,
--passphrase (asks for the recovery passphrase; with input from a pipe it reads one line).
"""

import argparse
import getpass
import json
import signal
import sys

import backend.storage as storage
from backend.common.process_group import exit_on_term
from backend.common import admin, app_settings, sealed
from backend.common.paths import ROOT

from . import (
    PortabilityError,
    adopt,
    credentials,
    full,
    inventory,
    jobs,
    plugin_runtime,
    restore,
)


def _pairs(values):
    result = {}
    for value in values or []:
        name, separator, path = value.partition("=")
        if not separator or not path:
            raise PortabilityError(f"Use NAME=DIRECTORY, not {value}")
        result[name] = path
    return result


def _secret(prompt):
    return (
        getpass.getpass(prompt)
        if sys.stdin.isatty()
        else sys.stdin.readline().rstrip("\n")
    )


def parser():
    top = argparse.ArgumentParser(
        prog="python -m backend.portability",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = top.add_subparsers(dest="command", required=True)
    commands.add_parser("inventory").add_argument("--sizes", action="store_true")
    for name in (
        "status",
        "health",
        "settings",
        "passphrase",
        "admin-password",
        "resume",
        "scheduled",
        "api",
    ):
        commands.add_parser(name)
    export = commands.add_parser("export")
    export.add_argument("--credentials", action="store_true")
    backup = commands.add_parser("backup")
    backup.add_argument("--skip-same-disk", action="store_true")
    backup.add_argument("--prune", action="store_true")
    prune = commands.add_parser("prune")
    prune.add_argument("--keep", type=int, required=True)
    for command in (export, backup, prune):
        command.add_argument("--dir")
    verify = commands.add_parser("verify")
    verify.add_argument("path")
    verify.add_argument("--quick", action="store_true")
    for name in ("preview", "restore"):
        command = commands.add_parser(name)
        command.add_argument("path")
        command.add_argument("--storage-dir")
        command.add_argument("--map", action="append")
        command.add_argument("--passphrase", action="store_true")
        command.add_argument("--replace", action="store_true")
    commands.add_parser("discover").add_argument("path")
    adopting = commands.add_parser("adopt")
    adopting.add_argument("path")
    adopting.add_argument("--use", action="append")
    adopting.add_argument("--replace", action="store_true")
    adopting.add_argument("--preview", action="store_true")
    commands.add_parser("job").add_argument("id")
    commands.add_parser("plugin-python").add_argument("path", nargs="?")
    secrets = commands.add_parser("credentials")
    secrets.add_argument("--protect", action="store_true")
    secrets.add_argument("--env", action="store_true")
    return top


def api(st, request):
    """Operations of the dashboard. The request comes on stdin, so passphrases never appear in a process list."""
    action, params = request.get("action"), request.get("params") or {}
    secret = params.pop("passphrase", None) or None
    if action == "overview":
        # Damaged settings must not hide the page that can restore them.
        damaged = app_settings.damage(st.root)
        with app_settings.ignoring_saved(bool(damaged)):
            return dict(
                status=dict(jobs.status(st), settings_error=damaged),
                inventory=inventory.report(st, sizes=bool(params.get("sizes"))),
            )
    if action == "destination":
        return dict(directory=str(jobs.destination(st)))
    if action == "job":
        return jobs.job(st.root, str(params.get("id", "")))
    if action == "settings":
        return app_settings.describe(st.root)
    if action in ("save", "clear", "reset"):
        name = str(params.get("name", ""))
        if app_settings.registry().get(name, {}).get("managed"):
            raise PortabilityError(f"{name} is changed by connecting existing storage")
        if action == "save":
            app_settings.save(name, params.get("value"), st.root)
        else:
            getattr(app_settings, action)(name, st.root)
        return app_settings.describe(st.root)
    if action == "passphrase":
        sealed.set_passphrase(st.root, secret or "", params.get("current"))
        return dict(recovery_passphrase=True)
    if action == "start":
        return dict(id=jobs.start(st, params.pop("kind", None), params, secret))
    if action == "preview":
        return restore.plan(
            st,
            params["path"],
            passphrase=secret,
            storage_dir=params.get("storage_dir"),
            maps=params.get("maps"),
        )
    if action == "adopt-preview":
        return adopt.plan(st, params["path"], params.get("choices"))
    if action == "validate":
        return restore.validate(st)
    if action == "resume":
        return restore.release(st)
    raise PortabilityError("Unknown operation")


def run(args, st):
    command = args.command
    if command == "inventory":
        return inventory.report(st, sizes=args.sizes)
    if command == "status":
        return jobs.status(st)
    if command == "health":
        return restore.validate(st)
    if command == "settings":
        return app_settings.describe(st.root)
    if command == "resume":
        return restore.release(st)
    if command == "passphrase":
        current = (
            _secret("Current recovery passphrase: ")
            if sealed.envelope(st.root)
            else None
        )
        sealed.set_passphrase(st.root, _secret("New recovery passphrase: "), current)
        return dict(recovery_passphrase=True)
    if command == "admin-password":
        password = _secret("New administrator password: ")
        if sys.stdin.isatty() and _secret("Repeat it: ") != password:
            raise PortabilityError("The two passwords are different")
        admin.set_password(st.root, password)
        return dict(administrator_password=True)
    if command == "plugin-python":
        runtime = (
            plugin_runtime.of_backup(restore.open_backup(args.path)[2])
            if args.path
            else None
        )
        return plugin_runtime.complete(st.root, runtime)
    if command == "credentials":
        if args.protect or args.env:
            return credentials.protect(st.root, env=args.env)
        return dict(credentials=credentials.audit(st.root))
    if command == "prune":
        return dict(
            freed_bytes=full.prune(st, args.dir or jobs.destination(st), args.keep)
        )
    if command == "scheduled":
        failed = jobs.scheduled(st)
        if failed:
            raise PortabilityError("; ".join(failed))
        return dict(ok=True)
    if command == "discover":
        return adopt.discover(args.path)
    if command == "api":
        return api(st, json.load(sys.stdin))
    if command == "job":
        request = json.load(sys.stdin)
        return jobs.recorded(
            st, request["kind"], request["params"], request.get("secret"), job=args.id
        )
    if command == "preview" or (command == "adopt" and args.preview):
        if command == "adopt":
            return adopt.plan(st, args.path, _pairs(args.use))
        secret = _secret("Recovery passphrase: ") if args.passphrase else None
        return restore.plan(
            st,
            args.path,
            passphrase=secret,
            storage_dir=args.storage_dir,
            maps=_pairs(args.map),
        )
    params, secret, kind = dict(vars(args)), None, command
    if command == "export":
        kind = "configuration"
    elif command == "backup":
        kind = "full"
    elif command == "restore":
        params["maps"] = _pairs(args.map)
        secret = _secret("Recovery passphrase: ") if args.passphrase else None
        params.pop("passphrase")
    elif command == "adopt":
        params["choices"] = _pairs(args.use)
    # The one lock of recorded() also covers jobs started in the dashboard.
    return jobs.recorded(st, kind, params, secret)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args, storage.for_root(ROOT))
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        print(str(error) or type(error).__name__, file=sys.stderr)
        return 1
    json.dump(
        result, sys.stdout, indent=None if args.command == "api" else 2, default=str
    )
    print()
    return 0


if __name__ == "__main__":
    # An interrupted backup still records its result, so the schedule does not repeat it at once.
    signal.signal(signal.SIGTERM, exit_on_term)
    sys.exit(main())
