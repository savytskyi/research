"""Check staged files, a Git source export, or a Vite build for data artifacts."""

import argparse
from functools import lru_cache
from pathlib import Path, PurePosixPath

from backend.common.paths import CHECKOUT
import re
import subprocess
import sys
import tarfile
import tempfile

MAX_BYTES = 2 * 1024 * 1024
RUNTIME = {
    "data",
    "db",
    "state",
    "logs",
    "reports",
    "cache",
    "backups",
    "exports",
    "recordings",
    "screenshots",
    "tmp",
}
PRIVATE = {
    "backend/collectors/asian_oil/nbs_archive.json",
    "config/jodi_release_calendar.json",
    "config/jodi_vintage_evidence.json",
    "config/opec_targets.json",
    "config/ism_calendar.json",
    "config/aisstream_permissions.json",
    "config/entsog.json",
    "config/bilateral_trade.json",
    "config/nga_infrastructure.json",
    "config/gfw_zones.json",
    "config/copernicus_rois.json",
    "config/satellite_evidence.json",
    "AGENTS.md",
    "CLAUDE.md",
    "deploy/README.md",
    "deploy/census_rollout_audit.py",
    "deploy/assessment-storage.md",
    "deploy/ibkr-direct.md",
    "deploy/ibkr-remote.md",
    "deploy/mount-data.sh",
    "deploy/healthcheck.sh",
    "deploy/install.sh",
    "deploy/node-launch.mjs",
    "docs/chart-publication-audit.md",
    "docs/release-audit.md",
    "docs/sec-statement-history-recovery.md",
    "docs/provider-licensing-audit.md",
    "docs/licensing-release-review.md",
    "config/usda_unreadable_releases.json",
    "docs/dependency-licenses.md",
    "docs/compliance-audit-2026-12.md",
    "docs/fred-retirement.md",
    "docs/macro-continuity.md",
    "config/equity_universe.json",
    "config/portwatch_usage.json",
    "config/release_date_audit.csv",
    "config/comtrade.json",
    "config/comtrade_hs.json",
    "config/comtrade_partners.json",
    "config/portwatch_global.json",
}
REVIEWED_CONFIG = {
    "config/app_settings.json",
    "config/aviation_activity.json",
    "config/browser_sessions.json",
    "config/catalysts.json",
    "config/cftc_combined_markets.json",
    "config/cftc_markets.json",
    # Calendar rules derived from public CFTC schedules and ICE circular 26/200.
    "config/cot_calendar.json",
    "config/contract_prices.json",
    "config/copernicus.json",
    "config/countries.json",
    "config/crypto_options.json",
    "config/data_providers.json",
    "config/data_sources.json",
    "config/eia_gas_monthly.json",
    "config/eia_petroleum.json",
    "config/eia_series.json",
    "config/epdk_countries.json",
    "config/equities.json",
    "config/equity_earnings.json",
    "config/equity_etfs.json",
    "config/equity_ownership.json",
    "config/equity_research.json",
    "config/event_reactions.json",
    "config/events.json",
    "config/fred_series.json",
    "config/gfw.json",
    "config/gfw_shipping.json",
    "config/gfw_shipping_regions.json",
    "config/infrastructure_rules.json",
    "config/historical_volatility.json",
    "config/inventory_intel.json",
    # Project-authored publisher selectors and legacy aliases; see the data inventory.
    "config/macro_publisher_series.json",
    "config/market_signals.json",
    "config/market_structure.json",
    "config/nga_regions.json",
    "config/opec_sources.json",
    "config/option_collection.json",
    "config/options.json",
    "config/petroleum_trade.json",
    "config/portwatch.json",
    "config/positioning_model.json",
    "config/pricing_series.json",
    "config/recovery.json",
    # Project-written titles and descriptions of datasets; no observations.
    "config/research_catalog.json",
    "config/risk_intel.json",
    "config/russian_seaborne.json",
    "config/settings.json",
    "config/source_availability.json",
    "config/storage.json",
    # Component names and patterns only; no host paths or values.
    "config/storage_inventory.json",
    "config/supply_demand.json",
    "config/tanker_activity.json",
    "config/trade_mirror.json",
    "config/trading_signals.json",
    "config/us_schedule_b.json",
    "config/weather_regions.json",
}
STATIC = {"maps/nga-land.json", "maps/nga-land-attribution.json"}
REVIEWED = {
    # Captures of the isolated synthetic chart demo, reviewed as source docs only.
    "docs/images/synthetic-price-volume.webp",
    "docs/images/synthetic-forecast-options.webp",
    # Isolated terminal captures. See docs/public-demo.md for source and reuse notes.
    "docs/images/synthetic-crypto-open-interest.webp",
    "docs/images/us-treasury-yield-curve.webp",
    "docs/images/wti-managed-money-positioning.webp",
    # README animation with invented figures, drawn entirely by scripts/maintenance/readme_terminal.py.
    "docs/images/research-terminal-ansi.gif",
    *(f"frontend/public/{path}" for path in STATIC),
    "backend/analytics/market_intelligence/driver_vocabulary.json",
    "backend/markets/instrument_specs.json",
    # Agency release evidence and project-derived weather weights; see THIRD_PARTY_NOTICES.md.
    "backend/collectors/steo/publication_dates.json",
    "config/cftc_bank_participation.json",
    "config/gfs_gas_weights.json",
    "frontend/src/config/graphite.json",
    "frontend/src/assets/fonts/NotoSans-Regular-latin.woff2",
    "frontend/src/assets/fonts/InterVariable.woff2",
    "frontend/src/assets/fonts/IBMPlexMono-Regular.woff2",
    "frontend/src/assets/fonts/IBMPlexMono-SemiBold.woff2",
    "frontend/index.html",
    "frontend/demo.html",
    # Synthetic cross-language calculation inputs and expected values.
    "tests/calculation_vectors.json",
    "tests/synthetic_comtrade.json",
    "tests/synthetic_gfw.json",
}
DATA_SUFFIX = re.compile(
    r"\.(?:db|duckdb|sqlite3?)(?:[.-].*)?$|"
    r"\.(?:parquet|npz|arrow|feather|ipc|avro|orc|pkl|pickle|pyc|pyo|csv|tsv|json|jsonl|ndjson|har|ipynb|"
    r"xlsx?|xlsm|xlsb|ods|pdf|docx|html?|xml|zip|gz|tgz|bz2|xz|zst|7z|rar|tar|"
    r"bmd|bmf|bmo|bin|wasm|woff2?|png|jpe?g|gif|webp|svg|mp4|webm|"
    r"log|bak|bundle|patch|diff|dump|pem|key|p12|pfx|crt|cer|der|jks|keystore|map)$",
    re.I,
)
BUILD_NOTICES = {
    "licenses/LICENSE",
    "licenses/THIRD_PARTY_NOTICES.md",
    "licenses/NotoSans-OFL.txt",
    "licenses/Inter-OFL.txt",
    "licenses/IBMPlexMono-OFL.txt",
    "licenses/npm.md",
    "licenses/Vite.txt",
}
BUILD_NOTICES |= {
    "licenses/chart-wasm/LICENSE",
    "licenses/chart-wasm/THIRD_PARTY_NOTICES.md",
    "licenses/chart-wasm/TailwindCSS-MIT.txt",
    "licenses/chart-wasm/cfg-if-1.0.5/LICENSE-APACHE",
    "licenses/chart-wasm/cfg-if-1.0.5/LICENSE-MIT",
    "licenses/chart-wasm/rust-standard-library/COPYRIGHT",
    "licenses/chart-wasm/rust-standard-library/COPYRIGHT-library.html",
    "licenses/chart-wasm/rust-standard-library/LICENSE-APACHE",
    "licenses/chart-wasm/rust-standard-library/LICENSE-MIT",
    "licenses/chart-wasm/unicode-ident-1.0.27/LICENSE-APACHE",
    "licenses/chart-wasm/unicode-ident-1.0.27/LICENSE-MIT",
    "licenses/chart-wasm/unicode-ident-1.0.27/LICENSE-UNICODE",
    "licenses/chart-wasm/wasm-bindgen-0.2.130/LICENSE-APACHE",
    "licenses/chart-wasm/wasm-bindgen-0.2.130/LICENSE-MIT",
    "licenses/chart-wasm/wasm-bindgen-shared-0.2.130/LICENSE-APACHE",
    "licenses/chart-wasm/wasm-bindgen-shared-0.2.130/LICENSE-MIT",
}
# Retired implementation paths must stay absent even without a plugin manifest.
RETIRED_PLUGIN_PREFIXES = (
    "backend/collectors/ukmto/",
    "backend/markets/crypto/arbitrage/",
    "backend/markets/market_depth/wall_research/",
)
RETIRED_PLUGIN_FILES = {
    "backend/markets/market_depth/analytics.py",
    "backend/markets/market_depth/archive_analytics.py",
    "backend/markets/market_depth/archive_liquidity.py",
    "backend/markets/market_depth/book_structure.py",
    "backend/markets/market_depth/heatmap_rendering.py",
    "backend/markets/market_depth/liquidity_analytics.py",
    "backend/markets/market_depth/liquidity_signals.py",
    "backend/markets/market_depth/microstructure.py",
    "backend/markets/market_depth/microstructure_archive.py",
    "backend/markets/market_depth/microstructure_saved.py",
    "backend/markets/market_depth/preparation_inventory.py",
    "backend/markets/market_depth/seasonality.py",
    "backend/markets/market_depth/seasonality_crypto.py",
    "backend/markets/market_depth/seasonality_history.py",
    "backend/markets/market_depth/strategy.py",
    "backend/markets/market_depth/wall_evaluation.py",
    "backend/markets/market_depth/wall_lifecycle.py",
    "backend/markets/market_depth/wall_study.py",
    "backend/markets/market_depth/wall_sweep.py",
    "backend/markets/market_depth/walls.py",
    "frontend/src/sections/market-depth/analyticscharts.tsx",
    "frontend/src/sections/market-depth/analyticspage.tsx",
    "frontend/src/sections/market-depth/archiveprogress.tsx",
    "frontend/src/sections/market-depth/liquidityresults.tsx",
    "frontend/src/sections/market-depth/liquiditystructure.tsx",
    "frontend/src/sections/market-depth/microstructurepilot.tsx",
    "frontend/src/sections/market-depth/orderflowtimeline.tsx",
    "frontend/src/sections/market-depth/savedresearch.tsx",
    "frontend/src/sections/market-depth/seasonalityheatmap.tsx",
    "frontend/src/sections/market-depth/seasonalitypage.tsx",
    "frontend/src/sections/market-depth/strategysimulation.tsx",
    "frontend/src/sections/market-depth/wallinspection.tsx",
    "frontend/src/sections/market-depth/wallreadiness.tsx",
    "frontend/src/sections/market-depth/wallstudy.tsx",
    "frontend/src/sections/market-depth/wallspage.tsx",
    "frontend/src/sections/market-depth/walloverlay.ts",
    "frontend/tests/browser/market-depth-order-flow.test.mjs",
    "tests/test_market_depth_strategy.py",
    "tests/test_market_depth_analytics.py",
    "tests/test_market_depth_microstructure.py",
    "tests/test_market_depth_longitudinal_walls.py",
    "tests/test_market_depth_seasonality.py",
    "tests/test_market_depth_wall_study.py",
    "tests/test_market_depth_walls.py",
    "backend/collectors/monitoring/collect_ukmto.py",
    "backend/collectors/monitoring/validate_ukmto.py",
    "frontend/server/trade/ukmto.ts",
    "frontend/shared/types/ukmto.ts",
    "frontend/src/pages/ukmtopage.tsx",
    "frontend/src/sections/crypto/arbitragepage.tsx",
    "frontend/tests/browser/crypto-arbitrage.test.mjs",
    "frontend/tests/browser/ukmto.test.mjs",
    "tests/test_crypto_arbitrage.py",
    "tests/test_ukmto.py",
}

