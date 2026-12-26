"""Storage settings for one application root: where database files, locks and spill files live, and resource limits.

Every path is explicit and configurable per environment. Environment variables apply only to the *production*
root (the checkout this code runs from, or the root named by SR_STORAGE_ROOT); any other root, e.g. a test's
temporary directory, gets self-contained defaults below that root, so a test can never open a production file.

  SR_STORAGE_CONFIG         layout/routing JSON                  default <checkout>/config/storage.json
  SR_STORAGE_DIR            default database directory           default <root>/data/db
  SR_STORAGE_DB_<NAME>      one database file, e.g. SR_STORAGE_DB_OPTIONS=/path/to/options.duckdb
  SR_STORAGE_ARCHIVE_DIR    bulk archive root                    default database directory parent
  SR_STORAGE_BACKUP_DIR     database backup directory            default <archive>/backups
  SR_STORAGE_LOCK_DIR       coordination lock files (local SSD)  default <root>/state/storage/locks
  SR_STORAGE_TEMP_DIR       DuckDB spill directory (local SSD)   default <root>/state/storage/tmp
  SR_STORAGE_MEMORY_BUDGET  aggregate DuckDB memory, all processes and databases   default 2GB
  SR_STORAGE_HEAVY_SLOTS    simultaneous heavy imports (machine-wide)              default 1
  SR_STORAGE_LIGHT_SLOTS    simultaneous ordinary connections (machine-wide)       default 2
  SR_STORAGE_THREADS        DuckDB threads per connection                          default 2
  SR_STORAGE_LOCK_TIMEOUT   seconds to wait for a database lock or slot            default 120
  SR_STORAGE_BATCH_ROWS     rows per bounded import transaction                    default 200000
  SR_STORAGE_BATCH_SECONDS  max seconds one import transaction may hold a writer   default 5
  SR_STORAGE_LEASE_IDLE     seconds a process keeps an idle write connection open           default 5
  SR_STORAGE_READ_IDLE      seconds a process keeps an idle read-only connection (and the shared lock) open between
                             reads in locked mode                                    default 5
                             Both are released at once when another process announces it waits for the database,
                             so a longer idle time costs other processes nothing and saves reopening the file (a
                             catalog load + WAL replay: 0.1-0.4 s idle, 2-6 s under load on the USB HDD).
  SR_STORAGE_CHECKPOINT_MB  WAL size at which DuckDB checkpoints automatically      default 16
  SR_STORAGE_HANDOVER_CHECKPOINT_MB  a write lease that is closed (idle, handover, exit) checkpoints first only
                             when its WAL exceeds this threshold (default 8), or when replay or heavy-write
                             heuristics call for one. Zero attempts a checkpoint for every nonempty WAL.
                             Committed WALs remain replayable if the process stops before checkpointing.
  SR_STORAGE_FSYNC          full (production default): commits are flushed with F_FULLFSYNC on macOS (fsync
                             elsewhere); standard: plain fsync (macOS: may stay in the drive's cache on power loss;
                             default for test/dev roots, where F_FULLFSYNC costs ~23 ms per commit on the SSD).
                             Measured: the FSKit exFAT driver of the USB HDD completes F_FULLFSYNC in <1 ms, i.e. it
                             does not reach the platter; committed data survives process crashes, power loss is
                             covered only by backups (and a UPS)
  SR_STORAGE_SLOW_MS        reads, transactions, lock waits and checkpoints slower than this are logged one by one
                             (everything else only in periodic summaries)          default 2000
  SR_STORAGE_EXPORTS        1 = also write CSV exports of tabular datasets at their legacy paths (default 0:
                             nothing reads them; the application works without them)
  SR_STORAGE_EXPORT_ADOPT   1 = exports may replace pre-existing legacy files (only after the historical import;
                             by default a legacy file not written by the storage layer is never overwritten)
  SR_STORAGE_SNAPSHOTS      locked (default, any filesystem): a process without the write lease reads the database
                             file under its shared lock; writers of *that* database wait for the read (urgent
                             writers queue ahead of new readers). clone: optional optimisation where the database
                             directory supports copy-on-write clones (APFS clonefile); readers then hold no lock while
                             querying. A filesystem that cannot clone falls back to locked reads (logged once), never
                             to copying a database file.

A configured SR_STORAGE_DIR (or SR_STORAGE_DB_<NAME>) is never created implicitly: it must exist and carry the
marker file written by ``python -m backend.storage init``, so an unmounted external disk is an error instead of a new,
empty database on the internal disk. Only the default directory below a (test/dev) root is created on demand.

The memory budget is split into fixed per-connection limits: heavy imports get half of it divided by the heavy
slots, ordinary connections share the other half. Slots are machine-wide (lock files), so the budget really is an
aggregate cap across processes and database files. Locks and spill files belong on the internal SSD; the database
directory may be an external HDD.
"""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re

