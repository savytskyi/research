"""Compact, immutable, content-addressed storage for Oil Market assessments (research.duckdb).

Logical identity is unchanged: every frozen object and saved assessment is still named by
the SHA-256 of its canonical JSON bytes (``json.dumps(sort_keys=True, separators=(',', ':'),
allow_nan=False)``), so every existing reference (``objects/<sha>.json``, history ``sha256``)
keeps resolving and every reconstruction is verified byte-for-byte.

Storage (since 2026-12-08): schema ``assessment_store`` of research.duckdb
(storage/schema/research/assessment_store/0001_store.sql)::

    blobs(sha256, size, content)   gzip chunk; sha256 names the *uncompressed* bytes
    objects(sha256, size, node)    gzip node tree of logical object sha256

Until then the same records were files under ``data/derived/oil_market/cas`` (``<aa>/<sha>.gz``,
``refs/<aa>/<sha>.json.gz``), one file per chunk on the USB HDD: a run writing ~1,200 new chunks spent
35 minutes in file creation. Those files are still read (after the database, never written), so every
assessment saved before keeps resolving.

A node tree is the logical JSON value in which large containers are replaced by chunked
references, so unchanged content is stored once across all assessments:

* ``{"$rows": [blob...], "$vol": blob|null}``: a list of objects. Rows are split at
  content-defined boundaries (by row id), so one changed row rewrites one chunk. Fields
  that change every day without new information (``VOLATILE``) are stored once per list
  as columns in the ``$vol`` blob, so the stable rows dedupe across days.
* ``{"$map": [blob...]}``: a large object; chunks hold sorted ``[key, node]`` pairs.
* ``{"$list": [blob...]}``: any other large list; chunks hold encoded items.
* ``{"$raw": blob}``: bytes that were not canonical JSON, kept verbatim.

Writes: new blobs and objects are kept in memory and committed in bounded transactions (``FLUSH_BYTES``
of uncompressed content each, set-based ``INSERT OR IGNORE``, never one row per transaction): when the
buffer is full, on ``flush()``, and finally inside the publication transaction (assessment/history.py).
Blobs are committed before the objects that reference them, so a committed object is always complete.
Rows are only inserted, never updated or deleted: a retried or interrupted run can only add rows that are
already, or not yet, referenced; an assessment exists only once its publication row is committed.
"""

import gzip
import hashlib
import json
import os
from collections import OrderedDict
from pathlib import Path

DATABASE = "research"
SCHEMA = "assessment_store"
FLUSH_BYTES = int(float(os.environ.get("ASSESSMENT_STORE_FLUSH_MB", "64")) * 2**20)
READ_BATCH = 2000
FORMAT = "oil-market-cas-v1"
VOLATILE = ("age_days", "last_success_at", "last_upstream_success_at")
MIN_ROWS = 64  # lists shorter than this stay inline in their parent
MIN_KEYS = 256  # objects with fewer keys stay inline in their parent
ROW_TARGET = 128  # average rows per chunk (content-defined)
ROW_MAX = 1024
MARKERS = ("$rows", "$map", "$list", "$raw", "$vol")


from backend.common.common import canonical_json_bytes as canonical


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def _strict_loads(content):
    def reject(value):
        raise ValueError("Non-finite JSON constant: " + value)

    return json.loads(content, parse_constant=reject)


def _boundary(key, target):
    return int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) % target == 0


def _row_key(row):
    for field in ("id", "key", "date", "period", "asset_id", "country"):
        value = row.get(field)
        if isinstance(value, str):
            return value
    return sha256(canonical(row))


def _split(items, keys, target=ROW_TARGET, maximum=ROW_MAX):
    chunks, current = [], []
    for item, key in zip(items, keys):
        current.append(item)
        if len(current) >= maximum or _boundary(key, target):
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


