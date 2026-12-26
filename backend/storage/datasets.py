"""Tabular datasets: the collectors' former primary CSV files, stored as typed rows in DuckDB.

Collectors keep calling ``lib.common.atomic_write_csv(df, path)``; readers call ``read_csv_if_exists(path)`` /
``read_dataset_csv(path, **kwargs)``. When ``path`` lies under a configured ``path_routes`` prefix (``data/clean/``,
``data/derived/`` ...) the frame is a *dataset* in the database its source routes to; other paths stay files.

Storage model
-------------
* **Typed columns.** Each column gets a native type from the frame: BIGINT, DOUBLE, DECIMAL(18,s), BOOLEAN, DATE,
  TIMESTAMP, TIMESTAMPTZ or VARCHAR. Text columns are typed only when that is lossless: ISO dates become DATE,
  canonical integers BIGINT, decimals with one scale DECIMAL (``12.50`` stays ``12.50``), ISO timestamps
  TIMESTAMP(TZ) with their text format recorded; identifiers such as ``0012`` stay VARCHAR. Missing values are
  NULL.
* **Shared tables.** Datasets with compatible structure share one table (``config/storage.json`` ->
  ``dataset_tables``: all JODI files, all EIA series files, the GACC files, every FRED series ...). Rows carry
  ``_dataset``; the registry ``_datasets`` holds each dataset's own column list and types, and a view per dataset
  (``_datasets.view_name``) exposes its rows with their own names and types for native SQL.
* **Incremental writes.** A write receives the complete current frame (the collectors' contract) but changes only
  what differs: the stored rows and the new frame are matched as multisets in SQL (hash + exact NULL-safe
  comparison), unmatched stored rows are deleted and unmatched new rows inserted, in one transaction. Appending
  a week to a 30-year history inserts one row; an identical frame is detected by fingerprint and writes nothing.
  Row order is kept (``_ord``; new rows get positions between their neighbours).
* **Editions.** ``.../versions/<id>/<name>.csv`` (immutable fast-source generations) are editions of dataset
  ``<name>``: each row is stored once with the interval ``[_valid_from, _valid_to)`` of edition sequence numbers it
  belongs to, so a generation repeating 99% of the previous one stores only the changed rows.

Reading
-------
``read(storage, dataset, **read_csv_kwargs)`` returns what ``pd.read_csv`` of the former file returned (same
column order, inference, NA handling; ``dtype``, ``keep_default_na``, ``usecols``, ``chunksize``, ``nrows``,
``parse_dates`` honoured), straight from the typed columns: no CSV text is rendered or parsed. ``sql(...)`` gives
the native relation for SQL filtering, aggregation and joins. ``read_text``/``digest`` give a canonical,
deterministic CSV rendering and its SHA-256 (for generation manifests; the digest is cached per revision).

CSV exports at the legacy path are optional (``SR_STORAGE_EXPORTS=1``, default off), derived and never read back.
"""

from dataclasses import dataclass
import fnmatch
import hashlib
import io
import itertools
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from . import metrics
from .engine import StorageError, one, utc_now
from .registry import registry_exists

TABLE_PREFIX = "ds_"
VIEW_PREFIX = "v_"
EDITION_DIR = "versions"
META_COLUMNS = ("_dataset", "_valid_from", "_valid_to", "_ord")
_INT = re.compile(r"0|-?[1-9][0-9]{0,17}")  # canonical: no '-0', no leading zeros
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)\.([0-9]+)")
_TIMESTAMPS = (  # (pattern, DuckDB type, strftime format: the exact text form, kept to render it back)
    (
        re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00"),
        "TIMESTAMPTZ",
        "%Y-%m-%dT%H:%M:%S+00:00",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"),
        "TIMESTAMPTZ",
        "%Y-%m-%dT%H:%M:%SZ",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00"),
        "TIMESTAMPTZ",
        "%Y-%m-%dT%H:%M:%S.%f+00:00",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z"),
        "TIMESTAMPTZ",
        "%Y-%m-%dT%H:%M:%S.%fZ",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\+00:00"),
        "TIMESTAMPTZ",
        "%Y-%m-%d %H:%M:%S+00:00",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"),
        "TIMESTAMP",
        "%Y-%m-%dT%H:%M:%S",
    ),
    (
        re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"),
        "TIMESTAMP",
        "%Y-%m-%d %H:%M:%S",
    ),
)
PANDAS_FORMAT = "pandas"  # timestamps from datetime64 columns: rendered like DataFrame.to_csv rendered them
# pd.read_csv's default missing-value strings (keep_default_na=True)
_NA_STRINGS = frozenset(
    [
        "",
        "#N/A",
        "#N/A N/A",
        "#NA",
        "-1.#IND",
        "-1.#QNAN",
        "-NaN",
        "-nan",
        "1.#IND",
        "1.#QNAN",
        "<NA>",
        "N/A",
        "NA",
        "NULL",
        "NaN",
        "None",
        "n/a",
        "nan",
        "null",
    ]
)
_NA_TOKENS = pa.array(sorted(_NA_STRINGS - {""}), pa.string())
_SAMPLE = 2000
_stage_ids = itertools.count()


@dataclass(frozen=True)
class Ref:
    """Where a dataset path lives: dataset id, edition (None for snapshots) and the root-relative path."""

    dataset: str
    edition: object
    rel: str


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def _lit(value):
    return "'" + str(value).replace("'", "''") + "'"


def _rel(storage, path):
    """Root-relative posix path, or None. Symlinked prefixes (macOS /var -> /private/var) are resolved too."""
    raw = os.fspath(path)
    for candidate in (os.path.abspath(raw), os.path.realpath(raw)):
        try:
            return PurePosixPath(Path(candidate).relative_to(storage.root)).as_posix()
        except ValueError:
            continue
    return None


def ref_for_path(storage, path):
    """Ref for a root-relative or absolute CSV path managed as a dataset, else None."""
    raw = os.fspath(path)
    rel = _rel(storage, raw) if os.path.isabs(raw) else PurePosixPath(raw).as_posix()
    if rel is None or not rel.lower().endswith(".csv"):
        return None
    for prefix, namespace in storage.settings.path_routes.items():
        if not rel.startswith(prefix):
            continue
        parts = rel[len(prefix) : -len(".csv")].split("/")
        if not parts or any(not p or p.startswith(".") for p in parts):
            return None
        edition = None
        if EDITION_DIR in parts[:-1]:
            i = parts.index(EDITION_DIR)
            if len(parts) == i + 3:  # <...>/versions/<edition>/<name>
                edition = parts[i + 1]
                parts = parts[:i] + parts[i + 2 :]
        return Ref(namespace + "." + ".".join(parts), edition, rel)
    return None


def dataset_for_path(storage, path):
    ref = ref_for_path(storage, path)
    return ref.dataset if ref else None


def _ident(text, prefix):
    name = prefix + re.sub(r"[^a-z0-9_]", "_", text.lower())
    if len(name) > 60:
        name = name[:48] + "_" + hashlib.sha1(text.encode()).hexdigest()[:10]
    return name


def table_name(dataset):
    """Default table of a dataset that shares no table (``ds_<id>``)."""
    return _ident(dataset, TABLE_PREFIX)


def view_name(dataset):
    """Native SQL view of a dataset: its rows with its own column names and types (``v_<id>``)."""
    return _ident(dataset, VIEW_PREFIX)


def table_spec(storage, dataset):
    """{'table': ..., 'shared_columns': [...], 'value_column': ...} from config ``dataset_tables`` (first match)."""
    for pattern, spec in storage.settings.dataset_tables.items():
        if fnmatch.fnmatchcase(dataset, pattern):
            spec = dict(spec) if isinstance(spec, dict) else {"table": spec}
            spec["table"] = (
                TABLE_PREFIX + spec["table"]
                if not spec["table"].startswith(TABLE_PREFIX)
                else spec["table"]
            )
            return spec
    return {"table": table_name(dataset)}


# -- typing ---------------------------------------------------------------------------------------------------
def _all_match(values, pattern):
    """True when every string in ``values`` fully matches; checks a sample first (cheap rejection)."""
    if values.empty:
        return False
    sample = values.iloc[:_SAMPLE]
    if not sample.str.fullmatch(pattern.pattern).all():
        return False
    return len(values) <= _SAMPLE or bool(values.str.fullmatch(pattern.pattern).all())


