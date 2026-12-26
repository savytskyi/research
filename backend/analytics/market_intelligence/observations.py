"""Physical market observations: qualitative indicator records (initially Brent CFD curve).

Stored in ``physical_observations`` (schema.sql). Never injects numeric values or creates
automatic scenario probabilities from qualitative commentary.

Identity and deduplication
--------------------------
Each record has a stable ``content_hash`` (SHA-256 of its material fields) that is the
primary deduplication key:

* Exact reimport of the same content is idempotent — the existing record is returned
  unchanged, approval status preserved.
* A distinct observation from the same source on the same date receives a new record
  (different evidence_excerpt → different content_hash).
* Multiple distinct observations about the same indicator within one article are each
  stored separately.

For Hermes-origin observations, ``source_article_id`` (``{hermes_event_id}::{index}``)
provides a stable per-article-item identifier used to detect and handle content changes:

* Changed Hermes content on an **approved** record → new draft created for review; the
  approved record is left intact.
* Changed Hermes content on a **draft** record → updated in place.
* Hermes can never promote its own observation to approved; that is a manual step.

The ``dedupe_key`` (``indicator_id|publication_date|source_name``) is kept for display
grouping but is no longer the unique identity key.

Material fields (used in content_hash and to identify a material change)
-------------------------------------------------------------------------
indicator_id, publication_date, source_name, evidence_excerpt,
market_structure, structure_change, observation_date, report_period,
agrees_with_futures, futures_structure
"""

from datetime import datetime, timezone
import hashlib
import re

MARKET_STRUCTURES = (
    "contango",
    "backwardation",
    "flat",
    "flattening",
    "steepening",
    "mixed",
    "unknown",
)
STRUCTURE_CHANGES = ("weakening", "strengthening", "unchanged", "mixed", "unknown")
CLASSIFICATIONS = ("reported_fact", "analyst_opinion")
ORIGINS = ("manual", "hermes")
STATUSES = ("draft", "approved")

# Known indicators. New indicators can be added here; the schema is generic.
KNOWN_INDICATORS = {
    "brent_cfd_curve": {
        "name": "Physical Brent CFD curve",
        "benchmark": "Brent CFD",
        "region": "North Sea",
    },
}

# Fields whose combination identifies materially distinct content. Any change here
# on a Hermes-origin observation that is already approved creates a new draft.
_MATERIAL_FIELDS = (
    "indicator_id",
    "publication_date",
    "source_name",
    "evidence_excerpt",
    "market_structure",
    "structure_change",
    "observation_date",
    "report_period",
    "agrees_with_futures",
    "futures_structure",
)


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_dedupe_key(indicator_id, publication_date, source_name):
    parts = [
        re.sub(r"\s+", "_", indicator_id.strip().lower()),
        publication_date.strip(),
        re.sub(r"\s+", "_", source_name.strip().lower()),
    ]
    return "|".join(parts)


def _compute_content_hash(obs):
    """SHA-256 of the normalized material fields, as a hex string."""
    parts = []
    for f in _MATERIAL_FIELDS:
        v = obs.get(f)
        if v is None:
            parts.append("")
        else:
            parts.append(str(v).strip().lower())
    blob = "\x00".join(parts).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class ObservationError(ValueError):
    pass


def _require_str(data, key, max_len=1000):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ObservationError(f"{key} is required and must be a non-empty string")
    if len(value) > max_len:
        raise ObservationError(f"{key} must be at most {max_len} characters")
    return value.strip()


def _opt_str(data, key, max_len=1000):
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ObservationError(f"{key} must be a string")
    value = value.strip()
    if len(value) > max_len:
        raise ObservationError(f"{key} must be at most {max_len} characters")
    return value or None


def _opt_enum(data, key, allowed):
    value = data.get(key)
    if value is None:
        return None
    if value not in allowed:
        raise ObservationError(f"{key} must be one of: {', '.join(allowed)}")
    return value


def _require_date(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", value.strip()
    ):
        raise ObservationError(f"{key} must be a date in YYYY-MM-DD format")
    return value.strip()


def _opt_date(data, key):
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", value.strip()
    ):
        raise ObservationError(f"{key} must be a date in YYYY-MM-DD format or omitted")
    return value.strip()


