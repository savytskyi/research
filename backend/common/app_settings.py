"""Settings saved in the dashboard, layered over the environment and the application defaults.

Precedence for every name in config/app_settings.json: the value saved in ``state/app_settings.json``, then the
process environment and .env, then the default. A saved value is explicit even when it is empty or a cleared
credential, so clearing never falls back to the environment; ``reset`` removes it and restores inheritance.
Secrets are stored sealed (backend/common/sealed.py) and never returned by ``describe``.

Collectors call ``load_environment(root)`` where they used to call ``load_dotenv``. It puts the effective values into
``os.environ``. The value each one replaced is kept in ``SR_INHERITED__<NAME>``, so a child process that starts after
a reset sees the inherited value again rather than its parent's copy.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from functools import lru_cache
from pathlib import Path

import dotenv

from backend.common import sealed
from backend.common.common import atomic_write_json
from backend.common.file_lock import locked
from backend.common.paths import CHECKOUT, ROOT

SETTINGS = "state/app_settings.json"
INHERITED = "SR_INHERITED__"
_ignored = ContextVar("ignored_settings", default=False)
MAX_LENGTH = 4096


class SettingsError(ValueError):
    """Saved settings are unreadable, or a change is invalid. Messages never contain secret values."""


@lru_cache(maxsize=1)
def _catalog():
    return json.loads((CHECKOUT / "config/app_settings.json").read_text())


def registry():
    return _catalog()["settings"]


def infrastructure():
    return _catalog()["infrastructure"]


@contextmanager
def ignoring_saved(ignore=True):
    """Read settings as if none were saved, to plan the recovery of damaged settings."""
    token = _ignored.set(ignore)
    try:
        yield
    finally:
        _ignored.reset(token)


def damage(root=ROOT):
    """Why the saved settings cannot be used, or None."""
    try:
        saved_values(root)
    except ValueError as error:
        return str(error)
    return None


def overrides(root=ROOT):
    """{name: {"value": text} | {"sealed": text} | {"cleared": True}} exactly as saved."""
    if _ignored.get():
        return {}
    try:
        data = json.loads((Path(root) / SETTINGS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise SettingsError(
            f"{SETTINGS} is unreadable. Restore it from a configuration backup."
        ) from error
    values = data.get("values") if isinstance(data, dict) else None
    if (
        not isinstance(values, dict)
        or data.get("version") != 1
        or not all(_valid(entry) for entry in values.values())
    ):
        raise SettingsError(
            f"{SETTINGS} is invalid. Restore it from a configuration backup."
        )
    return values


def _valid(entry):
    if not isinstance(entry, dict) or len(entry) != 1:
        return False
    (kind, value), *_ = entry.items()
    return (
        value is True
        if kind == "cleared"
        else kind in ("value", "sealed") and isinstance(value, str)
    )


def _text(root, name, entry):
    if "cleared" in entry:
        return ""
    if "sealed" in entry:
        return sealed.unseal(sealed.load_key(root), name, entry["sealed"])
    return entry["value"]


def saved_values(root=ROOT):
    """Decrypted saved values of the known settings."""
    known = registry()
    return {
        name: _text(root, name, entry)
        for name, entry in overrides(root).items()
        if name in known
    }


def inherited(environ=None):
    """The environment without values that ``load_environment`` applied in this process or a parent."""
    environ = os.environ if environ is None else environ
    env = {k: v for k, v in environ.items() if not k.startswith(INHERITED)}
    for mark, original in environ.items():
        if mark.startswith(INHERITED):
            name = mark.removeprefix(INHERITED)
            if original.startswith("="):
                env[name] = original[1:]
            else:
                env.pop(name, None)
    return env


def environment(root=ROOT, base=None):
    """Effective settings as an environment mapping."""
    if base is None:
        base = {**dotenv.dotenv_values(Path(root) / ".env"), **inherited()}
    return {**base, **saved_values(root)}


def load_environment(root=ROOT):
    """Apply .env and then the saved settings to ``os.environ``."""
    original = inherited()
    for mark in [name for name in os.environ if name.startswith(INHERITED)]:
        name = mark.removeprefix(INHERITED)
        del os.environ[mark]
        os.environ.pop(name, None)
        if name in original:
            os.environ[name] = original[name]
    dotenv.load_dotenv(Path(root) / ".env", override=False)
    for name, value in saved_values(root).items():
        previous = os.environ.get(name)
        os.environ[INHERITED + name] = "" if previous is None else "=" + previous
        os.environ[name] = value


def get(name, root=ROOT, default=None):
    entry = overrides(root).get(name)
    if entry is not None and name in registry():
        return _text(root, name, entry)
    value = inherited().get(name)
    if value is None:
        value = dotenv.dotenv_values(Path(root) / ".env").get(name)
    return registry().get(name, {}).get("default", default) if value is None else value


def _change(root, name, entry):
    row = registry().get(name)
    if row is None:
        raise SettingsError(f"{name} is not a dashboard setting")
    with locked(root, "app_settings"):
        values = dict(overrides(root))
        if entry is None:
            values.pop(name, None)
        else:
            values[name] = entry
        atomic_write_json({"version": 1, "values": values}, Path(root) / SETTINGS)


def save(name, value, root=ROOT):
    row = registry().get(name, {})
    if (
        not isinstance(value, str)
        or len(value) > MAX_LENGTH
        or "\0" in value
        or "\n" in value
    ):
        raise SettingsError(f"{name}: enter one line of text")
    if row.get("choices") and value not in row["choices"]:
        raise SettingsError(f"{name}: choose {', '.join(row['choices'])}")
    if row.get("number") and not value.strip().isdigit():
        raise SettingsError(f"{name}: enter a whole number, or use the inherited value")
    if row.get("secret"):
        if not value:
            return clear(name, root)
        entry = {
            "sealed": sealed.seal(
                sealed.load_key(root, create=not _has_sealed(root)), name, value
            )
        }
    else:
        entry = {"value": value}
    _change(root, name, entry)


def _has_sealed(root):
    # A lost key must be recovered. A new one would strand the values it protected.
    return any("sealed" in entry for entry in overrides(root).values())


def clear(name, root=ROOT):
    _change(root, name, {"cleared": True})


def reset(name, root=ROOT):
    _change(root, name, None)


def describe(root=ROOT):
    """Rows for the dashboard: effective source and state, with values only for settings that are not secret."""
    saved = overrides(root)
    base = {**dotenv.dotenv_values(Path(root) / ".env"), **inherited()}
    rows = []
    for name, row in registry().items():
        entry, below = saved.get(name), base.get(name)
        if entry is not None:
            source = "saved"
            configured = "cleared" not in entry and entry.get("value") != ""
            value = entry.get("value")
        elif below is not None:
            source, configured, value = "environment", bool(below.strip()), below
        else:
            value = row.get("default")
            source, configured = "default", value is not None
        rows.append(
            dict(
                name=name,
                label=row["label"],
                group=row["group"],
                secret=row.get("secret", False),
                restart=row.get("restart"),
                choices=row.get("choices"),
                source=source,
                configured=configured,
                cleared=entry is not None and "cleared" in entry,
                value=None if row.get("secret") else value,
            )
        )
    return rows