def _strings_plan(values):
    """(type, format, converter) for a column of non-missing strings; converter maps strings -> arrow array."""
    if _all_match(values, _DATE):
        try:
            pa.array(values.iloc[:_SAMPLE].tolist()).cast(pa.date32())
            return "DATE", None, lambda v: pa.array(v, pa.string()).cast(pa.date32())
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            pass
    if _all_match(values, _INT):
        return "BIGINT", None, lambda v: pa.array(v, pa.string()).cast(pa.int64())
    numeric = pd.to_numeric(values.iloc[:_SAMPLE], errors="coerce")
    if numeric.notna().all():
        # DOUBLE when every value is the shortest repr of its float (renders back identically) ...
        def roundtrip(series):
            floats = pd.to_numeric(series, errors="coerce")
            return floats.notna().all() and (floats.map(repr) == series).all()

        if roundtrip(values.iloc[:_SAMPLE]) and (
            len(values) <= _SAMPLE or roundtrip(values)
        ):
            return "DOUBLE", None, lambda v: pa.array(v, pa.string()).cast(pa.float64())
        # ... else DECIMAL when all values are plain decimals of one scale (``12.50``, ``2710.10``)
        if _all_match(values, _DECIMAL):
            scales = values.str.len() - values.str.find(".") - 1
            scale = int(scales.iloc[0])
            digits = int((values.str.lstrip("-").str.len() - 1).max())
            if (scales == scale).all() and digits <= 18:
                return (
                    f"DECIMAL(18,{scale})",
                    None,
                    lambda v, s=scale: pa.array(v, pa.string()).cast(
                        pa.decimal128(18, s)
                    ),
                )
    for pattern, kind, fmt in _TIMESTAMPS:
        if _all_match(values, pattern):
            parsed = pd.to_datetime(values, format=fmt, errors="coerce")
            if parsed.notna().all():
                tz = "UTC" if kind == "TIMESTAMPTZ" else None

                def convert(v, fmt=fmt, tz=tz):
                    ts = pd.to_datetime(pd.Series(v, dtype=object), format=fmt)
                    if tz is not None:
                        ts = (
                            ts.dt.tz_localize("UTC")
                            if ts.dt.tz is None
                            else ts.dt.tz_convert("UTC")
                        )
                    return pa.Array.from_pandas(
                        ts.astype("datetime64[us, UTC]" if tz else "datetime64[us]")
                    )

                return kind, fmt, convert
            break
    return "VARCHAR", None, lambda v: pa.array(v, pa.string())


def _plain_text(array):
    """True when pd.read_csv would keep this text column as strings with only empty cells missing: no default NA
    token and at least one value that is neither a number nor true/false. Lets reads skip inference."""
    if array.null_count == len(array):
        return False
    if pc.any(pc.is_in(array, value_set=_NA_TOKENS)).as_py():
        return False
    sample = pd.Series(array.drop_null().slice(0, _SAMPLE).to_pylist(), dtype=object)
    numeric = pd.to_numeric(sample, errors="coerce")
    words = sample[numeric.isna()]
    return bool(len(words)) and not words.str.lower().isin(["true", "false"]).all()


def _column(series):
    """(type, format, arrow array) for one frame column. Missing values (NaN/None/NaT/'') become NULL."""
    dtype = series.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        series = series.astype(object)
        dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return "BOOLEAN", None, pa.Array.from_pandas(series.astype("boolean"))
    if pd.api.types.is_integer_dtype(dtype):
        if (
            pd.api.types.is_unsigned_integer_dtype(dtype)
            and len(series)
            and series.max() > np.iinfo(np.int64).max
        ):
            return (
                "VARCHAR",
                None,
                pa.array([None if pd.isna(v) else str(v) for v in series], pa.string()),
            )
        return "BIGINT", None, pa.Array.from_pandas(series.astype("Int64"))
    if pd.api.types.is_float_dtype(dtype):
        return "DOUBLE", None, pa.Array.from_pandas(series.astype("float64"))
    if pd.api.types.is_datetime64_any_dtype(dtype):
        if (series.dropna().dt.nanosecond != 0).any():
            text = series.astype(str).where(series.notna(), None)
            return "VARCHAR", None, pa.array(text.tolist(), pa.string())
        if getattr(dtype, "tz", None) is not None:
            return (
                "TIMESTAMPTZ",
                PANDAS_FORMAT,
                pa.Array.from_pandas(
                    series.dt.tz_convert("UTC").astype("datetime64[us, UTC]")
                ),
            )
        return (
            "TIMESTAMP",
            PANDAS_FORMAT,
            pa.Array.from_pandas(series.astype("datetime64[us]")),
        )
    # object / string columns
    raw = series.astype(object)
    missing = raw.isna() | (raw == "")
    present = raw[~missing]
    if present.empty:
        return "VARCHAR", None, pa.nulls(len(raw), pa.string())
    kinds = set(map(type, present.iloc[:_SAMPLE]))
    if kinds <= {str} and present.map(type).eq(str).all():
        kind, fmt, convert = _strings_plan(present.reset_index(drop=True).astype(str))
        values = raw.where(~missing, None).tolist()
        return kind, fmt, convert(values)
    import datetime as _dt
    import decimal as _decimal

    types = set(map(type, present))
    if types <= {bool, np.bool_}:
        return (
            "BOOLEAN",
            None,
            pa.array(
                [None if m else bool(v) for v, m in zip(raw, missing)], pa.bool_()
            ),
        )
    if all(
        issubclass(t, (int, np.integer)) and not issubclass(t, (bool, np.bool_))
        for t in types
    ):
        ints = [None if m else int(v) for v, m in zip(raw, missing)]
        if all(v is None or -(2**63) <= v < 2**63 for v in ints):
            return "BIGINT", None, pa.array(ints, pa.int64())
    elif all(
        issubclass(t, (int, float, np.integer, np.floating))
        and not issubclass(t, (bool, np.bool_))
        for t in types
    ):
        return (
            "DOUBLE",
            None,
            pa.array(
                [None if m else float(v) for v, m in zip(raw, missing)], pa.float64()
            ),
        )
    elif types <= {_dt.date}:
        return (
            "DATE",
            None,
            pa.array([None if m else v for v, m in zip(raw, missing)], pa.date32()),
        )
    elif all(issubclass(t, _dt.datetime) for t in types):
        ts = pd.to_datetime(raw.where(~missing, None), utc=None)
        return _column(ts)
    # mixed content: the text a CSV would have held (str(v); floats render with repr)
    text = [
        None
        if m
        else (
            repr(v)
            if isinstance(v, float)
            else (str(v) if not isinstance(v, _decimal.Decimal) else format(v, "f"))
        )
        for v, m in zip(raw, missing)
    ]
    return "VARCHAR", None, pa.array(text, pa.string())


def _plan_frame(frame, spec):
    """(column specs, arrow table with columns named as table columns, in frame order)."""
    names = [str(c) for c in frame.columns]
    lowered = [n.lower() for n in names]
    if len(set(lowered)) != len(lowered):
        dupes = sorted({n for n in names if lowered.count(n.lower()) > 1})
        raise StorageError(
            f"dataset has duplicate column names (case-insensitive): {', '.join(dupes)}"
        )
    for n in names:
        if n.lower() in META_COLUMNS:
            raise StorageError(f"column name {n!r} is reserved by the storage layer")
    shared = spec.get("shared_columns")
    value_column = spec.get("value_column")
    extra = [n for n in names if shared is not None and n not in shared]
    rename = {extra[0]: value_column} if value_column and len(extra) == 1 else {}
    specs, arrays = [], []
    for i, name in enumerate(names):
        kind, fmt, array = _column(frame.iloc[:, i])
        column = rename.get(name, name)
        entry = {"name": name, "column": column, "type": kind, "format": fmt}
        if kind == "VARCHAR" and _plain_text(array):
            entry["plain"] = True
        specs.append(entry)
        arrays.append(array)
    table = (
        pa.Table.from_arrays(arrays, names=[s["column"] for s in specs])
        if specs
        else pa.table({})
    )
    return specs, table


def _fingerprint(frame):
    try:
        hashed = pd.util.hash_pandas_object(frame, index=False).to_numpy()
    except (TypeError, ValueError):
        return None
    digest = hashlib.sha256(hashed.tobytes())
    digest.update(
        json.dumps([[str(c), str(t)] for c, t in frame.dtypes.items()]).encode()
    )
    return digest.hexdigest()


# -- table evolution ------------------------------------------------------------------------------------------
_NUMERIC = ("BIGINT", "DOUBLE")


def _widen(old, new):
    if old == new:
        return old
    pair = {old, new}
    if pair <= {"BIGINT", "DOUBLE"} or (
        any(t.startswith("DECIMAL") for t in pair)
        and pair <= {"BIGINT", "DOUBLE"} | {t for t in pair if t.startswith("DECIMAL")}
    ):
        return "DOUBLE"
    return "VARCHAR"


def _table_columns(con, table):
    return {
        r[0].lower(): (r[0], r[1])
        for r in con.execute(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? AND table_schema = 'main'",
            [table],
        ).fetchall()
    }


def _norm_type(t):
    t = t.upper()
    return {"TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ", "INTEGER": "BIGINT"}.get(
        t, t
    ).replace(" ", "")


