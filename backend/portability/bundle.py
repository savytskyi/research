"""The configuration backup: one ZIP file with every setting, readable without Research.

  MANIFEST.json      format, versions, SHA-256 of every member, whether credentials are included
  settings.json      saved settings, and the values this installation inherited from its environment
  files/<base>/...   other configuration files (config/storage_inventory.json, kind "configuration")
  plugins.json       plugin registry without secret settings, and the plugin interpreter's packages
  storage.json       storage locations, database schema versions, infrastructure variables (information only)
  credentials.json   only on request: values sealed with the settings key + that key sealed with the passphrase

Values from the environment are included because a new machine has no .env. The .env file itself is never copied.
"""

from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import tempfile
import zipfile

from backend.common import app_settings, data_providers, sealed
from backend.common.common import atomic_write_json, atomic_write_bytes
from backend.common.paths import CHECKOUT
from backend.common.storage_local import host_layout
from backend.storage import backup as storage_backup
from backend.storage import deployment

from . import PortabilityError, inventory, plugins

FORMAT = "savytskyi-research-configuration"
VERSION = 1
MAX_BYTES = 64 * 2**20
README = """Savytskyi Research configuration backup.
Every file here is plain JSON or text. credentials.json, when present, is encrypted: the settings key is
encrypted with your recovery passphrase (scrypt, AES-256-GCM) and every value with that key.
Restore: Settings > Storage & Recovery, or python -m backend.portability restore --help
"""


def app_version():
    text = (CHECKOUT / "pyproject.toml").read_text()
    return re.search(r'^version = "(.+)"$', text, re.M).group(1)


def revision():
    return (
        storage_backup._revision(CHECKOUT)
        or os.environ.get("SR_BUILD_REVISION")
        or None
    )


def portable():
    """Settings that mean the same on another machine."""
    return {
        n: row for n, row in app_settings.registry().items() if not row.get("managed")
    }


def _dump(value):
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False).encode()


def _settings(root):
    known = portable()
    saved = {n: e for n, e in app_settings.overrides(root).items() if n in known}
    base = app_settings.environment(root, {**data_providers.environment(root)})
    env = {
        name: base[name]
        for name, row in known.items()
        if not row.get("secret") and name not in saved and base.get(name) is not None
    }
    switches = data_providers.overrides(root)
    providers = {}
    for provider, row in data_providers.registry().items():
        on, basis = data_providers.switch(provider, switches, base)
        if basis == "environment" and not row.get("metadata_only"):
            providers[provider] = on
    return {
        "saved": {
            name: entry for name, entry in saved.items() if "sealed" not in entry
        },
        "saved_credentials": sorted(n for n, e in saved.items() if "sealed" in e),
        "environment": env,
        "environment_providers": providers,
    }


def _credentials(root, plugin_secrets):
    envelope = sealed.envelope(root)
    if envelope is None:
        raise PortabilityError("Set a recovery passphrase before including credentials")
    key = sealed.load_key(root)
    env = app_settings.environment(root)
    saved = app_settings.overrides(root)
    values, origins = {}, {}
    for name, row in app_settings.registry().items():
        if row.get("secret") and env.get(name):
            values[name] = sealed.seal(key, name, env[name])
            origins[name] = "saved" if name in saved else "environment"
    files = {}
    for path in sorted((Path(root) / "state").glob("saxo_oauth_*.json")):
        session = sealed.read_json(root, path.name)
        if session is not None:
            files[path.name] = sealed.seal(key, path.name, json.dumps(session))
    return {
        "envelope": envelope,
        "values": values,
        "origins": origins,
        "sessions": files,
        "plugins": {
            plugin: {
                k: sealed.seal(key, f"plugin:{plugin}:{k}", v) for k, v in rows.items()
            }
            for plugin, rows in plugin_secrets.items()
        },
    }


def _schema(st):
    """Applied schema steps, from the last database backup or check; this never opens a database."""
    return {name: len(db.steps()) for name, db in st.databases.items()}


