"""Explicit test-mode safety guard: code running under the test suite can never touch production.

On 2026-12-07 a test (runpy of sync_all.py) re-executed itself with the production interpreter and ran a REAL sync:
publisher downloads, gigabytes written. Selecting the right interpreter or working directory is not a safeguard, so
when ``SR_TEST_MODE=1`` (set by tests/conftest.py before anything is imported, and inherited by every child process,
which installs the network part through lib/obs_boot/sitecustomize.py):

* network connections to anything but loopback are refused, and IBKR API ports are refused even on loopback, so no
  publisher, API or TWS/Gateway is contacted (``socket.connect``/``connect_ex``/``create_connection``);
* opening a production database for writing raises (the storage directory and the root named by local storage configuration
  "production", and the external volume behind production ``data/``);
* writing a file under a production directory (checkout ``data``/``state``/``reports``/``logs``, their symlink
  targets, the database directory) raises;
* starting a sync job or a Python process with the production checkout's interpreter or scripts raises (runner,
  sync_all.py's interpreter re-exec).

``install()`` adds, process-wide (one audit hook; each check is a prefix comparison):

* DNS lookups of anything but loopback are refused (a clear error before any resolver timeout);
* reading or writing production ``data``/``state``/``reports``/``logs``/``.env`` and the production storage volume, by
  any code path (``open``, ``os``/``shutil`` file operations, ``sqlite3.connect``, ``duckdb.connect``); writing
  anywhere in the production checkout (its ``.venv`` and ``frontend/node_modules``, which worktrees share, excepted)
  or in this checkout's ``data``/``state``/``reports``/``logs``;
* replacing the interpreter (``os.exec*``), and running ``launchctl``, ``hermes``, the scheduler, or a script or
  working directory inside the production checkout (``subprocess``/``os.posix_spawn``);
* real ``.env`` files are not loaded (``python-dotenv`` reads only files in the temporary directory) and credential
  variables are removed from the environment; ``SR_SCHEDULER=0``.

Live tests (``SR_TEST_LIVE=1``, docs/testing.md) may use the network and read production data; every write and service
check stays on.

Every refusal raises :class:`TestModeViolation` (a RuntimeError; network refusals are also ConnectionRefusedError)
with the reason; nothing is silently skipped.
Production paths come from local storage configuration shared with linked worktrees.
"""

from functools import lru_cache
import os
from pathlib import Path
import ipaddress
import re
import socket
import sys
import tempfile
from backend.common.paths import CHECKOUT

ENV = "SR_TEST_MODE"
LIVE_ENV = "SR_TEST_LIVE"
IBKR_PORTS = frozenset({7496, 7497, 4001, 4002})
_CODE_ROOT = CHECKOUT


def under_test(environ=None, modules=None):
    """True when running under pytest, unittest, or SR_TEST_MODE."""
    environ = os.environ if environ is None else environ
    modules = sys.modules if modules is None else modules
    if environ.get(ENV) or environ.get("PYTEST_CURRENT_TEST"):
        return True
    if "pytest" in modules or "_pytest" in modules:
        return True
    spec = getattr(modules.get("__main__"), "__spec__", None)
    return getattr(spec, "name", None) == "unittest.__main__"  # python -m unittest


class TestModeViolation(RuntimeError):
    __test__ = False  # not a pytest test class
    """A test tried to reach production (network, production database, production files or jobs)."""


class NetworkRefused(TestModeViolation, ConnectionRefusedError):
    """A refused connection. Also a ConnectionRefusedError, so code that handles an unreachable host (the IBKR
    reachability probe, collectors' retry/failure paths) takes that path, with this message, instead of crashing."""

    __test__ = False


def active():
    return os.environ.get(ENV) == "1"


@lru_cache(maxsize=1)
def production_paths():
    """Production checkout and protected directories, including resolved symlink targets."""
    from backend.common.storage_local import host_layout

    host = host_layout(_CODE_ROOT)
    root = Path(host["root"]).expanduser().resolve() if host.get("root") else None
    protected = set()
    if root is not None:
        for key in (
            "storage_dir",
            "archive_dir",
            "backup_dir",
            "platform_backup",
            "legacy_backups",
        ):
            if host.get(key):
                path = root / Path(host[key]).expanduser()
                protected.update({_resolve(path), Path(os.path.abspath(path))})
        for file in host.get("database_paths", {}).values():
            path = (root / Path(file).expanduser()).parent
            protected.update({_resolve(path), Path(os.path.abspath(path))})
        if host.get("storage_dir") and not host.get("archive_dir"):
            protected.add(
                _resolve(root / Path(host["storage_dir"]).expanduser()).parent
            )
    if root is not None:
        for name in ("data", "state", "reports", "logs", ".venv"):
            protected.add(
                _resolve(root / name)
            )  # follows the data/reports symlinks to the external volume
            protected.add(Path(os.path.abspath(root / name)))
    return (_resolve(root) if root else None), tuple(sorted(protected, key=str))