def _ensure_table(con, table, specs):
    """Create or evolve the shared table for ``specs``; sets spec['stored'] (the table column's type)."""
    existing = _table_columns(con, table)
    if not existing:
        cols = [
            '"_dataset" VARCHAR NOT NULL',
            '"_valid_from" INTEGER NOT NULL',
            '"_valid_to" INTEGER',
            '"_ord" DOUBLE NOT NULL',
        ] + [f"{_q(s['column'])} {s['type']}" for s in specs]
        con.execute(f"CREATE TABLE {_q(table)} ({', '.join(cols)})")
        for s in specs:
            s["stored"] = s["type"]
        return
    for s in specs:
        found = existing.get(s["column"].lower())
        if found is None:
            con.execute(
                f"ALTER TABLE {_q(table)} ADD COLUMN {_q(s['column'])} {s['type']}"
            )
            existing[s["column"].lower()] = (s["column"], s["type"])
            s["stored"] = s["type"]
            continue
        actual, stored = found[0], _norm_type(found[1])
        s["column"] = actual
        target = _widen(stored, s["type"])
        if target != stored:
            con.execute(
                f"ALTER TABLE {_q(table)} ALTER COLUMN {_q(actual)} TYPE {target}"
            )
            existing[actual.lower()] = (actual, target)
        s["stored"] = target


def _visible(seq):
    """WHERE fragment (after _dataset = ?) selecting the rows of a snapshot (seq None) or of edition ``seq``."""
    if seq is None:
        return "_valid_to IS NULL"
    return (
        f"_valid_from <= {int(seq)} AND (_valid_to IS NULL OR _valid_to > {int(seq)})"
    )


def _create_view(con, view, table, dataset, specs, kind):
    def col(s, alias=""):
        ref = alias + _q(s["column"])
        if s.get("stored", s["type"]) != s["type"]:
            return f"CAST({ref} AS {s['type']}) AS {_q(s['name'])}"
        return (
            f"{ref} AS {_q(s['name'])}" if (s["column"] != s["name"] or alias) else ref
        )

    if kind == "editions":
        select = (
            f"SELECT e.edition AS _edition, e.seq AS _edition_seq{''.join(', ' + col(s, 't.') for s in specs)} "
            f"FROM {_q(table)} t JOIN _dataset_editions e ON e.dataset = t._dataset "
            f"AND t._valid_from <= e.seq AND (t._valid_to IS NULL OR t._valid_to > e.seq) "
            f"WHERE t._dataset = {_lit(dataset)}"
        )
    else:
        cols = [col(s) for s in specs]
        select = (
            f"SELECT {', '.join(cols) if cols else 'NULL AS _empty'} FROM {_q(table)} "
            f"WHERE _dataset = {_lit(dataset)} AND _valid_to IS NULL"
        )
    con.execute(f"CREATE OR REPLACE VIEW {_q(view)} AS {select}")


# -- registry -------------------------------------------------------------------------------------------------
_INFO = (
    "table_name, view_name, kind, columns, row_count, fingerprint, revision, edition_seq, canonical_sha256, "
    "canonical_revision, export_sha256, legacy_path"
)


def _info(con, dataset):
    row = one(con, f"SELECT {_INFO} FROM _datasets WHERE dataset = ?", [dataset])
    if row is None:
        return None
    keys = [k.strip() for k in _INFO.split(",")]
    out = dict(zip(keys, row))
    out["columns"] = _loads(out["columns"])
    return out


def _edition_info(con, dataset, edition):
    row = one(
        con,
        "SELECT seq, columns, row_count, fingerprint, canonical_sha256, export_sha256, legacy_path "
        "FROM _dataset_editions WHERE dataset = ? AND edition = ?",
        [dataset, edition],
    )
    if row is None:
        return None
    return dict(
        seq=row[0],
        columns=_loads(row[1]),
        row_count=row[2],
        fingerprint=row[3],
        canonical_sha256=row[4],
        export_sha256=row[5],
        legacy_path=row[6],
    )


def _loads(value):
    return json.loads(value) if isinstance(value, str) else (value or [])


# -- write ----------------------------------------------------------------------------------------------------
def write(storage, dataset, frame, legacy_path=None, edition=None, priority="normal"):
    """Store ``frame`` as the complete current snapshot (or as one new immutable edition).

    Returns 'unchanged' or 'written'. Only rows that differ from the stored ones are deleted/inserted.
    """
    db = storage.database_for(dataset)
    if db.engine != "duckdb":
        raise StorageError(f"dataset {dataset} routes to non-DuckDB database {db.name}")
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(
            f"dataset frames must be pandas DataFrames, not {type(frame).__name__}"
        )
    fingerprint = _fingerprint(frame)
    with db.read() as con:
        current = (
            _edition_info(con, dataset, edition)
            if edition is not None
            else _info(con, dataset)
        )
    if (
        current is not None
        and fingerprint is not None
        and current["fingerprint"] == fingerprint
    ):
        _maybe_export(storage, db, dataset, edition, legacy_path)
        return "unchanged"
    spec = table_spec(storage, dataset)
    specs, data = _plan_frame(frame, spec)
    # Long or wide frames run as heavy operations (half the memory budget, limited machine-wide by heavy slots):
    # the set-based diff of a 188k-row, 192-column CFTC frame does not fit an ordinary connection's limit.
    heavy = (
        data.num_rows > storage.settings.batch_rows
        or data.nbytes > storage.settings.light_memory // 4
    )
    with db.write(priority=priority, heavy=heavy) as con:
        outcome = _apply(
            storage, con, dataset, edition, spec, specs, data, fingerprint, legacy_path
        )
    if outcome == "written":
        _maybe_export(storage, db, dataset, edition, legacy_path, force=True)
    return outcome


def write_text(
    storage,
    dataset,
    text,
    legacy_path=None,
    edition=None,
    priority="normal",
    replace=False,
):
    """Store CSV text (collectors that render CSV themselves): parsed once, then typed like any frame."""
    frame = _parse_text(text)
    if replace and edition is not None:
        return replace_edition(storage, dataset, edition, frame, legacy_path)
    return write(storage, dataset, frame, legacy_path, edition, priority)


def replace_edition(storage, dataset, edition, frame, legacy_path=None):
    """Overwrite an existing edition's rows (repair tools and corruption tests only: collectors never change an
    edition). Other editions are unaffected: rows shared with them are split at this edition's sequence number."""
    db = storage.database_for(dataset)
    spec = table_spec(storage, dataset)
    specs, data = _plan_frame(frame, spec)
    with db.write() as con:
        info, e = _info(con, dataset), _edition_info(con, dataset, edition)
        if e is None:
            pass
        else:
            table, k, latest = (
                info["table_name"],
                int(e["seq"]),
                int(info["edition_seq"]),
            )
            if specs:
                _ensure_table(con, table, specs)
            where = f"_dataset = {_lit(dataset)} AND {_visible(k)}"
            if (
                k < latest
            ):  # the part of each shared row's interval after k keeps serving later editions
                con.execute(
                    f"INSERT INTO {_q(table)} SELECT * REPLACE ({k + 1} AS _valid_from) FROM {_q(table)} "
                    f"WHERE {where} AND (_valid_to IS NULL OR _valid_to > {k + 1})"
                )
            removed = one(con, f"SELECT count(*) FROM {_q(table)} WHERE {where}")[0]
            con.execute(f"DELETE FROM {_q(table)} WHERE {where} AND _valid_from = {k}")
            con.execute(f"UPDATE {_q(table)} SET _valid_to = {k} WHERE {where}")
            if specs and data.num_rows:
                stage = _stage(con, specs, data)
                try:
                    names = ", ".join(_q(s["column"]) for s in specs)
                    until = "NULL" if k == latest else str(k + 1)
                    con.execute(
                        f"INSERT INTO {_q(table)} (_dataset, _valid_from, _valid_to, _ord, {names}) "
                        f"SELECT {_lit(dataset)}, {k}, {until}, _pos + 1, {names} FROM {stage}"
                    )
                finally:
                    _drop(con, stage)
            stored = [
                {k2: s[k2] for k2 in ("name", "column", "type", "format")}
                | {"stored": s.get("stored", s["type"])}
                for s in specs
            ]
            con.execute(
                "UPDATE _dataset_editions SET columns = ?, row_count = ?, fingerprint = ?, canonical_sha256 = "
                "NULL, rows_inserted = ?, rows_deleted = ?, created_at = ? WHERE dataset = ? AND edition = ?",
                [
                    json.dumps(stored),
                    data.num_rows,
                    _fingerprint(frame),
                    data.num_rows,
                    removed,
                    utc_now(),
                    dataset,
                    edition,
                ],
            )
            if k == latest:
                _create_view(
                    con, view_name(dataset), table, dataset, stored, "editions"
                )
            return "written"
    return write(storage, dataset, frame, legacy_path, edition)


def _parse_text(text):
    if not text.strip():
        return pd.DataFrame()
    return pd.read_csv(
        io.StringIO(text), dtype=str, keep_default_na=False, na_filter=False
    )


