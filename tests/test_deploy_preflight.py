"""deploy/preflight.py: tracked environments, schema registry vs database, frontend imports/deps, dirty checkout."""

import io
import json
import shutil
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
import preflight  # noqa: E402


def git(repo, *args):
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, env=env
    ).stdout.decode()


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("pass\n")
        (self.repo / ".env.example").write_text("IBKR_HOST=\n")
        (self.repo / "docs").mkdir()
        os.symlink(
            "../app.py", self.repo / "docs" / "app.py"
        )  # an in-repo relative symlink is fine
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "clean")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, *paths):
        git(self.repo, "add", "-f", *paths)
        git(self.repo, "commit", "-qm", "change")

    def test_clean_revision_passes(self):
        self.assertEqual(preflight.problems(self.repo, "HEAD"), [])
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD"]), 0)

    def test_venv_symlink_is_rejected(self):
        os.symlink("/outside/production/.venv", self.repo / ".venv")
        self.commit(".venv")
        found = preflight.problems(self.repo, "HEAD")
        self.assertEqual(len(found), 1)
        self.assertIn(".venv: tracked symlink to a local environment", found[0])
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD"]), 1)
        # The previous revision is still deployable.
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD~1"]), 0)

    def test_venv_directory_contents_are_rejected(self):
        (self.repo / "venv" / "lib").mkdir(parents=True)
        (self.repo / "venv" / "pyvenv.cfg").write_text("home = /usr\n")
        (self.repo / "venv" / "lib" / "x.py").write_text("")
        self.commit("venv")
        found = preflight.problems(self.repo, "HEAD")
        self.assertEqual(len(found), 2)
        self.assertTrue(all("virtual environment" in f for f in found))

    def test_env_files_and_outside_symlinks_are_rejected(self):
        (self.repo / ".env").write_text("SECRET=1\n")
        os.symlink("/etc/hosts", self.repo / "hosts")
        os.symlink("../../elsewhere", self.repo / "docs" / "up")
        self.commit(".env", "hosts", "docs/up")
        found = "\n".join(preflight.problems(self.repo, "HEAD"))
        self.assertIn(".env: tracked local environment file", found)
        self.assertIn("hosts: tracked symlink pointing outside the repository", found)
        self.assertIn("docs/up: tracked symlink pointing outside the repository", found)
        self.assertFalse(
            any(
                f.startswith(".env.example")
                for f in preflight.problems(self.repo, "HEAD")
            )
        )

    def test_unknown_revision_is_a_usage_error(self):
        self.assertEqual(preflight.main(["--repo", str(self.repo), "no-such-rev"]), 2)

    def test_live_check_reports_a_self_referencing_venv(self):
        os.symlink(".venv", self.repo / ".venv")
        found = preflight.live_problems(self.repo)
        self.assertEqual(len(found), 1)
        self.assertIn(".venv", found[0])


