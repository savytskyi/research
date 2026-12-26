#!/usr/bin/env python3
"""Check deployment revisions for tracked environments, storage compatibility and frontend dependencies.

    deploy/preflight.py [REV]       check REV (default HEAD) before `git merge --ff-only REV` / `git switch` in production
    deploy/preflight.py --live [REV]
                                    additionally check this checkout: clean tree and a .venv that runs
    deploy/preflight.py --status-json PATH
                                    write the --live findings for HEAD as JSON for /api/health; always exits 0
                                    (run by the watchdog, deploy/healthcheck.sh)

Checks of REV (git objects, so they run before production is switched to REV):

1. Environment. Rejected: any tracked path inside or named like a virtual environment
   (.venv, venv, env, ENV, virtualenv, site-packages, pyvenv.cfg) or node_modules; any tracked symlink that is a local
   environment link (named .venv/venv/env/node_modules/.env*, or pointing at an absolute path or outside the
   repository); tracked .env files other than .env.example.
2. Schema. A rollback below an applied migration can prevent the application from opening that database.
   For every existing database configured by storage.for_root(<this checkout>), including SR_STORAGE_DIR
   and SR_STORAGE_DB_* overrides,
   the migrations applied there (read through the storage lock on a read-only connection, nothing migrated or
   created) must all be known to REV's storage/schema with unchanged checksums, which is exactly what REV's code
   checks before it opens the database (storage.migrations.check): an applied step unknown to REV, a step whose file
   REV changed, and DuckDB databases with applied migrations while REV has no storage/schema at all (pre-DuckDB code)
   are rejected. A missing database file is compatible (REV creates it). The read runs in this checkout's
   .venv/bin/python (DuckDB is not in the system Python) and only when a database file exists.
   Legacy options registry (until options/store.py is ported): if REV's options/store.py declares SCHEMA_VERSION and
   MIGRATIONS, SCHEMA_VERSION must equal the newest registered migration, steps 2..N without gaps, every SQL file
   tracked; and the legacy options database (data/options/options.sqlite3, opened read-only) must not be at a newer
   schema than REV supports. A store.py that declares neither (DuckDB-era code) skips this legacy check.
3. Frontend. Every import in REV's frontend/vite.config.ts, frontend/server, frontend/shared and frontend/src resolves: a relative
   import to a file tracked in REV, a package import to a dependency of REV's package.json; every package of REV's
   package-lock.json is installed in frontend/node_modules at the locked version; and the node binary the installed
   web agent runs satisfies engines.node of package.json and of the installed vite.

With --live (install.sh; before any restart): no modified/staged tracked file and no untracked source or configuration
file in this checkout, because an uncommitted change here is production code (the scheduler starts Python jobs from
the working tree; the web server loads its Node bundle at start), and .venv/bin/python runs.
Warnings only: a branch other than main or a detached HEAD (normal during a rollback), untracked non-source files,
nested checkouts/worktrees.

Read-only, standard library only (it runs under /usr/bin/python3 3.9 so it works when .venv is broken).
Exit 0 ok (warnings printed), 1 rejected, 2 usage error.
"""

import argparse
import ast
import importlib.util
import json
import os
import plistlib
import posixpath
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENV_DIRS = {
    ".venv",
    "venv",
    "env",
    "ENV",
    ".virtualenv",
    "virtualenv",
    "site-packages",
    "node_modules",
}
ENV_FILES = {"pyvenv.cfg"}
SYMLINK_MODE = "120000"
PRODUCTION_BRANCH = "main"
OPTIONS_DB = "data/options/options.sqlite3"
OPTIONS_STORES = ("backend/markets/options/store.py", "options/store.py")
STORAGE_SCHEMAS = ("backend/storage/schema/", "storage/schema/")
# Seconds to wait for a storage database's read lock: a deploy check waits out a writer's bounded transaction; the
# watchdog's status check (every 2 min) only peeks and reports a busy database as unchecked, not as incompatible.
STORAGE_LOCK_TIMEOUT = 60
STATUS_STORAGE_LOCK_TIMEOUT = 5
STORAGE_HELPER_TIMEOUT = 600
WEB_AGENT = Path.home() / "Library/LaunchAgents/com.savytskyi-research.web.plist"
# Untracked files with these suffixes or names are code/configuration a service may load: they block a deploy.
SOURCE_SUFFIXES = {
    ".py",
    ".sql",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".json",
    ".css",
    ".html",
    ".sh",
    ".plist",
    ".toml",
    ".yaml",
    ".yml",
    ".cfg",
    ".ini",
}
SOURCE_NAMES = {"requirements.txt", "uv.lock", "Makefile"}