from backend.common.storage_local import host_layout
from backend.common.paths import CHECKOUT, ROOT

DEFAULT_LAYOUT = CHECKOUT / "config" / "storage.json"
ENGINES = ("duckdb", "sqlite")
SNAPSHOT_MODES = ("locked", "clone")
FSYNC_MODES = ("full", "standard")
# On-disk marker for existing managed database directories.
MARKER = ".oil-storage"
# A read-only open can pin hundreds of MiB while replaying a WAL, even
# for a metadata-only request. Keep the aggregate budget and limit overlap.
DEFAULT_LIGHT_SLOTS = 2

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)?\s*$", re.I)
_UNITS = {
    None: 1,
    "B": 1,
    "KB": 10**3,
    "MB": 10**6,
    "GB": 10**9,
    "TB": 10**12,
    "KIB": 2**10,
    "MIB": 2**20,
    "GIB": 2**30,
    "TIB": 2**40,
}


def parse_size(text):
    match = _SIZE.match(str(text))
    if not match:
        raise ValueError(f"invalid size {text!r}; use e.g. 512MB or 2GB")
    return int(float(match.group(1)) * _UNITS[(match.group(2) or "B").upper()])


def _storage_env(name):
    # Older installs may still export database paths. Never silently switch those to defaults.
    value = os.environ.get(name)
    return (
        value if value is not None else os.environ.get("OIL_" + name[3:], "")
    ).strip()


def production_root():
    value = _storage_env("SR_STORAGE_ROOT")
    return (
        Path(value).expanduser().resolve()
        if value
        else Path(os.environ.get("SR_RUNTIME_ROOT") or CHECKOUT).expanduser().resolve()
    )


@dataclass(frozen=True)
class DatabaseSpec:
    name: str
    engine: str
    path: Path
    workload: str = "batch"
    description: str = ""