def validate(data, *, origin="manual", hermes_event_id=None):
    """Return a normalized, validated observation dict or raise ObservationError."""
    indicator_id = _require_str(data, "indicator_id", 80)
    if not re.fullmatch(r"[a-z0-9_]{1,80}", indicator_id):
        raise ObservationError(
            "indicator_id must be lowercase alphanumeric with underscores"
        )

    indicator_name = _opt_str(data, "indicator_name", 200)
    if indicator_name is None:
        # Fall back to known indicator registry
        if indicator_id in KNOWN_INDICATORS:
            indicator_name = KNOWN_INDICATORS[indicator_id]["name"]
        else:
            raise ObservationError("indicator_name is required for unknown indicators")

    publication_date = _require_date(data, "publication_date")
    source_name = _require_str(data, "source_name", 200)
    evidence_excerpt = _require_str(data, "evidence_excerpt", 4000)

    classification = data.get("classification", "reported_fact")
    if classification not in CLASSIFICATIONS:
        raise ObservationError(
            f"classification must be one of: {', '.join(CLASSIFICATIONS)}"
        )

    has_numeric = data.get("has_numeric_values", False)
    if not isinstance(has_numeric, bool) and has_numeric not in (0, 1):
        raise ObservationError("has_numeric_values must be true/false or 0/1")

    agrees = data.get("agrees_with_futures")
    if agrees is not None and agrees not in (True, False, 1, 0):
        raise ObservationError(
            "agrees_with_futures must be true/false or 0/1 or omitted"
        )
    if isinstance(agrees, bool):
        agrees = 1 if agrees else 0

    status = data.get("status", "approved" if origin == "manual" else "draft")
    if status not in STATUSES:
        raise ObservationError(f"status must be one of: {', '.join(STATUSES)}")

    defaults = KNOWN_INDICATORS.get(indicator_id, {})

    obs = {
        "indicator_id": indicator_id,
        "indicator_name": indicator_name,
        "benchmark": _opt_str(data, "benchmark", 100) or defaults.get("benchmark"),
        "region": _opt_str(data, "region", 100) or defaults.get("region"),
        "source_name": source_name,
        "source_author": _opt_str(data, "source_author", 200),
        "source_url": _opt_str(data, "source_url", 2000),
        "publication_date": publication_date,
        "report_period": _opt_str(data, "report_period", 20),
        "observation_date": _opt_date(data, "observation_date"),
        "market_structure": _opt_enum(data, "market_structure", MARKET_STRUCTURES),
        "structure_change": _opt_enum(data, "structure_change", STRUCTURE_CHANGES),
        "evidence_excerpt": evidence_excerpt,
        "classification": classification,
        "has_numeric_values": 1 if has_numeric else 0,
        "futures_structure": _opt_enum(
            data, "futures_structure", MARKET_STRUCTURES + (None,)
        )
        if "futures_structure" in data
        else None,
        "agrees_with_futures": agrees,
        "origin": origin,
        "hermes_event_id": hermes_event_id,
        "status": status,
        "dedupe_key": _make_dedupe_key(indicator_id, publication_date, source_name),
        "source_article_id": None,  # set by caller for Hermes imports
    }
    obs["content_hash"] = _compute_content_hash(obs)
    return obs


def _fix_futures_structure(data):
    """futures_structure uses same enum as market_structure but _opt_enum doesn't allow None in the tuple cleanly."""
    value = data.get("futures_structure")
    if value is None:
        return None
    if value not in MARKET_STRUCTURES:
        raise ObservationError(
            f"futures_structure must be one of: {', '.join(MARKET_STRUCTURES)}"
        )
    return value


_INSERT_COLS = (
    "indicator_id",
    "indicator_name",
    "benchmark",
    "region",
    "source_name",
    "source_author",
    "source_url",
    "publication_date",
    "report_period",
    "observation_date",
    "market_structure",
    "structure_change",
    "evidence_excerpt",
    "classification",
    "has_numeric_values",
    "futures_structure",
    "agrees_with_futures",
    "origin",
    "hermes_event_id",
    "status",
    "dedupe_key",
    "content_hash",
    "source_article_id",
    "created_at",
    "updated_at",
)

_UPDATE_COLS = (
    "indicator_name",
    "benchmark",
    "region",
    "source_author",
    "source_url",
    "report_period",
    "observation_date",
    "market_structure",
    "structure_change",
    "evidence_excerpt",
    "classification",
    "has_numeric_values",
    "futures_structure",
    "agrees_with_futures",
    "hermes_event_id",
    "content_hash",
    "updated_at",
)