# No optional locks: `git status` from the watchdog must never write the index or contend with a git command.
GIT_ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
# Every git call is bounded: the watchdog runs this every 2 min and launchd starts no new watchdog run while one hangs,
# so an unbounded git (stuck NFS, a lock) would also stop the web/scheduler restarts it performs (TimeoutExpired is
# reported as a finding by write_status, a usage error by main).
GIT_TIMEOUT = 60


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=check,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    ).stdout.decode("utf-8", "surrogateescape")


def show(repo, rev, path):
    """Text of path in rev, or None when rev does not track it."""
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{rev}:{path}"],
        capture_output=True,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    )
    return (
        result.stdout.decode("utf-8", "surrogateescape")
        if result.returncode == 0
        else None
    )


def show_many(repo, rev, paths):
    """{path: text} of several files of rev in one `git cat-file --batch` (absent paths are left out)."""
    request = "".join(f"{rev}:{path}\n" for path in paths).encode(
        "utf-8", "surrogateescape"
    )
    out = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=request,
        capture_output=True,
        check=True,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    ).stdout
    texts, offset = {}, 0
    for path in paths:
        end = out.index(b"\n", offset)
        header = out[offset:end].split()
        offset = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[2])
        texts[path] = out[offset : offset + size].decode("utf-8", "surrogateescape")
        offset += size + 1
    return texts


# 1. Environment ---------------------------------------------------------------------------------------------------
def tree(repo, rev):
    """[(mode, type, object, path)] of every tracked entry in rev."""
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", "--full-tree", rev],
        capture_output=True,
        check=True,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    ).stdout.decode("utf-8", "surrogateescape")
    entries = []
    for record in filter(None, out.split("\0")):
        meta, path = record.split("\t", 1)
        mode, kind, obj = meta.split()
        entries.append((mode, kind, obj, path))
    return entries


def link_target(repo, obj):
    return subprocess.run(
        ["git", "-C", str(repo), "cat-file", "blob", obj],
        capture_output=True,
        check=True,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    ).stdout.decode("utf-8", "surrogateescape")


def is_env_file(name):
    return name == ".env" or (name.startswith(".env.") and name != ".env.example")


def problems(repo, rev, entries=None):
    found = []
    for mode, _kind, obj, path in tree(repo, rev) if entries is None else entries:
        parts = path.split("/")
        name = parts[-1]
        env_parts = [p for p in parts if p in ENV_DIRS]
        if mode == SYMLINK_MODE:
            target = link_target(repo, obj)
            resolved = posixpath.normpath(
                posixpath.join(posixpath.dirname(path), target)
            )
            if name in ENV_DIRS or is_env_file(name) or env_parts:
                found.append(
                    f"{path}: tracked symlink to a local environment ({target})"
                )
            elif (
                target.startswith("/") or resolved == ".." or resolved.startswith("../")
            ):
                found.append(
                    f"{path}: tracked symlink pointing outside the repository ({target})"
                )
            continue
        if env_parts:
            found.append(
                f"{path}: tracked file inside a virtual environment / dependency directory ({env_parts[0]})"
            )
        elif name in ENV_FILES:
            found.append(f"{path}: tracked virtual environment marker")
        elif is_env_file(name):
            found.append(
                f"{path}: tracked local environment file (only .env.example belongs in git)"
            )
    return found


