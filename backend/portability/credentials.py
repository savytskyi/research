"""Find credentials that are stored without encryption, and encrypt them.

Names and places are reported, never values. Three stores belong to the application: saved settings (always sealed),
Saxo sessions and secret plugin settings. ``.env`` belongs to the operator. Its credentials are moved only on request,
and only when a recovery passphrase exists, because the settings key would otherwise be their single copy.
"""

from io import StringIO
import json
import os
from pathlib import Path
import re

import dotenv
import dotenv.parser

from backend.common import app_settings, sealed
from backend.common.common import atomic_write_bytes
from backend.storage.locks import flock

from . import PortabilityError, plugins

SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CLIENT_ID)$")


def _sessions(root):
    return sorted((Path(root) / "state").glob("saxo_oauth_*.json"))


def _session_sealed(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    return isinstance(value, dict) and set(value) == {"sealed"}


def _env(root):
    return dotenv.dotenv_values(Path(root) / ".env")


def audit(root):
    """Rows of {store, name, encrypted, private}; ``private`` is whether only the owner can read the file."""
    root, rows = Path(root), []

    def add(store, name, encrypted, path):
        private = not path.stat().st_mode & 0o077
        rows.append(dict(store=store, name=name, encrypted=encrypted, private=private))

    known = app_settings.registry()
    for name, entry in app_settings.overrides(root).items():
        if known.get(name, {}).get("secret") and "cleared" not in entry:
            add("settings", name, "sealed" in entry, root / app_settings.SETTINGS)
    for path in _sessions(root):
        add("saxo session", path.name, _session_sealed(path), path)
    for key, entry in plugins.registry(root).items():
        manifest = (entry.get("release") or {}).get("manifest", {})
        for name in sorted(plugins.secret_names(manifest) & entry["settings"].keys()):
            if value := entry["settings"][name]:
                add(
                    f"plugin {key}",
                    name,
                    value.startswith(sealed.PREFIX),
                    plugins.root_dir(root) / "registry.json",
                )
    for name, value in _env(root).items():
        if value and (known.get(name, {}).get("secret") or SECRET_NAME.search(name)):
            if not known.get(name, {}).get("number"):
                add(".env", name, False, root / ".env")
    return rows


def _seal_session(root, path):
    # The lock of SaxoToken: a renewal must not be overwritten by an older session.
    held = flock(path.with_suffix(".lock"), True, 10)
    try:
        if _session_sealed(path):
            return False
        value = json.loads(path.read_text(encoding="utf-8"))
        key = sealed.load_key(root, create=True)
        text = sealed.seal(key, path.name, json.dumps(value))
        if json.loads(sealed.unseal(key, path.name, text)) != value:
            raise PortabilityError(f"{path.name} could not be encrypted")
        sealed.write_json(root, path.name, value)
        if sealed.read_json(root, path.name) != value:
            raise PortabilityError(f"{path.name} could not be read back")
        return True
    finally:
        held.release()


def _without(text, names):
    """``.env`` text without the assignments of ``names``. Other lines, comments and order stay as they are."""
    return "".join(
        binding.original.string
        for binding in dotenv.parser.parse_stream(StringIO(text))
        if binding.key not in names
    )


def _move_env(root):
    root = Path(root)
    if sealed.envelope(root) is None:
        raise PortabilityError(
            "Set a recovery passphrase first. Without it a lost settings key would lose these credentials"
        )
    known, values = app_settings.registry(), _env(root)
    secrets = {n: v for n, v in values.items() if v and known.get(n, {}).get("secret")}
    saved = app_settings.overrides(root)
    moved = {n: v for n, v in secrets.items() if n not in saved}
    for name, value in moved.items():
        app_settings.save(name, value, root)
    after = app_settings.saved_values(root)
    if any(after.get(name) != value for name, value in moved.items()):
        raise PortabilityError("A credential could not be read back; .env is unchanged")
    path = root / ".env"
    text = path.read_text(encoding="utf-8")
    remaining = _without(text, secrets.keys())
    expected = {n: v for n, v in values.items() if n not in secrets}
    if dotenv.dotenv_values(stream=StringIO(remaining)) != expected:
        raise PortabilityError(".env could not be rewritten safely; it is unchanged")
    if secrets:
        atomic_write_bytes(path, remaining.encode())
        os.chmod(path, 0o600)
    return sorted(secrets)


def protect(root, *, env=False):
    """Encrypt what the application stores in plain text. Safe to repeat."""
    changed = [p.name for p in _sessions(root) if _seal_session(root, p)]
    moved = _move_env(root) if env else []
    rows = audit(root)
    return dict(
        encrypted=changed,
        moved_from_env=moved,
        plain=[f"{r['store']}: {r['name']}" for r in rows if not r["encrypted"]],
        note="Plugin settings are encrypted when the dashboard starts"
        if any(r["store"].startswith("plugin") and not r["encrypted"] for r in rows)
        else None,
    )