CHART_WASM_ASSET = re.compile(r"assets/chart_wasm_bg-[\w-]+\.wasm$")
LOCAL_CHART_ENGINE_PATHS = (
    "chart-engine/",
    "frontend/src/charts/engine/",
    "frontend/src/charts/core/",
    "frontend/src/charts/views/",
)
LOCAL_CHART_RENDERERS = {
    "frontend/src/sections/market-depth/depthcanvas.ts",
}

BUILD_ASSET = re.compile(
    r"assets/[\w.-]+\.(?:js|css)$|assets/chart_wasm_bg-[\w-]+\.wasm$|"
    r"assets/(?:NotoSans-Regular-latin|InterVariable|IBMPlexMono-(?:Regular|SemiBold))-[\w-]+\.woff2$"
)


def issue(path, size, mode, regular=True):
    parts = PurePosixPath(path).parts
    if not parts or ".." in parts or parts[0] == "/" or "\\" in path:
        return "unsafe distribution path"
    if not regular:
        return "expected a regular file"
    if size > MAX_BYTES:
        return "exceeds 2 MiB"
    if parts[-1] == "research-plugin.json" or any(
        part.startswith("research-plugin-") for part in parts[:-1]
    ):
        return "independent plugin release path"
    key = path.lower()
    if key in RETIRED_PLUGIN_FILES or key.startswith(RETIRED_PLUGIN_PREFIXES):
        return "retired plugin implementation path"
    if mode == "demo":
        if path in BUILD_NOTICES | {
            "demo.html",
            "demo-manifest.json",
        } or BUILD_ASSET.fullmatch(path):
            return None
        return "unexpected demo asset"
    if mode == "build":
        if (
            path in STATIC
            or path in BUILD_NOTICES
            or path in {"index.html", "build-revision.json"}
            or BUILD_ASSET.fullmatch(path)
        ):
            return None
        return "unexpected build asset"
    if (
        key.startswith(LOCAL_CHART_ENGINE_PATHS)
        or key in LOCAL_CHART_RENDERERS
        or parts[-1].lower().startswith("chart_wasm")
    ):
        return "use the published Charts engine"
    if (
        parts[0].lower().split(".")[0] in RUNTIME
        or path.startswith(
            (
                "market_intelligence/data/",
                "frontend/dist/",
                "frontend/dist-server/",
                "frontend/dist-demo/",
                "deploy/launchd/",
                "deploy/storage/",
                "tests/fixtures/",
                "tests/private_regressions/",
                "scripts/maintenance/history_recovery/",
            )
        )
        or path in PRIVATE
        or (
            path.startswith("config/")
            and path.endswith((".local.json", ".private.json"))
        )
        or any(
            part.lower()
            in {
                ".git",
                ".aws",
                ".venv",
                "node_modules",
                ".ssh",
                ".agents",
                ".codex",
                ".claude",
                ".npmrc",
                ".netrc",
                "id_rsa",
                "id_ed25519",
            }
            for part in parts
        )
    ):
        return "private fixture, local settings or runtime path"
    if path == ".env.example":
        return None
    if path.lower().endswith(".env") or any(
        part.lower().startswith(".env") for part in parts
    ):
        return "local environment settings"
    if path in REVIEWED or path in {
        "frontend/package.json",
        "frontend/package-lock.json",
        "frontend/tsconfig.json",
        "frontend/tsconfig.app.json",
        "frontend/tsconfig.node.json",
    }:
        return None
    if path.startswith("frontend/public/"):
        return "unreviewed static asset"
    if DATA_SUFFIX.search(path):
        # Source definitions and deliberately synthetic JSON require human review of their contents.
        if path in REVIEWED_CONFIG:
            return None
        return "data-like file requires review"
    return None


