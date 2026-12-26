"""Hermes inbox importer: validated news records -> driver developments, review queue and Hermes catalysts.

    python -m backend.analytics.market_intelligence.hermes [--inbox DIR] [--db PATH] [--dry-run]
    python -m backend.analytics.market_intelligence.hermes --check-config ~/.hermes/scripts/market_intel_config.json

Hermes (~/.hermes/scripts/market_intel_writer.py) writes one ``<event_id>.json`` file per oil-relevant news event
(schema ``hermes-mi/1``) into market_intelligence/data/hermes_inbox/. This module only reads that directory: it never
writes, renames or deletes a file there. Everything it derives goes into the Market Intelligence database.

- Idempotent. Records are keyed on Hermes's ``event_id`` and the file's sha256. An unchanged file is skipped; a file
  whose content changed updates the stored record (``revisions`` + 1) and adds any new driver links, never removes one.
- Invalid files are recorded once per (file, content) in ``hermes_rejects`` and otherwise ignored. A later invalid
  version of a valid record leaves the stored record as it was.
- Linking. Hermes's own driver ids map onto registry drivers (by slug) through driver_vocabulary.json, confirmed by
  HERMES_CONFIRM; KEYWORD_RULES link the registry drivers Hermes has no id for (Hormuz, tanker attacks, US–Iran ...).
  Records nothing links go to
  ``mi_review_queue``, grouped by Hermes's driver ids; Hermes's proposed new driver name (it proposes one only for
  records none of its ids matched) is kept on the item. Drivers' direction and status are never changed here.
- Duplicates. Each driver has one ``driver_events`` row per development. A report joins an existing development of the
  same driver when it was published within DEDUPE_WINDOW_HOURS of that development and shares its rare words
  (rarity-weighted overlap >= DEDUPE_THRESHOLD with any report already in it) or its source URL. Reports are counted
  on the development; they never become separate developments or catalysts.
- Catalysts. Hermes ``catalysts`` items (string or {description, deadline}) become driver_catalysts rows, one per
  driver, normalized text and deadline: a different deadline is a different catalyst. No probability is stored.
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys

from . import vocabulary
from backend.common.paths import ROOT

from backend.common.data_providers import require

DEFAULT_INBOX = ROOT / "market_intelligence" / "data" / "hermes_inbox"

SCHEMA_RE = re.compile(r"^hermes-mi/1(\.\d+)?$")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
SLUG_RE = re.compile(r"^[a-z0-9_]{1,64}$")
MAX_FILE_BYTES = 256 * 1024
EVENT_TYPES = ("actual_event", "statement", "forecast", "data_release", "confirmation")
WTI_DIRECTIONS = ("bullish", "bearish", "mixed", "uncertain")
NOVELTY = ("new", "confirmation", "correction", "repeated")
VERIFICATION = ("single_source", "corroborated")

DEDUPE_WINDOW_HOURS = 48
DEDUPE_THRESHOLD = 0.35

# Hermes driver id (market_intel_config.json) -> confirming pattern. Which registry drivers a Hermes id links to comes
# from driver_vocabulary.json (vocabulary.HERMES). Hermes's own patterns are broad (its US-production rule matches any
# "us"), so a Hermes id links only when the summary also matches this pattern. Ids with no registry driver in the
# vocabulary link only through KEYWORD_RULES.
_US_PLACE = r"(u\.s\.|united states|american|shale|permian|bakken|eagle ford|gulf of mexico|eia)"
HERMES_CONFIRM = {
    "opec_production_policy": re.compile(
        r"\b(opec|saudi|riyadh|aramco|uae|iraq|kuwait|kazakhstan)\b.*\b(output|production|quotas?|supply|supplies|mb/d|bpd|barrels per day)\b|\b(output|production|quotas?)\b.*\bopec"
    ),
    "opec_compliance": re.compile(r"\bopec"),
    "us_crude_production": re.compile(
        rf"\b{_US_PLACE}\b.{{0,80}}\b(production|output|rig counts?|drilling|frac)\b|\b(production|output|rig counts?)\b.{{0,80}}\b{_US_PLACE}\b"
    ),
    "us_inventories": re.compile(
        r"\b(inventor(y|ies)|stocks?|stockpiles?|draws?|builds?|cushing)\b"
    ),
    "iran_sanctions": re.compile(r"\biran"),
    "macro_demand_china": re.compile(
        r"\b(china|chinese|beijing|sinopec|petrochina|teapot)\b"
    ),
    "strategic_reserves": re.compile(
        r"\b(spr|strategic (petroleum )?reserves?|emergency (oil )?(stocks?|reserves?))\b"
    ),
    # transit_strait_risk (Hormuz/Bab el-Mandeb) confirms when the summary mentions Hormuz or tanker/vessel ops in the Strait.
    "transit_strait_risk": re.compile(
        r"\b(hormuz|persian gulf|strait of hormuz|bab el.?mandeb|red sea)\b|\b(tanker|vessel|ship|carrier)s?\b.{0,80}\b(seized|struck|disabled|intercepted|targeted|attacked|limpet|mine|striking)\b|\b(striking|targeting|seized|attacked|disabled|intercepted)\b.{0,80}\b(tanker|vessel|ship|carrier)s?\b"
    ),
}

# Actor aliases. "Iran" also covers "Iranian officials"; plain "us" counts only before a noun that makes it the
# country ("US officials", "US-Iran", "US strikes"), never the pronoun ("told us").
_IRAN_ACTOR = r"(iran|tehran|irgc|khamenei|pezeshkian|araghchi)"
_US_ACTOR = (
    r"(u\.s\.|united states|washington|trump|american|pentagon|white house|centcom|"
    r"us(?=[- ](iran|officials?|military|forces|navy|president|strikes?|attacks?|airstrikes?|administration|"
    r"envoy|blockade|sanctions?|treasury|government|troops|warships?|commander|negotiators?|and iran)\b))"
)
_IRAN = rf"(?=.*\b{_IRAN_ACTOR})"
_US = rf"(?=.*\b{_US_ACTOR})"
# Escalation stated as a US–Iran exchange: "US strikes on Iran", "renewed US-Iran escalation", "war between the United
# States and Iran", "fears of a new US attack". A bare "war" or "escalation" elsewhere in the text is not enough.
_ESCALATION = (
    rf"\b{_US_ACTOR}\W{{1,3}}{_IRAN_ACTOR}\w*\W{{1,3}}(escalat\w*|war|conflict|hostilities|fighting)\b"
    rf"|\b(escalat\w*|war|conflict|hostilities|fighting)\b.{{0,30}}\bbetween (the )?({_US_ACTOR}|{_IRAN_ACTOR})\b"
    rf"|\b{_US_ACTOR}\b.{{0,30}}\b(strikes?|attacks?|airstrikes?|bombing|military action)\b.{{0,15}}\b(on|against)\b.{{0,10}}\b{_IRAN_ACTOR}"
    rf"|\b(new|renewed|further|fresh|possible|another) {_US_ACTOR} (attacks?|strikes?|airstrikes?|military action)\b"
)
_STRIKE = r"(attack|airstrike|airstrikes?|air.strikes?|strike|struck|hit|damage|explosion|exploded|fire|drone|missile|projectile|sabotage|knocked out)"
KEYWORD_RULES = (
    (
        "hormuz_normalization",
        re.compile(
            r"\bhormuz\b|\bpersian gulf\b.{0,80}\b(oil|crude|disrupt|block|export|flow|tanker)\b|\b(oil|crude|disrupt|block|export|flow|tanker)\b.{0,80}\bpersian gulf\b"
        ),
    ),
    (
        "tanker_attacks",
        re.compile(
            rf"\b(tankers?|vlccs?|merchant (ship|vessel)s?|crude (tanker|carrier)s?|container ships?|oil (tanker|carrier)s?)\b.{{0,80}}\b{_STRIKE}|\b{_STRIKE}\w*\b.{{0,80}}\b(tankers?|vlccs?|container ships?)\b|\b(tankers?)\b.{{0,40}}\b(mines?|seized|seizure)\b|\b(vessel|ship)s?\b.{{0,60}}\b(seized|struck|hit|targeted|attacked|disabled|intercepted|limpet|striking)\b|\b(striking|targeting|seized|attacked|disabled|intercepted)\b.{{0,60}}\b(vessel|ship|tanker|carrier)s?\b"
        ),
    ),
    (
        "oil_infrastructure_damage",
        re.compile(
            rf"\b(refiner(y|ies)|pipelines?|oil terminal|export terminal|pumping station|oil ?fields?|oil.{{0,10}}platform|processing (plant|facility)|abqaiq|ras tanura|ras isa|kharg|yanbu)\b.{{0,100}}\b{_STRIKE}|\b{_STRIKE}\w*\b.{{0,100}}\b(refiner(y|ies)|pipelines?|oil terminal|pumping station|oil ?fields?|oil.{{0,10}}platform|abqaiq|ras tanura|ras isa|kharg)\b"
        ),
    ),
    (
        "us_iran_ceasefire",
        re.compile(rf"^{_IRAN}{_US}.*\b(ceasefire|cease-fire|truce)\b"),
    ),
    (
        "us_iran_peace_agreement",
        re.compile(
            rf"^{_IRAN}{_US}.*\b(peace (deal|agreement|talks|accord|negotiations)|nuclear (deal|agreement|talks|negotiations))\b"
        ),
    ),
    (
        "us_iran_military_escalation",
        re.compile(
            rf"^{_IRAN}{_US}.*(\b(airstrikes?|air strikes?|military (action|strike|escalation)|bomb(ing|ed|s)?|warships?|retaliat\w*)\b|{_ESCALATION})"
        ),
    ),
    ("us_iran_regime_change", re.compile(rf"^{_IRAN}.*\bregime change\b")),
    (
        "commercial_inventories",
        re.compile(
            r"\b(eia|api|cushing|u\.s\.)\b.{0,80}\b(crude|gasoline|distillate|oil)? ?(inventor(y|ies)|stocks?|stockpiles?)\b.{0,40}\b(draws?|builds?|fell|rose|declin\w*|increas\w*)|\b(inventory|stock) (draw|build)\b"
        ),
    ),
    (
        "global_supply_glut",
        re.compile(r"\b(glut|oversuppl\w*|supply surplus|surplus of (crude|oil))\b"),
    ),
)

# Rules matched against summary + details (see link_targets); every other rule sees the summary only.
FULL_TEXT_RULES = frozenset(
    {
        "us_iran_ceasefire",
        "us_iran_peace_agreement",
        "us_iran_military_escalation",
        "us_iran_regime_change",
        "tanker_attacks",
        "oil_infrastructure_damage",
    }
)

# Labour strikes are not physical damage.
KEYWORD_EXCLUDE = {
    "oil_infrastructure_damage": re.compile(
        r"\b(workers?|unions?|labou?r|walkout|staff)\b.{0,60}\bstrikes?\b|\bstrike action\b"
    ),
}

_STOP = frozenset(
    """