def live_problems(repo):
    venv = repo / ".venv"
    python = venv / "bin" / "python"
    if not venv.exists():
        return [f"{venv}: missing or a broken symlink"]
    try:
        venv.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        return [f"{venv}: does not resolve ({error})"]
    try:
        subprocess.run(
            [str(python), "-c", "pass"], check=True, capture_output=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as error:
        return [f"{python}: does not run ({error})"]
    return []


# 2. Options schema ------------------------------------------------------------------------------------------------
def declared_schema(source):
    """(SCHEMA_VERSION, [(version, sql path)]) from options/store.py source, without importing it."""
    schema_version, migrations = None, None
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            if node.targets[0].id == "SCHEMA_VERSION":
                schema_version = ast.literal_eval(node.value)
            elif node.targets[0].id == "MIGRATIONS":
                migrations = [tuple(m) for m in ast.literal_eval(node.value)]
    return schema_version, migrations


def database_versions(path, attempts=4, pause=1.0):
    """Applied options schema versions, read-only; None when there is no database.

    Under the system Python's SQLite (3.43.2), a mode=ro reader that starts its WAL read while the last writer closes
    (checkpoint, then -wal/-shm removed) intermittently fails with SQLITE_CANTOPEN "unable to open database file" on
    its first query (seen 2026-11-16 17:25 UTC as a false schema_compatible=false; reproduced 2026-11-17, not with
    SQLite 3.53). A missing -wal/-shm alone is fine: the reader creates them. Retry briefly; a database that stays
    unreadable is still reported.
    """
    if not Path(path).is_file():
        return None
    for attempt in range(attempts):
        try:
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                return sorted(
                    r[0] for r in db.execute("SELECT version FROM schema_version")
                )
            finally:
                db.close()
        except sqlite3.OperationalError:
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def schema_report(repo, rev, paths, db_path):
    """{code_version, migrations_newest, database_version, problems} of rev against the production database."""
    report = {
        "code_version": None,
        "migrations_newest": None,
        "database_version": None,
        "problems": [],
    }
    store = next((path for path in OPTIONS_STORES if path in paths), None)
    source = show(repo, rev, store) if store else None
    if source is None:
        return report
    try:
        schema_version, migrations = declared_schema(source)
    except (SyntaxError, ValueError, TypeError) as error:
        report["problems"].append(
            f"{store}: cannot read SCHEMA_VERSION/MIGRATIONS ({error})"
        )
        return report
    if schema_version is None and migrations is None:
        return report  # DuckDB-era store.py: schema lives in storage/schema, checked by storage_schema_report
    if not isinstance(schema_version, int) or migrations is None:
        report["problems"].append(
            f"{store}: SCHEMA_VERSION or MIGRATIONS is not a literal"
        )
        return report
    versions = [version for version, _sql in migrations]
    newest = max(versions, default=1)
    report["code_version"], report["migrations_newest"] = schema_version, newest
    if versions != list(range(2, len(versions) + 2)):
        report["problems"].append(
            f"{store}: migration versions must run 2, 3, ... without gaps: {versions}"
        )
    if newest != schema_version:
        report["problems"].append(
            f"{store}: SCHEMA_VERSION is {schema_version} but the newest registered migration is "
            f"{newest} (a migration would advance the database past what the code supports)"
        )
    for version, sql in migrations:
        if (
            posixpath.normpath(posixpath.join(posixpath.dirname(store), sql))
            not in paths
        ):
            report["problems"].append(
                f"{store}: migration {version} file options/{sql} is not tracked in {rev}"
            )
    try:
        applied = database_versions(db_path)
    except sqlite3.Error as error:
        report["problems"].append(f"{db_path}: cannot read schema_version ({error})")
        report["database_error"] = f"{type(error).__name__}: {error}"
        return report
    if applied:
        report["database_version"] = applied[-1]
        if applied[-1] > schema_version:
            report["problems"].append(
                f"the production options database is at schema {applied[-1]} but {rev} supports only "
                f"{schema_version}: every options job would fail. Roll back to a revision that keeps the applied "
                'migrations (deploy/README.md, "Schema-compatible rollback")'
            )
    return report


# 2b. Storage databases (DuckDB + system.sqlite) ----------------------------------------------------------------------
def storage_settings(root):
    """This checkout's storage settings for ``root`` (storage/config.py is standard library only, so it is loaded
    on its own, without the storage package and DuckDB); None when this checkout has no storage layer."""
    path = REPO / (
        "backend/storage/config.py"
        if (REPO / "backend/storage").is_dir()
        else "storage/config.py"
    )
    if not path.is_file():
        return None
    name = "_preflight_storage_config"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = (
        module  # dataclasses look their module up while the class is created
    )
    try:
        spec.loader.exec_module(module)
        return module.for_root(root)
    finally:
        sys.modules.pop(name, None)


def blobs(repo, objects):
    """{object id: bytes} of blobs, in one `git cat-file --batch`."""
    request = "".join(f"{obj}\n" for obj in objects).encode()
    out = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=request,
        capture_output=True,
        check=True,
        env=GIT_ENV,
        timeout=GIT_TIMEOUT,
    ).stdout
    found, offset = {}, 0
    for obj in objects:
        end = out.index(b"\n", offset)
        header = out[offset:end].split()
        offset = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[2])
        found[obj] = out[offset : offset + size]
        offset += size + 1
    return found