# Check content before trusting filename-based exceptions or source extensions.
DATA_MAGIC = (
    b"SQLite format 3\0",
    b"PAR1",
    b"ARROW1",
    b"FEA1",
    b"%PDF-",
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ\0",
    b"\x28\xb5\x2f\xfd",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!",
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    b"PGDMP",
    b"Obj\x01",
    b"\x93NUMPY",
    b"version https://git-lfs.github.com/spec/v1",
)
SECRET_PATTERN = re.compile(
    rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"
    rb"|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,}"
    rb"|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{15,}"
    rb"|sk-(?:proj-|ant-)[A-Za-z0-9_-]{20,}|[0-9]{8,12}:[A-Za-z0-9_-]{35})\b"
)


# Home folders of the maintainer and machine names that only the private installation uses.
PRIVATE_PATH = re.compile(rb"/Users/(?!runner\b|you\b|name\b|example\b)[a-z][\w.-]*/")
# Names that public files must not contain. The list itself stays in private Git.
PRIVATE_TERMS = CHECKOUT / "tests/private_regressions/release_terms.txt"


@lru_cache(maxsize=1)
def private_terms():
    if not PRIVATE_TERMS.exists():
        return None
    lines = (line.strip() for line in PRIVATE_TERMS.read_text().splitlines())
    terms = [line for line in lines if line and not line.startswith("#")]
    return re.compile("|".join(terms).encode(), re.I)