def _apply(storage, con, dataset, edition, spec, specs, data, fingerprint, legacy_path):
    info = _info(con, dataset)
    kind = "snapshot" if edition is None else "editions"
    if info is not None and info["kind"] != kind:
        raise StorageError(
            f"{dataset} is stored as {info['kind']}; it cannot be written as {kind}"
        )
    if info is not None and info["table_name"] != spec["table"]:
        raise StorageError(
            f"{dataset} lives in table {info['table_name']} but dataset_tables now maps it to "
            f"{spec['table']}; move it explicitly"
        )
    table, view = spec["table"], view_name(dataset)
    legacy = _legacy_rel(storage, legacy_path)
    seq = None
    base_seq = None
    if edition is not None:
        existing = _edition_info(con, dataset, edition)
        if existing is not None:
            if (
                existing["fingerprint"] is not None
                and existing["fingerprint"] == fingerprint
            ):
                return "unchanged"
            # an edition is immutable: identical typed content is a no-op, anything else is refused
            known = set(_table_columns(con, table))
            same = (
                _diff_counts(con, table, dataset, existing["seq"], specs, data)
                if specs and all(s["column"].lower() in known for s in specs)
                else None
            )
            if same == (0, 0) and [s["name"] for s in existing["columns"]] == [
                s["name"] for s in specs
            ]:
                return "unchanged"
            raise StorageError(
                f"{dataset} edition {edition} already exists with different content (editions are "
                "immutable; write a new edition)"
            )
        base_seq = (
            info["edition_seq"] if info is not None and info["edition_seq"] else None
        )
        seq = (info["edition_seq"] if info is not None else 0) + 1
    if specs:
        _ensure_table(con, table, specs)
    elif not _table_columns(con, table):
        _ensure_table(con, table, [])
    inserted, deleted, rows = _merge(con, table, dataset, specs, data, seq, base_seq)
    metrics.rows(
        inserted=inserted,
        deleted=deleted,
        unchanged=max(0, data.num_rows - inserted),
        batch_rows=data.num_rows,
    )
    columns_changed = info is None or [
        (s["name"], s["type"], s["format"]) for s in info["columns"]
    ] != [(s["name"], s["type"], s["format"]) for s in specs]
    changed = bool(inserted or deleted or columns_changed or edition is not None)
    stored_specs = [
        {k: s[k] for k in ("name", "column", "type", "format")}
        | {"stored": s.get("stored", s["type"])}
        | ({"plain": True} if s.get("plain") else {})
        for s in specs
    ]
    if columns_changed or info is None or edition is not None:
        _create_view(con, view, table, dataset, stored_specs, kind)
    now = utc_now()
    if info is None:
        con.execute(
            "INSERT INTO _datasets (dataset, table_name, view_name, kind, legacy_path, columns, row_count, "
            "fingerprint, revision, rows_inserted, rows_deleted, edition_seq, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
            [
                dataset,
                table,
                view,
                kind,
                legacy if edition is None else None,
                json.dumps(stored_specs if edition is None else []),
                rows if edition is None else 0,
                fingerprint if edition is None else None,
                inserted,
                deleted,
                seq or 0,
                now,
            ],
        )
    elif changed:
        con.execute(
            "UPDATE _datasets SET columns = ?, row_count = ?, fingerprint = ?, revision = revision + 1, "
            "rows_inserted = ?, rows_deleted = ?, edition_seq = ?, legacy_path = coalesce(?, legacy_path), "
            "updated_at = ? WHERE dataset = ?",
            [
                json.dumps(stored_specs)
                if edition is None
                else json.dumps(info["columns"]),
                rows if edition is None else info["row_count"],
                fingerprint if edition is None else None,
                inserted,
                deleted,
                seq if seq is not None else info["edition_seq"],
                legacy if edition is None else None,
                now,
                dataset,
            ],
        )
    else:
        con.execute(
            "UPDATE _datasets SET fingerprint = ? WHERE dataset = ?",
            [fingerprint, dataset],
        )
    if edition is not None:
        con.execute(
            "INSERT INTO _dataset_editions (dataset, edition, seq, legacy_path, columns, row_count, "
            "fingerprint, rows_inserted, rows_deleted, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                dataset,
                edition,
                seq,
                legacy,
                json.dumps(stored_specs),
                rows,
                fingerprint,
                inserted,
                deleted,
                now,
            ],
        )
    return "written" if changed else "unchanged"


def _stage(con, specs, data):
    """Temp table ``_ds_stage_N`` (_pos, columns cast to the table types) from the arrow batch; returns its name."""
    name = f"_ds_stage_{next(_stage_ids)}"
    source = f"_ds_in_{next(_stage_ids)}"
    positions = pa.array(np.arange(data.num_rows, dtype=np.int64))
    con.register(source, data.append_column("_pos", positions))
    try:
        cols = ", ".join(
            f"CAST({_q(s['column'])} AS {s.get('stored', s['type'])}) AS {_q(s['column'])}"
            for s in specs
        )
        con.execute(
            f"CREATE TEMP TABLE {name} AS SELECT _pos{', ' + cols if cols else ''} FROM {source}"
        )
    finally:
        con.unregister(source)
    return name


def _drop(con, *tables):
    """Drop temp tables; ignored when the transaction already failed (the rollback discards them)."""
    for t in tables:
        try:
            con.execute(f"DROP TABLE IF EXISTS {t}")
        except Exception:
            return


def _match_sql(table, dataset, seq, columns, stage):
    cols = ", ".join(_q(c) for c in columns)
    hashed = f"hash({cols})" if columns else "0"
    same = (
        " AND ".join(f"s2.{_q(c)} IS NOT DISTINCT FROM c2.{_q(c)}" for c in columns)
        or "TRUE"
    )
    return (
        f"WITH s AS (SELECT _pos, {hashed} AS _h{', ' + cols if cols else ''} FROM {stage}), "
        f"s2 AS (SELECT *, row_number() OVER (PARTITION BY _h ORDER BY _pos) AS _occ FROM s), "
        f"c AS (SELECT rowid AS _rid, _ord, {hashed} AS _h{', ' + cols if cols else ''} FROM {_q(table)} "
        f"WHERE _dataset = {_lit(dataset)} AND {_visible(seq)}), "
        f"c2 AS (SELECT *, row_number() OVER (PARTITION BY _h ORDER BY _ord, _rid) AS _occ FROM c) "
        f"SELECT s2._pos, c2._rid, c2._ord FROM s2 JOIN c2 ON s2._h = c2._h AND s2._occ = c2._occ AND {same}"
    )


def _diff_counts(con, table, dataset, seq, specs, data):
    """(rows only in the stored edition, rows only in ``data``) — used to accept identical edition rewrites."""
    stage = _stage(con, specs, data)
    try:
        columns = [s["column"] for s in specs]
        con.execute(
            f"CREATE TEMP TABLE {stage}_m AS {_match_sql(table, dataset, seq, columns, stage)}"
        )
        matched = one(con, f"SELECT count(*) FROM {stage}_m")[0]
        stored = one(
            con,
            f"SELECT count(*) FROM {_q(table)} WHERE _dataset = ? AND {_visible(seq)}",
            [dataset],
        )[0]
        return stored - matched, data.num_rows - matched
    finally:
        _drop(con, stage + "_m", stage)


