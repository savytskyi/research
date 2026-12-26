"""Versioned, checksummed schema migrations per database.

Layout: ``storage/schema/<database>/<component>/NNNN_<name>.sql``. A database hosts one or more components
(``research`` holds market_signals, trading_signals, ...); each component's steps are numbered independently, so
modules sharing a database never collide on version numbers. ``storage/schema/_core/`` is applied to every DuckDB
database first (ingest checkpoints, dataset registry).

Rules enforced here:

* every step runs in its own transaction together with its ``_schema_migrations`` row: it commits completely or
  not at all, and a crash between steps resumes at the first missing step;
* an applied step whose file changed (checksum) is refused: never edit a released migration, add a new one;
* a released step can be reissued with other identifiers only together with ``NNNN_<name>.replaces``, which lists the
  SHA-256 of every file it replaces. Databases keep their recorded component and checksum and count as migrated;
* a database that has a step this code does not know (newer code wrote it) is refused: the code was rolled back
  below the database's schema (deploy/README.md, *Schema-compatible rollback*).
"""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
CORE = "_core"
_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    component: str
    version: int
    name: str
    path: Path

    @property
    def retired(self):
        return self.path.suffix == ".retired"

    @property
    def sql(self):
        if self.retired:
            raise MigrationError("Retired migrations cannot execute")
        return self.path.read_text(encoding="utf-8")

    @property
    def replaces(self):
        """Checksums of the released files this step stands for, besides its own."""
        path = self.path.with_suffix(".replaces")
        return path.read_text(encoding="ascii").split() if path.exists() else []

    @property
    def checksum(self):
        if self.retired:
            return self.path.read_text(encoding="ascii").strip()
        return hashlib.sha256(self.path.read_bytes()).hexdigest()


def _component_steps(component, directory):
    steps = []
    for path in sorted(
        p for p in Path(directory).iterdir() if p.suffix in {".sql", ".retired"}
    ):
        match = _FILE.match(path.with_suffix(".sql").name)
        if not match:
            raise MigrationError(
                f"{path}: migration files are named NNNN_lower_snake.sql"
            )
        step = Step(component, int(match.group(1)), match.group(2), path)
        if step.retired and not re.fullmatch(r"[a-f0-9]{64}", step.checksum):
            raise MigrationError(
                f"{path}: retired migration needs its original SHA-256"
            )
        if any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in step.replaces):
            raise MigrationError(f"{path}: replaced files are listed by SHA-256")
        steps.append(step)
    versions = [s.version for s in steps]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"{directory}: duplicate migration version")
    if versions and versions != list(range(1, len(versions) + 1)):
        raise MigrationError(
            f"{directory}: versions must be 1..N without gaps, found {versions}"
        )
    if any(step.retired for step in steps) and not all(step.retired for step in steps):
        raise MigrationError(
            f"{directory}: retire a component's complete migration sequence"
        )
    return steps


def steps_for(database, engine, schema_dir=SCHEMA_DIR):
    """All known steps for ``database`` in application order (core first, then components alphabetically)."""
    schema_dir = Path(schema_dir)
    steps = []
    if engine == "duckdb" and (schema_dir / CORE).is_dir():
        steps += _component_steps(CORE, schema_dir / CORE)
    base = schema_dir / database
    if base.is_dir():
        for component in sorted(
            p
            for p in base.iterdir()
            if p.is_dir() and not p.name.startswith((".", "_"))
        ):
            steps += _component_steps(component.name, component)
    return steps


BOOKKEEPING = """CREATE TABLE IF NOT EXISTS _schema_migrations (
    component VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    name VARCHAR NOT NULL,
    checksum VARCHAR NOT NULL,
    applied_at VARCHAR NOT NULL,
    PRIMARY KEY (component, version)
)"""


def applied(con):
    try:
        rows = con.execute(
            "SELECT component, version, name, checksum FROM _schema_migrations"
        ).fetchall()
    except Exception as exc:  # table missing: nothing applied (duckdb CatalogException / sqlite OperationalError)
        if "no such table" in str(exc).lower() or "does not exist" in str(exc).lower():
            return {}
        raise
    return {(r[0], int(r[1])): (r[2], r[3]) for r in rows}


def replaced(steps, done):
    """{applied key: step} for steps applied from a file that has since been reissued or moved to another component."""
    known = {(s.component, s.version): s for s in steps}
    checksums = {
        checksum: s
        for s in steps
        for checksum in (*s.replaces, *([s.checksum] if s.retired else []))
    }
    return {
        key: checksums[checksum]
        for key, (_, checksum) in done.items()
        if checksum in checksums
        and (key not in known or known[key].checksum != checksum)
    }


def check(steps, done):
    """Problems that forbid using the database with this code; [] when compatible."""
    known = {(s.component, s.version): s for s in steps}
    reissued = replaced(steps, done)
    problems = []
    for key, (name, checksum) in sorted(done.items()):
        if key in reissued:
            continue
        step = known.get(key)
        if step is None:
            problems.append(
                f"applied migration {key[0]}/{key[1]:04d}_{name} is unknown to this code "
                "(database is newer than the code; do not roll back below its schema)"
            )
        elif step.checksum != checksum or (step.retired and step.name != name):
            problems.append(
                f"migration {step.component}/{step.path.name} changed after it was applied"
            )
    return problems


def pending(steps, done):
    present = done.keys() | {
        (s.component, s.version) for s in replaced(steps, done).values()
    }
    return [
        s for s in steps if not s.retired and (s.component, s.version) not in present
    ]


def table_renames(steps, done, tables):
    """[(old, new)] for tables named after a recorded component whose steps now belong to another component.

    Such steps name their tables ``<component>_*``. Pending steps expect the current prefix."""
    prefixes = {
        f"{key[0]}_": f"{step.component}_"
        for key, step in replaced(steps, done).items()
        if key[0] != step.component and not step.retired
    }
    return [
        (table, new + table.removeprefix(old))
        for old, new in sorted(prefixes.items())
        for table in sorted(tables)
        if table.startswith(old)
    ]


def split_statements(sql):
    """Split a migration script on top-level semicolons (no procedural bodies are used in these schemas)."""
    out, buf, quote = [], [], None
    i = 0
    while i < len(sql):
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
            continue
        elif ch == "/" and sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise ValueError("Unterminated SQL block comment")
            buf.append(" ")
            i = end + 2
            continue
        elif ch == ";":
            statement = "".join(buf).strip()
            if statement:
                out.append(statement)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out
