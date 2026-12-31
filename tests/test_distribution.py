import io
import sys
import tarfile

import pytest

from scripts.maintenance import check_distribution
from scripts.maintenance.check_distribution import (
    BUILD_NOTICES,
    MAX_BYTES,
    build_files,
    content_issue,
    issue,
    main,
    tar_files,
)


def test_rejects_runtime_database_and_recording_even_if_force_added():
    for path in (
        "data/raw/archive.json",
        "state.legacy-old/checkpoint",
        "collector/history.duckdb.wal",
        "replay.bmf",
        "analysis.ipynb",
    ):
        assert issue(path, 10, "staged")
    assert issue("config/portwatch_usage.json", 10, "archive")


def test_rejects_independent_plugin_release_paths():
    for path in (
        "frontend/server/research-plugin-private/service.py",
        "backend/private/research-plugin.json",
    ):
        assert issue(path, 10, "archive") == "independent plugin release path"


@pytest.mark.parametrize(
    ("path", "marker"),
    [("assets/index.js", b"//#"), ("assets/index.css", b"/*#")],
)
def test_rejects_source_map_directives_in_allowed_build_assets(path, marker):
    body = marker + b" sourceMappingURL=data:application/json;base64,e30="
    assert issue(path, len(body), "build") is None
    assert content_issue(path, body) == "source map directive"


def test_rejects_large_files_and_symlinks():
    assert issue("notes.txt", MAX_BYTES + 1, "staged")
    assert issue("frontend/public/maps/nga-land.json", 0, "archive", regular=False)


def test_allows_reviewed_source_and_build_assets():
    assert issue(".env.example", 100, "archive") is None
    assert issue("tests/synthetic_comtrade.json", 100, "archive") is None
    assert issue("maps/nga-land-attribution.json", 100, "build") is None
    assert issue("assets/chart_wasm_bg-ABC123.wasm", 100, "build") is None
    assert issue("assets/raw-history.json", 100, "build")
    assert issue("maps/private-trades.json", 100, "build")
    screenshot = "docs/images/synthetic-price-volume.webp"
    assert issue(screenshot, 100, "archive") is None
    assert issue(screenshot, 100, "build")
    assert issue("docs/images/vendor-capture.webp", 100, "archive")
    assert issue("docs/images/research-terminal-ansi.gif", 100, "archive") is None
    assert issue("docs/images/vendor-capture.gif", 100, "archive")


def test_allows_only_the_reviewed_federal_reference_files():
    for path in (
        "backend/collectors/steo/publication_dates.json",
        "config/cftc_bank_participation.json",
        "config/gfs_gas_weights.json",
    ):
        assert issue(path, 100, "archive") is None
        assert issue(path, 100, "staged") is None
    assert issue("backend/collectors/steo/workbook.json", 100, "archive")
    assert issue("config/cftc_bank_participation_reports.json", 100, "archive")
    assert issue("config/gfs_gas_weights_backup.json", 100, "archive")


def test_allows_only_the_reviewed_cot_publication_calendar():
    for mode in ("archive", "staged"):
        assert issue("config/cot_calendar.json", 100, mode) is None
        assert issue("config/cot_calendar_observations.json", 100, mode)


def test_allows_only_the_reviewed_macro_publisher_registry():
    path = "config/macro_publisher_series.json"
    assert issue(path, 100, "staged") is None
    assert issue(path, 100, "archive") is None
    assert issue("config/macro_publisher_series_backup.json", 100, "archive")
    assert issue("config/macro_publisher_observations.json", 100, "archive")


def test_source_archive_allows_audited_font_and_package_build_notices():
    assert issue("deploy/preflight.py", 100, "archive") is None
    assert (
        issue("frontend/src/assets/fonts/NotoSans-Regular-latin.woff2", 100, "archive")
        is None
    )
    assert issue("licenses/npm.md", 100, "build") is None


def test_build_requires_supplemental_notices(tmp_path):
    paths = {"index.html"} | BUILD_NOTICES
    for path in paths - {"licenses/Vite.txt"}:
        output = tmp_path / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("fixture")
    with pytest.raises(SystemExit, match="Vite.txt"):
        list(build_files(tmp_path))
    (tmp_path / "licenses/Vite.txt").write_text("fixture")
    assert {path for path, _, _, _ in build_files(tmp_path)} == paths


def test_build_revision_manifest_contains_only_revision(tmp_path, monkeypatch):
    for path in {"index.html", "assets/chart_wasm_bg-from-npm.wasm"} | BUILD_NOTICES:
        output = tmp_path / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("fixture")
    monkeypatch.setattr(sys, "argv", ["check_distribution", "--build", str(tmp_path)])
    manifest = tmp_path / "build-revision.json"
    manifest.write_text('{"revision":null}')
    assert main() == 0
    manifest.write_text(f'{{"revision":"{"a" * 40}"}}')
    assert main() == 0
    manifest.write_text('{"revision":null,"data":"private"}')
    assert main() == 1
    assert issue(manifest.name, 17, "demo")


