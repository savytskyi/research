"""The options / IBKR schema guard (storage.migrations, deploy/README.md "Schema-compatible rollback").

options.duckdb and ibkr.duckdb are versioned per component by storage/schema/<database>/<component>/NNNN_*.sql; the
former SCHEMA_VERSION / MIGRATIONS registry of options/store.py is gone, and with it the 2026-11-16 failure mode
(migration 016 registered while SCHEMA_VERSION stayed 15): a step is applied iff its file exists, exactly once.
What remains to guard, reproduced here on temporary roots with a copied schema directory:
  * code rolled back below the database's schema (an applied step unknown to the code) is refused before any job
    touches the data, and the database is left unchanged;
  * an applied step whose file was edited afterwards is refused;
  * a failing step rolls back together with its bookkeeping row and is applied once when fixed.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import backend.storage as storage
from backend.storage import SchemaError, Storage, migrations
from backend.markets.options import storage_map
from backend.markets.options.store import OptionsStore

SHIPPED = migrations.SCHEMA_DIR
NEWER_SQL = "CREATE TABLE futures_probe (con_id BIGINT PRIMARY KEY);\n"


def tables(st, database):
    with st.read(database) as con:
        return {
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }


def applied(st, database):
    with st.read(database) as con:
        return sorted(
            (r[0], r[1])
            for r in con.execute(
                "SELECT component, version FROM _schema_migrations"
            ).fetchall()
        )


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "root"
        self.root.mkdir()
        self.schema = base / "schema"
        for name in ("_core", "options", "ibkr"):
            shutil.copytree(SHIPPED / name, self.schema / name)
        self.settings = storage.for_root(self.root).settings

    def next_step(self, database, component, name):
        versions = [
            step.version
            for step in migrations.steps_for(database, "duckdb", self.schema)
            if step.component == component
        ]
        version = max(versions) + 1
        return version, self.schema / database / component / f"{version:04d}_{name}.sql"

    def code(self):
        """A fresh Storage reading the (possibly edited) schema directory, as a newly deployed process would."""
        return Storage(self.settings, schema_dir=self.schema)


class ShippedSchemaTests(unittest.TestCase):
    def test_components_and_steps_are_well_formed(self):
        options = migrations.steps_for("options", "duckdb")
        ibkr = migrations.steps_for("ibkr", "duckdb")
        self.assertEqual(
            {s.component for s in options} - {migrations.CORE},
            {"analytics", "capture", "ibkr_ingest", "portfolio", "volatility_history"},
        )
        self.assertEqual({s.component for s in ibkr} - {migrations.CORE}, {"futures"})

    def test_every_mapped_table_exists_in_its_database_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OptionsStore(root=tmp)
            in_options, in_ibkr = (
                tables(store.storage, "options"),
                tables(store.storage, "ibkr"),
            )
            self.assertLessEqual(set(storage_map.OPTIONS_TABLES), in_options)
            self.assertLessEqual(set(storage_map.IBKR_TABLES), in_ibkr)
            self.assertEqual(
                (set(storage_map.IBKR_TABLES) - set(storage_map.SHARED_TABLES))
                & in_options,
                set(),
            )
            self.assertEqual(
                (set(storage_map.OPTIONS_TABLES) - set(storage_map.SHARED_TABLES))
                & in_ibkr,
                set(),
            )
            self.assertEqual(storage_map.database_of("futures_daily_bars"), "ibkr")
            self.assertEqual(storage_map.database_of("option_observations"), "options")
            self.assertEqual(
                storage_map.databases_of("futures_contracts"), ("options", "ibkr")
            )

    def test_store_module_no_longer_declares_a_legacy_registry(self):
        """deploy/preflight.py skips its legacy SCHEMA_VERSION/MIGRATIONS check for a store.py declaring neither."""
        import ast
        import backend.markets.options.store as module

        names = {
            t.id
            for node in ast.parse(Path(module.__file__).read_text()).body
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(t, ast.Name)
        }
        self.assertFalse({"SCHEMA_VERSION", "MIGRATIONS"} & names)


class RollbackCompatibilityTests(Case):
    """Rolling code back below an applied step cannot open the database (deploy/preflight.py rejects it first)."""

    def test_older_code_refuses_a_newer_database_without_changing_it(self):
        version, newer = self.next_step("ibkr", "futures", "futures_probe")
        newer.write_text(NEWER_SQL)
        OptionsStore(storage_obj=self.code())  # the newer code migrates the database
        newer.unlink()  # roll the code back
        for _ in range(2):  # every later open refuses too, before touching data
            with self.assertRaises(SchemaError) as caught:
                OptionsStore(storage_obj=self.code())
            self.assertIn("unknown to this code", str(caught.exception))
        newer.write_text(
            NEWER_SQL
        )  # the database itself was never changed by the refused opens
        current = self.code()
        self.assertIn(("futures", version), applied(current, "ibkr"))
        self.assertIn("futures_probe", tables(current, "ibkr"))
        self.assertNotIn(("futures", version), applied(current, "options"))

    def test_options_database_is_guarded_independently(self):
        OptionsStore(storage_obj=self.code())
        _, newer = self.next_step("options", "capture", "capture_probe")
        newer.write_text("CREATE TABLE capture_probe (id BIGINT);\n")
        OptionsStore(storage_obj=self.code())
        newer.unlink()
        with self.assertRaises(SchemaError) as caught:
            OptionsStore(storage_obj=self.code())
        self.assertIn("options", str(caught.exception))


class EditedStepTests(Case):
    def test_changed_applied_step_is_refused(self):
        OptionsStore(storage_obj=self.code())
        released = self.schema / "ibkr/futures/0001_futures.sql"
        released.write_text(released.read_text() + "\n-- edited after release\n")
        with self.assertRaises(SchemaError) as caught:
            OptionsStore(storage_obj=self.code())
        self.assertIn("changed after it was applied", str(caught.exception))


class FailedStepTests(Case):
    def test_failed_step_rolls_back_with_its_row_and_applies_once_when_fixed(self):
        OptionsStore(storage_obj=self.code())
        before = applied(self.code(), "ibkr")
        version, step = self.next_step("ibkr", "futures", "futures_probe")
        step.write_text(
            "CREATE TABLE futures_probe (con_id BIGINT);\nSELECT * FROM no_such_table;\n"
        )
        with self.assertRaises(SchemaError):
            OptionsStore(storage_obj=self.code())
        current = Storage(
            self.settings, schema_dir=SHIPPED
        )  # the released code still opens it
        self.assertEqual(applied(current, "ibkr"), before)
        self.assertNotIn("futures_probe", tables(current, "ibkr"))
        step.write_text(NEWER_SQL)
        OptionsStore(storage_obj=self.code())
        OptionsStore(storage_obj=self.code())
        fixed = self.code()
        self.assertEqual(
            applied(fixed, "ibkr"), sorted([*before, ("futures", version)])
        )
        self.assertIn("futures_probe", tables(fixed, "ibkr"))


if __name__ == "__main__":
    unittest.main()