def _merge(con, table, dataset, specs, data, seq, base_seq):
    """Make the rows of (dataset, edition seq) equal ``data``, touching only rows that differ.

    Snapshot (seq None): unmatched stored rows are deleted. Edition (seq = n, diffed against base edition n-1's
    rows): unmatched base rows are closed (_valid_to = n), matched rows simply stay valid, new rows are inserted
    with _valid_from = n. Returns (inserted, deleted_or_closed, row_count).
    """
    columns = [s["column"] for s in specs]
    if not _table_columns(con, table):
        return 0, 0, 0
    stage = _stage(con, specs, data)
    m, add, gone = stage + "_m", stage + "_a", stage + "_g"
    try:
        base_vis = None if seq is None else base_seq
        if seq is not None and base_seq is None:
            con.execute(
                f"CREATE TEMP TABLE {m} (_pos BIGINT, _rid BIGINT, _ord DOUBLE)"
            )
        else:
            con.execute(
                f"CREATE TEMP TABLE {m} AS {_match_sql(table, dataset, base_vis, columns, stage)}"
            )
        if seq is not None and base_seq is None:
            con.execute(f"CREATE TEMP TABLE {gone} (_rid BIGINT)")
        else:
            con.execute(
                f"CREATE TEMP TABLE {gone} AS SELECT rowid AS _rid FROM {_q(table)} "
                f"WHERE _dataset = {_lit(dataset)} AND {_visible(base_vis)} "
                f"AND rowid NOT IN (SELECT _rid FROM {m})"
            )  # hash anti-join in DuckDB
        deleted = one(con, f"SELECT count(*) FROM {gone}")[0]
        reorder = (
            one(
                con,
                f"SELECT count(*) FROM (SELECT _ord, lag(_ord) OVER (ORDER BY _pos) AS p FROM {m}) "
                "WHERE p >= _ord",
            )[0]
            > 0
        )
        if not reorder:
            # Only the new rows need positions: each one takes its nearest kept neighbours (ASOF joins on _pos)
            # and new rows between the same neighbours are spread evenly between their _ord values.
            con.execute(
                f"CREATE TEMP TABLE {add} AS WITH n AS (SELECT _pos FROM {stage} ANTI JOIN {m} USING (_pos)), "
                f"a AS (SELECT n._pos, p._ord AS lo, p._pos AS lp FROM n ASOF LEFT JOIN {m} p ON n._pos >= p._pos), "
                f"b AS (SELECT a._pos, a.lo, a.lp, q._ord AS hi FROM a ASOF LEFT JOIN {m} q ON a._pos <= q._pos), "
                f"x AS (SELECT _pos, lo, hi, row_number() OVER (PARTITION BY lp ORDER BY _pos) AS i, "
                f"count(*) OVER (PARTITION BY lp) AS n FROM b) "
                f"SELECT _pos, lo, hi, CASE WHEN lo IS NULL AND hi IS NULL THEN i::DOUBLE "
                f"WHEN lo IS NULL THEN hi - (n - i + 1) WHEN hi IS NULL THEN lo + i "
                f"ELSE lo + (hi - lo) * i / (n + 1) END AS _ord FROM x"
            )
            exhausted = one(
                con,
                f"SELECT count(*) FROM {add} WHERE (lo IS NOT NULL AND _ord <= lo) "
                f"OR (hi IS NOT NULL AND _ord >= hi)",
            )[0]
            reorder = exhausted > 0
            if reorder:
                con.execute(f"DROP TABLE {add}")
        if reorder:
            # Order changed (or no room between neighbours): every row gets its new position. Snapshots renumber
            # the kept rows in place; editions must not alter rows shared with older editions, so they close the
            # kept rows too and re-insert them.
            if seq is None:
                con.execute(
                    f"UPDATE {_q(table)} SET _ord = m._pos + 1 FROM {m} m WHERE {_q(table)}.rowid = m._rid"
                )
                con.execute(
                    f"CREATE TEMP TABLE {add} AS SELECT _pos, (_pos + 1)::DOUBLE AS _ord FROM {stage} "
                    f"ANTI JOIN {m} USING (_pos)"
                )
            else:
                con.execute(f"INSERT INTO {gone} SELECT _rid FROM {m}")
                con.execute(
                    f"CREATE TEMP TABLE {add} AS SELECT _pos, (_pos + 1)::DOUBLE AS _ord FROM {stage}"
                )
                deleted = one(con, f"SELECT count(*) FROM {gone}")[0]
        if deleted:
            if seq is None:
                con.execute(
                    f"DELETE FROM {_q(table)} WHERE rowid IN (SELECT _rid FROM {gone})"
                )
            else:
                con.execute(
                    f"UPDATE {_q(table)} SET _valid_to = {int(seq)} WHERE rowid IN (SELECT _rid FROM {gone})"
                )
        inserted = one(con, f"SELECT count(*) FROM {add}")[0]
        if inserted:
            names = ", ".join(_q(c) for c in columns)
            con.execute(
                f"INSERT INTO {_q(table)} (_dataset, _valid_from, _valid_to, _ord{', ' + names if names else ''}) "
                f"SELECT {_lit(dataset)}, {int(seq or 0)}, NULL, a._ord"
                f"{''.join(', s.' + _q(c) for c in columns)} FROM {stage} s JOIN {add} a USING (_pos)"
            )
        return inserted, deleted, data.num_rows
    finally:
        _drop(con, m, add, gone, stage)


# -- read -----------------------------------------------------------------------------------------------------
def _locate(con, dataset, edition):
    """(table, specs, seq) or None when the dataset/edition was never written."""
    if not registry_exists(con):
        return None
    info = _info(con, dataset)
    if info is None:
        return None
    if edition is None:
        if info["kind"] != "snapshot":
            return None
        return (
            info["table_name"],
            _current_stored(con, info["table_name"], info["columns"]),
            None,
        )
    e = _edition_info(con, dataset, edition)
    if e is None:
        return None
    return (
        info["table_name"],
        _current_stored(con, info["table_name"], e["columns"]),
        e["seq"],
    )


def _current_stored(con, table, specs):
    """``specs`` with 'stored' set to the table column's type now: a dataset sharing the table may have widened a
    column (e.g. TIMESTAMP to VARCHAR) after these specs were recorded, and reads must cast from what is stored."""
    try:
        columns = {
            name.lower(): kind
            for name, kind in con.execute(
                "SELECT name, type FROM pragma_table_info(?)", [table]
            ).fetchall()
        }  # ~0.5 ms (catalog: ~4 ms)
    except (
        Exception
    ):  # no such table: keep the recorded types (the read reports the problem itself)
        return specs
    for s in specs:
        kind = columns.get(s["column"].lower())
        if kind is not None:
            s["stored"] = _norm_type(kind)
    return specs


def sql(storage, dataset, edition=None):
    """(database name, SELECT statement) of the dataset's typed rows in order, for native SQL use."""
    db = storage.database_for(dataset)
    with db.read() as con:
        found = _locate(con, dataset, edition)
    if found is None:
        raise FileNotFoundError(f"dataset {dataset} not stored")
    table, specs, seq = found
    return db.name, _select(
        table, dataset, specs, seq, [s["name"] for s in specs], native=True
    )


def _render_expr(s, as_text):
    """SQL expression for one column: native value, or (as_text) the text a CSV of the frame would have held."""
    col = _q(s["column"])
    kind = s["type"]
    if s.get("stored", kind) != kind:
        col = f"CAST({col} AS {kind})"
    if kind in ("DATE",):
        return f"CAST({col} AS VARCHAR)"
    if (
        kind in ("TIMESTAMP", "TIMESTAMPTZ")
        and s.get("format")
        and s["format"] != PANDAS_FORMAT
    ):
        return f"strftime({col}{' AT TIME ZONE ' + _lit('UTC') if kind == 'TIMESTAMPTZ' else ''}, {_lit(s['format'])})"
    if not as_text:
        return col
    if kind == "BOOLEAN":
        return (
            f"CASE WHEN {col} IS NULL THEN NULL WHEN {col} THEN 'True' ELSE 'False' END"
        )
    if kind in ("TIMESTAMP", "TIMESTAMPTZ"):
        return col  # PANDAS_FORMAT: formatted in Python like to_csv
    if kind == "DOUBLE":
        return col  # formatted in Python with repr, like to_csv
    return f"CAST({col} AS VARCHAR)"


STREAM_CHUNK_ROWS = 50_000


def _exprs(specs, names, native=False, text_cols=frozenset()):
    by_name = {s["name"]: s for s in specs}
    parts = []
    for name in names:
        s = by_name[name]
        if native:
            expr = (
                _q(s["column"])
                if s.get("stored", s["type"]) == s["type"]
                else f"CAST({_q(s['column'])} AS {s['type']})"
            )
        else:
            expr = _render_expr(s, name in text_cols)
        parts.append(f"{expr} AS {_q(name)}")
    return ", ".join(parts) if parts else "1 AS _x"


def _stream(
    con, table, dataset, seq, exprs, conds=(), qualify=None, limit=None, rows=None
):
    """Arrow record batches of ``SELECT exprs`` over the visible rows, in ``_ord`` order, with bounded memory.

    One ``ORDER BY _ord`` over wide rows cannot run within a connection's memory limit (DuckDB 2.0.1 fails with
    'failed to pin block' instead of spilling: a 242k-row, 37-column PortWatch edition needs more than 158 MiB). So
    the narrow order keys are sorted in NumPy, and the rows are fetched in key ranges of at most ``rows`` rows,
    each sorted on its own."""
    rows = rows or STREAM_CHUNK_ROWS
    inner = (
        f'SELECT {exprs}, _ord AS "__ord" FROM {_q(table)} WHERE _dataset = {_lit(dataset)} AND {_visible(seq)}'
        + "".join(f" AND {c}" for c in conds)
        + (f" QUALIFY {qualify}" if qualify else "")
    )
    key_query = f'SELECT "__ord" FROM ({inner})'
    if limit is None:
        keys = np.sort(con.sql(key_query).fetchnumpy()["__ord"])
    else:
        keys = con.sql(f'{key_query} ORDER BY "__ord" LIMIT {int(limit)}').fetchnumpy()[
            "__ord"
        ]
    if not len(keys):  # no rows: one empty batch that still carries the columns
        schema = (
            con.sql(f'SELECT * EXCLUDE ("__ord") FROM ({inner}) LIMIT 0')
            .fetch_arrow_table()
            .schema
        )
        yield pa.RecordBatch.from_pylist([], schema=schema)
        return
    cuts = np.unique(keys[::rows])
    remaining = len(keys)
    for i, lo in enumerate(cuts):
        last = i + 1 == len(cuts)
        hi = float(keys[-1]) if last else float(cuts[i + 1])
        query = (
            f'SELECT * EXCLUDE ("__ord") FROM ({inner}) WHERE "__ord" >= ? AND "__ord" {"<=" if last else "<"} ? '
            f'ORDER BY "__ord"'
        )
        for batch in con.sql(query, params=[float(lo), hi]).to_arrow_reader(rows):
            if batch.num_rows > remaining:
                batch = batch.slice(0, remaining)
            remaining -= batch.num_rows
            if batch.num_rows:
                yield batch
            if remaining <= 0:
                return


