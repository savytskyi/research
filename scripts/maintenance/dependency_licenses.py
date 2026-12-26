"""List the license of every locked Python and npm dependency, and reject one that needs a review.

    python -m scripts.maintenance.dependency_licenses           # rewrite docs/dependency-inventory.md
    python -m scripts.maintenance.dependency_licenses --check   # fail on a stale file or an unreviewed license

Versions come from the lockfiles. Python licenses come from the installed packages, so run it in the locked
environment. The allowed licenses can be combined with AGPL-3.0-only code. That is a policy check on declared
licenses. It does not inspect the native libraries inside a wheel or an image.
"""

import argparse
from importlib import metadata
import json
import re
import sys
import tomllib

from backend.common.paths import CHECKOUT

OUTPUT = CHECKOUT / "docs/dependency-inventory.md"
ALLOWED = {
    "0BSD",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC0-1.0",
    "ISC",
    "MIT",
    "MIT-0",
    "MIT-CMU",
    "MPL-2.0",
    "PSF-2.0",
    "Zlib",
}
# Installed only to build or test. None of these files is part of a distribution.
ALLOWED_DEVELOPMENT = ALLOWED | {"BlueOak-1.0.0", "CC-BY-4.0"}
# Read from the packaged license text where the metadata is missing, ambiguous or incomplete.
REVIEWED = {
    "aeventkit": "BSD-2-Clause",
    "eccodeslib": "Apache-2.0",
    "eckitlib": "Apache-2.0",
    "ib-async": "BSD-2-Clause",
    "nest-asyncio": "BSD-2-Clause",
    "pypdfium2": "BSD-3-Clause AND Apache-2.0",
    "websockets": "BSD-3-Clause",
    "xlrd": "BSD-3-Clause AND LicenseRef-xlrd-Giffin",
}
# Known exceptions. The note is printed beside the package.
EXCEPTIONS = {
    "xlrd": "BSD, with older portions under a BSD license that has an advertising clause. "
    "Keep both license texts and the acknowledgement in THIRD_PARTY_NOTICES.md.",
}
NOTES = {
    "certifi": "File-level copyleft. Offer the source of the covered files with a binary.",
    "eccodeslib": "Bundles OpenJPEG, libaec and libpng without their notices. The container uses Debian's ecCodes.",
    "eckitlib": "Bundles OpenSSL 1.1, Kerberos, OpenLDAP and LGPL libraries without notices. Not in the container.",
    "pyluach": "The wheel omits its license. Use config/licenses/pyluach-2.3.0.txt.",
    "shapely": "Wheels bundle GEOS (LGPL-2.1).",
    "numpy": "Wheels bundle OpenBLAS and the GCC runtime.",
    "pypdfium2": "Wheels bundle PDFium with its own notices.",
}
ALIASES = {
    "Apache License 2.0": "Apache-2.0",
    "Apache License Version 2.0": "Apache-2.0",
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-3-Clause",
    "MIT License": "MIT",
}