def _resolve(path):
    try:
        return Path(path).resolve()
    except OSError:
        return Path(os.path.abspath(path))


def _under(path, bases):
    # Both the literal and the resolved path: a venv interpreter is a symlink out of the checkout (production's
    # .venv/bin/python resolves to the shared mise Python), a data/ symlink points at the external volume.
    candidates = {Path(os.path.abspath(path)), _resolve(path)}
    return any(c == base or base in c.parents for c in candidates for base in bases)


def is_production_root(root):
    production, _ = production_paths()
    return production is not None and _resolve(root) == production


def check_write_path(path, what="write"):
    """Raise in test mode when ``path`` lies in a production directory (database directory, data, state, ...)."""
    if not active():
        return
    _, protected = production_paths()
    if _under(path, protected):
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to {what} {path}: it is in a production directory"
        )


def check_storage_root(root):
    """Raise in test mode when the storage layer is pointed at the production checkout."""
    if active() and is_production_root(root):
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to open production storage for {root}"
        )


def check_command(command):
    """Raise in test mode when ``command`` runs the production checkout's interpreter or one of its scripts."""
    if not active():
        return
    production, protected = production_paths()
    if production is None:
        return
    for part in command:
        text = str(part)
        if os.path.isabs(text) and (
            _under(text, (production,)) or _under(text, protected)
        ):
            raise TestModeViolation(
                f"test mode ({ENV}=1): refusing to run {' '.join(map(str, command[:3]))}: "
                "it is a production job or interpreter"
            )


def live():
    """Live tests (SR_TEST_LIVE=1): network and production reads allowed, writes and services still refused."""
    return os.environ.get(LIVE_ENV) == "1"


def _allowed(address):
    if isinstance(address, (str, bytes)):  # AF_UNIX path
        return True
    if live():
        return True
    if not isinstance(address, tuple) or not address:
        return True
    host, port = str(address[0]), (address[1] if len(address) > 1 else None)
    if port in IBKR_PORTS:
        return False
    return host == "" or is_loopback(host)


def is_loopback(host):
    """True only for a literal loopback address or a localhost name: 127.0.0.1.example.com resolves through DNS."""
    host = str(host).strip("[]")
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or bool(mapped and mapped.is_loopback)


def _refuse(address):
    raise NetworkRefused(
        f"test mode ({ENV}=1): network connection to {address!r} refused "
        "(tests must not contact publishers, APIs or IBKR)"
    )


_installed = False


def install():
    """Install the network guard in this process (idempotent; no-op outside test mode)."""
    global _installed
    if _installed or not active():
        return
    original_connect, original_connect_ex = (
        socket.socket.connect,
        socket.socket.connect_ex,
    )
    original_create = socket.create_connection

    def connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _allowed(address):
            _refuse(address)
        return original_connect(self, address)

    def connect_ex(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _allowed(address):
            _refuse(address)
        return original_connect_ex(self, address)

    def create_connection(address, *args, **kwargs):
        if not _allowed(address):
            _refuse(address)
        return original_create(address, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.create_connection = create_connection
    _installed = True
    _install_process_guard()


# ---------------------------------------------------------------------------------------------------------------------
# Process-wide guard (test mode only): file access, databases, processes, DNS, credentials.

_SECRET = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|ACCESS_KEY|CHAT_ID|CREDENTIAL)$",
    re.I,
)
_SECRET_PREFIXES = ("TELEGRAM_", "IBKR_", "TWS_", "HERMES_")
SERVICE_COMMANDS = frozenset(
    {"launchctl", "hermes", "brew", "osascript", "shutdown", "reboot"}
)
_SHARED_TOOLS = (
    ".venv",
    "frontend/node_modules",
)  # a worktree may link and run these from production
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_DIR_FD_ARGS = {
    "os.remove": (1,),
    "os.rmdir": (1,),
    "os.mkdir": (2,),
    "os.chmod": (2,),
    "os.utime": (4,),
    "os.rename": (2, 3),
    "os.link": (2, 3),
    "os.symlink": (2,),
    "shutil.rmtree": (1,),
}
_NO_ACCESS = _NO_WRITE = _EXEMPT = _TEMP = ()