def save(db, params, *, origin="manual", hermes_event_id=None, article_index=None):
    """Validate and upsert an observation. Returns (id, created: bool).

    Identity resolution order:
    1. Explicit ``id`` → update that row unconditionally (manual edit path).
    2. ``content_hash`` match → exact duplicate, return existing record unchanged (idempotent).
    3. ``source_article_id`` match (Hermes imports) → update draft in place or, if already
       approved, create a new draft for review while leaving the approved record intact.
    4. Fall through → insert a new record.

    ``hermes_event_id`` and ``article_index`` are used only by the Hermes importer to build
    the stable ``source_article_id`` (``{event_id}::{index}``). Manual callers leave both None.
    Hermes can never promote its own observation to approved; that is a manual review step.
    """
    if "futures_structure" in params:
        params = dict(params, futures_structure=_fix_futures_structure(params))
    obs = validate(params, origin=origin, hermes_event_id=hermes_event_id)
    if origin == "hermes" and hermes_event_id and article_index is not None:
        obs["source_article_id"] = f"{hermes_event_id}::{article_index}"

    now = _utc_now()
    obs["created_at"] = now
    obs["updated_at"] = now

    # 1. Explicit id → update that row unconditionally (manual edit path)
    edit_id = params.get("id")
    if edit_id is not None:
        try:
            edit_id = int(edit_id)
        except (TypeError, ValueError):
            raise ObservationError("id must be an integer")
        row = db.execute(
            "SELECT id FROM physical_observations WHERE id = ?", (edit_id,)
        ).fetchone()
        if row is None:
            raise ObservationError(f"Observation not found: {edit_id}")
        sets = ", ".join(f"{c} = ?" for c in _UPDATE_COLS)
        values = [obs[c] for c in _UPDATE_COLS] + [edit_id]
        with db:
            db.execute(f"UPDATE physical_observations SET {sets} WHERE id = ?", values)
        return edit_id, False

    # 2. content_hash match → exact duplicate, idempotent, preserve approval
    existing_hash = db.execute(
        "SELECT id FROM physical_observations WHERE content_hash = ?",
        (obs["content_hash"],),
    ).fetchone()
    if existing_hash:
        return existing_hash["id"], False

    # 3. source_article_id match (Hermes stable per-article-item identity)
    if obs.get("source_article_id"):
        existing_article = db.execute(
            "SELECT id, status FROM physical_observations WHERE source_article_id = ?",
            (obs["source_article_id"],),
        ).fetchone()
        if existing_article:
            if existing_article["status"] == "approved":
                # Content changed on an approved record: create a new draft for review.
                # The approved record is left intact.
                obs["status"] = "draft"
                placeholders = ", ".join("?" * len(_INSERT_COLS))
                values = [obs[c] for c in _INSERT_COLS]
                with db:
                    row_id = db.execute(
                        f"INSERT INTO physical_observations ({', '.join(_INSERT_COLS)}) VALUES ({placeholders}) RETURNING id",
                        values,
                    ).fetchone()[0]
                return row_id, True
            else:
                # Draft: update in place
                sets = ", ".join(f"{c} = ?" for c in _UPDATE_COLS)
                values = [obs[c] for c in _UPDATE_COLS] + [existing_article["id"]]
                with db:
                    db.execute(
                        f"UPDATE physical_observations SET {sets} WHERE id = ?", values
                    )
                return existing_article["id"], False

    # 4. Insert new record
    placeholders = ", ".join("?" * len(_INSERT_COLS))
    values = [obs[c] for c in _INSERT_COLS]
    with db:
        row_id = db.execute(
            f"INSERT INTO physical_observations ({', '.join(_INSERT_COLS)}) VALUES ({placeholders}) RETURNING id",
            values,
        ).fetchone()[0]
    return row_id, True


def approve(db, observation_id):
    """Approve a draft observation (manual review step)."""
    with db:
        changed = db.execute(
            "UPDATE physical_observations SET status = 'approved', updated_at = ? WHERE id = ? AND status = 'draft'",
            (_utc_now(), observation_id),
        ).rowcount
    return changed > 0


def list_observations(db, indicator_id=None, status=None, limit=100):
    """Return all observations ordered by publication_date DESC, id DESC."""
    q = "SELECT * FROM physical_observations WHERE 1=1"
    params = []
    if indicator_id:
        q += " AND indicator_id = ?"
        params.append(indicator_id)
    if status:
        q += " AND status = ?"
        params.append(status)
    q += " ORDER BY publication_date DESC, id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in db.execute(q, params).fetchall()]


def get_observation(db, observation_id):
    row = db.execute(
        "SELECT * FROM physical_observations WHERE id = ?", (observation_id,)
    ).fetchone()
    return dict(row) if row else None


def latest_by_indicator(db, limit=10):
    """One most-recent approved observation per indicator, ordered by publication_date DESC.

    When multiple approved records share the same publication_date for an indicator,
    the one with the highest id (most recently inserted) is returned, making the
    result deterministic.
    """
    rows = db.execute(
        """
        SELECT * FROM physical_observations
        WHERE status = 'approved'
        QUALIFY row_number() OVER (PARTITION BY indicator_id ORDER BY publication_date DESC, id DESC) = 1
        ORDER BY publication_date DESC, id DESC
        LIMIT ?
    """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]