def storage_python():
    """An interpreter with DuckDB: this checkout's .venv, else the running one (tests)."""
    venv = REPO / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def storage_applied(root, schema_dir, lock_timeout):
    """Helper run in the .venv (--storage-applied-json): per existing database of root, the applied migrations and
    the problems REV's schema files (schema_dir) would raise. Read-only: nothing is created or migrated."""
    # Use the running checkout's code to inspect the existing database.
    package = "backend.storage" if (REPO / "backend/storage").is_dir() else "storage"
    storage = importlib.import_module(package)
    migrations = importlib.import_module(f"{package}.migrations")
    LockTimeout = storage.LockTimeout
    st = storage.for_root(root, overrides={"lock_timeout": float(lock_timeout)})
    out = {}
    for name, db in sorted(st.databases.items()):
        if not db.path.exists():
            continue  # never create a database file here
        entry = out[name] = {
            "engine": db.engine,
            "path": str(db.path),
            "applied": 0,
            "pending": 0,
            "problems": [],
        }
        try:
            # Not st.read(): that would apply this checkout's pending migrations (a write) or refuse to open a
            # database this checkout's own code is behind. Same lock and read-only connection, without the schema step.
            with db._read_cursor(ensure_schema=False) as con:
                done = migrations.applied(con)
        except LockTimeout as error:
            entry["busy"] = str(error)
            continue
        except Exception as error:  # noqa: BLE001 - reported per database
            entry["error"] = f"{type(error).__name__}: {error}"
            continue
        entry["applied"] = len(done)
        try:
            steps = migrations.steps_for(name, db.engine, schema_dir)
        except migrations.MigrationError as error:
            entry["problems"].append(f"invalid migration files: {error}")
            continue
        entry["problems"] = migrations.check(steps, done)
        entry["pending"] = len(migrations.pending(steps, done))
    return out


def storage_schema_report(
    repo, rev, entries, lock_timeout=STORAGE_LOCK_TIMEOUT, busy_ok=False
):
    """{databases, problems, busy} of rev's storage/schema against the existing storage databases of this checkout."""
    report = {"databases": {}, "problems": [], "busy": []}
    try:
        settings = storage_settings(repo)
    except Exception as error:  # noqa: BLE001
        report["problems"].append(
            f"storage configuration of this checkout is unreadable ({type(error).__name__}: "
            f"{error}); cannot check the storage databases against {rev}"
        )
        return report
    if settings is None or not any(
        db.path.exists() for db in settings.databases.values()
    ):
        return report  # no storage layer here, or no database yet: every revision is compatible
    files = {
        path.removeprefix(prefix): obj
        for mode, kind, obj, path in entries
        for prefix in STORAGE_SCHEMAS
        if kind == "blob" and mode != SYMLINK_MODE and path.startswith(prefix)
    }
    with tempfile.TemporaryDirectory(prefix="preflight-schema-") as tmp:
        schema_dir = Path(tmp) / "schema"
        schema_dir.mkdir()
        contents = blobs(repo, sorted(set(files.values())))
        for path, obj in files.items():
            target = schema_dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents[obj])
        command = [
            storage_python(),
            str(Path(__file__).resolve()),
            "--storage-applied-json",
            str(repo),
            "--repo",
            str(REPO),
            "--schema-dir",
            str(schema_dir),
            "--lock-timeout",
            str(lock_timeout),
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=STORAGE_HELPER_TIMEOUT
            )
            if result.returncode:
                lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
                raise RuntimeError(lines[-1] if lines else f"exit {result.returncode}")
            databases = json.loads(result.stdout)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            report["problems"].append(
                f"cannot read the applied migrations of the storage databases ({error}); "
                f"{rev} is not verified against them"
            )
            report["error"] = str(error)
            return report
    report["databases"] = databases
    for name, entry in databases.items():
        label = f"storage database {name} ({entry['path']})"
        if entry.get("busy"):
            report["busy"].append(name)
            if not busy_ok:
                report["problems"].append(
                    f"{label}: busy, applied migrations not read ({entry['busy']}); retry"
                )
        elif entry.get("error"):
            report["problems"].append(
                f"{label}: cannot read applied migrations ({entry['error']})"
            )
        elif entry["problems"] and not files:
            report["problems"].append(
                f"{label} has {entry['applied']} applied migrations but {rev} has no storage/schema (code from before "
                "the storage layer): it cannot use this database. Roll back to a revision that keeps the applied "
                'migrations (deploy/README.md, "Schema-compatible rollback")'
            )
        else:
            report["problems"] += [
                f"{label}: {problem} [{rev}]" for problem in entry["problems"]
            ]
    return report


