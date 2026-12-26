"""The Python environment of plugin services, recreated from the exact packages listed in a backup.

The interpreter differs between computers, so a backup holds the list and not the environment. The new one goes beside
the plugin storage and becomes the saved ``SR_PLUGIN_PYTHON``. An existing environment is never changed. Building it does
not enable any plugin.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from backend.common import app_settings
from backend.common.common import atomic_write_json, read_json

from . import PortabilityError, plugins

WANTED = "state/portability/plugin-runtime.json"
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9.!+_-]*")
VERSION = re.compile(r"3\.\d{1,2}\.\d{1,2}[a-z0-9]*")


def needed(entries, runtime):
    """Whether these plugins used a separate Python interpreter."""
    return bool(runtime) and any(
        (entry.get("release") or {})
        .get("manifest", {})
        .get("backend", {})
        .get("runtime")
        == "python3"
        for entry in entries.values()
    )


def _checked(runtime):
    """The list comes from a file. Only plain pinned names may reach pip."""
    if runtime.get("error"):
        raise PortabilityError(
            "The backup does not list the plugin packages: " + runtime["error"]
        )
    version, packages = runtime.get("python", ""), runtime.get("packages", [])
    if not VERSION.fullmatch(version) or not all(
        isinstance(p, str) and PACKAGE.fullmatch(p) for p in packages
    ):
        raise PortabilityError("The backup has an invalid list of plugin packages")
    return version, sorted(packages, key=str.lower)


def _version(python):
    try:
        return subprocess.run(
            [python, "-I", "-c", "import platform;print(platform.python_version())"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _interpreter(version):
    """A Python with the same minor version: compiled packages are built for one minor version."""
    minor = version.rsplit(".", 1)[0]
    base = getattr(sys, "_base_executable", None) or sys.executable
    for candidate in (base, shutil.which(f"python{minor}"), shutil.which("python3")):
        if candidate and _version(candidate).rsplit(".", 1)[0] == minor:
            return candidate
    raise PortabilityError(f"Plugins need Python {minor}. Install it and try again")


def _directory(root, version):
    """Beside the plugin storage, or in the home directory when that disk has no symbolic links (exFAT)."""
    for parent in (
        plugins.root_dir(root).parent,
        Path("~/.local/share/savytskyi-research").expanduser(),
    ):
        folder = parent / "plugin-runtime"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        probe = folder / f".probe-{os.getpid()}"
        try:
            probe.symlink_to(folder)
        except OSError:
            continue
        probe.unlink()
        number = 1
        while (folder / f"python-{version}-restored-{number}").exists():
            number += 1
        return folder / f"python-{version}-restored-{number}"
    raise PortabilityError("There is no disk that can hold a Python environment")


def _run(*command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    if result.returncode:
        lines = result.stderr.strip().splitlines() or ["unknown error"]
        raise PortabilityError(
            f"The plugin Python environment could not be created: {lines[-1][:300]}"
        )


def _packages(python):
    return set((plugins.inspect_python(python) or {}).get("packages", []))


def provision(root, runtime):
    """Create the environment and select it. Returns its interpreter and any difference from the old Python version."""
    version, packages = _checked(runtime)
    current = app_settings.environment(root).get("SR_PLUGIN_PYTHON")
    if (
        current
        and _version(current).rsplit(".", 1)[0] == version.rsplit(".", 1)[0]
        and set(packages) <= _packages(current)
    ):
        return dict(python=current, created=False, packages=len(packages))
    interpreter = _interpreter(version)
    target = _directory(root, version)
    python = target / "bin/python"
    try:
        _run(interpreter, "-I", "-m", "venv", str(target))
        requirements = target / "requirements.txt"
        requirements.write_text("\n".join(packages) + "\n")
        # Every dependency is listed, so nothing is resolved. Wheels only: no package script runs.
        _run(
            str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
            "--no-input", "--no-deps", "--only-binary", ":all:", "-r", str(requirements),
        )  # fmt: skip
        if missing := set(packages) - _packages(python):
            raise PortabilityError(
                f"The plugin Python environment is incomplete: {', '.join(sorted(missing))}"
            )
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    app_settings.save("SR_PLUGIN_PYTHON", str(python), root)
    actual = _version(interpreter)
    return dict(
        python=str(python),
        created=True,
        packages=len(packages),
        python_version=actual,
        note=None if actual == version else f"The backup used Python {version}",
    )


def remember(root, runtime):
    atomic_write_json(runtime, Path(root) / WANTED)


def pending(root):
    return read_json(Path(root) / WANTED)


def complete(root, runtime=None):
    """Create the environment of the last restore, or of ``runtime``. Can be repeated, for example after a network failure."""
    runtime = runtime or pending(root)
    if not runtime:
        raise PortabilityError(
            "No plugin packages are known. Name the backup that lists them"
        )
    result = provision(root, runtime)
    (Path(root) / WANTED).unlink(missing_ok=True)
    return result


def of_backup(members):
    return json.loads(members["plugins.json"]).get("runtime")