def private_term(path, content):
    """Whether an exported file names a term from the private list, in its path or text."""
    terms = private_terms()
    return bool(terms and (terms.search(path.encode()) or terms.search(content)))


SOURCE_MAP_DIRECTIVE = re.compile(rb"(?://|/\*)[#@][ \t]*sourceMappingURL\s*=")


def content_issue(path, content):
    if (
        content.startswith(DATA_MAGIC)
        or content[8:12] == b"DUCK"
        or content[257:262] == b"ustar"
    ):
        return "unexpected data, archive or Git LFS file signature"
    if Path(path).suffix.lower() in {".js", ".cjs", ".mjs", ".css"} and (
        SOURCE_MAP_DIRECTIVE.search(content)
    ):
        return "source map directive"
    if SECRET_PATTERN.search(content):
        return "credential or private-key pattern"
    if PRIVATE_PATH.search(content):
        return "private home folder"
    return None


def staged_files():
    names = set(
        subprocess.check_output(
            [
                "git",
                "-C",
                str(CHECKOUT),
                "diff",
                "--cached",
                "--name-only",
                "--diff-filter=ACMRT",
                "-z",
            ]
        ).split(b"\0")
    )
    for entry in subprocess.check_output(
        ["git", "-C", str(CHECKOUT), "ls-files", "--stage", "-z"]
    ).split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        if name in names:
            mode, oid, stage = metadata.split()
            if stage != b"0":
                continue
            size = int(
                subprocess.check_output(
                    ["git", "-C", str(CHECKOUT), "cat-file", "-s", oid]
                )
            )
            yield (
                name.decode(errors="surrogateescape"),
                size,
                mode in (b"100644", b"100755"),
                content_issue(
                    name.decode(errors="surrogateescape"),
                    subprocess.check_output(
                        ["git", "-C", str(CHECKOUT), "cat-file", "blob", oid]
                    ),
                )
                if size <= MAX_BYTES and mode in (b"100644", b"100755")
                else None,
            )