STORE_TEMPLATE = """SCHEMA_VERSION = {version}
MIGRATIONS = [{migrations}]
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fake_node(directory, version):
    node = Path(directory) / "bin" / "node"
    write(node, f"#!/bin/sh\necho {version}\n")
    node.chmod(0o755)
    return str(node)


class GitRepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        write(self.repo / ".gitignore", ".venv\nnode_modules\n/data/\n/state/\n")
        self.node = fake_node(self.tmp.name, "v24.21.0")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, message="change"):
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", message)

    def evaluate(self, rev="HEAD", live=False):
        return preflight.evaluate(self.repo, rev, live, node=self.node)


class SchemaPreflightTests(GitRepoCase):
    """Check that the legacy schema version agrees with the migration registry."""

    def store(self, version, newest):
        migrations = ", ".join(
            f"({v}, 'migrations/{v:03d}.sql')" for v in range(2, newest + 1)
        )
        write(
            self.repo / "options" / "store.py",
            STORE_TEMPLATE.format(version=version, migrations=migrations),
        )
        for v in range(2, newest + 1):
            write(
                self.repo / "options" / "migrations" / f"{v:03d}.sql", f"-- step {v}\n"
            )

    def database(self, newest):
        path = self.repo / "data" / "options" / "options.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE schema_version(version INTEGER PRIMARY KEY)")
        db.executemany(
            "INSERT INTO schema_version VALUES (?)",
            [(v,) for v in range(1, newest + 1)],
        )
        db.commit()
        db.close()

    def test_consistent_registry_passes(self):
        self.store(16, 16)
        self.commit()
        self.database(16)
        errors, _warnings, details = self.evaluate()
        self.assertEqual(errors, [])
        self.assertEqual(details["schema"]["database_version"], 16)

    def test_migration_16_with_schema_version_15_is_rejected(self):
        self.store(15, 16)
        self.commit()
        self.database(15)
        errors, _warnings, _details = self.evaluate()
        self.assertEqual(len(errors), 1)
        self.assertIn(
            "SCHEMA_VERSION is 15 but the newest registered migration is 16", errors[0]
        )
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD"]), 1)

    def test_status_json_logs_only_a_final_database_read_failure(self):
        self.store(16, 16)
        self.commit()
        self.database(16)
        out = self.repo / "state" / "deploy_integrity.json"
        real, calls = sqlite3.connect, []

        def flaky(
            *args, **kwargs
        ):  # the 3.43.2 CANTOPEN race: fails for the first `failures` attempts
            calls.append(1)
            if len(calls) <= failures:
                raise sqlite3.OperationalError("unable to open database file")
            return real(*args, **kwargs)

        for failures, logged in ((2, False), (99, True)):
            calls.clear()
            stderr = io.StringIO()
            with (
                patch.object(preflight.sqlite3, "connect", flaky),
                patch.object(preflight.time, "sleep"),
                redirect_stderr(stderr),
            ):
                report = preflight.write_status(self.repo, out, node=self.node)
            self.assertEqual(report["schema_compatible"], not logged)
            if logged:
                self.assertEqual(len(calls), 4)
                self.assertEqual(stderr.getvalue().count("\n"), 1)
                self.assertIn(
                    "options database unreadable after retries", stderr.getvalue()
                )
                self.assertIn(
                    "OperationalError: unable to open database file", stderr.getvalue()
                )
            else:
                self.assertEqual(stderr.getvalue(), "")

    def test_untracked_migration_file_is_rejected(self):
        self.store(16, 16)
        (self.repo / ".gitignore").write_text(
            (self.repo / ".gitignore").read_text() + "016.sql\n"
        )
        self.commit()
        errors, _warnings, _details = self.evaluate()
        self.assertEqual(
            errors,
            [
                "options/store.py: migration 16 file options/migrations/016.sql is not tracked in HEAD"
            ],
        )

    def test_rollback_below_an_applied_migration_is_rejected(self):
        self.store(15, 15)
        self.commit("schema 15")
        self.store(16, 16)
        self.commit("schema 16")
        self.database(16)  # production applied 016
        self.assertEqual(self.evaluate("HEAD")[0], [])
        errors = self.evaluate("HEAD~1")[0]
        self.assertEqual(len(errors), 1)
        self.assertIn(
            "production options database is at schema 16 but HEAD~1 supports only 15",
            errors[0],
        )
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD~1"]), 1)

    def test_transient_unreadable_database_is_retried(self):
        path = Path(self.tmp.name) / "options.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(
            "CREATE TABLE schema_version(version INTEGER); INSERT INTO schema_version VALUES (15), (16);"
        )
        db.commit()
        db.close()
        real = sqlite3.connect
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise sqlite3.OperationalError("unable to open database file")
            return real(*args, **kwargs)

        with patch.object(preflight.sqlite3, "connect", flaky):
            self.assertEqual(preflight.database_versions(path, pause=0), [15, 16])
        calls.clear()
        with patch.object(
            preflight.sqlite3,
            "connect",
            lambda *a, **k: (
                calls.append(1),
                (_ for _ in ()).throw(
                    sqlite3.OperationalError("unable to open database file")
                ),
            )[1],
        ):
            with self.assertRaises(sqlite3.OperationalError):
                preflight.database_versions(path, attempts=3, pause=0)
        self.assertEqual(len(calls), 3)

    def test_no_database_yet_is_fine(self):
        self.store(16, 16)
        self.commit()
        errors, _warnings, details = self.evaluate()
        self.assertEqual(errors, [])
        self.assertIsNone(details["schema"]["database_version"])


class StoragePreflightTests(GitRepoCase):
    """Storage databases (DuckDB + system.sqlite): REV must know every migration applied in the live databases."""

    STEP1 = "CREATE TABLE preflight_probe (id BIGINT);\n"
    STEP2 = "ALTER TABLE preflight_probe ADD COLUMN note VARCHAR;\n"

    def schema(self, *steps):
        base = self.repo / "storage" / "schema"
        for path in (ROOT / "storage" / "schema" / "_core").glob("*.sql"):
            write(base / "_core" / path.name, path.read_text())
        for version, sql in enumerate(steps, 1):
            write(
                base / "positioning" / "probe" / f"{version:04d}_step{version}.sql", sql
            )

    def live_database(self):
        """Production stand-in: the tmp root's positioning database, migrated with the working tree's schema."""
        import backend.storage as storage

        st = storage.for_root(
            self.repo,
            schema_dir=self.repo / "storage" / "schema",
            overrides={"lock_timeout": 20.0},
        )
        st.database("positioning").migrate()
        st.release()  # production is another process: it holds no lease on our behalf
        return st.database("positioning").path

    def test_code_only_preflight_skips_storage_reads_for_a_forward_deploy(self):
        self.schema(self.STEP1)
        self.commit("storage step 1")
        baseline = git(self.repo, "rev-parse", "HEAD").strip()
        write(self.repo / "app.py", "pass\n")
        self.commit("application update")
        with patch.object(
            preflight,
            "storage_schema_report",
            side_effect=AssertionError("storage read"),
        ):
            errors, _, _ = preflight.evaluate(
                self.repo, "HEAD", False, node=self.node, storage_baseline=baseline
            )
        self.assertEqual(errors, [])
        self.assertIn(
            "not a forward deployment",
            preflight.unchanged_storage(self.repo, baseline, baseline, False),
        )
        self.schema(self.STEP1, self.STEP2)
        self.commit("storage step 2")
        self.assertIn(
            "changes storage code",
            preflight.unchanged_storage(self.repo, baseline, "HEAD", False),
        )

    def test_no_storage_database_is_compatible_and_nothing_is_created(self):
        self.schema(self.STEP1)
        self.commit()
        errors, _warnings, details = self.evaluate()
        self.assertEqual(errors, [])
        self.assertEqual(details["storage_schema"]["databases"], {})
        self.assertFalse((self.repo / "data" / "db").exists())

    def test_rollback_below_an_applied_storage_migration_is_rejected(self):
        self.schema(self.STEP1)
        self.commit("storage step 1")
        self.schema(self.STEP1, self.STEP2)
        self.commit("storage step 2")
        path = self.live_database()  # production applied positioning/probe 0002
        self.assertEqual(
            path, (self.repo / "data" / "db" / "positioning.duckdb").resolve()
        )
        before = path.stat().st_mtime_ns
        errors, _warnings, details = self.evaluate("HEAD")
        self.assertEqual(errors, [])
        self.assertEqual(
            details["storage_schema"]["databases"]["positioning"]["pending"], 0
        )
        errors = self.evaluate("HEAD~1")[0]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("storage database positioning", errors[0])
        self.assertIn(
            "applied migration probe/0002_step2 is unknown to this code", errors[0]
        )
        self.assertEqual(preflight.main(["--repo", str(self.repo), "HEAD~1"]), 1)
        self.assertEqual(
            path.stat().st_mtime_ns, before
        )  # read-only: nothing written or migrated
        # Only positioning exists: no other database file is created by the check.
        self.assertEqual(
            sorted(p.name for p in path.parent.glob("*.duckdb")), ["positioning.duckdb"]
        )

    def test_migrations_can_move_between_package_layouts_without_changing_identity(
        self,
    ):
        self.schema(self.STEP1)
        self.commit("original storage layout")
        self.live_database()
        moved = self.repo / "backend/storage"
        moved.parent.mkdir()
        (self.repo / "storage").rename(moved)
        self.commit("move the schema with its package")
        errors, _, details = self.evaluate()
        self.assertEqual(errors, [])
        self.assertEqual(
            details["storage_schema"]["databases"]["positioning"],
            {
                "engine": "duckdb",
                "path": str((self.repo / "data/db/positioning.duckdb").resolve()),
                "applied": 1,
                "pending": 0,
                "problems": [],
            },
        )

    def test_changed_migration_and_pre_storage_revision_are_rejected(self):
        write(self.repo / "app.py", "pass\n")
        self.commit("before the storage layer")
        self.schema(self.STEP1)
        self.commit("storage step 1")
        self.live_database()
        self.schema(self.STEP1.replace("id", "pk"))
        self.commit("edited a released migration")
        errors = self.evaluate("HEAD")[0]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("changed after it was applied", errors[0])
        errors = self.evaluate("HEAD~2")[0]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("has no storage/schema", errors[0])

    def test_status_json_reports_busy_database_as_unchecked(self):
        self.schema(self.STEP1)
        self.commit()
        self.live_database()
        import backend.storage as storage

        st = storage.for_root(
            self.repo,
            schema_dir=self.repo / "storage" / "schema",
            overrides={"lock_timeout": 20.0},
        )
        out = self.repo / "state" / "deploy_integrity.json"
        with (
            patch.object(preflight, "STATUS_STORAGE_LOCK_TIMEOUT", 0.2),
            st.write("positioning"),
        ):
            report = preflight.write_status(self.repo, out, node=self.node)
        self.assertEqual(report["storage_busy"], ["positioning"])
        self.assertTrue(report["schema_compatible"])
        report = preflight.write_status(self.repo, out, node=self.node)
        self.assertEqual(
            report["storage_schema"], {"positioning": {"applied": 1, "pending": 0}}
        )


class FrontendPreflightTests(GitRepoCase):
    def setUp(self):
        super().setUp()
        front = self.repo / "frontend"
        package = {
            "name": "x",
            "dependencies": {"react": "^19.1.1"},
            "devDependencies": {"vite": "^7.1.3"},
        }
        write(front / "package.json", json.dumps(package))
        lock = {
            "packages": {
                "": {
                    "dependencies": package["dependencies"],
                    "devDependencies": package["devDependencies"],
                },
                "node_modules/react": {"version": "19.1.1"},
                "node_modules/vite": {"version": "7.1.3", "dev": True},
                "node_modules/@rollup/rollup-linux-x64-gnu": {
                    "version": "4.0.0",
                    "optional": True,
                },
            }
        }
        write(front / "package-lock.json", json.dumps(lock))
        write(
            front / "node_modules" / "react" / "package.json",
            json.dumps({"version": "19.1.1"}),
        )
        write(
            front / "node_modules" / "vite" / "package.json",
            json.dumps(
                {"version": "7.1.3", "engines": {"node": "^20.19.0 || >=22.12.0"}}
            ),
        )
        write(
            front / "vite.config.ts",
            "import { defineConfig } from 'vite'\nimport { join } from 'node:path'\n"
            "import {\n  loadA,\n  type A\n} from './server/a'\n",
        )
        write(
            front / "server" / "a.ts",
            "import { readFileSync } from 'fs'\nexport type A = 1\nexport const loadA = 1\n",
        )
        write(
            front / "src" / "main.tsx",
            "import React from 'react'\nimport './index.css'\n"
            "const page = () => import('./Page')\n",
        )
        write(front / "src" / "index.css", "body {}\n")
        write(front / "src" / "Page.tsx", "export default 1\n")
        self.commit("frontend")

    def test_clean_frontend_passes(self):
        self.assertEqual(self.evaluate()[0], [])

    def test_config_importing_an_untracked_server_module_is_rejected(self):
        # The 2026-11-16 live tree: vite.config.ts imported ./server/weeklyPrice, which existed only untracked.
        config = self.repo / "frontend" / "vite.config.ts"
        config.write_text(
            config.read_text()
            + "import { loadWeeklyPrice } from './server/weeklyPrice'\n"
        )
        self.commit()
        write(
            self.repo / "frontend" / "server" / "weeklyPrice.ts",
            "export const loadWeeklyPrice = 1\n",
        )
        errors = self.evaluate()[0]
        self.assertEqual(
            errors,
            [
                "frontend/vite.config.ts: imports ./server/weeklyPrice, which is not a file tracked in HEAD"
            ],
        )

    def test_untracked_dependency_of_shared_module_is_rejected(self):
        write(
            self.repo / "frontend" / "shared" / "boundary.ts",
            "export { value } from './missing'\n",
        )
        self.commit()
        self.assertEqual(
            self.evaluate()[0],
            [
                "frontend/shared/boundary.ts: imports ./missing, which is not a file tracked in HEAD"
            ],
        )

    def test_undeclared_package_is_rejected(self):
        write(
            self.repo / "frontend" / "server" / "b.ts",
            "export { format } from 'date-fns/format'\n",
        )
        self.commit()
        self.assertEqual(
            self.evaluate()[0],
            [
                "frontend/server/b.ts: imports date-fns/format, but date-fns is not in frontend/package.json"
            ],
        )

    def test_package_missing_or_at_another_version_is_rejected(self):
        write(
            self.repo / "frontend" / "node_modules" / "react" / "package.json",
            json.dumps({"version": "19.0.0"}),
        )
        errors = self.evaluate()[0]
        self.assertEqual(len(errors), 1)
        self.assertIn("react 19.0.0 installed, 19.1.1 locked", errors[0])
        (self.repo / "frontend" / "node_modules" / "react" / "package.json").unlink()
        self.assertIn("react (not installed)", self.evaluate()[0][0])

    def test_staged_dependencies_are_checked_against_candidate_manifests(self):
        front = self.repo / "frontend"
        stage = Path(self.tmp.name) / "staged-frontend"
        shutil.copytree(front, stage)
        (front / "node_modules" / "react" / "package.json").unlink()

        def evaluate(staged=None):
            return preflight.evaluate(
                self.repo, "HEAD", False, node=self.node, staged_frontend=staged
            )[0]

        self.assertIn("react (not installed)", evaluate()[0])
        self.assertEqual(evaluate(stage), [])
        write(stage / "package-lock.json", "{}")
        self.assertIn("staged manifest does not match HEAD", evaluate(stage)[0])
        with self.assertRaisesRegex(ValueError, "live checks require"):
            preflight.evaluate(
                self.repo, "HEAD", True, node=self.node, staged_frontend=stage
            )

    def test_lockfile_out_of_date_with_package_json_is_rejected(self):
        package = json.loads((self.repo / "frontend" / "package.json").read_text())
        package["dependencies"]["papaparse"] = "^5.5.3"
        (self.repo / "frontend" / "package.json").write_text(json.dumps(package))
        self.commit()
        self.assertIn(
            "package-lock.json does not match package.json", self.evaluate()[0][0]
        )

    def test_node_runtime_must_satisfy_engines_and_builtin_modules(self):
        self.node = fake_node(Path(self.tmp.name) / "old", "v18.20.0")
        self.assertIn(
            "does not satisfy ^20.19.0 || >=22.12.0 required by the installed vite",
            self.evaluate()[0][0],
        )
        write(
            self.repo / "frontend" / "server" / "db.ts",
            "import { DatabaseSync } from 'node:sqlite'\n",
        )
        self.commit()
        self.node = fake_node(Path(self.tmp.name) / "mid", "v22.12.0")
        errors = self.evaluate()[0]
        self.assertEqual(len(errors), 1)
        self.assertIn("node:sqlite (imported by frontend/server/db.ts)", errors[0])
        self.node = fake_node(Path(self.tmp.name) / "new", "v24.21.0")
        self.assertEqual(self.evaluate()[0], [])

    def test_missing_node_is_rejected(self):
        self.node = str(Path(self.tmp.name) / "no-node")
        self.assertIn("does not run", self.evaluate()[0][0])

    def test_semver_subset(self):
        for version, spec, expected in [
            ("v24.21.0", "^20.19.0 || >=22.12.0", True),
            ("v22.1.0", "^20.19.0 || >=22.12.0", False),
            ("20.19.5", "^20.19.0", True),
            ("21.0.0", "^20.19.0", False),
            ("1.2.9", "~1.2.0", True),
            ("1.3.0", "~1.2.0", False),
            ("0.2.5", "^0.2.3", True),
            ("0.3.0", "^0.2.3", False),
            ("5.0.0", ">=4 <6", True),
            ("6.0.0", ">=4 <6", False),
            ("3.1.0", "3.x", True),
            ("1.0.0", "*", True),
        ]:
            self.assertEqual(
                preflight.satisfies(version, spec), expected, (version, spec)
            )


class CheckoutPreflightTests(GitRepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo / "app.py", "pass\n")
        write(self.repo / "README.md", "x\n")
        self.commit("clean")
        (self.repo / ".venv" / "bin").mkdir(
            parents=True
        )  # a working interpreter, ignored like production's
        os.symlink(sys.executable, self.repo / ".venv" / "bin" / "python")

    def test_clean_checkout_on_main_passes(self):
        errors, warnings, details = self.evaluate(live=True)
        self.assertEqual((errors, warnings), ([], []))
        self.assertEqual(details["checkout"]["branch"], "main")
        self.assertEqual(preflight.main(["--repo", str(self.repo), "--live"]), 0)

    def test_modified_tracked_file_blocks(self):
        (self.repo / "app.py").write_text("raise SystemExit\n")
        errors = self.evaluate(live=True)[0]
        self.assertEqual(len(errors), 1)
        self.assertIn(
            "uncommitted changes to tracked files in the production checkout", errors[0]
        )
        self.assertIn("M app.py", errors[0])
        self.assertEqual(preflight.main(["--repo", str(self.repo), "--live"]), 1)
        # Without --live (checking a revision before switching to it) the working tree is not inspected.
        self.assertEqual(self.evaluate(live=False)[0], [])

    def test_staged_rename_blocks(self):
        git(self.repo, "mv", "app.py", "main.py")
        errors = self.evaluate(live=True)[0]
        self.assertIn("R main.py", errors[0])

    def test_untracked_source_blocks_and_other_files_warn(self):
        write(
            self.repo / "options" / "migrations" / "016_futures_intraday.sql",
            "CREATE TABLE t(x);\n",
        )
        write(self.repo / "frontend" / "server" / "weeklyPrice.ts", "export {}\n")
        write(self.repo / "notes.md", "x\n")
        write(self.repo / "data" / "big.csv", "ignored\n")
        errors, warnings, _details = self.evaluate(live=True)
        self.assertEqual(len(errors), 1)
        self.assertIn("frontend/server/weeklyPrice.ts", errors[0])
        self.assertIn("options/migrations/016_futures_intraday.sql", errors[0])
        self.assertEqual(
            warnings, ["untracked files in the production checkout: notes.md"]
        )

    def test_branch_and_nested_worktree_warn_only(self):
        git(self.repo, "checkout", "-q", "--detach")
        git(
            self.repo,
            "worktree",
            "add",
            "-q",
            "--detach",
            str(self.repo / "base"),
            "HEAD",
        )
        errors, warnings, _details = self.evaluate(live=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("detached HEAD" in w for w in warnings), warnings)
        self.assertIn(
            "nested checkouts/worktrees inside the production checkout: base/", warnings
        )

    def test_status_json_reports_dirty_tree_without_failing(self):
        (self.repo / "app.py").write_text("raise SystemExit\n")
        out = self.repo / "state" / "deploy_integrity.json"
        report = preflight.write_status(self.repo, out, node=self.node)
        self.assertEqual(json.loads(out.read_text()), report)
        self.assertTrue(report["dirty"])
        self.assertEqual(report["branch"], "main")
        self.assertEqual(report["head"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertTrue(report["schema_compatible"])
        self.assertIn("uncommitted changes", report["errors"][0])
        self.assertEqual(
            preflight.main(["--repo", str(self.repo), "--status-json", str(out)]), 0
        )

    def test_status_json_survives_a_broken_repository(self):
        out = Path(self.tmp.name) / "integrity.json"
        report = preflight.write_status(
            Path(self.tmp.name) / "not-a-repo", out, node=self.node
        )
        self.assertIn("integrity check failed", report["errors"][0])
        self.assertFalse(report["schema_compatible"])

    def test_a_hung_git_is_bounded_and_reported(self):
        # The watchdog must never block on git: a timeout becomes a finding (status-json) or a usage error (main).
        fake = Path(self.tmp.name) / "hung-git"
        fake.mkdir()
        write(fake / "git", "#!/bin/sh\nexec sleep 30\n")
        (fake / "git").chmod(0o755)
        out = Path(self.tmp.name) / "integrity.json"
        env = dict(preflight.GIT_ENV, PATH=f"{fake}:{os.environ['PATH']}")
        with (
            patch.object(preflight, "GIT_ENV", env),
            patch.object(preflight, "GIT_TIMEOUT", 1),
        ):
            report = preflight.write_status(self.repo, out, node=self.node)
            self.assertIn("integrity check failed", report["errors"][0])
            self.assertIn("timed out", report["errors"][0])
            self.assertEqual(preflight.main(["--repo", str(self.repo), "--live"]), 2)


if __name__ == "__main__":
    unittest.main()