@pytest.mark.parametrize(
    "path",
    [
        "config/positions.json",
        "config/nbs_archive.private.json",
        "examples/capture.html",
        "examples/capture.xml",
        "examples/weekly-report.xlsb",
        "examples/vendor-report.pdf",
        "config/custom.env",
        "frontend/dist-server/production.js",
        "frontend/dist-demo/assets/history.js",
        ".ssh/config",
        "nested/.netrc",
        "private.bundle",
        "deploy/launchd/job.plist",
        "deploy/README.md",
        "deploy/census_rollout_audit.py",
        "tests/private_regressions/test_census_rollout_audit.py",
        "docs/macro-continuity.md",
        "docs/provider-licensing-audit.md",
        "docs/sec-statement-history-recovery.md",
        "docs/fred-retirement.md",
        "CLAUDE.md",
        ".git/config",
    ],
)
def test_archive_rejects_operator_files(path):
    assert issue(path, 10, "archive")


def test_demo_excludes_data_and_private_client():
    assert issue("demo.html", 100, "demo") is None
    assert issue("demo-manifest.json", 100, "demo") is None
    for path in (
        "index.html",
        "maps/nga-land.json",
        "logs/api.log",
        "assets/history.csv",
    ):
        assert issue(path, 100, "demo")


@pytest.mark.parametrize(
    "contents",
    [
        b"SQLite format 3\0",
        b"PAR1",
        b"PK\x03\x04",
        b"DUCK".rjust(12, b"\0"),
        b"example = '" + b"ghp_" + b"A" * 36 + b"'",
    ],
)
def test_source_archive_checks_disguised_data_and_credentials(tmp_path, contents):
    path = tmp_path / "source.tar"
    with tarfile.open(path, "w") as archive:
        member = tarfile.TarInfo("backend/example.py")
        member.size = len(contents)
        archive.addfile(member, io.BytesIO(contents))
    [(name, size, regular, problem)] = tar_files(path)
    assert (name, size, regular) == ("backend/example.py", len(contents), True)
    assert problem


def test_docker_config_allowlist_matches_reviewed_source_files():
    from backend.common.paths import CHECKOUT
    from scripts.maintenance.check_distribution import REVIEWED, REVIEWED_CONFIG

    rules = (CHECKOUT / ".dockerignore").read_text().splitlines()
    assert "!/config/*.json" not in rules
    config_rules = {
        rule.removeprefix("!/") for rule in rules if rule.startswith("!/config/")
    }
    assert config_rules == REVIEWED_CONFIG | {
        path for path in REVIEWED if path.startswith("config/")
    }
    assert "COPY . ./" not in (CHECKOUT / "Dockerfile").read_text()


def test_retired_plugin_paths_are_blocked_without_a_manifest():
    for path in (
        "backend/collectors/ukmto/archive.py",
        "backend/markets/crypto/arbitrage/worker.py",
        "frontend/src/pages/UkmtoPage.tsx",
        "frontend/src/sections/crypto/ArbitragePage.tsx",
        "tests/test_crypto_arbitrage.py",
    ):
        for mode in ("archive", "staged"):
            assert issue(path, 100, mode) == "retired plugin implementation path"

    assert issue("backend/collectors/monitoring/notices.py", 100, "archive") is None
    assert (
        issue(
            "backend/storage/schema/physical/ukmto/0001_reports.retired", 64, "archive"
        )
        is None
    )
    assert (
        issue(
            "backend/storage/schema/arbitrage/results/0001_results.retired",
            64,
            "archive",
        )
        is None
    )


@pytest.mark.parametrize(
    "path",
    [
        "chart-engine/crates/chart-core/src/lib.rs",
        "frontend/src/charts/engine/controller/chart-controller.ts",
        "frontend/src/charts/views/OhlcvChart.tsx",
        "frontend/src/sections/market-depth/depthCanvas.ts",
        "frontend/src/chart_wasm_bg.wasm",
    ],
)
def test_source_rejects_local_chart_engines(path):
    assert issue(path, 10, "archive") == "use the published Charts engine"


def test_build_requires_exactly_one_charts_wasm(tmp_path, monkeypatch):
    for path in {"index.html"} | BUILD_NOTICES:
        output = tmp_path / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("fixture")
    assets = tmp_path / "assets"
    assets.mkdir()
    monkeypatch.setattr(sys, "argv", ["check_distribution", "--build", str(tmp_path)])
    assert main() == 1
    (assets / "chart_wasm_bg-from-npm.wasm").touch()
    assert main() == 0
    (assets / "chart_wasm_bg-duplicate.wasm").touch()
    assert main() == 1


def test_reports_private_names_and_home_folders(tmp_path, monkeypatch):
    terms = tmp_path / "terms.txt"
    terms.write_text("# private list\nacme[ _-]?letter\n")
    monkeypatch.setattr(check_distribution, "PRIVATE_TERMS", terms)
    check_distribution.private_terms.cache_clear()
    try:
        assert check_distribution.private_term("docs/a.md", b"The ACME Letter")
        assert check_distribution.private_term("backend/acme_letter.py", b"")
        assert not check_distribution.private_term("docs/a.md", b"private list")
        monkeypatch.setattr(check_distribution, "PRIVATE_TERMS", tmp_path / "absent")
        check_distribution.private_terms.cache_clear()
        assert not check_distribution.private_term("docs/a.md", b"The ACME Letter")
    finally:
        check_distribution.private_terms.cache_clear()
    home = b"/Us" + b"ers/somebody/project"
    assert content_issue("docs/a.md", home) == "private home folder"
    assert content_issue("docs/a.md", b"/Us" + b"ers/you/project") is None