def archive_files(revision):
    # Export a tree, not a commit. Git otherwise embeds the private revision in a PAX header.
    tree = subprocess.check_output(
        [
            "git",
            "-C",
            str(CHECKOUT),
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{revision}^{{tree}}",
        ],
        text=True,
    ).strip()
    with tempfile.TemporaryFile() as output:
        subprocess.run(
            ["git", "-C", str(CHECKOUT), "archive", "--format=tar", tree],
            stdout=output,
            check=True,
        )
        output.seek(0)
        yield from tar_files(fileobj=output)


def tar_files(name=None, *, fileobj=None):
    with tarfile.open(name=name, fileobj=fileobj, mode="r:*") as archive:
        if archive.pax_headers:
            raise SystemExit(
                "Unexpected global source archive metadata; export a Git tree"
            )
        for member in archive:
            if member.isdir():
                continue
            problem = None
            if member.isfile() and member.size <= MAX_BYTES:
                with archive.extractfile(member) as stream:
                    content = stream.read()
                problem = content_issue(member.name, content)
                if not problem and private_term(member.name, content):
                    problem = "name listed in the private release terms"
            if member.pax_headers:
                problem = "unexpected source archive member metadata"
            yield member.name, member.size, member.isfile(), problem


def build_files(directory, demo=False):
    entries = {"demo.html", "demo-manifest.json"} if demo else {"index.html"}
    for path in sorted(entries | BUILD_NOTICES):
        if not (directory / path).is_file():
            raise SystemExit(f"Build file missing: {directory / path}")
    for file in sorted(directory.rglob("*")):
        if file.is_symlink() or not file.is_dir():
            size = file.lstat().st_size
            regular = file.is_file() and not file.is_symlink()
            problem = None
            if regular and size <= MAX_BYTES:
                content = file.read_bytes()
                problem = content_issue(file.name, content)
                if not problem and private_term(file.name, content):
                    problem = "name listed in the private release terms"
            yield file.relative_to(directory).as_posix(), size, regular, problem


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--staged", action="store_true")
    action.add_argument("--archive", metavar="REVISION")
    action.add_argument("--source-file", type=Path, metavar="ARCHIVE")
    action.add_argument("--build", type=Path, metavar="DIRECTORY")
    action.add_argument("--demo", type=Path, metavar="DIRECTORY")
    args = parser.parse_args()
    if args.staged:
        mode, files = "staged", staged_files()
    elif args.demo:
        mode, files = "demo", build_files(args.demo, demo=True)
    elif args.build:
        mode, files = "build", build_files(args.build)
    elif args.source_file:
        mode, files = "archive", tar_files(args.source_file)
    else:
        mode, files = "archive", archive_files(args.archive)
    errors = 0
    count = 0
    names = set()
    for path, size, regular, contents in files:
        count += 1
        problem = issue(path, size, mode, regular) or contents
        if path in names:
            problem = "duplicate distribution path"
        names.add(path)
        if not problem and mode == "build" and path == "build-revision.json":
            manifest = (args.build / path).read_bytes()
            if not re.fullmatch(
                rb'\{"revision":(?:null|"[0-9a-f]{40}"|"[0-9a-f]{64}")\}', manifest
            ):
                problem = "expected only a build revision"
        if problem:
            errors += 1
            print(f"{path}: {problem}", file=sys.stderr)
    if mode == "archive":
        for path in sorted(
            {
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "config/CLDR-LICENSE.txt",
                "config/licenses/CLDR-48.txt",
                "pyproject.toml",
                "config/data_providers.json",
            }
            - names
        ):
            errors += 1
            print(f"{path}: required source archive file missing", file=sys.stderr)
    if mode in {"build", "demo"}:
        modules = sorted(path for path in names if CHART_WASM_ASSET.fullmatch(path))
        if len(modules) != 1:
            errors += 1
            print(f"Expected one Charts WASM module, found {modules}", file=sys.stderr)
    print(f"{mode}: checked {count} files, {errors} flagged")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