# 3. Frontend ------------------------------------------------------------------------------------------------------
NODE_BUILTINS = {
    "assert",
    "buffer",
    "child_process",
    "crypto",
    "events",
    "fs",
    "http",
    "https",
    "net",
    "os",
    "path",
    "process",
    "readline",
    "stream",
    "timers",
    "tty",
    "url",
    "util",
    "worker_threads",
    "zlib",
}
# Static `import ... from 'x'` / `export ... from 'x'` (the clause holds only names, braces, commas, `* as`, `type`),
# side-effect `import 'x'`, and dynamic `import('x')`.
IMPORT_FROM = re.compile(
    r"^\s*(?:import|export)\s+[\w*{}\s,$]*?\bfrom\s*['\"]([^'\"]+)['\"]", re.M
)
IMPORT_BARE = re.compile(r"^\s*import\s*['\"]([^'\"]+)['\"]", re.M)
IMPORT_DYNAMIC = re.compile(r"\bimport\(\s*['\"]([^'\"]+)['\"]\s*\)")
# Built-in modules newer than the engines of vite: the node that loads them must be at least this (flag-free).
BUILTIN_NODE = {"node:sqlite": "^22.13.0 || >=23.4.0"}
RESOLVE_SUFFIXES = (
    "",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".json",
    "/index.ts",
    "/index.tsx",
    "/index.js",
)


def frontend_sources(paths):
    return sorted(
        p
        for p in paths
        if p == "frontend/vite.config.ts"
        or (
            p.startswith(("frontend/server/", "frontend/shared/", "frontend/src/"))
            and p.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs"))
        )
    )


def imports(text):
    return (
        set(IMPORT_FROM.findall(text))
        | set(IMPORT_BARE.findall(text))
        | set(IMPORT_DYNAMIC.findall(text))
    )


def package_name(spec):
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


def resolves(source, spec, paths):
    target = posixpath.normpath(
        posixpath.join(posixpath.dirname(source), spec.split("?")[0])
    )
    candidates = [target + suffix for suffix in RESOLVE_SUFFIXES]
    if target.endswith(".js"):
        candidates += [target[:-3] + ".ts", target[:-3] + ".tsx"]
    return any(candidate in paths for candidate in candidates)


def _version(text):
    """((major, minor, patch), number of parts given) of '1', '1.2', '1.2.3', 'v24.1.0', '1.x'; None if unparsable."""
    match = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", text.strip())
    if not match:
        return None
    given = [int(g) for g in match.groups() if g is not None]
    return tuple(given + [0] * (3 - len(given))), len(given)


def _comparator_ok(version, comparator):
    match = re.match(r"^(\^|~|>=|<=|>|<|=)?\s*(.*)$", comparator)
    op, text = match.group(1) or "", match.group(2)
    if text in ("", "*", "x", "X"):
        return True
    parsed = _version(text)
    if parsed is None:
        return True  # syntax this subset does not know: do not block a deploy on it
    low, given = parsed
    if op in (">=", ">", "<=", "<"):
        return {
            ">=": version >= low,
            ">": version > low,
            "<=": version <= low,
            "<": version < low,
        }[op]
    if op == "^":
        if low[0] or given == 1:
            high = (low[0] + 1, 0, 0)
        elif low[1] or given == 2:
            high = (0, low[1] + 1, 0)
        else:
            high = (0, 0, low[2] + 1)
    elif op == "~" or given < 3:
        high = (low[0] + 1, 0, 0) if given == 1 else (low[0], low[1] + 1, 0)
    else:
        return version == low
    return low <= version < high


def satisfies(version, spec):
    """node-semver subset: `||`, space-joined comparators, ^ ~ >= > <= < =, partial and x versions."""
    parsed = _version(version)
    if parsed is None:
        return True
    return any(
        all(_comparator_ok(parsed[0], c) for c in alternative.split())
        for alternative in spec.split("||")
    )