def name_key(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def python_license(name):
    if name in REVIEWED:
        return REVIEWED[name]
    try:
        info = metadata.metadata(name)
    except metadata.PackageNotFoundError:
        return None
    declared = info.get("License-Expression") or info.get("License") or ""
    if not declared or len(declared) > 80:
        declared = next(
            (
                value.rsplit("::", 1)[-1].strip()
                for value in info.get_all("Classifier") or ()
                if value.startswith("License ::")
            ),
            "",
        )
    return ALIASES.get(declared, declared) or None


def permitted(expression, allowed):
    """Every AND term must be allowed; one allowed alternative satisfies an OR."""
    if not expression:
        return False
    return all(
        any(choice.strip(" ()") in allowed for choice in re.split(r"\s+OR\s+|/", term))
        for term in re.split(r"\s+AND\s+", expression)
    )


def python_packages():
    lock = tomllib.loads((CHECKOUT / "uv.lock").read_text())
    packages = {}
    for row in lock["package"]:
        packages.setdefault(row["name"], []).append(row)
    project = packages.pop("savytskyi-research")[0]

    def closure(names):
        found, queue = set(), list(names)
        while queue:
            name = queue.pop()
            if name in found:
                continue
            found.add(name)
            for row in packages[name]:
                queue += [item["name"] for item in row.get("dependencies", ())]
                for group in row.get("optional-dependencies", {}).values():
                    queue += [item["name"] for item in group]
        return found

    direct = {row["name"] for row in project["dependencies"]}
    optional = {
        row["name"]
        for group in project.get("optional-dependencies", {}).values()
        for row in group
    }
    runtime = closure(direct | optional)
    for name, rows in sorted(packages.items()):
        scope = (
            "direct"
            if name in direct
            else "optional"
            if name in optional
            else "transitive"
            if name in runtime
            else "development"
        )
        versions = ", ".join(row["version"] for row in rows)
        yield name, versions, python_license(name_key(name)), scope


def npm_packages():
    lock = json.loads((CHECKOUT / "frontend/package-lock.json").read_text())["packages"]
    direct = lock[""]["dependencies"]
    for path, row in sorted(lock.items()):
        if not path:
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        scope = (
            "development"
            if row.get("dev") or row.get("devOptional")
            else "direct"
            if name in direct
            else "transitive"
        )
        yield name, row["version"], row.get("license"), scope


def problems(packages):
    for name, version, expression, scope in packages:
        allowed = ALLOWED_DEVELOPMENT if scope == "development" else ALLOWED
        if name not in EXCEPTIONS and not permitted(expression, allowed):
            yield f"{name} {version}: {expression or 'no license found'} ({scope}) needs a review"


def table(packages):
    yield "| Package | Version | License | Use | Note |"
    yield "| --- | --- | --- | --- | --- |"
    for name, version, expression, scope in packages:
        note = EXCEPTIONS.get(name) or NOTES.get(name, "")
        yield f"| {name} | {version} | {expression} | {scope} | {note} |"


def render(python, npm):
    shipped = [row for row in npm if row[3] != "development"]
    counts = {}
    for row in npm:
        if row[3] == "development":
            counts[row[2]] = counts.get(row[2], 0) + 1
    return "\n".join(
        [
            "# Dependency license inventory",
            "",
            "Generated from `uv.lock` and `frontend/package-lock.json` by",
            "`python -m scripts.maintenance.dependency_licenses`. Do not edit it by hand.",
            "",
            "The source distribution contains none of these packages. The package managers download them",
            "from PyPI and npm. The browser build carries the notices of the modules it bundles. A container",
            "or another binary has further obligations for native libraries. See",
            "[binary distribution](data-distribution.md#binary-distribution) and",
            "[third-party notices](../THIRD_PARTY_NOTICES.md).",
            "",
            "## Python",
            "",
            *table(python),
            "",
            "## npm runtime",
            "",
            *table(shipped),
            "",
            "## npm development tools",
            "",
            "Used to build and test. Exact versions are in the lockfile.",
            "",
            "| License | Packages |",
            "| --- | ---: |",
            *(f"| {name} | {count} |" for name, count in sorted(counts.items())),
            "",
        ]
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Do not write the file")
    args = parser.parse_args(argv)
    python, npm = list(python_packages()), list(npm_packages())
    found = list(problems(python + npm))
    text = render(python, npm)
    if not args.check:
        OUTPUT.write_text(text)
    elif not OUTPUT.exists() or OUTPUT.read_text() != text:
        found.append(
            f"{OUTPUT.name} is out of date. Run python -m scripts.maintenance.dependency_licenses"
        )
    for problem in found:
        print(problem, file=sys.stderr)
    print(
        f"Checked {len(python)} Python and {len(npm)} npm packages, {len(found)} problems"
    )
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