def create(st, destination, *, credentials=False, registry=None):
    """Write ``research-config-<stamp>.zip`` below ``destination`` and return its path."""
    root = Path(st.root)
    registry, plugin_secrets = plugins.split_registry(root, registry)
    env = data_providers.environment(root)
    members = {
        "README.txt": README.encode(),
        "settings.json": _dump(_settings(root)),
        "plugins.json": _dump(
            {"registry": registry, "runtime": plugins.runtime_packages(root)}
        ),
        "storage.json": _dump(
            {
                "layout": host_layout(CHECKOUT),
                "locations": deployment.locations(st),
                "bases": {
                    k: os.path.realpath(v) for k, v in inventory.bases(st).items()
                },
                "schema_steps": _schema(st),
                "infrastructure": {
                    name: env[name]
                    for name in app_settings.infrastructure()
                    if env.get(name)
                },
            }
        ),
    }
    for _, base, relative, path in inventory.walk(st, ("configuration",)):
        if (base, relative) != (
            "state",
            "app_settings.json",
        ):  # settings.json has it without secrets
            members[f"files/{base}/{relative}"] = path.read_bytes()
    missing = sorted(
        name
        for name, row in app_settings.registry().items()
        if row.get("secret") and env.get(name)
    )
    if credentials:
        members["credentials.json"] = _dump(_credentials(root, plugin_secrets))
    manifest = {
        "format": FORMAT,
        "version": VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "app_version": app_version(),
        "app_revision": revision(),
        "platform": platform.platform(),
        "credentials": "encrypted" if credentials else "excluded",
        "credential_names": missing,
        "files": {
            name: hashlib.sha256(data).hexdigest() for name, data in members.items()
        },
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("MANIFEST.json", _dump(manifest))
        for name, data in members.items():
            archive.writestr(name, data)
    destination = Path(destination)
    if not destination.is_dir():
        raise PortabilityError(f"The backup destination {destination} is not available")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = destination / f"research-config-{stamp}.zip"
    atomic_write_bytes(target, buffer.getvalue())
    read(target)
    return target


def read(path):
    """Verified members of a configuration backup: (manifest, {name: bytes})."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > 5000 or sum(i.file_size for i in infos) > MAX_BYTES:
                raise PortabilityError(
                    "The configuration backup is larger than expected"
                )
            members = {i.filename: archive.read(i) for i in infos}
        manifest = json.loads(members.pop("MANIFEST.json"))
        files = manifest["files"]
    except PortabilityError:
        raise
    except (
        OSError,
        zipfile.BadZipFile,
        KeyError,
        ValueError,
        TypeError,
        RuntimeError,
        EOFError,
    ) as error:
        raise PortabilityError(
            f"{Path(path).name} is not a complete configuration backup"
        ) from error
    if manifest.get("format") != FORMAT:
        raise PortabilityError(
            f"{Path(path).name} is not a Research configuration backup"
        )
    if manifest.get("version") != VERSION:
        raise PortabilityError(
            "This configuration backup needs a newer version of Research"
        )
    if set(files) != set(members) or any(
        hashlib.sha256(data).hexdigest() != files[name]
        for name, data in members.items()
    ):
        raise PortabilityError(
            f"{Path(path).name} is damaged: a file does not match its checksum"
        )
    for name in members:
        parts = Path(name).parts
        if name.startswith("/") or ".." in parts:
            raise PortabilityError("The configuration backup contains an unsafe path")
        if parts[0] == "files":
            component = (
                inventory.classify(parts[1], "/".join(parts[2:]))
                if len(parts) > 2
                else None
            )
            if component is None or component["kind"] != "configuration":
                raise PortabilityError(
                    f"The configuration backup contains an unexpected file: {name}"
                )
    return manifest, members


def open_credentials(members, passphrase):
    """Decrypted credentials of a backup, using only the backup and the passphrase."""
    data = json.loads(members["credentials.json"])
    key = sealed.unwrap_key(data["envelope"], passphrase)
    return {
        "key": key,
        "envelope": data["envelope"],
        "values": {n: sealed.unseal(key, n, v) for n, v in data["values"].items()},
        "sessions": {
            n: json.loads(sealed.unseal(key, n, v)) for n, v in data["sessions"].items()
        },
        "plugins": {
            p: {k: sealed.unseal(key, f"plugin:{p}:{k}", v) for k, v in rows.items()}
            for p, rows in data["plugins"].items()
        },
    }


def provider_overrides(root):
    try:
        return data_providers.overrides(root)
    except ValueError:
        return {}  # damaged: the restore moves the file aside


def changes(root, members, credentials=None):
    """What restoring would do: rows of {item, action: add|replace|same, kind}. Values are never included."""
    root = Path(root)
    wanted = json.loads(members["settings.json"])
    saved = app_settings.overrides(root)
    env = app_settings.environment(root)
    known = portable()
    rows, settings = [], {}
    for name, entry in wanted["saved"].items():
        if name not in known:
            rows.append(dict(kind="setting", item=name, action="unknown"))
            continue
        current = saved.get(name)
        settings[name] = entry
        rows.append(
            dict(
                kind="setting",
                item=name,
                action="same" if current == entry else "replace" if current else "add",
            )
        )
    for name, value in wanted["environment"].items():
        if name not in known or env.get(name) == value:
            continue
        settings[name] = {"value": value}
        rows.append(
            dict(
                kind="setting", item=name, action="replace" if name in saved else "add"
            )
        )
    switches = provider_overrides(root)
    current_env = data_providers.environment(root)
    providers = {}
    for provider, on in wanted["environment_providers"].items():
        if (
            provider in data_providers.registry()
            and data_providers.switch(provider, switches, current_env)[0] != on
        ):
            providers[provider] = on
    for provider in providers:
        rows.append(
            dict(
                kind="data source",
                item=provider,
                action="replace" if provider in switches else "add",
            )
        )
    for name, data in members.items():
        if name.startswith("files/"):
            path = root / name.removeprefix("files/")
            action = (
                "add"
                if not path.exists()
                else "same"
                if path.read_bytes() == data
                else "replace"
            )
            rows.append(
                dict(kind="file", item=name.removeprefix("files/"), action=action)
            )
    secrets = {}
    for name, value in (credentials or {}).get("values", {}).items():
        if name in known and env.get(name) != value:
            secrets[name] = value
            rows.append(
                dict(
                    kind="credential",
                    item=name,
                    action="replace" if env.get(name) else "add",
                )
            )
    return rows, dict(settings=settings, providers=providers, credentials=secrets)


def adopt_key(root, credentials):
    """Keep using the backup's key and passphrase, unless this installation already has a key of its own."""
    root = Path(root)
    if not sealed.key_path(root).exists():
        sealed.install_key(root, credentials["key"])
    if sealed.envelope(root) is None and sealed.load_key(root) == credentials["key"]:
        atomic_write_json(credentials["envelope"], root / sealed.ENVELOPE)


def apply(root, members, credentials, *, keep):
    """Restore settings. ``keep(path)`` preserves an existing file before it is replaced."""
    root = Path(root)
    _, todo = changes(root, members, credentials)
    for name, data in members.items():
        if name.startswith("files/"):
            path = root / name.removeprefix("files/")
            if path.exists() and path.read_bytes() == data:
                continue
            keep(path)
            atomic_write_bytes(path, data)
    for provider, on in todo["providers"].items():
        # A provider switched in the restored dashboard settings keeps that choice.
        if provider not in data_providers.overrides(root):
            data_providers.set_override(provider, on, root)
    keep(root / app_settings.SETTINGS)
    for name, entry in todo["settings"].items():
        app_settings._change(root, name, entry)
    for name, value in todo["credentials"].items():
        app_settings.save(name, value, root)
    for name, session in (credentials or {}).get("sessions", {}).items():
        path = root / "state" / name
        if not path.exists():
            sealed.write_json(root, name, session)


def temporary():
    return tempfile.TemporaryDirectory(prefix="research-config-")