def web_node():
    """The node binary of the installed web agent (else $NODE, else node on PATH)."""
    for agent in (WEB_AGENT, WEB_AGENT.with_name("com.oil-dashboard.web.plist")):
        try:
            with agent.open("rb") as handle:
                node = plistlib.load(handle)["ProgramArguments"][0]
            if os.path.basename(node) == "node":
                return node
        except (
            OSError,
            KeyError,
            IndexError,
            ValueError,
            plistlib.InvalidFileException,
        ):
            pass
    return os.environ.get("NODE") or shutil.which("node")


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def frontend_problems(repo, rev, paths, node=None, staged_frontend=None):
    found = []
    package = json.loads(show(repo, rev, "frontend/package.json") or "null")
    if package is None:
        return found
    declared = dict(
        package.get("devDependencies") or {}, **(package.get("dependencies") or {})
    )
    builtins = {}
    sources = frontend_sources(paths)
    for source, text in sorted(show_many(repo, rev, sources).items()):
        for spec in sorted(imports(text)):
            if spec.startswith("."):
                if not resolves(source, spec, paths):
                    found.append(
                        f"{source}: imports {spec}, which is not a file tracked in {rev}"
                    )
            elif spec in BUILTIN_NODE:
                builtins.setdefault(spec, source)
            elif not (
                spec.startswith(("node:", "virtual:", "/"))
                or spec.split("/")[0] in NODE_BUILTINS
            ):
                if package_name(spec) not in declared:
                    found.append(
                        f"{source}: imports {spec}, but {package_name(spec)} is not in frontend/package.json"
                    )
    frontend = Path(staged_frontend) if staged_frontend else Path(repo) / "frontend"
    modules = frontend / "node_modules"
    lock_path = "frontend/package-lock.json"
    lock = json.loads(show(repo, rev, lock_path) or "null")
    if staged_frontend:
        for name, expected in (("package.json", package), ("package-lock.json", lock)):
            if read_json(frontend / name) != expected:
                found.append(f"{frontend / name}: staged manifest does not match {rev}")
    if lock is None:
        found.append(f"frontend/package-lock.json is not tracked in {rev}")
    else:
        packages = lock.get("packages") or {}
        root = packages.get("", {})
        if (
            dict(root.get("devDependencies") or {}, **(root.get("dependencies") or {}))
            != declared
        ):
            found.append(
                "frontend/package-lock.json does not match package.json (run `npm install` on the branch "
                "and commit the lockfile)"
            )
        mismatched = []
        for key, entry in sorted(packages.items()):
            name = key[len("node_modules/") :]
            if (
                not key.startswith("node_modules/")
                or "/node_modules/" in name
                or entry.get("link")
            ):
                continue  # nested copies are checked by npm; links are workspace packages
            installed = read_json(modules / name / "package.json")
            if installed is None:
                if not entry.get("optional"):
                    mismatched.append(f"{name} (not installed)")
            elif entry.get("version") and installed.get("version") != entry["version"]:
                mismatched.append(
                    f"{name} {installed.get('version')} installed, {entry['version']} locked"
                )
        if mismatched:
            found.append(
                f"{modules} does not match the package-lock.json of {rev}; run `npm ci` in "
                f"{frontend} before proceeding: "
                + ", ".join(mismatched[:8])
                + (f" and {len(mismatched) - 8} more" if len(mismatched) > 8 else "")
            )
    node = node or web_node()
    try:
        version = (
            subprocess.run(
                [node, "--version"], capture_output=True, check=True, timeout=30
            )
            .stdout.decode()
            .strip()
        )
    except (OSError, TypeError, subprocess.SubprocessError) as error:
        found.append(f"the web agent node {node!r} does not run ({error})")
        return found
    requirements = [
        ("frontend/package.json", (package.get("engines") or {}).get("node")),
        (
            "the installed vite",
            (
                (read_json(modules / "vite" / "package.json") or {}).get("engines")
                or {}
            ).get("node"),
        ),
    ]
    requirements += [
        (f"{module} (imported by {source})", BUILTIN_NODE[module])
        for module, source in builtins.items()
    ]
    for owner, wanted in requirements:
        if wanted and not satisfies(version, wanted):
            found.append(
                f"the web agent node {version} ({node}) does not satisfy {wanted} required by {owner}"
            )
    return found


