"""Collection switches shared by scheduled jobs and provider transports."""

from collections import ChainMap
from functools import lru_cache
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from backend.common import app_settings
from backend.common.collector_config import collection_config
from backend.common.common import atomic_write_json
from backend.common.file_lock import locked
from backend.common.obs_http import RetiredProviderError, refuse_retired
from backend.common.paths import CHECKOUT, ROOT

SETTINGS = "state/data_provider_settings.json"
# Written by a restore. Collection stays off until restored storage was validated (backend/portability/restore.py).
HOLD = "state/restore_hold.json"
SETTINGS_ERROR = (
    "Provider settings are invalid or unreadable. Provider collection is blocked "
    f"until valid settings are restored to {SETTINGS}."
)
FALSE = {"0", "false", "no", "off"}
TRUE = {"1", "true", "yes", "on"}


class ProviderDisabled(RuntimeError):
    def __init__(self, provider, *, settings_unavailable=False, held=False):
        self.provider = provider
        self.settings_unavailable = settings_unavailable
        super().__init__(
            f"{provider} collection is held until the restored installation is validated"
            if held
            else f"{provider}: {SETTINGS_ERROR}"
            if settings_unavailable
            else f"{provider} collection is disabled in Data Sources settings"
        )


class ProviderSettingsError(ValueError):
    """The persisted overrides cannot be used for permission decisions."""


@lru_cache(maxsize=1)
def registry():
    providers = json.loads((CHECKOUT / "config/data_providers.json").read_text())
    for row in providers.values():
        row["sources"] = []
    for source in collection_config()["sources"]:
        for provider in source.get("access_providers", ()):
            providers[provider]["sources"].append(source["id"])
        for provider in source.get("required_providers", ()):
            providers[provider].setdefault("required_sources", []).append(source["id"])
    return providers


@lru_cache(maxsize=1)
def health_credentials():
    return {
        label: row["credentials"] or row.get("optional_credentials", [])
        for row in registry().values()
        for label in row.get("credential_health_rows", ())
    }


def env_name(provider):
    return f"DATA_SOURCE_{provider.upper()}_ENABLED"


def _dotenv(path):
    try:
        version = path.stat()
    except FileNotFoundError:
        return {}
    try:
        return _dotenv_version(path, version.st_mtime_ns, version.st_ino)
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=32)
def _dotenv_version(path, mtime_ns, inode):
    return dotenv_values(path)


def _unique_settings(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate provider setting")
    return values


def _parse_overrides(text):
    value = json.loads(text, object_pairs_hook=_unique_settings)
    if not isinstance(value, dict) or any(
        type(flag) is not bool for flag in value.values()
    ):
        raise ValueError("Provider settings must be an object with boolean values")
    return value


def environment(root=ROOT):
    return app_settings.environment(
        root, {**_dotenv(Path(root) / ".env"), **app_settings.inherited()}
    )


def overrides(root=ROOT):
    try:
        # Atomic replacements let readers see a complete old or new snapshot.
        text = (Path(root) / SETTINGS).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as error:
        raise ProviderSettingsError(SETTINGS_ERROR) from error
    try:
        return _parse_overrides(text)
    except (ValueError, RecursionError) as error:
        raise ProviderSettingsError(SETTINGS_ERROR) from error


def permission_overrides(root=ROOT):
    """Return None when permissions cannot be established from persisted settings."""
    try:
        return overrides(root)
    except ProviderSettingsError:
        return None


def restore_overrides(replacement, root=ROOT):
    """Install a complete, explicitly supplied override set during degradation."""
    try:
        values = _parse_overrides(Path(replacement).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise ProviderSettingsError(
            "Supply a readable JSON object with unique provider keys and boolean values"
        ) from error
    with locked(root, "data_provider_settings"):
        if permission_overrides(root) is not None:
            raise ProviderSettingsError("Provider settings do not need recovery")
        atomic_write_json(values, Path(root) / SETTINGS, mode=0o644)


def set_override(provider, value, root=ROOT):
    row = registry().get(provider)
    if (
        row is None
        or row.get("metadata_only")
        or (value is not None and type(value) is not bool)
    ):
        raise ValueError(
            "Choose a known provider and an enabled, disabled or default setting"
        )
    with locked(root, "data_provider_settings"):
        values = overrides(root).copy()
        if value is None:
            values.pop(provider, None)
        else:
            values[provider] = value
        atomic_write_json(values, Path(root) / SETTINGS, mode=0o644)


def switch(provider, saved, env):
    if saved is None:
        return False, "settings_unavailable"
    row = registry().get(provider, {})
    if row.get("metadata_only"):
        return False, "default"
    if provider in saved:
        return saved[provider], "saved"
    value = (env.get(env_name(provider)) or "").strip().lower()
    if value in TRUE | FALSE:
        return value in TRUE, "environment"
    return row.get("default_enabled", True), "default"


def held(root=ROOT):
    return (Path(root) / HOLD).exists()


def _permission(provider, root):
    if held(root):
        return False, "restore_hold"
    saved = permission_overrides(root)
    env = (
        ChainMap(os.environ, _dotenv(Path(root) / ".env")) if saved is not None else {}
    )
    return switch(provider, saved, env)


def enabled(provider, root=ROOT):
    return _permission(provider, root)[0]


def require(provider, root=ROOT):
    on, basis = _permission(provider, root)
    if not on:
        raise ProviderDisabled(
            provider,
            settings_unavailable=basis == "settings_unavailable",
            held=basis == "restore_hold",
        )


@lru_cache(maxsize=1)
def _hosts():
    hosts = [
        (host, provider)
        for provider, row in registry().items()
        for host in row["hosts"]
    ]
    return sorted(hosts, key=lambda match: len(match[0]), reverse=True)


def provider_for_url(url):
    address = urlsplit(url)
    host = (address.hostname or "").lower().rstrip(".")
    for pattern, provider in _hosts():
        suffix, _, path = pattern.partition("/")
        if host != suffix and not host.endswith("." + suffix):
            continue
        if (
            not path
            or address.path == f"/{path}"
            or address.path.startswith(f"/{path}/")
        ):
            return provider
    return None


def collection_url(url, *, provider=None, root=ROOT):
    """Check immediately before external collection, including direct CLI calls."""
    if provider in ("fred", "alfred"):
        raise RetiredProviderError("FRED and ALFRED collection is retired")
    refuse_retired(url)
    source = provider or provider_for_url(url)
    if source:
        require(source, root)
    return url


@lru_cache(maxsize=1)
def scheduled_providers():
    mapping = {}
    for provider, row in registry().items():
        for source in row["sources"]:
            mapping.setdefault(source, []).append(provider)
    return mapping


def disabled_sources(root=ROOT):
    return blocked_sources(permission_overrides(root), environment(root))


def blocked_sources(saved, env):
    disabled = {key for key in registry() if not switch(key, saved, env)[0]}
    blocked = {
        source
        for source, keys in scheduled_providers().items()
        if disabled.issuperset(keys)
    }
    for provider in disabled:
        blocked.update(registry()[provider].get("required_sources", []))
    return blocked