the a an and or in on at to of for is are was were has have had been be as by from that this it its with into after
amid over says said say reported reports report reportedly latest energy oil crude news reposted replying quote watch
new also more than about will would could not but their they which who what when where while per one two three four
five six seven eight nine ten other some first last near just very today early hours hour via according oott amp
""".split()
)


class RecordError(ValueError):
    pass


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value):
    if not isinstance(value, str) or not value.strip():
        raise RecordError("published_at must be an ISO-8601 timestamp")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise RecordError(f"published_at is not ISO-8601: {value[:40]}")
    if dt.tzinfo is None:
        raise RecordError("published_at has no time zone")
    return dt.astimezone(timezone.utc)


# ------------------------------------------------------------------ validation
def _opt_str(data, key, errors, limit=300):
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        errors.append(f"{key} must be a string of at most {limit} characters")
        return None
    return value.strip() or None


def _opt_num(data, key, errors, low=None, high=None):
    value = data.get(key)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        errors.append(f"{key} must be a number")
        return None
    if (low is not None and value < low) or (high is not None and value > high):
        errors.append(f"{key} must be within {low}..{high}")
        return None
    return float(value)


def _enum(data, key, allowed, errors):
    value = data.get(key)
    if value not in allowed:
        errors.append(f"{key} must be one of {', '.join(allowed)}")
    return value


def _catalysts(value, errors):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 20:
        errors.append("catalysts must be a list of at most 20 items")
        return []
    out = []
    for item in value:
        if isinstance(item, str):
            item = {"description": item}
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("description"), str)
            or not item["description"].strip()
        ):
            errors.append("each catalyst needs a description")
            continue
        deadline = item.get("deadline")
        if deadline is not None:
            if not isinstance(deadline, str) or not re.match(
                r"^\d{4}-\d{2}-\d{2}", deadline
            ):
                errors.append("catalyst deadline must be an ISO date")
                continue
            deadline = deadline[:10]
        out.append(
            {"description": item["description"].strip()[:300], "deadline": deadline}
        )
    return out


def validate(data, file_stem, now=None):
    """Return the normalized record or raise RecordError listing every problem."""
    if not isinstance(data, dict):
        raise RecordError("record must be a JSON object")
    errors = []
    version = data.get("schema_version")
    if not isinstance(version, str) or not SCHEMA_RE.match(version):
        errors.append(f"unsupported schema_version: {str(version)[:40]}")
    event_id = data.get("event_id")
    if not isinstance(event_id, str) or not EVENT_ID_RE.match(event_id):
        errors.append("event_id is missing or malformed")
    elif event_id != file_stem:
        errors.append(f"event_id {event_id} does not match the file name")
    published = None
    try:
        published = parse_time(data.get("published_at"))
        now = now or datetime.now(timezone.utc)
        if published > now + timedelta(days=1) or published.year < 2000:
            errors.append(f"published_at out of range: {data['published_at']}")
    except RecordError as e:
        errors.append(str(e))
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary is required")
    elif len(summary) > 4000:
        errors.append("summary is longer than 4000 characters")
    driver_ids = data.get("driver_ids")
    if (
        not isinstance(driver_ids, list)
        or len(driver_ids) > 30
        or not all(isinstance(d, str) and SLUG_RE.match(d) for d in driver_ids)
    ):
        errors.append("driver_ids must be a list of driver id slugs")
        driver_ids = []
    record = {
        "schema_version": version,
        "event_id": event_id,
        "published_at": _iso(published) if published else None,
        "summary": summary.strip() if isinstance(summary, str) else None,
        "hermes_driver_ids": list(dict.fromkeys(driver_ids)),
        "event_type": _enum(data, "event_type", EVENT_TYPES, errors),
        "wti_direction": _enum(data, "wti_direction", WTI_DIRECTIONS, errors),
        "novelty": _enum(data, "novelty", NOVELTY, errors),
        "verification_status": _enum(data, "verification_status", VERIFICATION, errors),
        "hermes_run_id": _opt_str(data, "hermes_run_id", errors),
        "source_name": _opt_str(data, "source_name", errors),
        "source_type": _opt_str(data, "source_type", errors, 40),
        "source_url": _opt_str(data, "source_url", errors, 2000),
        "proposed_driver_name": _opt_str(data, "proposed_driver_name", errors, 200),
        # Optional (writer >= 2026-11-13): Hermes's full event text. Used only for driver matching; the 180-character
        # summary stays the display text.
        "details": _opt_str(data, "details", errors, 8000),
        "claim_confidence": _opt_num(data, "claim_confidence", errors, 0, 1),
        "source_quality": _opt_num(data, "source_quality", errors, 0, 1),
        "impact_magnitude": _opt_num(data, "oil_impact_magnitude", errors, 0, 100),
        "catalysts": _catalysts(data.get("catalysts"), errors),
    }
    if record["source_url"] and not re.match(r"^https?://", record["source_url"]):
        errors.append("source_url must be http(s)")
    direction = data.get("oil_impact_direction")
    if direction is not None and (
        isinstance(direction, bool) or direction not in (-1, 0, 1)
    ):
        errors.append("oil_impact_direction must be -1, 0 or 1")
        direction = None
    record["impact_direction"] = direction
    physical = data.get("physical_supply_confirmed", False)
    if not isinstance(physical, bool):
        errors.append("physical_supply_confirmed must be true or false")
    record["physical_supply_confirmed"] = 1 if physical is True else 0
    # Optional: physical market observations extracted by Hermes (hermes-mi/1 extension).
    # Each item is validated independently; items that fail are skipped (item-level errors go
    # into record['obs_errors']) without invalidating the whole record.
    physical_obs = data.get("physical_observations")
    obs_errors = []
    if physical_obs is not None:
        if not isinstance(physical_obs, list) or len(physical_obs) > 20:
            errors.append("physical_observations must be a list of at most 20 items")
            physical_obs = []
        record["physical_observations"] = _parse_physical_observations(
            physical_obs, obs_errors
        )
    else:
        record["physical_observations"] = []
    record["obs_errors"] = obs_errors
    if errors:
        raise RecordError("; ".join(errors))
    return record


def _parse_physical_observations(items, record_errors):
    """Validate physical_observations items from a Hermes record.

    Returns a list of validated observation dicts. Invalid items are skipped so that one
    bad observation does not reject the whole Hermes record. Each item-level error is
    appended to ``record_errors`` with an ``obs_validation:`` prefix so callers can track
    them in diagnostics without failing the import.
    """
    from . import observations as obs_mod

    out = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            record_errors.append(
                f"obs_validation: physical_observations[{i}] must be an object"
            )
            continue
        try:
            obs = obs_mod.validate(item, origin="hermes")
            out.append(obs)
        except obs_mod.ObservationError as e:
            record_errors.append(f"obs_validation: physical_observations[{i}]: {e}")
    return out


def scan(inbox):
    """(name, bytes | None, error | None) for each candidate file. Read-only; symlinks and temp files are skipped."""
    inbox = Path(inbox)
    if not inbox.is_dir():
        return
    for path in sorted(inbox.iterdir()):
        name = path.name
        if (
            name.startswith(".")
            or not name.endswith(".json")
            or path.is_symlink()
            or not path.is_file()
        ):
            continue
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            yield name, None, f"file is larger than {MAX_FILE_BYTES} bytes"
            continue
        with open(path, "rb") as handle:
            yield name, handle.read(), None


# ------------------------------------------------------------------ duplicate detection
def tokens(text):
    s = text.lower()
    # "Name @handle · 4h" prefixes of X posts, then URLs and handles.
    s = re.sub(r"^.{0,120}?@\w+\s*·\s*\d+\s*[smhd]\b", "", s)
    s = re.sub(r"https?://\S+|@\w+", "", s)
    out = set()
    for w in re.findall(r"[a-z0-9]+", s):
        if w in _STOP or (len(w) < 3 and not (w.isdigit() and len(w) >= 2)):
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > 5 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.add(w)
    return out


class Similarity:
    """Rarity-weighted overlap between report texts, idf from every stored Hermes record."""

    def __init__(self, texts):
        self.n = max(len(texts), 1)
        self.df = {}
        for t in texts:
            for w in tokens(t):
                self.df[w] = self.df.get(w, 0) + 1

    def weight(self, w):
        return math.log((self.n + 1) / (self.df.get(w, 0) + 0.5))

    def score(self, a, b):
        ta, tb = tokens(a), tokens(b)
        if not ta or not tb:
            return 0.0
        shared = sum(self.weight(w) for w in ta & tb)
        return shared / min(
            sum(self.weight(w) for w in ta), sum(self.weight(w) for w in tb)
        )


# ------------------------------------------------------------------ linking
def link_targets(record, drivers_by_slug):
    """[(driver_id, rule)] for a record; registry drivers missing from this database (removed) are skipped."""
    targets = {}
    # Hermes's summary is its title cut at ~180 characters. Rules that need a specific co-occurrence (US and Iran actors,
    # an attack verb next to an asset) also read Hermes's full event text (details); bare-term rules and the Hermes-id
    # confirmations stay on the summary, where a passing "Hormuz" or "Iran" in the body cannot trigger them.
    text = record["summary"].lower()
    full = re.sub(
        r"\s+", " ", f"{record['summary']} {record.get('details') or ''}"
    ).lower()
    for hid in record["hermes_driver_ids"]:
        confirm = HERMES_CONFIRM.get(hid)
        for slug in vocabulary.HERMES.get(hid, ()):
            if slug in drivers_by_slug and confirm is not None and confirm.search(text):
                targets.setdefault(drivers_by_slug[slug], f"hermes:{hid}")
    for slug, pattern in KEYWORD_RULES:
        subject = full if slug in FULL_TEXT_RULES else text
        if slug in KEYWORD_EXCLUDE and KEYWORD_EXCLUDE[slug].search(subject):
            continue
        if slug in drivers_by_slug and pattern.search(subject):
            targets.setdefault(drivers_by_slug[slug], f"keyword:{slug}")
    return sorted(targets.items())


def _merge_direction(values):
    values = {v for v in values if v}
    if len(values) == 1:
        return values.pop()
    return "mixed" if values else None


def _refresh_development(db, dev_id):
    rows = db.execute(
        """
        SELECT r.* FROM driver_event_reports l JOIN hermes_records r ON r.event_id = l.hermes_event_id
        WHERE l.driver_event_id = ? ORDER BY r.published_at, r.event_id""",
        (dev_id,),
    ).fetchall()
    if not rows:
        return
    first = rows[0]
    sources = {r["source_name"] or r["source_url"] for r in rows}
    corroborated = (
        any(r["verification_status"] == "corroborated" for r in rows)
        or len(sources) >= 2
    )
    corrected = [r for r in rows if r["novelty"] == "correction"]
    direction = (
        corrected[-1]["wti_direction"]
        if corrected
        else _merge_direction(r["wti_direction"] for r in rows)
    )
    event_type = (
        "actual_event"
        if any(r["event_type"] == "actual_event" for r in rows)
        else first["event_type"]
    )
    db.execute(
        """
        UPDATE driver_events SET summary = ?, source_url = ?, source_name = ?, occurred_at = ?, last_reported_at = ?,
               report_count = ?, verification = ?, verified = ?, physical = ?, direction = ?, event_type = ?
        WHERE id = ?""",
        (
            first["summary"],
            first["source_url"],
            first["source_name"],
            first["published_at"],
            rows[-1]["published_at"],
            len(rows),
            "corroborated" if corroborated else "single_source",
            1 if corroborated else 0,
            max(r["physical_supply_confirmed"] for r in rows),
            direction,
            event_type,
            dev_id,
        ),
    )


def _find_development(db, driver_id, record, similarity):
    published = parse_time(record["published_at"])
    lo, hi = (
        _iso(published - timedelta(hours=DEDUPE_WINDOW_HOURS)),
        _iso(published + timedelta(hours=DEDUPE_WINDOW_HOURS)),
    )
    candidates = db.execute(
        """
        SELECT id FROM driver_events WHERE driver_id = ? AND origin = 'hermes'
          AND occurred_at <= ? AND COALESCE(last_reported_at, occurred_at) >= ?
        ORDER BY occurred_at DESC""",
        (driver_id, hi, lo),
    ).fetchall()
    best, best_score = None, 0.0
    for c in candidates:
        for r in db.execute(
            """SELECT r.summary, r.source_url FROM driver_event_reports l
                               JOIN hermes_records r ON r.event_id = l.hermes_event_id WHERE l.driver_event_id = ?""",
            (c["id"],),
        ):
            if record["source_url"] and r["source_url"] == record["source_url"]:
                return c["id"]
            s = similarity.score(record["summary"], r["summary"])
            if s > best_score:
                best, best_score = c["id"], s
    return best if best_score >= DEDUPE_THRESHOLD else None


def _catalyst_key(item):
    words = sorted(tokens(item["description"]))
    return "hermes:" + " ".join(words)[:200] + "|" + (item["deadline"] or "")


def link_record(db, record, drivers_by_slug, similarity, now):
    """Attach a stored record to drivers (one development per driver), queue it for review if nothing matched."""
    stats = {
        "links": 0,
        "developments": 0,
        "duplicates": 0,
        "catalysts": 0,
        "review": 0,
    }
    event_id = record["event_id"]
    targets = link_targets(record, drivers_by_slug)
    for driver_id, rule in targets:
        if db.execute(
            "SELECT 1 FROM driver_event_reports WHERE hermes_event_id = ? AND driver_id = ?",
            (event_id, driver_id),
        ).fetchone():
            continue
        dev_id = _find_development(db, driver_id, record, similarity)
        if dev_id is None:
            dev_id = db.execute(
                """
                INSERT INTO driver_events (driver_id, summary, source_url, occurred_at, verified, created_at, origin, report_count)
                VALUES (?,?,?,?,0,?, 'hermes', 0) RETURNING id""",
                (
                    driver_id,
                    record["summary"],
                    record["source_url"],
                    record["published_at"],
                    now,
                ),
            ).fetchone()[0]
            stats["developments"] += 1
        else:
            stats["duplicates"] += 1
        db.execute(
            "INSERT INTO driver_event_reports (hermes_event_id, driver_id, driver_event_id, link_rule, linked_at) VALUES (?,?,?,?,?)",
            (event_id, driver_id, dev_id, rule, now),
        )
        _refresh_development(db, dev_id)
        stats["links"] += 1
        for item in record["catalysts"]:
            stats["catalysts"] += db.execute(
                """
                INSERT OR IGNORE INTO driver_catalysts (driver_id, description, deadline, created_at, updated_at, origin, dedupe_key)
                VALUES (?,?,?,?,?, 'hermes', ?)""",
                (
                    driver_id,
                    item["description"],
                    item["deadline"],
                    now,
                    now,
                    _catalyst_key(item),
                ),
            ).rowcount
    for (dev_id,) in db.execute(
        "SELECT DISTINCT driver_event_id FROM driver_event_reports WHERE hermes_event_id = ?",
        (event_id,),
    ).fetchall():
        _refresh_development(
            db, dev_id
        )  # a changed record may have changed a development's summary or verification
    linked = (
        bool(targets)
        or db.execute(
            "SELECT 1 FROM driver_event_reports WHERE hermes_event_id = ?", (event_id,)
        ).fetchone()
    )
    if not linked:
        # Grouped by Hermes's driver ids, so the queue holds one row per vocabulary gap rather than one per article.
        # Hermes proposes a new driver name only for such records; the proposal is kept on the item.
        key = ",".join(record["hermes_driver_ids"]) or "(no Hermes driver)"
        stats["review"] += db.execute(
            """INSERT OR IGNORE INTO mi_review_queue (kind, item_key, hermes_event_id, detail, created_at)
                                         VALUES ('unmatched_event',?,?,?,?)""",
            (key, event_id, record["proposed_driver_name"], now),
        ).rowcount
    db.execute(
        "UPDATE hermes_records SET link_status = ? WHERE event_id = ?",
        ("linked" if linked else "review", event_id),
    )
    return stats


# ------------------------------------------------------------------ import
_COLUMNS = (
    "file_name",
    "content_hash",
    "schema_version",
    "hermes_run_id",
    "published_at",
    "summary",
    "source_url",
    "source_name",
    "source_type",
    "event_type",
    "wti_direction",
    "novelty",
    "verification_status",
    "physical_supply_confirmed",
    "claim_confidence",
    "source_quality",
    "impact_direction",
    "impact_magnitude",
    "hermes_driver_ids",
    "proposed_driver_name",
    "catalysts",
    "raw",
)


def _row(record, name, digest, raw):
    values = dict(
        record,
        file_name=name,
        content_hash=digest,
        raw=raw,
        hermes_driver_ids=json.dumps(record["hermes_driver_ids"]),
        catalysts=json.dumps(record["catalysts"]),
    )
    return [values[c] for c in _COLUMNS]


def import_inbox(db, inbox=DEFAULT_INBOX, now=None, dry_run=False):
    """Import every valid record in ``inbox`` and link new or changed ones. Returns counts."""
    require("hermes")
    now_dt = now or datetime.now(timezone.utc)
    stamp = _iso(now_dt)
    stats = {
        "files": 0,
        "imported": 0,
        "updated": 0,
        "unchanged": 0,
        "invalid": 0,
        "links": 0,
        "developments": 0,
        "duplicates": 0,
        "catalysts": 0,
        "review": 0,
        "observations": 0,
        "observation_errors": 0,
    }
    to_link = []
    run_id = None
    if not dry_run:
        run_id = db.execute(
            "INSERT INTO hermes_runs (started_at, inbox) VALUES (?,?) RETURNING id",
            (stamp, str(inbox)),
        ).fetchone()[0]
    # One research transaction for the whole import (the run row above is already committed, so a failed import
    # leaves a run without finished_at). A dry run only reads, through one read-only session.
    with db.reading() if dry_run else db:
        for name, content, error in scan(inbox):
            stats["files"] += 1
            stem = name[: -len(".json")]
            digest = (
                hashlib.sha256(content).hexdigest()
                if content is not None
                else "oversize"
            )
            existing = db.execute(
                "SELECT content_hash FROM hermes_records WHERE event_id = ?", (stem,)
            ).fetchone()
            if existing and existing["content_hash"] == digest:
                stats["unchanged"] += 1
                continue
            try:
                if error:
                    raise RecordError(error)
                try:
                    data = json.loads(content.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as e:
                    raise RecordError(f"not valid JSON: {str(e)[:80]}")
                record = validate(data, stem, now_dt)
            except RecordError as e:
                stats["invalid"] += 1
                if not dry_run:
                    db.execute(
                        """INSERT INTO hermes_rejects (file_name, content_hash, errors, first_seen, last_seen) VALUES (?,?,?,?,?)
                                  ON CONFLICT (file_name, content_hash) DO UPDATE SET last_seen = excluded.last_seen""",
                        (name, digest, json.dumps(str(e).split("; ")), stamp, stamp),
                    )
                continue
            raw = content.decode("utf-8")
            if dry_run:
                stats["updated" if existing else "imported"] += 1
                continue
            if existing:
                sets = ", ".join(f"{c} = ?" for c in _COLUMNS)
                db.execute(
                    f"UPDATE hermes_records SET {sets}, revisions = revisions + 1, last_imported_at = ? WHERE event_id = ?",
                    _row(record, name, digest, raw) + [stamp, stem],
                )
                stats["updated"] += 1
            else:
                db.execute(
                    f"""INSERT INTO hermes_records (event_id, {", ".join(_COLUMNS)}, link_status, first_imported_at, last_imported_at)
                               VALUES ({", ".join("?" * (len(_COLUMNS) + 4))})""",
                    [stem] + _row(record, name, digest, raw) + ["review", stamp, stamp],
                )
                stats["imported"] += 1
            to_link.append(record)
        if dry_run:
            return stats
        if to_link:
            from . import observations as obs_mod

            similarity = Similarity(
                [r[0] for r in db.execute("SELECT summary FROM hermes_records")]
            )
            drivers_by_slug = vocabulary.driver_ids(db)
            for record in sorted(
                to_link, key=lambda r: (r["published_at"], r["event_id"])
            ):
                for key, value in link_record(
                    db, record, drivers_by_slug, similarity, stamp
                ).items():
                    stats[key] += value
                stats["observation_errors"] += len(record.get("obs_errors", ()))
                for idx, obs in enumerate(record.get("physical_observations", ())):
                    try:
                        obs_mod.save(
                            db,
                            obs,
                            origin="hermes",
                            hermes_event_id=record["event_id"],
                            article_index=idx,
                        )
                        stats["observations"] += 1
                    except obs_mod.ObservationError:
                        pass  # already validated upstream; a dedupe no-op counts as 0
        db.execute(
            "UPDATE hermes_runs SET finished_at = ?, stats = ? WHERE id = ?",
            (utc_now(), json.dumps(stats), run_id),
        )
        return stats


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Import Hermes market-intelligence records (read-only on the inbox)."
    )
    parser.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    parser.add_argument(
        "--db",
        type=Path,
        help="legacy Market Intelligence DB path; only selects the application root "
        "(<root>/data/market_intelligence/...); data lives in <root>/data/db/research.duckdb",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and count only; no records are stored",
    )
    parser.add_argument(
        "--no-polymarket",
        action="store_true",
        help="skip linking approved Polymarket mappings to catalysts",
    )
    parser.add_argument(
        "--check-config",
        type=Path,
        metavar="CONFIG",
        help="compare Hermes's market_intel_config.json driver ids with driver_vocabulary.json and exit",
    )
    args = parser.parse_args(argv)
    if args.check_config:
        result = vocabulary.check_hermes_config(
            json.loads(args.check_config.expanduser().read_text(encoding="utf-8"))
        )
        print(json.dumps(result))
        return 1 if result["unknown"] else 0
    from .store import Store
    from .catalysts import link_polymarket_catalysts

    store = Store(ROOT, args.db)
    try:
        stats = import_inbox(store.db, args.inbox, dry_run=args.dry_run)
        if not args.dry_run and not args.no_polymarket:
            stats["polymarket"] = link_polymarket_catalysts(store.db)
    finally:
        store.close()
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