# Production checkout ----------------------------------------------------------------------------------------------
def checkout_state(repo):
    """{head, branch, tracked, untracked_source, untracked_other, nested} of the working tree (read-only)."""
    head = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).strip() or None
    branch = (
        git(repo, "symbolic-ref", "-q", "--short", "HEAD", check=False).strip() or None
    )
    state = {
        "head": head,
        "branch": branch,
        "tracked": [],
        "untracked_source": [],
        "untracked_other": [],
        "nested": [],
    }
    records = git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"
    ).split("\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        code, path = record[:2], record[3:]
        if "R" in code or "C" in code:
            index += 1  # the rename/copy source follows as its own record
        if code != "??":
            state["tracked"].append(f"{code.strip()} {path}")
        elif path.endswith("/") and (Path(repo) / path / ".git").exists():
            state["nested"].append(path)
        elif Path(path).suffix in SOURCE_SUFFIXES or Path(path).name in SOURCE_NAMES:
            state["untracked_source"].append(path)
        else:
            state["untracked_other"].append(path)
    return state


def checkout_findings(state):
    errors, warnings = [], []
    if state["tracked"]:
        errors.append(
            "uncommitted changes to tracked files in the production checkout (services load them on their "
            "next run or restart): "
            + ", ".join(state["tracked"][:10])
            + (
                f" and {len(state['tracked']) - 10} more"
                if len(state["tracked"]) > 10
                else ""
            )
        )
    if state["untracked_source"]:
        errors.append(
            "untracked source/configuration files in the production checkout: "
            + ", ".join(state["untracked_source"][:10])
            + (
                f" and {len(state['untracked_source']) - 10} more"
                if len(state["untracked_source"]) > 10
                else ""
            )
        )
    if state["branch"] != PRODUCTION_BRANCH:
        warnings.append(
            f"the production checkout is on {state['branch'] or 'a detached HEAD'} "
            f"({(state['head'] or '?')[:9]}), not {PRODUCTION_BRANCH}; expected only during a rollback"
        )
    if state["nested"]:
        warnings.append(
            "nested checkouts/worktrees inside the production checkout: "
            + ", ".join(state["nested"])
        )
    if state["untracked_other"]:
        warnings.append(
            "untracked files in the production checkout: "
            + ", ".join(state["untracked_other"][:10])
        )
    return errors, warnings


def unchanged_storage(repo, baseline, rev, live):
    """Prove a code-only deploy against a revision already served with this storage layout."""
    base = git(repo, "rev-parse", "--verify", f"{baseline}^{{commit}}").strip()
    target = git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").strip()
    head = git(repo, "rev-parse", "HEAD").strip()
    for ancestor in (base, head):
        result = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, target],
            env=GIT_ENV,
            timeout=GIT_TIMEOUT,
        )
        if result.returncode:
            return f"{rev} is not a forward deployment from {baseline} and the current checkout"
    if live and target != head:
        return "the live code-only check requires the target to be checked out"
    changed = git(
        repo,
        "diff",
        "--name-only",
        base,
        target,
        "--",
        "storage/",
        "backend/storage/",
        "config/storage.json",
    )
    if changed:
        return f"{rev} changes storage code, layout or migrations since {baseline}; run the full preflight"
    return None


def evaluate(
    repo,
    rev,
    live,
    db_path=None,
    node=None,
    storage_lock_timeout=STORAGE_LOCK_TIMEOUT,
    storage_busy_ok=False,
    storage_baseline=None,
    staged_frontend=None,
):
    """(errors, warnings, details) of rev (and this checkout with live); CalledProcessError for an unknown rev."""
    if live and staged_frontend:
        raise ValueError("live checks require the production checkout dependencies")
    entries = tree(repo, rev)
    paths = {path for _mode, _kind, _obj, path in entries}
    schema = schema_report(repo, rev, paths, db_path or Path(repo) / OPTIONS_DB)
    if storage_baseline:
        issue = unchanged_storage(repo, storage_baseline, rev, live)
        storage_schema = {"problems": [issue] if issue else []}
    else:
        storage_schema = storage_schema_report(
            repo, rev, entries, storage_lock_timeout, storage_busy_ok
        )
    frontend = frontend_problems(repo, rev, paths, node, staged_frontend)
    errors, warnings = (
        problems(repo, rev, entries)
        + schema["problems"]
        + storage_schema["problems"]
        + frontend,
        [],
    )
    details = {"schema": schema, "storage_schema": storage_schema, "frontend": frontend}
    if live:
        errors += live_problems(Path(repo))
        state = checkout_state(repo)
        checkout_errors, warnings = checkout_findings(state)
        errors += checkout_errors
        details["checkout"] = state
    return errors, warnings, details


