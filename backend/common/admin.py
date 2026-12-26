"""The administrator password of the dashboard, set on the host only: python -m backend.portability admin-password.

The dashboard can check it (frontend/server/infra/admin.ts) but has no way to set or change it, so opening the
dashboard first gives nobody control. The file holds a salted scrypt hash, never the password.
"""

from base64 import b64encode
import os
from pathlib import Path

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from backend.common.common import atomic_write_json

FILE = "state/admin.json"
# Checked only when a password is set: an existing shorter one keeps working.
MIN_PASSWORD = 12
SCRYPT = {"n": 2**16, "r": 8, "p": 1}


def set_password(root, password):
    if len(password) < MIN_PASSWORD:
        raise ValueError(
            f"Use an administrator password of at least {MIN_PASSWORD} characters"
        )
    salt = os.urandom(16)
    digest = Scrypt(salt=salt, length=32, **SCRYPT).derive(password.encode())
    path = Path(root) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        {
            "version": 1,
            "kdf": "scrypt",
            **SCRYPT,
            "salt": b64encode(salt).decode(),
            "hash": b64encode(digest).decode(),
        },
        path,
    )