class Store:
    """The assessment store of ``root``: research.duckdb, then the legacy filesystem store (read only)."""

    def __init__(self, root, *, cache_size=512):
        self.root = Path(root)
        self.output = self.root / "data/derived/oil_market"
        self.directory = (
            self.output / "cas"
        )  # legacy filesystem store: read, never written
        self.legacy = self.output / "objects"
        self._cache = OrderedDict()
        self._cache_size = cache_size
        self._blobs = {}  # sha -> uncompressed bytes, not yet committed
        self._objects = {}  # sha -> (size, canonical node tree bytes), not yet committed
        self._pending_bytes = 0
        self._known = set()  # objects known to be committed
        self._storage = None
        self.written = dict(blobs=0, blob_bytes=0, refs=0, transactions=0)

    # ---- database ----------------------------------------------------------------------
    def storage(self):
        if self._storage is None:
            import backend.storage as storage

            self._storage = storage.for_root(self.root)
        return self._storage

    def _select(self, sql, keys):
        """Rows of ``sql`` (one ``?`` bound to a VARCHAR[] of ``keys``), in batches; none before the schema exists."""
        import duckdb

        rows = []
        keys = list(keys)
        if not keys:
            return rows
        try:
            with self.storage().read(DATABASE) as con:
                for start in range(0, len(keys), READ_BATCH):
                    rows.extend(
                        con.execute(sql, [keys[start : start + READ_BATCH]]).fetchall()
                    )
        except duckdb.CatalogException:
            return []  # assessment_store not created yet (migration pending): nothing committed there
        return rows

    def _lookup(self, sql, keys):
        """Rows of ``sql`` (``WHERE sha256 = ?``) for each key: primary-key point lookups in one read lease. Content
        reads use this, never ``= ANY(list)``, which DuckDB runs as a scan of the whole table: over a multi-GB blob
        table that scan exhausted the read memory limit (2026-12-08, recovered assessments with 200+ blobs)."""
        import duckdb

        rows = []
        if not keys:
            return rows
        try:
            with self.storage().read(DATABASE) as con:
                for key in keys:
                    rows.extend(con.execute(sql, [key]).fetchall())
        except duckdb.CatalogException:
            return []  # assessment_store not created yet (migration pending): nothing committed there
        return rows

    def _blob_contents(self, keys):
        """{sha256: content} of stored blobs, in one read: the rowid of each key by primary-key lookup, then one query
        per storage vector (2048 rows) for all requested keys in it. Fetching one row of a large-BLOB column reads its
        whole vector (~170 ms on the storage HDD), so per-key fetches made an assessment with 800 blobs take minutes;
        evidence of one assessment was written together and shares few vectors (2026-12-09)."""
        import duckdb

        if not keys:
            return {}
        out = {}
        try:
            with self.storage().read(DATABASE) as con:
                groups = {}
                for key in keys:
                    found = con.execute(
                        f"SELECT rowid FROM {SCHEMA}.blobs WHERE sha256 = ?", [key]
                    ).fetchall()
                    if found:
                        groups.setdefault(found[0][0] // 2048, []).append(key)
                for vector, members in sorted(groups.items()):
                    for start in range(0, len(members), 256):
                        part = members[start : start + 256]
                        out.update(
                            con.execute(
                                f"SELECT sha256, content FROM {SCHEMA}.blobs WHERE rowid >= ? AND rowid < ? "
                                f"AND sha256 IN ({', '.join('?' * len(part))})",
                                [vector * 2048, (vector + 1) * 2048, *part],
                            ).fetchall()
                        )
        except duckdb.CatalogException:
            return {}  # assessment_store not created yet (migration pending): nothing committed there
        return out

    def pending(self):
        return dict(
            blobs=len(self._blobs),
            objects=len(self._objects),
            bytes=self._pending_bytes,
        )

    def flush(self, con=None):
        """Commit every buffered blob, then every buffered object. ``con``: an open write transaction on
        research.duckdb to join (the publication); otherwise bounded transactions of ``FLUSH_BYTES`` each."""
        if not self._blobs and not self._objects:
            return
        blobs, objects = self._blobs, self._objects
        existing = {
            r[0]
            for r in (
                self._select(
                    f"SELECT sha256 FROM {SCHEMA}.blobs WHERE sha256 = ANY(?::VARCHAR[])",
                    blobs,
                )
                if con is None
                else _rows_in(con, f"{SCHEMA}.blobs", blobs)
            )
        }
        rows = [
            (sha, len(content), gzip.compress(content, compresslevel=6, mtime=0))
            for sha, content in blobs.items()
            if sha not in existing
        ]
        refs = [
            (sha, size, gzip.compress(node, mtime=0))
            for sha, (size, node) in objects.items()
        ]
        if con is not None:
            _insert(con, "blobs", rows)
            _insert(con, "objects", refs)
        else:
            for table, batch in [("blobs", b) for b in _batches(rows)] + [
                ("objects", b) for b in _batches(refs)
            ]:
                with self.storage().write(DATABASE, mark=None) as write:
                    _insert(write, table, batch)
                self.written["transactions"] += 1
        self.written["blobs"] += len(rows)
        self.written["blob_bytes"] += sum(len(r[2]) for r in rows)
        self.written["refs"] += len(refs)
        self._known.update(objects)
        for sha, content in blobs.items():
            self._remember(sha, content)
        self._blobs, self._objects, self._pending_bytes = {}, {}, 0

    def _buffer(self, nbytes):
        self._pending_bytes += nbytes
        if self._pending_bytes >= FLUSH_BYTES:
            self.flush()

    # ---- legacy filesystem store (read only) ---------------------------------------------
    def blob_path(self, sha):
        return self.directory / sha[:2] / f"{sha}.gz"

    def ref_path(self, sha):
        return self.directory / "refs" / sha[:2] / f"{sha}.json.gz"

    # ---- blobs -----------------------------------------------------------------------
    def put_blob(self, content):
        sha = sha256(content)
        if sha not in self._blobs and sha not in self._cache:
            self._blobs[sha] = content
            self._buffer(len(content))
        return sha

    def _remember(self, sha, content):
        # Large verbatim objects already have a durable copy. Keep the LRU for
        # small chunks so that reading/writing a few large slices stays bounded.
        if len(content) > 4 * 2**20:
            return
        self._cache[sha] = content
        self._cache.move_to_end(sha)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def blobs(self, shas):
        """{sha: verified uncompressed bytes} for every sha: buffer, cache, database (one batched read), legacy file."""
        found, missing = {}, []
        for sha in dict.fromkeys(shas):
            if sha in self._blobs:
                found[sha] = self._blobs[sha]
            elif sha in self._cache:
                self._cache.move_to_end(sha)
                found[sha] = self._cache[sha]
            else:
                missing.append(sha)
        stored = self._blob_contents(missing)
        for sha in missing:
            packed = stored.get(sha)
            content = gzip.decompress(
                packed if packed is not None else self.blob_path(sha).read_bytes()
            )
            if sha256(content) != sha:
                raise ValueError(f"CAS blob checksum mismatch: {sha}")
            self._remember(sha, content)
            found[sha] = content
        return found

    def get_blob(self, sha):
        return self.blobs([sha])[sha]

    # ---- node trees ------------------------------------------------------------------
    def _encode(self, value):
        if isinstance(value, list):
            if len(value) >= MIN_ROWS and all(isinstance(item, dict) for item in value):
                return self._encode_rows(value)
            if len(value) >= MIN_ROWS:
                encoded = [self._encode(item) for item in value]
                keys = [sha256(canonical(item)) for item in encoded]
                return {
                    "$list": [
                        self.put_blob(canonical(chunk))
                        for chunk in _split(encoded, keys)
                    ]
                }
            return [self._encode(item) for item in value]
        if isinstance(value, dict):
            if any(key in MARKERS for key in value):
                raise ValueError("Object uses a reserved CAS marker key")
            if len(value) >= MIN_KEYS:
                pairs = [[key, self._encode(value[key])] for key in sorted(value)]
                return {
                    "$map": [
                        self.put_blob(canonical(chunk))
                        for chunk in _split(
                            pairs, [p[0] for p in pairs], target=256, maximum=2048
                        )
                    ]
                }
            return {key: self._encode(item) for key, item in value.items()}
        return value

    def _encode_rows(self, rows):
        if any(key in MARKERS for row in rows for key in row):
            raise ValueError("Row uses a reserved CAS marker key")
        columns = {}
        for field in VOLATILE:
            present = [field in row for row in rows]
            if any(present):
                columns[field] = dict(
                    values=[row.get(field) for row in rows],
                    absent=[i for i, flag in enumerate(present) if not flag],
                )
        stable = (
            [{k: v for k, v in row.items() if k not in columns} for row in rows]
            if columns
            else rows
        )
        chunks = _split(stable, [_row_key(row) for row in stable])
        node = {"$rows": [self.put_blob(canonical(chunk)) for chunk in chunks]}
        node["$vol"] = (
            self.put_blob(canonical(dict(n=len(rows), columns=columns)))
            if columns
            else None
        )
        return node

    def _decode(self, node):
        if isinstance(node, list):
            return [self._decode(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$rows" in node:
            content = self.blobs(
                node["$rows"] + ([node["$vol"]] if node.get("$vol") else [])
            )
            rows = []
            for sha in node["$rows"]:
                rows.extend(_strict_loads(content[sha]))
            if node.get("$vol"):
                vol = _strict_loads(content[node["$vol"]])
                if vol["n"] != len(rows):
                    raise ValueError("CAS volatile column length mismatch")
                for field, column in vol["columns"].items():
                    absent = set(column["absent"])
                    for i, value in enumerate(column["values"]):
                        if i not in absent:
                            rows[i][field] = value
            return rows
        if "$map" in node:
            content = self.blobs(node["$map"])
            result = {}
            for sha in node["$map"]:
                for key, item in _strict_loads(content[sha]):
                    result[key] = self._decode(item)
            return result
        if "$list" in node:
            content = self.blobs(node["$list"])
            result = []
            for sha in node["$list"]:
                result.extend(
                    self._decode(item) for item in _strict_loads(content[sha])
                )
            return result
        return {key: self._decode(item) for key, item in node.items()}

    # ---- logical objects -------------------------------------------------------------
    def has(self, sha):
        if sha in self._objects or sha in self._known:
            return True
        if (
            self._select(
                f"SELECT 1 FROM {SCHEMA}.objects WHERE sha256 = ANY(?::VARCHAR[])",
                [sha],
            )
            or self.ref_path(sha).exists()
        ):
            self._known.add(sha)
            return True
        return False

    def preload(self, shas):
        """Record which of ``shas`` are committed objects, in one batched read (callers then use ``has``)."""
        shas = [
            s
            for s in dict.fromkeys(shas)
            if s and s not in self._known and s not in self._objects
        ]
        self._known.update(
            r[0]
            for r in self._select(
                f"SELECT sha256 FROM {SCHEMA}.objects WHERE sha256 = ANY(?::VARCHAR[])",
                shas,
            )
        )

    def _put_node(self, sha, size, node):
        packed = canonical(dict(format=FORMAT, sha256=sha, size=size, node=node))
        self._objects[sha] = (size, packed)
        self._buffer(len(packed))

    def put_value(self, value, *, verify=True, compact=True):
        """Store canonical JSON, using verbatim blobs for inputs already sharded upstream."""
        raw = canonical(value)
        sha = sha256(raw)
        if self.has(sha):
            return sha
        size = len(raw)
        if not compact:
            self._put_node(sha, size, {"$raw": self.put_blob(raw)})
            return sha
        del raw
        node = self._encode(value)
        if verify and sha256(canonical(self._decode(node))) != sha:
            raise ValueError("CAS round trip changed the object")
        self._put_node(sha, size, node)
        return sha

    def put_bytes(self, content, *, verify=True):
        """Store exact bytes (legacy objects/snapshots). Non-canonical bytes stay verbatim."""
        sha = sha256(content)
        if self.has(sha):
            return sha
        try:
            value = _strict_loads(content)
            exact = canonical(value) == content
        except ValueError:
            value, exact = None, False
        if exact:
            del content
            return self.put_value(value, verify=verify)
        self._put_node(sha, len(content), {"$raw": self.put_blob(content)})
        return sha

    def _ref(self, sha):
        if sha in self._objects:
            packed = self._objects[sha][1]
        else:
            stored = self._lookup(
                f"SELECT node FROM {SCHEMA}.objects WHERE sha256 = ?", [sha]
            )
            packed = gzip.decompress(
                stored[0][0] if stored else self.ref_path(sha).read_bytes()
            )
        ref = _strict_loads(packed)
        if ref.get("format") != FORMAT or ref.get("sha256") != sha:
            raise ValueError(f"Invalid CAS ref: {sha}")
        return ref

    def get_bytes(self, sha, *, legacy=None):
        """Exact original bytes, verified. Falls back to a legacy file when not migrated."""
        if self.has(sha):
            node = self._ref(sha)["node"]
            content = (
                self.get_blob(node["$raw"])
                if isinstance(node, dict) and "$raw" in node
                else canonical(self._decode(node))
            )
        else:
            path = legacy if legacy is not None else self.legacy / f"{sha}.json"
            content = Path(path).read_bytes()
        if sha256(content) != sha:
            raise ValueError(f"Assessment object checksum mismatch: {sha}")
        return content

    def get_value(self, sha, *, legacy=None, verify=True):
        if self.has(sha) and not verify:
            node = self._ref(sha)["node"]
            return (
                _strict_loads(self.get_blob(node["$raw"]))
                if isinstance(node, dict) and "$raw" in node
                else self._decode(node)
            )
        return _strict_loads(self.get_bytes(sha, legacy=legacy))

    def references(self, sha):
        """Every blob a logical object needs (for garbage collection and audits)."""
        found = set()

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                if "$raw" in node:
                    found.add(node["$raw"])
                elif "$rows" in node:
                    found.update(node["$rows"])
                    if node.get("$vol"):
                        found.add(node["$vol"])
                elif "$map" in node or "$list" in node:
                    for blob in node.get("$map") or node.get("$list"):
                        found.add(blob)
                        for item in _strict_loads(self.get_blob(blob)):
                            walk(item[1] if "$map" in node else item)
                else:
                    for item in node.values():
                        walk(item)

        walk(self._ref(sha)["node"])
        return found


def _batches(rows, limit=None):
    """Rows (sha, size, packed) in consecutive batches of at most ``limit`` uncompressed bytes (one row at least)."""
    limit = limit or FLUSH_BYTES
    batch, size = [], 0
    for row in rows:
        if batch and size + row[1] > limit:
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += row[1]
    if batch:
        yield batch


def _rows_in(con, table, keys):
    keys = list(keys)
    rows = []
    for start in range(0, len(keys), READ_BATCH):
        rows.extend(
            con.execute(
                f"SELECT sha256 FROM {table} WHERE sha256 = ANY(?::VARCHAR[])",
                [keys[start : start + READ_BATCH]],
            ).fetchall()
        )
    return rows


def _insert(con, table, rows):
    """One set-based INSERT OR IGNORE of (sha256, size, bytes) rows."""
    if not rows:
        return
    import pyarrow as pa

    column = "content" if table == "blobs" else "node"
    data = pa.table(
        {
            "sha256": pa.array([r[0] for r in rows], pa.string()),
            "size": pa.array([r[1] for r in rows], pa.int64()),
            column: pa.array([r[2] for r in rows], pa.binary()),
        }
    )
    view = f"_assessment_store_{table}"
    con.register(view, data)
    try:
        con.execute(
            f"INSERT OR IGNORE INTO {SCHEMA}.{table} (sha256, size, {column}) SELECT sha256, size, {column} FROM {view}"
        )
    finally:
        con.unregister(view)


_shared = {}


def shared(root):
    """The store of ``root`` shared by one assessment run (its buffer is committed by the publication)."""
    root = Path(root).resolve()
    if root not in _shared:
        _shared[root] = Store(root)
    return _shared[root]


def object_sha(ref):
    """SHA of an assessment-directory reference ``{'directory': 'assessment', 'file': 'objects/<sha>.json'}``."""
    name = Path(ref["file"]).name
    if (
        ref.get("directory") != "assessment"
        or Path(ref["file"]).parent.name != "objects"
        or name != f"{ref['sha256']}.json"
    ):
        raise ValueError("Invalid assessment object reference")
    return ref["sha256"]
