"""Create a worktree's own Python environment for development and tests, without touching production's.

    /usr/bin/python3 -m scripts.maintenance.dev_venv
    /usr/bin/python3 -m scripts.maintenance.dev_venv --check

Create a clean environment from uv.lock. Use production's base interpreter when
available, without inheriting packages from its environment.
"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from backend.common.paths import CHECKOUT as ROOT
from backend.common.storage_local import host_layout


def production():
    root = host_layout(ROOT).get("root")
    return Path(root).expanduser().resolve() if root else None


def venv_home(venv):
    cfg = venv / "pyvenv.cfg"
    for line in cfg.read_text().splitlines() if cfg.exists() else []:
        key, _, value = line.partition("=")
        if key.strip() == "home":
            return Path(value.strip())
    return None


def describe(venv, prod):
    if not venv.exists() and not venv.is_symlink():
        return "missing"
    if venv.is_symlink():
        return f"symlink to {os.readlink(venv)}" + (
            " (PRODUCTION venv: not safe for tests)"
            if prod and venv.resolve() == (prod / ".venv").resolve()
            else ""
        )
    return f"own venv (home {venv_home(venv)})"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="only report the current .venv"
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        help="use the invoking interpreter instead of the production interpreter by default",
    )
    parser.add_argument(
        "--replace-link",
        action="store_true",
        help="remove a .venv symlink (only the link) before creating the venv",
    )
    parser.add_argument(
        "--python",
        type=Path,
        help="base Python interpreter when setting up a separate environment",
    )
    args = parser.parse_args(argv)

    prod = production()
    venv = ROOT / ".venv"
    print(f"checkout {ROOT}\n.venv    {describe(venv, prod)}")
    if args.check:
        return 0
    if prod is not None and ROOT == prod:
        print(
            "refusing: this is the production checkout; create a worktree (deploy/README.md) and run it there",
            file=sys.stderr,
        )
        return 2
    if venv.is_symlink():
        if not args.replace_link:
            print(
                "refusing: .venv is a symlink; rerun with --replace-link to remove the link (its target is kept)",
                file=sys.stderr,
            )
            return 2
        venv.unlink()
    elif venv.exists():
        cfg = venv / "pyvenv.cfg"
        if not cfg.is_file():
            print(
                f"refusing: {venv} exists and is not a virtual environment",
                file=sys.stderr,
            )
            return 2
        if "include-system-site-packages = true" in cfg.read_text().lower() or any(
            venv.glob("lib/python*/site-packages/prod.pth")
        ):
            print(
                "move the old .venv aside before creating an isolated environment",
                file=sys.stderr,
            )
            return 2

    prod_venv = prod / ".venv" if prod else None
    home = venv_home(prod_venv) if prod_venv else None
    base = args.python or next(
        p
        for p in (
            (home / "python3") if home and not args.isolated else None,
            Path(sys.executable),
        )
        if p and p.exists()
    )
    if (
        args.python
        and not args.isolated
        and home
        and base.resolve().parent != home.resolve()
    ):
        parser.error("use --isolated with a different interpreter from production")
    uv = shutil.which("uv")
    if uv is None:
        parser.error("install uv as described in docs/testing.md")
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
    synced = subprocess.run(
        [uv, "sync", "--locked", "--python", str(base)], cwd=ROOT, env=env
    )
    if synced.returncode:
        print(
            "uv could not create the environment (see its message above). This project pins the uv version: "
            "see required-version in pyproject.toml and docs/testing.md",
            file=sys.stderr,
        )
        return synced.returncode
    python = venv / "bin" / "python"
    out = subprocess.run(
        [
            str(python),
            "-c",
            "import sys, duckdb, pandas, pytest; "
            'print(sys.prefix, "duckdb", duckdb.__version__, "pandas", pandas.__version__, '
            '"pytest", pytest.__version__)',
        ],
        capture_output=True,
        text=True,
    )
    print(out.stdout.strip() or out.stderr.strip())
    print(
        "tests: .venv/bin/python -m pytest -q -p no:cacheprovider tests   (frontend: cd frontend && npm test)"
    )
    return out.returncode


if __name__ == "__main__":
    sys.exit(main())
