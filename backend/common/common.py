from pathlib import Path
from datetime import datetime, timezone
from backend.common import testguard as _testguard
import hashlib, json, math, numbers, os, tempfile
from backend.common.paths import ROOT

DATA = ROOT / "data"
STATE = ROOT / "state"
LOGS = ROOT / "logs"
CONFIG = ROOT / "config"


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def finite_float(value):
    """The value as a float, or None when it is missing, not a number or not finite."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def read_json(path, default=None):
    """Read a JSON file, returning ``default`` if it is missing, unreadable or invalid JSON."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def canonical_json_bytes(value):
    """Deterministic compact UTF-8 JSON bytes rejecting NaN/Infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def settings():
    return load_json(CONFIG / "settings.json")


def ensure_parent(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def atomic_write_bytes(path, content, *, before_replace=None):
    """Atomically replace a file, with an optional callback before publication.

    The content is flushed to the drive before the rename. Otherwise a drive that disconnects can keep the new
    name with blocks that were never written (2026-12-22, a futures quote snapshot on the USB drive)."""
    _testguard.check_write_path(path)  # SR_TEST_MODE=1: never a production file
    path = Path(path)
    ensure_parent(path)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace(Path(tmp))
        os.replace(tmp, path)
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink(missing_ok=True)


def atomic_write_json(obj, path, *, mode=None):
    """Replace a JSON file atomically. Keep mkstemp's private mode unless explicitly shared."""
    _testguard.check_write_path(path)
    path = Path(path)
    ensure_parent(path)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(obj, indent=2, ensure_ascii=False))
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def merge_revisions(old, new, key_cols):
    """
    Upsert `new` over `old` by key. Returns merged, count_new_keys, count_changed_existing.
    Changed means at least one non-key value differs after string normalization.
    """
    if old.empty:
        deduped = new.drop_duplicates(key_cols, keep="last").copy()
        return deduped, len(deduped), 0
    if new.empty:
        return old.copy(), 0, 0

    import pandas as pd

    old = old.drop_duplicates(key_cols, keep="last")
    new = new.drop_duplicates(key_cols, keep="last")
    added, changed = revision_keys(old, new, key_cols)
    merged = pd.concat([old, new], ignore_index=True)
    merged = merged.drop_duplicates(key_cols, keep="last")
    return merged, len(added), len(changed)


def revision_keys(old, new, key_cols):
    """Return added and changed keys, comparing the last row for each key."""
    import pandas as pd

    before = old.set_index(key_cols) if not old.empty else pd.DataFrame()
    after = new.set_index(key_cols) if not new.empty else pd.DataFrame()
    before = before.loc[~before.index.duplicated(keep="last")]
    after = after.loc[~after.index.duplicated(keep="last")]
    old_keys, new_keys = set(before.index), set(after.index)
    columns = before.columns.union(after.columns, sort=False)
    before, after = before.reindex(columns=columns), after.reindex(columns=columns)

    def values_equal(left, right):
        left_missing = bool(pd.isna(left))
        right_missing = bool(pd.isna(right))
        if left_missing or right_missing:
            return left_missing and right_missing
        if isinstance(left, numbers.Number) and isinstance(right, numbers.Number):
            # Reading a CSV and writing the same calculated float can alter its
            # final machine-representation digit. Do not report that harmless
            # round trip as a source revision.
            return math.isclose(float(left), float(right), rel_tol=1e-12, abs_tol=1e-12)
        return str(left) == str(right)

    changed = {
        key
        for key in new_keys & old_keys
        if any(
            not values_equal(left, right)
            for left, right in zip(before.loc[key], after.loc[key], strict=True)
        )
    }
    return new_keys - old_keys, changed


def print_summary(name, df, new_rows=0, revised_rows=0, date_col=None):
    print("\n" + "=" * 80)
    print(name)
    print("=" * 80)
    print(f"Rows: {len(df):,} | New: {new_rows:,} | Revised: {revised_rows:,}")
    if date_col and date_col in df.columns and not df.empty:
        d = df[date_col].dropna().astype(str)
        if len(d):
            print(f"Coverage: {d.min()} -> {d.max()}")
    print("\nLast 10 rows:")
    print(df.tail(10).to_string(index=False) if not df.empty else "(empty)")


# Annual source files keep changing after December 31: the last December report
# is published in early January and late corrections follow. Re-check the previous
# year until one check has happened on or after this day of the next year.
PREVIOUS_YEAR_SETTLED = (2, 1)


def previous_year_settled(manifest, year):
    checked = manifest.get("files", {}).get(str(year), {}).get("checked_at_utc")
    month, day = PREVIOUS_YEAR_SETTLED
    return bool(checked) and checked[:10] >= f"{year + 1:04d}-{month:02d}-{day:02d}"


def unpublished_new_year(error, year, today):
    """A new year's file does not exist until its first January report."""
    response = getattr(error, "response", None)
    return (
        response is not None
        and response.status_code == 404
        and year == today.year
        and today.month == 1
    )


# A change in any of these is a revision; descriptions and collector timestamps are not.
OBSERVED_COLUMNS = ("value", "units", "source_status")


def preserve_first_seen(new, old, key):
    """Add first_seen_at and revision_first_seen_at to each observation.

    first_seen_at is when this collector first stored the period and never changes.
    revision_first_seen_at is when it first stored the current value: a revised value
    was not available before that. Existing observations keep both recorded times
    (unknown for rows stored before tracking began). These are collector possession
    times, not the publisher's release timestamp.
    """
    new = new.copy()
    captured = utc_now()
    if old.empty or key not in old.columns:
        new["first_seen_at"] = captured
        new["revision_first_seen_at"] = captured
        return new

    known = old.drop_duplicates(key, keep="last").set_index(key)
    added, revised = revision_keys(
        old.reindex(columns=[key, *OBSERVED_COLUMNS]),
        new.reindex(columns=[key, *OBSERVED_COLUMNS]),
        [key],
    )
    for column, changed in (
        ("first_seen_at", added),
        ("revision_first_seen_at", added | revised),
    ):
        prior = known.reindex(columns=[column])[column].astype(object)
        new[column] = (
            new[key].map(prior).astype(object).mask(new[key].isin(changed), captured)
        )
    return new