def _select(
    table, dataset, specs, seq, names, native=False, text_cols=frozenset(), limit=None
):
    by_name = {s["name"]: s for s in specs}
    parts = []
    for name in names:
        s = by_name[name]
        if native:
            expr = (
                _q(s["column"])
                if s.get("stored", s["type"]) == s["type"]
                else f"CAST({_q(s['column'])} AS {s['type']})"
            )
        else:
            expr = _render_expr(s, name in text_cols)
        parts.append(f"{expr} AS {_q(name)}")
    sql_ = (
        f"SELECT {', '.join(parts) if parts else '1 AS _x'} FROM {_q(table)} "
        f"WHERE _dataset = {_lit(dataset)} AND {_visible(seq)} ORDER BY _ord"
    )
    return sql_ + (f" LIMIT {int(limit)}" if limit is not None else "")


_READ_KWARGS = {
    "dtype",
    "keep_default_na",
    "na_filter",
    "usecols",
    "low_memory",
    "chunksize",
    "nrows",
    "parse_dates",
    "encoding",
    "na_values",
}


def _text_columns(dtype, names):
    if dtype in (str, "str", object, "object", "string"):
        return set(names)
    if isinstance(dtype, dict):
        return {
            n
            for n, t in dtype.items()
            if t in (str, "str", object, "object", "string") and n in names
        }
    return set()


def _finish(frame, specs, text_cols, kwargs):
    """Apply pd.read_csv semantics to a frame fetched from typed columns."""
    by_name = {s["name"]: s for s in specs}
    keep_na = kwargs.get("keep_default_na", True) and kwargs.get("na_filter", True)
    na_values = kwargs.get("na_values")
    extra_na = (
        set([na_values] if isinstance(na_values, str) else (na_values or []))
        if not isinstance(na_values, dict)
        else set()
    )
    na_set = (_NA_STRINGS | extra_na) if keep_na else extra_na
    out = {}
    for name in frame.columns:
        s = by_name[name]
        col = frame[name]
        kind = s["type"]
        is_text = name in text_cols
        if (
            kind in ("TIMESTAMP", "TIMESTAMPTZ")
            and (s.get("format") in (None, PANDAS_FORMAT))
            and pd.api.types.is_datetime64_any_dtype(col)
        ):
            mask = col.isna()
            col = col.astype(str).astype(object).where(~mask, None)
            kind = "VARCHAR"
        elif kind == "DOUBLE" and is_text:
            mask = col.isna()
            col = pd.Series(
                [
                    None if m else repr(float(v))
                    for v, m in zip(col.tolist(), mask.tolist())
                ],
                index=col.index,
                dtype=object,
            )
            kind = "VARCHAR"
        if (
            is_text
            or kind == "VARCHAR"
            or kind == "DATE"
            or (
                kind.startswith("TIMESTAMP")
                and s.get("format") not in (None, PANDAS_FORMAT)
            )
        ):
            if s.get("plain") and not is_text and kind == "VARCHAR" and not extra_na:
                # known at write time: strings, missing only where NULL
                out[name] = (
                    col.astype(object)
                    .where(col.notna(), np.nan if keep_na else "")
                    .astype("str")
                )
                continue
            values = col.astype(object)
            missing = values.isna()
            if na_set:
                missing = missing | values.isin(na_set)
            if is_text:
                fill = np.nan if keep_na else ""
                values = values.where(~missing, fill)
                out[name] = (
                    values.astype("str")
                    if not (keep_na and missing.all() and len(values))
                    else values
                )
                continue
            values = values.where(~missing, np.nan if keep_na else "")
            if not keep_na and (missing.any() or not len(values)):
                out[name] = values.astype(
                    "str"
                )  # '' cells keep the column text, as with read_csv
                continue
            out[name] = _infer_like_csv(values)
            continue
        if (
            not keep_na
            and kind in ("BIGINT", "DOUBLE", "BOOLEAN")
            or not keep_na
            and kind.startswith("DECIMAL")
        ):
            mask = col.isna()
            if mask.any():  # read_csv keeps '' here, so the column is text: render the values as the CSV had
                if kind == "BIGINT":
                    render = lambda v: str(int(v))
                elif kind == "BOOLEAN":
                    render = lambda v: str(bool(v))
                elif kind == "DOUBLE":
                    render = lambda v: repr(float(v))
                else:
                    scale = int(kind[kind.index(",") + 1 : -1])
                    render = lambda v, scale=scale: f"{float(v):.{scale}f}"
                out[name] = pd.Series(
                    [
                        "" if m else render(v)
                        for v, m in zip(col.tolist(), mask.tolist())
                    ],
                    index=col.index,
                    dtype=object,
                ).astype("str")
                continue
        if kind == "BIGINT":
            out[name] = (
                col.astype("float64") if col.isna().any() else col.astype("int64")
            )
        elif kind == "BOOLEAN":
            out[name] = (
                col.astype(object).where(col.notna(), np.nan)
                if col.isna().any()
                else col.astype(bool)
            )
        elif kind.startswith("DECIMAL") or kind == "DOUBLE":
            out[name] = pd.to_numeric(col, errors="coerce").astype("float64")
        else:
            out[name] = col
    result = (
        pd.DataFrame(out, columns=list(frame.columns))
        if out
        else pd.DataFrame(index=frame.index)
    )
    dtype = kwargs.get("dtype")
    if isinstance(dtype, dict):
        for name, t in dtype.items():
            if name in result.columns and name not in text_cols:
                result[name] = result[name].astype(t)
    elif dtype is not None and not text_cols:
        result = result.astype(dtype)
    for name in kwargs.get("parse_dates") or []:
        if name in result.columns:
            result[name] = pd.to_datetime(result[name], errors="coerce")
    return result


def _infer_like_csv(values):
    """Text column (NaN for missing) -> what pd.read_csv's inference made of it: numbers, booleans, or str."""
    present = values[values.notna()]
    if present.empty:
        return values.astype("float64") if len(values) else values.astype("str")
    try:
        numeric = pd.to_numeric(present, errors="raise")
    except (ValueError, TypeError):
        numeric = None
    if numeric is not None:
        full = pd.Series(np.nan, index=values.index, dtype="float64")
        full[present.index] = numeric.astype("float64")
        if pd.api.types.is_integer_dtype(numeric.dtype) and len(present) == len(values):
            return numeric.astype("int64").reindex(values.index)
        return full
    lowered = present.str.lower() if hasattr(present, "str") else present
    if lowered.isin(["true", "false"]).all():
        mapped = lowered.map({"true": True, "false": False})
        if len(present) == len(values):
            return mapped.astype(bool)
        return values.where(values.isna(), mapped.reindex(values.index)).astype(object)
    return values.astype("str")


def read(storage, dataset, edition=None, **read_csv_kwargs):
    """The dataset as ``pd.read_csv(former file, **kwargs)`` returned it; empty DataFrame when never written.

    With ``chunksize`` an iterator of DataFrames is returned (rows streamed from DuckDB in that many rows).
    """
    unknown = set(read_csv_kwargs) - _READ_KWARGS
    if unknown:
        raise TypeError(
            f"unsupported read option(s) for stored datasets: {sorted(unknown)}"
        )
    chunksize = read_csv_kwargs.get("chunksize")
    db = storage.database_for(dataset)
    if chunksize:
        return _read_chunks(db, dataset, edition, read_csv_kwargs)
    with db.read() as con:
        found = _locate(con, dataset, edition)
        if found is None:
            return pd.DataFrame()
        table, specs, seq = found
        if not specs:
            return pd.DataFrame()
        names, text_cols = _projection(specs, read_csv_kwargs)
        batches = list(
            _stream(
                con,
                table,
                dataset,
                seq,
                _exprs(specs, names, text_cols=text_cols),
                limit=read_csv_kwargs.get("nrows"),
            )
        )
    frame = pa.Table.from_batches(batches).to_pandas() if batches else pd.DataFrame()
    if not names:
        return pd.DataFrame(index=range(len(frame)))
    return _finish(frame, specs, text_cols, read_csv_kwargs)


def _projection(specs, kwargs):
    names = [s["name"] for s in specs]
    usecols = kwargs.get("usecols")
    if usecols is not None:
        if callable(usecols):
            names = [n for n in names if usecols(n)]
        else:
            wanted = list(usecols)
            if wanted and all(isinstance(c, int) for c in wanted):
                names = [names[i] for i in sorted(set(wanted))]
            else:
                missing = [c for c in wanted if c not in names]
                if missing:
                    raise ValueError(
                        f"Usecols do not match columns, columns expected but not found: {missing}"
                    )
                names = [n for n in names if n in set(wanted)]
    return names, _text_columns(kwargs.get("dtype"), names)