def write_status(repo, out, db_path=None, node=None):
    """Integrity summary of HEAD and this checkout for /api/health, written atomically; never raises for a finding."""
    now = (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    try:
        errors, warnings, details = evaluate(
            repo,
            "HEAD",
            True,
            db_path,
            node,
            storage_lock_timeout=STATUS_STORAGE_LOCK_TIMEOUT,
            storage_busy_ok=True,
        )
    except Exception as error:  # noqa: BLE001 - the watchdog must keep going; report instead
        errors, warnings, details = [f"integrity check failed: {error}"], [], {}
    checkout = details.get("checkout") or {}
    schema = details.get("schema") or {}
    storage_schema = details.get("storage_schema") or {}
    report = {
        "checked_at": now,
        "head": checkout.get("head"),
        "branch": checkout.get("branch"),
        "dirty": bool(checkout.get("tracked") or checkout.get("untracked_source")),
        "schema": {
            key: schema.get(key)
            for key in ("code_version", "migrations_newest", "database_version")
        },
        "schema_compatible": bool(schema)
        and not schema.get("problems")
        and not storage_schema.get("problems"),
        "storage_schema": {
            name: {key: entry.get(key) for key in ("applied", "pending")}
            for name, entry in (storage_schema.get("databases") or {}).items()
        },
        "storage_busy": storage_schema.get("busy") or [],
        "errors": errors,
        "warnings": warnings,
    }
    if schema.get("database_error"):
        # Only the final failure after database_versions' retries; stderr goes to logs/dashboard/healthcheck.log
        # (deploy/healthcheck.sh), which the watchdog already rotates.
        print(
            f"{now} preflight: options database unreadable after retries: {db_path or Path(repo) / OPTIONS_DB}: "
            f"{schema['database_error']}",
            file=sys.stderr,
        )
    if storage_schema.get("error"):
        print(
            f"{now} preflight: storage databases unreadable: {storage_schema['error']}",
            file=sys.stderr,
        )
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(out.name + ".tmp")
    temporary.write_text(json.dumps(report, indent=1) + "\n")
    os.replace(str(temporary), str(out))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("rev", nargs="?", default="HEAD")
    parser.add_argument(
        "--live",
        action="store_true",
        help="also check this checkout: clean tree, .venv runs",
    )
    parser.add_argument(
        "--status-json",
        metavar="PATH",
        help="write the live findings of HEAD as JSON; exit 0",
    )
    parser.add_argument(
        "--unchanged-storage-from",
        metavar="DEPLOYED_REV",
        help="forward code-only deployment on the same storage layout and database files",
    )
    parser.add_argument(
        "--staged-frontend",
        metavar="DIR",
        help="before switching, check dependencies installed in the candidate frontend directory",
    )
    parser.add_argument("--repo", default=str(REPO), help=argparse.SUPPRESS)
    # Internal: the storage-database read of check 2, run in the .venv by storage_schema_report.
    parser.add_argument(
        "--storage-applied-json", metavar="ROOT", help=argparse.SUPPRESS
    )
    parser.add_argument("--schema-dir", help=argparse.SUPPRESS)
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=STORAGE_LOCK_TIMEOUT,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    if args.staged_frontend and (
        args.live or args.status_json or args.storage_applied_json
    ):
        parser.error("--staged-frontend is for revision preflight only")
    if args.storage_applied_json:
        print(
            json.dumps(
                storage_applied(
                    args.storage_applied_json, args.schema_dir, args.lock_timeout
                )
            )
        )
        return 0
    repo = Path(args.repo)
    if args.status_json:
        write_status(repo, args.status_json)
        return 0
    try:
        errors, warnings, _details = evaluate(
            repo,
            args.rev,
            args.live,
            storage_baseline=args.unchanged_storage_from,
            staged_frontend=args.staged_frontend,
        )
    except subprocess.CalledProcessError as error:
        print(
            f"preflight: cannot read {args.rev}: {error.stderr.decode().strip()}",
            file=sys.stderr,
        )
        return 2
    except subprocess.TimeoutExpired as error:
        print(
            f"preflight: git timed out after {error.timeout} s: {error.cmd}",
            file=sys.stderr,
        )
        return 2
    for warning in warnings:
        print(f"preflight warning: {warning}", file=sys.stderr)
    if errors:
        print(f"preflight REJECTED {args.rev}:", *errors, sep="\n  ", file=sys.stderr)
        print(
            "Do not deploy, roll back or restart services until these are fixed (deploy/README.md). Development "
            "belongs in a worktree: git worktree add <dir> -b <branch> main",
            file=sys.stderr,
        )
        return 1
    checked = (
        f"storage code, layout and migrations match {args.unchanged_storage_from} in Git"
        if args.unchanged_storage_from
        else "applied storage migrations checked"
    )
    print(
        f"preflight ok: {args.rev}: no tracked environment; {checked}; frontend imports, lockfile and node runtime ok"
        + ("; checkout clean, .venv runs" if args.live else "")
    )
    return 0


if __name__ == "__main__":
    # A candidate preflight can be staged outside the production checkout.
    # Inspect the running code and data there before switching its revision.
    if "--repo" in sys.argv:
        REPO = Path(sys.argv[sys.argv.index("--repo") + 1]).resolve()
    sys.path.insert(0, str(REPO))
    sys.exit(main())