@dataclass(frozen=True)
class Settings:
    root: Path
    production: bool
    storage_dir: Path
    lock_dir: Path
    temp_dir: Path
    databases: dict  # name -> DatabaseSpec
    routes: dict  # route key -> database name
    path_routes: dict  # root-relative directory prefix -> dataset namespace
    memory_budget: int = 2 * 10**9
    heavy_slots: int = 1
    light_slots: int = DEFAULT_LIGHT_SLOTS
    threads: int = 2
    lock_timeout: float = 120.0
    batch_rows: int = 200_000
    batch_seconds: float = 5.0
    checkpoint_bytes: int = 16 * 10**6
    handover_checkpoint_bytes: int = 8 * 10**6
    fsync_mode: str = "full"
    slow_ms: float = 2000.0
    lease_idle_seconds: float = 5.0
    read_idle_seconds: float = 5.0
    exports: bool = False
    export_adopt: bool = False
    snapshot_mode: str = "locked"
    archive_dir: Path = None  # explicit archive root, when independently configured
    backup_dir: Path = None
    managed_dirs: tuple = ()  # configured directories that must exist with MARKER (never created implicitly)
    readonly: bool = False  # production storage opened from another checkout (SR_STORAGE_PRODUCTION_READONLY=1)
    dataset_tables: dict = field(
        default_factory=dict
    )  # dataset id glob -> shared table spec
    extra: dict = field(default_factory=dict)

    @property
    def archive_root(self):
        return self.archive_dir or self.storage_dir.parent

    @property
    def heavy_memory(self):
        return max(64 * 2**20, self.memory_budget // 2 // max(1, self.heavy_slots))

    @property
    def light_memory(self):
        return max(32 * 2**20, self.memory_budget // 2 // max(1, self.light_slots))


def _env(name, production, default):
    if not production:
        return default
    return _storage_env(name) or default


def load_layout(path=None):
    path = (
        Path(path)
        if path
        else Path(_storage_env("SR_STORAGE_CONFIG") or DEFAULT_LAYOUT)
    )
    layout = json.loads(path.read_text(encoding="utf-8"))
    for key in ("databases", "routes"):
        if not isinstance(layout.get(key), dict) or not layout[key]:
            raise ValueError(f'{path}: storage layout needs a non-empty "{key}" object')
    return layout


def _path(value, root):
    """Expand user paths and anchor relative settings at the application root."""
    return Path(os.path.abspath(root / Path(value).expanduser()))


class ProductionStorageRefused(PermissionError):
    """Code of another checkout (a worktree, a copy) resolved to the production databases without explicit read-only
    access. Production storage belongs to the production checkout's own code: anything else could apply its migrations
    or write with its own schema (2026-12-08: a worktree benchmark migrated production fundamentals.duckdb)."""


def for_root(root, layout=None, overrides=None):
    """Settings for ``root``. ``layout`` (dict) replaces config/storage.json, ``overrides`` replaces fields."""
    root = Path(root).resolve()
    if (
        os.environ.get("SR_TEST_MODE") == "1"
    ):  # never the production checkout's storage under tests (lib/testguard.py)
        from backend.common import testguard

        testguard.check_storage_root(root)
    production = root == production_root()
    host = (layout or {}).get("production") or host_layout(CHECKOUT)
    if layout is None:
        # A linked worktree must choose its layout before consulting inherited environment.
        use_env = production and (
            not host.get("root")
            or Path(host["root"]).expanduser().resolve() == CHECKOUT
            or bool(_storage_env("SR_STORAGE_ROOT"))
        )
        runtime_layout = root / "config/storage.json"
        fallback = (
            runtime_layout
            if root == ROOT and runtime_layout.is_file()
            else DEFAULT_LAYOUT
        )
        layout = load_layout(_path(_env("SR_STORAGE_CONFIG", use_env, fallback), root))
    host = host or layout.get("production") or {}
    host_root = Path(host["root"]).expanduser().resolve() if host.get("root") else None
    host_dir = (
        _path(host["storage_dir"], host_root or root)
        if host.get("storage_dir")
        else None
    )
    foreign = host_root is not None and CHECKOUT.resolve() != host_root
    if (
        foreign
        and production
        and root == CHECKOUT.resolve()
        and not _storage_env("SR_STORAGE_ROOT")
    ):
        production = (
            False  # a linked worktree must ignore inherited production environment
        )
    readonly = False
    if foreign and root == host_root:
        if _storage_env("SR_STORAGE_PRODUCTION_READONLY") != "1":
            raise ProductionStorageRefused(
                f"{CHECKOUT} is not the production checkout {host_root}: use its own code, or set "
                "SR_STORAGE_PRODUCTION_READONLY=1 for read-only access."
            )
        readonly, production = True, True
    # The canonical root keeps its host layout even if an inherited
    # SR_STORAGE_ROOT points elsewhere. Only that environment root gets overrides.
    local = host if root == host_root else {}
    explicit_dir = _env("SR_STORAGE_DIR", production, None)
    configured_dir = explicit_dir or local.get("storage_dir")
    host_paths = local.get("database_paths", {}) if not explicit_dir else {}
    storage_dir = _path(configured_dir or root / "data" / "db", root)
    archive_dir = _env("SR_STORAGE_ARCHIVE_DIR", production, local.get("archive_dir"))
    backup_dir = _env("SR_STORAGE_BACKUP_DIR", production, local.get("backup_dir"))
    managed = [storage_dir] if configured_dir else []
    state = root / "state" / "storage"
    databases = {}
    for name, spec in layout["databases"].items():
        if name.startswith("_"):
            continue
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ValueError(f"database name {name!r} must be lower_snake_case")
        engine = spec.get("engine", "duckdb")
        if engine not in ENGINES:
            raise ValueError(f"database {name}: engine must be one of {ENGINES}")
        override = _env(
            f"SR_STORAGE_DB_{name.upper()}", production, host_paths.get(name)
        )
        path = (
            _path(override, root)
            if override
            else storage_dir / spec.get("file", f"{name}.{engine}")
        )
        if not override and (path.parent != storage_dir or path.name in ("", "..")):
            raise ValueError(
                f"database {name}: file must be a filename under {storage_dir}"
            )
        if override and path.parent not in managed:
            managed.append(path.parent)
        databases[name] = DatabaseSpec(
            name,
            engine,
            path,
            spec.get("workload", "batch"),
            spec.get("description", ""),
        )
    routes = {k: v for k, v in layout["routes"].items() if not k.startswith("_")}
    if production:
        prefix = "SR_STORAGE_ROUTE_"
        old_prefix = "OIL_STORAGE_ROUTE_"
        route_keys = {
            key.removeprefix(prefix).removeprefix(old_prefix)
            for key in os.environ
            if key.startswith((prefix, old_prefix))
        }
        for key in route_keys:
            value = _storage_env(prefix + key)
            if value:
                routes[key.lower()] = value
    for key, target in routes.items():
        if target not in databases:
            raise ValueError(f"route {key!r} points at unknown database {target!r}")
    values = dict(
        root=root,
        production=production,
        storage_dir=storage_dir,
        archive_dir=_path(archive_dir, root) if archive_dir else None,
        backup_dir=_path(backup_dir, root) if backup_dir else None,
        lock_dir=_path(_env("SR_STORAGE_LOCK_DIR", production, state / "locks"), root),
        temp_dir=_path(_env("SR_STORAGE_TEMP_DIR", production, state / "tmp"), root),
        databases=databases,
        routes=routes,
        path_routes={
            k: v
            for k, v in layout.get("path_routes", {}).items()
            if not k.startswith("_")
        },
        dataset_tables={
            k: v
            for k, v in layout.get("dataset_tables", {}).items()
            if not k.startswith("_")
        },
        memory_budget=parse_size(_env("SR_STORAGE_MEMORY_BUDGET", production, "2GB")),
        heavy_slots=int(_env("SR_STORAGE_HEAVY_SLOTS", production, 1)),
        light_slots=int(
            _env("SR_STORAGE_LIGHT_SLOTS", production, DEFAULT_LIGHT_SLOTS)
        ),
        threads=int(_env("SR_STORAGE_THREADS", production, 2)),
        lock_timeout=float(
            _env("SR_STORAGE_LOCK_TIMEOUT", production, 120 if production else 30)
        ),
        batch_rows=int(_env("SR_STORAGE_BATCH_ROWS", production, 200_000)),
        batch_seconds=float(_env("SR_STORAGE_BATCH_SECONDS", production, 5)),
        lease_idle_seconds=float(_env("SR_STORAGE_LEASE_IDLE", production, 5.0)),
        read_idle_seconds=float(_env("SR_STORAGE_READ_IDLE", production, 5.0)),
        checkpoint_bytes=int(
            float(_env("SR_STORAGE_CHECKPOINT_MB", production, 16)) * 10**6
        ),
        handover_checkpoint_bytes=int(
            float(_env("SR_STORAGE_HANDOVER_CHECKPOINT_MB", production, 8)) * 10**6
        ),
        fsync_mode=_env(
            "SR_STORAGE_FSYNC", production, "full" if production else "standard"
        ).lower(),
        slow_ms=float(_env("SR_STORAGE_SLOW_MS", production, 2000)),
        exports=_env("SR_STORAGE_EXPORTS", production, "0") == "1",
        export_adopt=_env("SR_STORAGE_EXPORT_ADOPT", production, "0") == "1",
        snapshot_mode=_env("SR_STORAGE_SNAPSHOTS", production, "locked").lower(),
        managed_dirs=tuple(managed),
    )
    if local:
        values["production"] = True
    values["readonly"] = readonly
    values.update(overrides or {})
    # A resolved raw-data path can make its volume look like an application
    # root. The host's shared data tree is never a default database location.
    data_link = (host_root or ROOT) / "data"
    if data_link.is_symlink():
        data_target = data_link.resolve()
        if any(
            spec.path.parent not in values["managed_dirs"]
            and spec.path.resolve().is_relative_to(data_target)
            for spec in values["databases"].values()
        ):
            raise ProductionStorageRefused(
                f"root {root} would use implicit database storage inside shared data "
                f"{data_target}; use the application root or configure SR_STORAGE_DIR"
            )
    protected_paths = {
        _path(path, host_root or root).resolve()
        for path in host.get("database_paths", {}).values()
    }
    if (
        foreign
        and not values["readonly"]
        and any(
            path in protected_paths or (host_dir and path.parent == host_dir.resolve())
            for path in (
                spec.path.expanduser().resolve()
                for spec in values["databases"].values()
            )
        )
    ):
        raise ProductionStorageRefused(
            f"{CHECKOUT} is not the production checkout {host_root}, but root {root} resolves "
            f"to a configured production database; refused"
        )
    if values["snapshot_mode"] not in SNAPSHOT_MODES:
        raise ValueError(
            f"SR_STORAGE_SNAPSHOTS must be one of {SNAPSHOT_MODES}, not {values['snapshot_mode']!r}"
        )
    if values["fsync_mode"] not in FSYNC_MODES:
        raise ValueError(
            f"SR_STORAGE_FSYNC must be one of {FSYNC_MODES} (never 'none'), not {values['fsync_mode']!r}"
        )
    return Settings(**values)