def _prefixes(paths):
    return tuple(
        sorted(
            {str(p).rstrip(os.sep) + os.sep for p in paths if p and str(p) != os.sep}
        )
    )


def guarded_paths():
    """(no access, no write, exempt from no-write) real-path prefixes for the process guard."""
    production, protected = production_paths()
    no_access, no_write, exempt = set(protected), set(), set()
    if production is not None:
        for name in (".env",):
            no_access.update(
                {_resolve(production / name), Path(os.path.abspath(production / name))}
            )
        for tool in _SHARED_TOOLS:
            no_access.discard(_resolve(production / tool))
            no_access.discard(Path(os.path.abspath(production / tool)))
            exempt.update(
                {_resolve(production / tool), Path(os.path.abspath(production / tool))}
            )
        if production != _resolve(_CODE_ROOT):
            no_write.add(
                production
            )  # a worktree runs the tests: production is read-only
    for name in ("data", "state", "reports", "logs"):
        no_write.update(
            {_resolve(_CODE_ROOT / name), Path(os.path.abspath(_CODE_ROOT / name))}
        )
    no_access.update(
        {_resolve(_CODE_ROOT / ".env"), Path(os.path.abspath(_CODE_ROOT / ".env"))}
    )
    return _prefixes(no_access), _prefixes(no_write), _prefixes(exempt)


def _starts(path, prefixes):
    return bool(path) and (path if path.endswith(os.sep) else path + os.sep).startswith(
        prefixes
    )


@lru_cache(maxsize=8192)
def _real_dir(directory):
    return os.path.realpath(directory)


def _real(absolute):
    """Real path with the directory part cached (every open is checked; resolving costs one lstat per component)."""
    head, tail = os.path.split(absolute)
    real = os.path.join(_real_dir(head), tail)
    return os.path.realpath(real) if os.path.islink(real) else real


def check_path(path, *, write):
    """Raise in test mode when ``path`` is production data (any access) or outside where tests may write."""
    if not _installed or isinstance(path, int):
        return
    try:
        raw = os.fsdecode(path)
    except TypeError:
        return
    if raw in ("", ":memory:") or raw.startswith((":memory:", "file::memory:")):
        return
    if raw.startswith("file:"):
        raw = raw[5:].split("?", 1)[0]
    absolute = os.path.abspath(raw)
    real = _real(absolute)
    if _starts(absolute, _NO_ACCESS) or _starts(real, _NO_ACCESS):
        if write or not live():
            raise TestModeViolation(
                f"test mode ({ENV}=1): refusing {'writes to' if write else 'reads of'} "
                f"production data {real} (tests use temporary roots, docs/testing.md)"
            )
    if (
        write
        and (_starts(absolute, _NO_WRITE) or _starts(real, _NO_WRITE))
        and not (_starts(real, _EXEMPT) or _starts(absolute, _EXEMPT))
    ):
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to write {real}: tests write only temporary "
            "directories, never a checkout's data/state/reports/logs or the production checkout"
        )


def _relative_to_fd(event, args):
    first = args[0] if args else None
    if isinstance(first, (str, bytes)) and os.path.isabs(os.fsdecode(first)):
        return False
    return any(
        len(args) > i and isinstance(args[i], int) and args[i] >= 0
        for i in _DIR_FD_ARGS.get(event, ())
    )


def _check_host(host):
    if live() or host is None:
        return
    host = os.fsdecode(host) if isinstance(host, bytes) else str(host)
    if host and not is_loopback(host):
        raise NetworkRefused(
            f"test mode ({ENV}=1): DNS lookup of {host} refused "
            "(tests must not contact publishers, APIs or IBKR)"
        )


def check_process(executable, argv, cwd=None):
    """Raise in test mode for a production service command, or a script/working directory in production."""
    if isinstance(argv, (str, bytes, os.PathLike)):
        argv = [argv]
    words = [
        os.fsdecode(a) for a in (argv or ()) if isinstance(a, (str, bytes, os.PathLike))
    ]
    if isinstance(executable, (str, bytes, os.PathLike)):
        words.insert(0, os.fsdecode(executable))
    if not words:
        return
    shown = " ".join(words[:6])
    if {
        os.path.basename(w.split()[0]) for w in words[:2] if w.strip()
    } & SERVICE_COMMANDS:
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing a production service command: {shown}"
        )
    if any(
        os.path.basename(w) in {"sync_scheduler.py", "scripts.sync_scheduler"}
        for w in words
    ):
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to start the scheduler: {shown}"
        )
    production, _ = production_paths()
    if production is None or production == _resolve(_CODE_ROOT):
        return
    inside = (str(production).rstrip(os.sep) + os.sep,)
    for word in words:
        if os.sep in word:
            real = os.path.realpath(word)
            if (_starts(real, inside) and not _starts(real, _EXEMPT)) or _starts(
                real, _NO_ACCESS
            ):
                raise TestModeViolation(
                    f"test mode ({ENV}=1): refusing to run {shown}: it is in production"
                )
    if cwd is not None and _starts(os.path.realpath(os.fsdecode(cwd)), inside):
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to run {shown} in the production checkout"
        )


