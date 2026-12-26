"""Reproducibility record saved inside every assessment.

Captures the exact code (Git commit plus a content hash of the files that compute the
assessment, so uncommitted edits are visible), configuration hashes, the energy database
publication marker the inputs came from, and the versions of non-catalog sources.
"""

import hashlib
import subprocess
from pathlib import Path

from backend.common.paths import CHECKOUT

# Code whose behaviour determines an assessment. Hashing file contents (not only the Git
# commit) records local modifications that a commit id alone would hide.
CODE = (
    "backend/analytics/assessment",
    "backend/markets/energy/analytics.py",
    "backend/markets/energy/time.py",
    "backend/common/volatility.py",
    "backend/common/common.py",
    "backend/storage/path_io.py",
)
CONFIG = ("config/data_sources.json", "config/fred_series.json")
SOURCE_PREFIXES = (
    "steo",
    "opec",
    "pricing/",
    "macro/",
    "options/",
    "volatility/",
    "shipping/",
    "context/",
    "catalog/",
)


def _git(root, *args):
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def files_sha256(root, entries):
    digest = hashlib.sha256()
    for entry in entries:
        path = Path(root) / entry
        for file in sorted(path.rglob("*.py")) if path.is_dir() else [path]:
            if file.exists() and "__pycache__" not in file.parts:
                digest.update(
                    str(file.relative_to(root)).encode()
                    + b"\0"
                    + hashlib.sha256(file.read_bytes()).digest()
                )
    return digest.hexdigest()


def energy_marker(catalog):
    """The energy publication the inputs came from: its generation in fundamentals.duckdb, the revision cutoff per
    source and the derivation ruleset (pointer_sha256 identified the former current.json publication)."""
    return dict(
        generation=catalog.get("generation"),
        ruleset=catalog.get("ruleset"),
        pointer_sha256=catalog.get("_pointer_sha256"),
        published_at=catalog.get("published_at"),
        revision_watermark=catalog.get("revision_watermark"),
        revision_watermarks=catalog.get("revision_watermarks"),
        vintage_watermark=catalog.get("vintage_watermark"),
        sync_run_watermark=catalog.get("sync_run_watermark"),
        basis="catalog"
        if catalog.get("revision_watermark") is not None
        else "unavailable",
    )


def provenance(root, catalog, inputs):
    root = Path(root)
    code_root = root if (root / "backend/analytics/assessment").is_dir() else CHECKOUT
    status = _git(
        code_root, "status", "--porcelain", "--untracked-files=no", "--", *CODE, *CONFIG
    )
    return dict(
        git_commit=_git(code_root, "rev-parse", "HEAD"),
        git_dirty=None if status is None else bool(status),
        code_sha256=files_sha256(code_root, CODE),
        config_sha256={
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in CONFIG
            if (root / name).exists()
        },
        policy_sha256=inputs.get("policy"),
        energy_marker=energy_marker(catalog),
        source_versions={
            k: v for k, v in sorted(inputs.items()) if k.startswith(SOURCE_PREFIXES)
        },
        trade_index_sha256=_sha_file(root / "data/derived/petroleum_trade/index.json"),
    )


def _sha_file(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