def _read_chunks(db, dataset, edition, kwargs):
    size = int(kwargs["chunksize"])
    with db.read() as con:
        found = _locate(con, dataset, edition)
        if found is None:
            return
        table, specs, seq = found
        if not specs:
            return
        names, text_cols = _projection(specs, kwargs)
        pending, count = (
            [],
            0,
        )  # regroup bounded batches into chunks of exactly ``size`` rows

        def emit(tables):
            frame = pa.Table.from_batches(tables).to_pandas() if names else None
            n = sum(t.num_rows for t in tables)
            return (
                _finish(frame, specs, text_cols, kwargs)
                if names
                else pd.DataFrame(index=range(n))
            )

        for batch in _stream(
            con,
            table,
            dataset,
            seq,
            _exprs(specs, names, text_cols=text_cols),
            limit=kwargs.get("nrows"),
            rows=min(size, STREAM_CHUNK_ROWS),
        ):
            while batch.num_rows:
                take = min(batch.num_rows, size - count)
                pending.append(batch.slice(0, take))
                count += take
                batch = batch.slice(take)
                if count == size:
                    yield emit(pending)
                    pending, count = [], 0
        if count:
            yield emit(pending)


_TEXT_KWARGS = {"dtype": str, "keep_default_na": False}


def _pandas_ts(spec):
    return spec["type"] in ("TIMESTAMP", "TIMESTAMPTZ") and spec.get("format") in (
        None,
        PANDAS_FORMAT,
    )


def _ts_flags(con, table, dataset, specs, seq):
    """{column: (dates_only, fraction_digits)} for pandas-format timestamp columns, over the whole dataset.

    pandas renders a datetime column as text column-wide: a naive column shows dates only when every value is a
    midnight, and every value carries the fewest fraction digits (0, 3 or 6) that represent all values exactly.
    A chunk must be rendered under the whole column's decision."""
    cols = [s for s in specs if _pandas_ts(s)]
    if not cols:
        return {}
    parts = []
    for s in cols:
        e = _render_expr(s, True)
        parts += [
            f"coalesce(bool_and({e} = date_trunc('day', {e})), true)",
            f"coalesce(bool_or(epoch_us({e}) % 1000000 <> 0), false)",
            f"coalesce(bool_or(epoch_us({e}) % 1000 <> 0), false)",
        ]
    row = con.execute(
        f"SELECT {', '.join(parts)} FROM {_q(table)} "
        f"WHERE _dataset = {_lit(dataset)} AND {_visible(seq)}"
    ).fetchall()[0]
    out = {}
    for i, s in enumerate(cols):
        midnight, fraction, sub_ms = row[3 * i : 3 * i + 3]
        out[s["name"]] = (
            bool(midnight) and s["type"] == "TIMESTAMP",
            6 if sub_ms else 3 if fraction else 0,
        )
    return out


def _ts_text(col, flags):
    """A datetime chunk as pandas would render it within the whole column (None where missing)."""
    dates_only, digits = flags
    mask = col.isna()
    if dates_only:
        text = col.astype(str)
    else:  # one sentinel forces the column-wide format onto this chunk
        tz = getattr(col.dt, "tz", None)
        sentinel = pd.Timestamp(
            {
                0: "1970-01-01 00:00:01",
                3: "1970-01-01 00:00:00.001",
                6: "1970-01-01 00:00:00.000001",
            }[digits],
            tz=tz,
        )
        text = (
            pd.concat([col, pd.Series([sentinel], dtype=col.dtype)], ignore_index=True)
            .astype(str)
            .iloc[:-1]
        )
        text.index = col.index
    return text.astype(object).where(~mask, None)


def _render_frames(
    con, table, dataset, specs, seq, names, conds=(), qualify=None, rows=None
):
    """Chunks of the canonical rendering (every cell a string, '' when empty) of the selected rows, streamed with
    bounded memory (``_stream``)."""
    by_name = {s["name"]: s for s in specs}
    flags = _ts_flags(con, table, dataset, specs, seq)
    exprs = (
        ", ".join(f"{_render_expr(by_name[n], True)} AS {_q(n)}" for n in names)
        or "1 AS _x"
    )
    for batch in _stream(con, table, dataset, seq, exprs, conds, qualify, rows=rows):
        frame = batch.to_pandas()
        if not names:
            yield pd.DataFrame(index=range(len(frame)))
            continue
        for n in names:
            if n in flags:
                frame[n] = _ts_text(frame[n], flags[n])
        yield _finish(frame, specs, set(names), _TEXT_KWARGS)


def _csv_pieces(frames, names):
    """CSV text pieces of rendered chunks: the header once (also for no rows), then the rows."""
    first = True
    for frame in frames:
        yield frame[names].to_csv(index=False, header=first)
        first = False
    if first:
        yield pd.DataFrame(columns=names).to_csv(index=False)


def consume_text(storage, dataset, consume, edition=None):
    """``consume(pieces)`` over the canonical CSV rendering streamed in bounded pieces, inside one consistent read;
    returns its result, or None when the dataset was never written (``consume`` not called)."""
    db = storage.database_for(dataset)
    with db.read() as con:
        found = _locate(con, dataset, edition)
        if found is None:
            return None
        table, specs, seq = found
        if not specs:
            return consume(iter([""]))
        names = [s["name"] for s in specs]
        return consume(
            _csv_pieces(_render_frames(con, table, dataset, specs, seq, names), names)
        )


def read_text(storage, dataset, edition=None):
    """Canonical CSV rendering of the dataset (deterministic for the stored data); None when never written."""
    return consume_text(storage, dataset, "".join, edition)


def _sha256_pieces(pieces):
    h = hashlib.sha256()
    for piece in pieces:
        h.update(piece.encode("utf-8"))
    return h.hexdigest()


def _text_exact(spec):
    """True when SQL computes the column's canonical text exactly (DOUBLE and pandas-format timestamps are
    formatted in Python)."""
    kind = spec["type"]
    if kind == "DOUBLE":
        return False
    return not (
        kind in ("TIMESTAMP", "TIMESTAMPTZ")
        and spec.get("format") in (None, PANDAS_FORMAT)
    )


def select_text(storage, dataset, edition=None, columns=None, where=None, latest=None):
    """Canonical CSV text of a selection: exactly ``read_text`` reduced to the selected rows and columns.

    ``columns``: projection (dataset order kept; names the dataset lacks are ignored). ``where``: {column: [texts]}
    keeps rows whose canonical text in that column is one of the texts ('' = empty; a column the dataset lacks is
    empty in every row). ``latest``: {'by': [columns], 'max': column} keeps, per distinct ``by`` texts, the row with
    the greatest ``max`` text (ties: the last row). Rows keep the dataset order. Filters and grouping run in SQL when
    SQL computes the columns' text exactly, else on the rendered text in pandas. None when never written."""
    db = storage.database_for(dataset)
    with db.read() as con:
        found = _locate(con, dataset, edition)
        if found is None:
            return None
        table, specs, seq = found
        if not specs:
            return ""
        by_name = {s["name"]: s for s in specs}
        names = [s["name"] for s in specs]
        keep = names if columns is None else [n for n in names if n in set(columns)]
        where = {c: [str(v) for v in values] for c, values in (where or {}).items()}
        for c, values in where.items():
            if not values or (
                c not in by_name and "" not in values
            ):  # no row can match
                return pd.DataFrame(columns=keep).to_csv(index=False)
        where = {c: v for c, v in where.items() if c in by_name}
        latest_cols = [*latest["by"], latest["max"]] if latest else []
        needed = [
            n
            for n in names
            if n in set(keep) | set(where) | {c for c in latest_cols if c in by_name}
        ]
        text = lambda c: f"coalesce({_render_expr(by_name[c], True)}, '')"
        conds, post_where = [], {}
        for c, values in where.items():
            if _text_exact(by_name[c]):
                conds.append(f"{text(c)} IN ({', '.join(_lit(v) for v in values)})")
            else:
                post_where[c] = set(values)
        sql_latest = (
            bool(latest)
            and all(c not in by_name or _text_exact(by_name[c]) for c in latest_cols)
            and not post_where
        )
        qualify = None
        if sql_latest:
            part = (
                ", ".join(text(c) if c in by_name else "''" for c in latest["by"])
                or "''"
            )
            order = text(latest["max"]) if latest["max"] in by_name else "''"
            qualify = f"row_number() OVER (PARTITION BY {part} ORDER BY {order} DESC, _ord DESC) = 1"
        frames = _render_frames(con, table, dataset, specs, seq, needed, conds, qualify)
        if post_where:
            frames = (
                f[np.logical_and.reduce([f[c].isin(v) for c, v in post_where.items()])]
                for f in frames
            )
        if not latest or sql_latest:
            return "".join(_csv_pieces(frames, keep))
        frame = (
            pd.concat(list(frames), ignore_index=True)
            if needed
            else pd.DataFrame(columns=keep)
        )
    cols = [c for c in latest["by"] if c in frame.columns]
    frame = frame.assign(
        _max=frame[latest["max"]] if latest["max"] in frame.columns else "",
        _pos=range(len(frame)),
    ).sort_values(["_max", "_pos"], kind="stable")
    frame = frame.groupby(cols, sort=False).tail(1) if cols else frame.tail(1)
    frame = frame.sort_values("_pos").drop(columns=["_max", "_pos"])
    return frame.reindex(columns=keep).to_csv(index=False)


