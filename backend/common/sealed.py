"""Encryption of persisted credentials, and recovery of their key with a passphrase.

Every sealed value is ``v1:`` + base64(nonce[12] + AES-256-GCM ciphertext), with the value's name as associated
data. The key is 32 random bytes, base64 in a mode-0600 file: SR_SETTINGS_KEY_FILE or ``state/settings.key``.
frontend/server/infra/sealed.ts reads and writes the same format.

A backup never contains the plain key. It contains the *recovery envelope*: the key encrypted with a key derived
from the user's recovery passphrase (scrypt). Backup + passphrase therefore recover every credential without the
original machine; the envelope alone recovers nothing.
"""

from base64 import b64decode, b64encode
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from backend.common import testguard
from backend.common.common import atomic_write_json

KEY_FILE = "state/settings.key"
ENVELOPE = "state/settings_recovery.json"
PREFIX = "v1:"
# Checked only when a passphrase is set: existing shorter ones still open their backups.
MIN_PASSPHRASE = 12
SCRYPT = {"n": 2**16, "r": 8, "p": 1}


class SealError(ValueError):
    """Sealed credentials cannot be read; the message never contains a value."""


def key_path(root):
    configured = os.environ.get("SR_SETTINGS_KEY_FILE", "").strip()
    return Path(configured).expanduser() if configured else Path(root) / KEY_FILE


def load_key(root, *, create=False):
    path = key_path(root)
    try:
        key = b64decode(path.read_text().strip(), validate=True)
    except FileNotFoundError:
        if not create:
            raise SealError(
                f"The settings key {path} is missing. Restore it from a backup with the recovery passphrase."
            ) from None
        install_key(root, os.urandom(32))
        return load_key(root)
    except (OSError, ValueError) as error:
        raise SealError(f"The settings key {path} is unreadable") from error
    if len(key) != 32:
        raise SealError(f"The settings key {path} is invalid")
    return key


def install_key(root, key):
    """Create the key file. An existing key is never replaced: it may protect values that exist elsewhere."""
    path = key_path(root)
    testguard.check_write_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(b64encode(key).decode())
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)  # atomic, and fails when another process was first
        except FileExistsError:
            pass
        except OSError:  # no hard links on this filesystem (exFAT)
            if not path.exists():
                os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def seal(key, name, text):
    nonce = os.urandom(12)
    data = AESGCM(key).encrypt(nonce, text.encode(), name.encode())
    return PREFIX + b64encode(nonce + data).decode()


def unseal(key, name, value):
    try:
        if not value.startswith(PREFIX):
            raise ValueError
        data = b64decode(value.removeprefix(PREFIX), validate=True)
        return AESGCM(key).decrypt(data[:12], data[12:], name.encode()).decode()
    except (InvalidTag, ValueError, AttributeError):
        raise SealError(
            f"{name}: the stored credential does not match this settings key"
        ) from None


def _derive(passphrase, salt, parameters):
    return Scrypt(salt=salt, length=32, **parameters).derive(passphrase.encode())


def wrap_key(key, passphrase):
    if len(passphrase) < MIN_PASSPHRASE:
        raise SealError(
            f"Use a recovery passphrase of at least {MIN_PASSPHRASE} characters"
        )
    salt = os.urandom(16)
    wrapped = seal(
        _derive(passphrase, salt, SCRYPT), "settings-key", b64encode(key).decode()
    )
    return {
        "version": 1,
        "kdf": "scrypt",
        **SCRYPT,
        "salt": b64encode(salt).decode(),
        "wrapped_key": wrapped,
    }


def unwrap_key(envelope, passphrase):
    try:
        if envelope["version"] != 1 or envelope["kdf"] != "scrypt":
            raise SealError("Unsupported recovery envelope")
        parameters = {name: int(envelope[name]) for name in SCRYPT}
        if parameters["n"] > 2**20 or parameters["r"] > 16 or parameters["p"] > 4:
            raise SealError("Unsupported recovery envelope")
        derived = _derive(passphrase, b64decode(envelope["salt"]), parameters)
        return b64decode(unseal(derived, "settings-key", envelope["wrapped_key"]))
    except SealError as error:
        if "does not match" in str(error):
            raise SealError("The recovery passphrase is incorrect") from None
        raise
    except (KeyError, TypeError, ValueError):
        raise SealError("The recovery envelope is invalid") from None


def envelope(root):
    try:
        return json.loads((Path(root) / ENVELOPE).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise SealError(f"{ENVELOPE} is unreadable") from error


def set_passphrase(root, passphrase, current=None):
    """Choose the recovery passphrase, or change it by proving the current one."""
    existing = envelope(root)
    if existing is not None:
        if not current:
            raise SealError("Enter the current recovery passphrase to change it")
        unwrap_key(existing, current)
    atomic_write_json(
        wrap_key(load_key(root, create=True), passphrase), Path(root) / ENVELOPE
    )


def read_json(root, name):
    """A sealed JSON file ``state/<name>``. Plain files written before encryption are still accepted."""
    path = Path(root) / "state" / name
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(value, dict) and set(value) == {"sealed"}:
        return json.loads(unseal(load_key(root), name, value["sealed"]))
    return value


def write_json(root, name, value):
    key = load_key(root, create=True)
    atomic_write_json(
        {"sealed": seal(key, name, json.dumps(value))}, Path(root) / "state" / name
    )