def _audit(event, args):
    if event == "open":
        path, mode, flags = args
        if path is not None:
            write = (
                any(c in mode for c in "wax+")
                if isinstance(mode, str)
                else bool((flags or 0) & _WRITE_FLAGS)
            )
            check_path(path, write=write)
    elif event in (
        "os.remove",
        "os.rmdir",
        "os.mkdir",
        "os.truncate",
        "os.chmod",
        "os.utime",
        "shutil.rmtree",
    ):
        if not _relative_to_fd(
            event, args
        ):  # shutil.rmtree's walk: the tree's top was checked
            check_path(args[0], write=True)
    elif event in (
        "os.rename",
        "os.link",
        "shutil.copyfile",
        "shutil.move",
        "os.symlink",
    ):
        if not _relative_to_fd(event, args):
            check_path(args[0], write=event in ("os.rename", "shutil.move"))
            check_path(args[1], write=True)
    elif event == "sqlite3.connect":
        # A read-only URI (file:...?mode=ro or immutable=1) is a read: live tests may read production data.
        database = (
            os.fsdecode(args[0])
            if isinstance(args[0], (str, bytes, os.PathLike))
            else ""
        )
        read_only = database.startswith("file:") and re.search(
            r"[?&](mode=ro|immutable=1)(&|$)", database
        )
        check_path(args[0], write=not read_only)
    elif event == "os.exec":
        # Replacing a test interpreter drops every mock and guard (the 2026-12-07 incident).
        raise TestModeViolation(
            f"test mode ({ENV}=1): refusing to replace the test interpreter with "
            f"{' '.join(map(os.fsdecode, (args[1] or [args[0]])[:4]))}"
        )
    elif event == "subprocess.Popen":
        check_process(args[0], args[1], args[2])
    elif event in ("os.posix_spawn", "os.spawn"):
        check_process(args[0], args[1])
    elif event == "socket.getaddrinfo":
        _check_host(args[0])


def _scrub_environment():
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith(_SECRET_PREFIXES) or (
            _SECRET.search(upper) and not upper.startswith("OIL_")
        ):
            os.environ.pop(name)
    os.environ["SR_SCHEDULER"] = (
        "0"  # the web server never starts the scheduler under a test
    )


def _guard_dotenv():
    global _TEMP
    try:
        import dotenv
        import dotenv.main
    except ImportError:
        return
    real_load, real_values = dotenv.main.load_dotenv, dotenv.main.dotenv_values
    _TEMP = _prefixes([os.path.realpath(tempfile.gettempdir())])

    def readable(path, kwargs):
        if kwargs.get("stream") is not None:
            return True
        return path is not None and _starts(os.path.realpath(os.fspath(path)), _TEMP)

    def load_dotenv(dotenv_path=None, *args, **kwargs):
        return (
            real_load(dotenv_path, *args, **kwargs)
            if readable(dotenv_path, kwargs)
            else False
        )

    def dotenv_values(dotenv_path=None, *args, **kwargs):
        return (
            real_values(dotenv_path, *args, **kwargs)
            if readable(dotenv_path, kwargs)
            else {}
        )

    for module in (dotenv, dotenv.main):
        module.load_dotenv, module.dotenv_values = load_dotenv, dotenv_values


def _guard_duckdb():
    try:
        import duckdb
    except ImportError:
        return
    real_connect = duckdb.connect

    def connect(database=":memory:", *args, **kwargs):
        config = kwargs.get("config") or {}
        check_path(
            database,
            write=not (
                kwargs.get("read_only") or config.get("access_mode") == "READ_ONLY"
            ),
        )
        return real_connect(database, *args, **kwargs)

    duckdb.connect = connect


def _install_process_guard():
    global _NO_ACCESS, _NO_WRITE, _EXEMPT
    _NO_ACCESS, _NO_WRITE, _EXEMPT = guarded_paths()
    _scrub_environment()
    _guard_dotenv()
    _guard_duckdb()
    sys.addaudithook(_audit)