def digest(storage, dataset, edition=None, persist=True):
    """SHA-256 of ``read_text`` (cached per revision / edition); None when never written. ``persist=False`` never
    writes (readers such as the web server's CLI): an uncached digest is computed and not stored."""
    db = storage.database_for(dataset)
    with db.read() as con:
        if not registry_exists(con):
            return None
        info = _info(con, dataset)
        if info is None:
            return None
        if edition is None:
            if info["kind"] != "snapshot":
                return None
            if (
                info["canonical_sha256"]
                and info["canonical_revision"] == info["revision"]
            ):
                return info["canonical_sha256"]
            revision = info["revision"]
        else:
            e = _edition_info(con, dataset, edition)
            if e is None:
                return None
            if e["canonical_sha256"]:
                return e["canonical_sha256"]
    value = consume_text(
        storage, dataset, _sha256_pieces, edition
    )  # streamed: never the whole text in memory
    if value is None or not persist:
        return value
    with db.write(mark=None) as con:
        if edition is None:
            con.execute(
                "UPDATE _datasets SET canonical_sha256 = ?, canonical_revision = ? WHERE dataset = ? "
                "AND revision = ?",
                [value, revision, dataset, revision],
            )
        else:
            con.execute(
                "UPDATE _dataset_editions SET canonical_sha256 = ? WHERE dataset = ? AND edition = ?",
                [value, dataset, edition],
            )
    return value


def stamp(storage, dataset, edition=None):
    """{'revision', 'updated_at', 'rows'} of a dataset (editions: seq/created_at); None when never written."""
    db = storage.database_for(dataset)
    if not db.path.exists():
        return None
    with db.read() as con:
        if not registry_exists(con):
            return None
        if edition is None:
            row = one(
                con,
                "SELECT revision, updated_at, row_count FROM _datasets WHERE dataset = ? AND kind = 'snapshot'",
                [dataset],
            )
        else:
            row = one(
                con,
                "SELECT seq, created_at, row_count FROM _dataset_editions WHERE dataset = ? AND edition = ?",
                [dataset, edition],
            )
    if row is None:
        return None
    token = (
        f"r{row[0]}"
        if edition is None
        else f"e{row[0]}.{int(row[1].timestamp() * 1e6)}"
    )
    return {"revision": row[0], "updated_at": row[1], "rows": row[2], "token": token}


def exists(storage, dataset, edition=None):
    db = storage.database_for(dataset)
    if not db.path.exists():
        return False
    with db.read() as con:
        return _locate(con, dataset, edition) is not None


def delete(storage, dataset, legacy_path=None, priority="normal"):
    """Remove a snapshot dataset (its rows, view and registry row); returns True if it existed.

    Its CSV export at ``legacy_path`` is removed only when it is still exactly the last export (a file this layer
    did not write is never deleted). Editions are immutable and are not deleted here.
    """
    db = storage.database_for(dataset)
    if not db.path.exists():
        return False
    with db.write(priority=priority) as con:
        if not registry_exists(con):
            return False
        info = _info(con, dataset)
        if info is None:
            return False
        if info["kind"] != "snapshot":
            raise StorageError(f"{dataset} holds editions; they are not deleted")
        con.execute(
            f"DELETE FROM {_q(info['table_name'])} WHERE _dataset = ?", [dataset]
        )
        con.execute(f"DROP VIEW IF EXISTS {_q(info['view_name'])}")
        con.execute("DELETE FROM _datasets WHERE dataset = ?", [dataset])
        last_export = info["export_sha256"]
    if (
        legacy_path is not None
        and Path(legacy_path).exists()
        and last_export
        and sha256_file(legacy_path) == last_export
    ):
        Path(legacy_path).unlink()
    return True


def editions(storage, dataset):
    db = storage.database_for(dataset)
    with db.read() as con:
        if not registry_exists(con):
            return []
        return [
            r[0]
            for r in con.execute(
                "SELECT edition FROM _dataset_editions WHERE dataset = ? ORDER BY seq",
                [dataset],
            ).fetchall()
        ]


def listing(storage, database=None):
    out = []
    names = (
        [database]
        if database
        else [n for n, d in storage.databases.items() if d.engine == "duckdb"]
    )
    for name in names:
        db = storage.database(name)
        if not db.path.exists():
            continue
        with db.read() as con:
            if not registry_exists(con):
                continue
            for r in con.execute(
                "SELECT dataset, table_name, view_name, kind, legacy_path, row_count, revision, "
                "updated_at, rows_inserted, rows_deleted FROM _datasets "
                "WHERE kind = 'snapshot' ORDER BY dataset"
            ).fetchall():
                out.append(
                    dict(
                        database=name,
                        dataset=r[0],
                        table=r[1],
                        view=r[2],
                        kind=r[3],
                        legacy_path=r[4],
                        rows=r[5],
                        revision=r[6],
                        updated_at=r[7],
                        last_inserted=r[8],
                        last_deleted=r[9],
                        edition=None,
                    )
                )
            for r in con.execute(
                "SELECT e.dataset, e.edition, e.legacy_path, e.row_count, e.created_at, d.table_name, "
                "d.view_name, e.seq, e.rows_inserted, e.rows_deleted FROM _dataset_editions e "
                "JOIN _datasets d USING (dataset) ORDER BY e.dataset, e.seq"
            ).fetchall():
                out.append(
                    dict(
                        database=name,
                        dataset=r[0],
                        table=r[5],
                        view=r[6],
                        kind="edition",
                        legacy_path=r[2],
                        rows=r[3],
                        revision=r[7],
                        updated_at=r[4],
                        last_inserted=r[8],
                        last_deleted=r[9],
                        edition=r[1],
                    )
                )
    return out


# -- exports (optional, user-facing) --------------------------------------------------------------------------
def export(storage, dataset, path, fmt="csv", edition=None):
    """Write the dataset to ``path`` as CSV (canonical rendering) or Parquet (native types); returns the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        text = read_text(storage, dataset, edition)
        if text is None:
            raise FileNotFoundError(f"dataset {dataset} not stored")
        _atomic_text(path, text)
        return path
    if fmt != "parquet":
        raise ValueError("fmt must be 'csv' or 'parquet'")
    database, select = sql(storage, dataset, edition)
    tmp = path.with_name(path.name + ".tmp")
    with storage.read(database) as con:
        con.execute(f"COPY ({select}) TO {_lit(str(tmp))} (FORMAT PARQUET)")
    os.replace(tmp, path)
    return path


def export_all(storage, database=None, fmt="csv", directory=None):
    """Write every dataset with a legacy path (or into ``directory``); returns files written."""
    written = 0
    for item in listing(storage, database):
        if item["edition"] is not None or not item["legacy_path"]:
            continue
        target = (
            storage.root / item["legacy_path"]
            if directory is None
            else Path(directory)
            / (item["dataset"] + (".csv" if fmt == "csv" else ".parquet"))
        )
        if directory is None and fmt == "csv":
            written += bool(
                _export_legacy(
                    storage,
                    storage.database(item["database"]),
                    item["dataset"],
                    None,
                    target,
                )
            )
        else:
            export(storage, item["dataset"], target, fmt)
            written += 1
    return written


def _legacy_rel(storage, path):
    if path is None:
        return None
    return _rel(storage, path) or os.fspath(path)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _maybe_export(storage, db, dataset, edition, legacy_path, force=False):
    """Automatic CSV export at the legacy path, only when SR_STORAGE_EXPORTS=1 (default off)."""
    if legacy_path is None or not storage.settings.exports:
        return
    if not force and Path(legacy_path).exists():
        return
    _export_legacy(storage, db, dataset, edition, legacy_path)


def _export_legacy(storage, db, dataset, edition, path):
    """Write the CSV export unless that would overwrite a pre-existing file this layer did not write."""
    path = Path(path)
    text = read_text(storage, dataset, edition) or ""
    value = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with db.read() as con:
        last = (
            (_edition_info(con, dataset, edition) or {}).get("export_sha256")
            if edition is not None
            else (_info(con, dataset) or {}).get("export_sha256")
        )
    blocked = None
    if (
        path.exists()
        and not storage.settings.export_adopt
        and sha256_file(path) not in (last, value)
    ):
        blocked = (
            f"{path} exists and was not written by the storage layer; not overwritten "
            "(SR_STORAGE_EXPORT_ADOPT=1 allows it)"
        )
    if blocked is None:
        _atomic_text(path, text)
    with db.write(mark=None) as con:
        if edition is None:
            con.execute(
                "UPDATE _datasets SET export_sha256 = ?, export_blocked = ? WHERE dataset = ?",
                [None if blocked else value, blocked, dataset],
            )
        else:
            con.execute(
                "UPDATE _dataset_editions SET export_sha256 = ? WHERE dataset = ? AND edition = ?",
                [None if blocked else value, dataset, edition],
            )
    return blocked is None


def _atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
