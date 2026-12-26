"""Plugins as the backup sees them: the web server's registry, retained packages and declared data.

A plugin describes its data in ``research-plugin.json``:

    "persistence": {"exclude": ["cache/*"], "recovery": "How to rebuild anything that is excluded"}

Without a declaration the whole data directory is treated as irreplaceable. The registry is written by
frontend/server/plugins/runtime.ts, which holds an exclusive lock on ``owner.sqlite`` while the dashboard runs."""

from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess

from backend.common import app_settings, sealed
from backend.common.common import atomic_write_json

from . import PortabilityError

API_VERSION = 1
PENDING = "registry.restored.json"
ID = re.compile(r"(?:[a-z][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}")
REVISION = re.compile(r"[a-f0-9]{40}")
GENERATION = re.compile(r"[A-Za-z0-9-]{1,64}")
SKIPPED = ("Library/*", ".cache/*", "*.lock", "__pycache__/*", "*/__pycache__/*")


def root_dir(root):
    configured = app_settings.get("SR_PLUGIN_ROOT", root)
    return Path(configured or "~/.local/share/savytskyi-research/plugins").expanduser()


def registry(root):
    path = root_dir(root) / "registry.json"
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise PortabilityError(f"The plugin registry {path} is unreadable") from error
    for key, entry in value.items():
        release = entry.get("release")
        if not ID.fullmatch(key) or (
            release and not REVISION.fullmatch(release["revision"])
        ):
            raise PortabilityError("The plugin registry contains an invalid entry")
        if entry.get("generation") and not GENERATION.fullmatch(entry["generation"]):
            raise PortabilityError(
                "The plugin registry contains an invalid data generation"
            )
    return value


def secret_names(manifest):
    return {s["id"] for s in manifest.get("settings", []) if s.get("secret")}


def data_dir(root, key, entry):
    return (
        root_dir(root) / "data" / key / entry["generation"]
        if entry.get("generation")
        else None
    )


def release_dir(root, key, entry):
    return root_dir(root) / "releases" / key / entry["release"]["revision"]


def files(directory, patterns=(), failed=lambda message: None):
    """Regular files below a plugin directory, without declared exclusions and runtime caches."""
    if directory is None or not directory.is_dir():
        return

    def unreadable(error):
        if not isinstance(error, FileNotFoundError):
            failed(f"{error.filename}: {error.strerror}")

    for folder, names, found in os.walk(directory, onerror=unreadable):
        for name in names:
            if os.path.islink(os.path.join(folder, name)):
                failed(f"{Path(folder, name)}: links are not backed up")
        names[:] = sorted(
            n for n in names if not os.path.islink(os.path.join(folder, n))
        )
        for name in sorted(found):
            path = Path(folder, name)
            relative = path.relative_to(directory).as_posix()
            if any(fnmatchcase(relative, p) for p in (*SKIPPED, *patterns)):
                continue
            if path.is_symlink():
                failed(f"{path}: links are not backed up")
                continue
            yield relative, path


def exclusions(manifest):
    declared = manifest.get("persistence") or {}
    return tuple(p for p in declared.get("exclude", []) if isinstance(p, str))


def inventory(root):
    rows = []
    for key, entry in sorted(registry(root).items()):
        release = entry.get("release")
        manifest = (release or {}).get("manifest", {})
        current = data_dir(root, key, entry)
        generations = root_dir(root) / "data" / key
        rows.append(
            dict(
                id=key,
                name=manifest.get("name", key),
                version=manifest.get("version"),
                revision=(release or {}).get("revision"),
                enabled=bool(entry.get("enabled")),
                installed=release is not None,
                api_version=manifest.get("apiVersion"),
                data_version=entry.get("dataVersion"),
                reads_data_versions=manifest.get("readsDataVersions"),
                capabilities=manifest.get("capabilities") or [],
                package_retained=bool(release)
                and release_dir(root, key, entry).is_dir(),
                data_path=str(current) if current else None,
                bytes=sum(
                    p.stat().st_size
                    for _, p in files(current, exclusions(manifest))
                    if p.exists()
                ),
                previous_generations=max(
                    0, sum(1 for p in generations.iterdir() if p.is_dir()) - 1
                )
                if generations.is_dir()
                else 0,
                recovery=(manifest.get("persistence") or {}).get("recovery")
                or "The retained package and data are restored together.",
            )
        )
    return rows


def runtime_packages(root):
    """Exact Python packages of the plugin interpreter, needed to provision it on another machine."""
    python = app_settings.environment(root).get("SR_PLUGIN_PYTHON")
    if not python:
        return None
    return inspect_python(python) or {
        "error": "The plugin Python interpreter could not be inspected"
    }


def inspect_python(python):
    """{"python": version, "packages": ["name==version"]} of an interpreter, or None."""
    code = (
        "import importlib.metadata as m,json,platform;"
        "print(json.dumps({'python':platform.python_version(),'packages':sorted("
        "d.metadata['Name']+'=='+d.version for d in m.distributions())}))"
    )
    try:
        out = subprocess.run(
            [python, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return json.loads(out.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def split_registry(root, entries=None):
    """(registry without secret settings and job history, {plugin: {setting: value}})."""
    public, secrets = {}, {}
    for key, entry in (registry(root) if entries is None else entries).items():
        manifest = (entry.get("release") or {}).get("manifest", {})
        hidden = secret_names(manifest)
        settings = entry.get("settings", {})
        public[key] = {
            **{k: v for k, v in entry.items() if k not in ("settings", "jobs")},
            "settings": {k: v for k, v in settings.items() if k not in hidden},
            "secret_settings": sorted(hidden & settings.keys()),
        }
        found = {
            k: open_setting(root, key, k, settings[k]) for k in hidden & settings.keys()
        }
        if found:
            secrets[key] = found
    return public, secrets


def open_setting(root, key, name, value):
    if value.startswith(sealed.PREFIX):
        return sealed.unseal(sealed.load_key(root), f"plugin:{key}:{name}", value)
    return value


def compatibility(entry):
    """Reasons this plugin cannot run here; [] when it can."""
    manifest = (entry.get("release") or {}).get("manifest")
    if manifest is None:
        return [
            "The plugin was not installed when the backup was made; only its data is restored"
        ]
    problems = []
    if manifest.get("apiVersion") != API_VERSION:
        problems.append(
            f"needs plugin API {manifest.get('apiVersion')}; this version provides {API_VERSION}"
        )
    version = entry.get("dataVersion")
    if version and version not in manifest.get("readsDataVersions", []):
        problems.append(f"cannot read data version {version}")
    return problems


def pending(root, entries):
    """Hand restored plugins to the dashboard, which adds them to its registry the next time it starts.

    They are always disabled: enabling one, and with it anything it may trade, is the user's decision."""
    path = root_dir(root) / PENDING
    try:
        current = json.loads(path.read_text())
    except FileNotFoundError:
        current = {}
    for key, (entry, secrets, generation) in entries.items():
        settings = dict(entry.get("settings", {}))
        if secrets:
            master = sealed.load_key(root, create=True)
            for name, value in secrets.items():
                settings[name] = sealed.seal(master, f"plugin:{key}:{name}", value)
        current[key] = {
            **{
                k: v
                for k, v in entry.items()
                if k not in ("secret_settings", "previous")
            },
            "enabled": False,
            "settings": settings,
            "jobs": {},
            "generation": generation,
        }
    atomic_write_json(current, path)
