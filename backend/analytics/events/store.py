"""System of record for the historical event database.

Tables live in fundamentals.duckdb (storage/schema/fundamentals/events/; formerly data/events/events.sqlite3).
``EventStore`` holds no connection: ``store.db`` is the connection-less facade of energy/db.py, so each statement
or ``with store.db:`` block (one transaction) opens and closes its own short-lived connection.

Invariants:
  * expected is set only before the release (append-only log in expectation_entries); after
    the release it can never be overwritten. A missing expectation stays NULL.
  * actual / previous / revised_previous are frozen when the release is first attached.
    Later vintages only update actual_latest and append metric_revisions.
  * surprise statistics are derived (recomputed by recompute_statistics) and use only
    events released earlier than the one being scored.
"""

from datetime import datetime, timedelta, timezone
import json
import math
import itertools
from pathlib import Path
import tempfile

import pyarrow as pa

from backend.markets.energy.db import EVENTS, Database, root_from_legacy_path

from . import stats
from backend.common.paths import ROOT

SCHEMA_VERSION = 1
TOLERANCE = 1e-9
_names = itertools.count()
_SCORES = pa.schema(
    [
        ("event_id", pa.string()),
        ("metric", pa.string()),
        ("surprise_abs", pa.float64()),
        ("surprise_pct", pa.float64()),
        ("surprise_z", pa.float64()),
        ("surprise_percentile", pa.float64()),
        ("surprise_history_n", pa.int64()),
        ("has_move", pa.bool_()),
        ("move_z", pa.float64()),
        ("move_percentile", pa.float64()),
        ("move_history_n", pa.int64()),
    ]
)


class EventError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


LEGACY_PATH = "data/events/events.sqlite3"


def default_path(root=ROOT):
    """The former SQLite path; EventStore maps it (and EVENTS_DB) back to its application root."""
    return Path(root) / LEGACY_PATH


def load_config(root=ROOT):
    return json.loads((Path(root) / "config/events.json").read_text())


def iso(moment):
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def parse_time(text):
    return (
        None
        if not text
        else datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
    )


def event_id(event_type, reference):
    return f"{event_type}:{reference}"


def _transaction(method):
    """Run a multi-statement method in one write transaction (joins the caller's ``with store.db:``)."""

    def run(self, *args, **kwargs):
        with self.db:
            return method(self, *args, **kwargs)

    run.__name__, run.__doc__ = method.__name__, method.__doc__
    return run


def _same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=0, abs_tol=TOLERANCE)


class EventStore:
    def __init__(self, path, config=None):
        """``path``: the former SQLite location, kept for callers and EVENTS_DB.

        ``<root>/data/events/events.sqlite3`` (the default) -> the root's fundamentals database; any other file path
        -> its directory used as a self-contained root (tests, EVENTS_DB overrides); ``':memory:'`` -> a temporary
        root removed by close()."""
        self.path = path if str(path) == ":memory:" else Path(path)
        self._temporary = (
            tempfile.TemporaryDirectory(prefix="events_")
            if str(path) == ":memory:"
            else None
        )
        self.root = root_from_legacy_path(
            path, LEGACY_PATH, temporary=lambda: self._temporary.name
        )
        self.db = Database(self.root, EVENTS)
        self.config = config or load_config()

    def close(self):
        """Nothing is held between operations; a ':memory:' store's temporary root is removed."""
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    # Type registry -------------------------------------------------------------------------------
    def type_config(self, event_type):
        try:
            return self.config["types"][event_type]
        except KeyError:
            raise EventError(404, f"Unknown event type: {event_type}") from None

    def metric_config(self, event_type, name):
        for metric in self.type_config(event_type)["metrics"]:
            if name == metric["metric"] or name in metric.get("aliases", ()):
                return metric
        raise EventError(400, f"Unknown {event_type} metric: {name}")

    # Events --------------------------------------------------------------------------------------
    @_transaction
    def ensure_event(self, event_type, reference, scheduled_at, schedule_basis, now):
        """Create the event and its (empty) metric rows; refresh the schedule while still unreleased."""
        cfg = self.type_config(event_type)
        eid = event_id(event_type, reference)
        stamp = iso(now)
        row = self.db.execute(
            "SELECT status, scheduled_at, schedule_basis FROM events WHERE id=?", (eid,)
        ).fetchone()
        if row is None:
            self.db.execute(
                "INSERT INTO events (id, event_type, title, reference_period, scheduled_at, schedule_basis, source, status,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    event_type,
                    cfg["title"],
                    reference,
                    iso(scheduled_at) if scheduled_at else None,
                    schedule_basis,
                    cfg["source"],
                    "scheduled",
                    stamp,
                    stamp,
                ),
            )
        elif (row["scheduled_at"], row["schedule_basis"]) != (
            iso(scheduled_at) if scheduled_at else None,
            schedule_basis,
        ):
            if row["status"] == "scheduled":
                self.db.execute(
                    "UPDATE events SET scheduled_at=?, schedule_basis=?, updated_at=? WHERE id=?",
                    (
                        iso(scheduled_at) if scheduled_at else None,
                        schedule_basis,
                        stamp,
                        eid,
                    ),
                )
            elif schedule_basis == "override":
                # A confirmed time corrects a released event too, and with it the release-time evidence.
                self._apply_override(eid, scheduled_at, cfg, stamp)
        have = {
            r[0]: r[1]
            for r in self.db.execute(
                "SELECT metric, position FROM event_metrics WHERE event_id=?", (eid,)
            ).fetchall()
        }
        missing = [m for m in cfg["metrics"] if m["metric"] not in have]
        if missing:  # one statement; position keeps the configured (insertion) order that metrics() reads back
            base = max([p for p in have.values() if p is not None], default=-1) + 1
            self.db.execute(
                "INSERT OR IGNORE INTO event_metrics (event_id, metric, label, units, basis, position) VALUES "
                + ",".join("(?,?,?,?,?,?)" for _ in missing),
                [
                    v
                    for i, m in enumerate(missing)
                    for v in (
                        eid,
                        m["metric"],
                        m["label"],
                        m["units"],
                        m["basis"],
                        base + i,
                    )
                ],
            )
        return eid

    @_transaction
    def _apply_override(self, eid, scheduled_at, cfg, stamp):
        self.db.execute(
            "UPDATE events SET scheduled_at=?, schedule_basis=? WHERE id=?",
            (iso(scheduled_at), "override", eid),
        )
        row = self.event(eid)
        first_hand = self.db.execute(
            "SELECT 1 FROM event_metrics WHERE event_id=? AND actual_quality='first_release'",
            (eid,),
        ).fetchone()
        released_at, basis = self._release_time(
            row,
            row["first_seen_at"],
            cfg.get("release", {}).get("grace_hours", 30),
            "first_release" if first_hand else "current_vintage",
        )
        self.db.execute(
            "UPDATE events SET released_at=?, released_basis=?, updated_at=? WHERE id=?",
            (released_at, basis, stamp, eid),
        )

    def event(self, eid):
        row = self.db.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
        if row is None:
            raise EventError(404, f"Event not found: {eid}")
        return row

    def previous_event(self, row):
        return self.db.execute(
            "SELECT * FROM events WHERE event_type=? AND reference_period<? "
            "ORDER BY reference_period DESC LIMIT 1",
            (row["event_type"], row["reference_period"]),
        ).fetchone()

    # Expectations --------------------------------------------------------------------------------
    def is_locked(self, row, now):
        scheduled = parse_time(row["scheduled_at"])
        return row["status"] != "scheduled" or (
            scheduled is not None and now >= scheduled
        )

    def set_expectations(
        self,
        eid,
        values,
        now,
        *,
        source=None,
        note=None,
        backfill=False,
        raw_inputs=None,
    ):
        """Record consensus values {metric: value | None} (already parsed into metric units).

        Before the release: appended to the log and made effective (None clears).
        At or after the scheduled time / once released: refused, unless backfill=True, which may only fill
        a metric that has no expectation at all; it is stored as 'backfilled' and never replaces one.
        """
        row = self.event(eid)
        locked = self.is_locked(row, now)
        if locked and not backfill:
            raise EventError(
                409,
                f"{eid} is released or past its scheduled time; expectations are frozen. "
                "Use backfill only to record a consensus that was never entered.",
            )
        if not locked and backfill:
            raise EventError(
                400, "backfill is only for events that are already released"
            )
        if not values:
            raise EventError(400, "no expectation values given")
        quality = "backfilled" if backfill else "pre_release"
        resolved = {
            self.metric_config(row["event_type"], name)["metric"]: value
            for name, value in values.items()
        }
        stamp = iso(now)
        with self.db:
            for metric, value in resolved.items():
                current = self.db.execute(
                    "SELECT expected FROM event_metrics WHERE event_id=? AND metric=?",
                    (eid, metric),
                ).fetchone()
                if backfill:
                    if value is None:
                        raise EventError(400, "backfill cannot clear an expectation")
                    if current["expected"] is not None:
                        raise EventError(
                            409,
                            f"{metric} already has an expectation for {eid}; it is never overwritten",
                        )
                self.db.execute(
                    "INSERT INTO expectation_entries (event_id, metric, value, raw_input, source, note, entered_at, quality)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (
                        eid,
                        metric,
                        value,
                        (raw_inputs or {}).get(metric),
                        source,
                        note,
                        stamp,
                        quality,
                    ),
                )
                self.db.execute(
                    "UPDATE event_metrics SET expected=?, expected_entered_at=?, expected_source=?, expected_quality=?"
                    " WHERE event_id=? AND metric=?",
                    (
                        value,
                        stamp if value is not None else None,
                        source if value is not None else None,
                        quality if value is not None else None,
                        eid,
                        metric,
                    ),
                )
            if backfill:
                self.recompute_statistics(
                    row["event_type"]
                )  # later events' z-scores gain history
            else:
                self._score_event(eid)
        return resolved

    # Releases ------------------------------------------------------------------------------------
    @_transaction
    def attach_release(
        self,
        eid,
        observations,
        now,
        *,
        first_seen_at=None,
        quality="first_release",
        grace_hours=30,
    ):
        """Attach official values to the matching event.

        observations: {metric: {'actual': x, 'level': y, 'prior': p, 'quality': q}} in metric units, where
        'prior' is the previous period's value (same basis) in the vintage being attached and 'quality'
        (default: the call's) is first_release when no later release could have revised the value yet.
        Returns the revisions logged.
        """
        row = self.event(eid)
        stamp = iso(now)
        revisions = []
        if row["status"] == "scheduled":
            released_at, basis = self._release_time(
                row, first_seen_at, grace_hours, quality
            )
            self.db.execute(
                "UPDATE events SET status=?, released_at=?, released_basis=?, first_seen_at=?, updated_at=? WHERE id=?",
                ("released", released_at, basis, first_seen_at, stamp, eid),
            )
            self._exclude_late_expectations(row, first_seen_at, stamp)
        prior_event = self.previous_event(row)
        changed = False
        rows = {
            r["metric"]: r
            for r in self.db.execute(
                "SELECT * FROM event_metrics WHERE event_id=?", (eid,)
            ).fetchall()
        }
        prior_rows = None
        for metric, obs in observations.items():
            actual = obs.get("actual")
            if actual is None:
                continue
            current = rows.get(metric)
            if current is None:
                raise EventError(400, f"{eid} has no metric {metric}")
            if current["actual"] is None:
                previous = None
                if prior_event is not None:
                    if prior_rows is None:
                        prior_rows = {
                            r["metric"]: r
                            for r in self.db.execute(
                                "SELECT metric, actual, actual_quality FROM event_metrics WHERE event_id=?",
                                (prior_event["id"],),
                            ).fetchall()
                        }
                    before = prior_rows.get(metric)
                    # "As originally reported" is only known when the prior release was captured first-hand.
                    if (
                        before is not None
                        and before["actual_quality"] == "first_release"
                    ):
                        previous = before["actual"]
                revised = obs.get("prior")
                self.db.execute(
                    "UPDATE event_metrics SET actual=?, actual_level=?, actual_quality=?, actual_attached_at=?, actual_latest=?,"
                    " previous=?, revised_previous=?, previous_revision=? WHERE event_id=? AND metric=?",
                    (
                        actual,
                        obs.get("level"),
                        obs.get("quality", quality),
                        stamp,
                        actual,
                        previous,
                        revised,
                        None
                        if previous is None or revised is None
                        else round(revised - previous, 9),
                        eid,
                        metric,
                    ),
                )
                changed = True
            elif not _same(current["actual_latest"], actual):
                self.db.execute(
                    "INSERT INTO metric_revisions (event_id, metric, field, old_value, new_value, observed_at) VALUES (?,?,?,?,?,?)",
                    (eid, metric, "actual", current["actual_latest"], actual, stamp),
                )
                self.db.execute(
                    "UPDATE event_metrics SET actual_latest=? WHERE event_id=? AND metric=?",
                    (actual, eid, metric),
                )
                revisions.append((metric, current["actual_latest"], actual))
        if changed or revisions:
            self.db.execute("UPDATE events SET updated_at=? WHERE id=?", (stamp, eid))
        return revisions

    def _exclude_late_expectations(self, row, first_seen_at, stamp):
        """Consensus entered once the data already existed is not a consensus.

        Entries lock at the scheduled time, but a wrong calendar rule (data out before the scheduled
        time) leaves a window. The effective expectation becomes the latest entry made before the
        earlier of the scheduled time and the first collection; later entries stay in the log and the
        exclusion is recorded in metric_revisions (field 'expected_excluded').
        """
        cutoffs = [
            t
            for t in (parse_time(row["scheduled_at"]), parse_time(first_seen_at))
            if t is not None
        ]
        if not cutoffs:
            return
        cutoff = min(cutoffs)
        for metric in self.db.execute(
            "SELECT metric, expected, expected_entered_at FROM event_metrics WHERE event_id=? "
            "AND expected_quality='pre_release'",
            (row["id"],),
        ).fetchall():
            if parse_time(metric["expected_entered_at"]) < cutoff:
                continue
            valid = [
                e
                for e in self.db.execute(
                    "SELECT value, source, entered_at FROM expectation_entries WHERE event_id=? AND metric=? "
                    "AND quality='pre_release' ORDER BY id",
                    (row["id"], metric["metric"]),
                )
                if parse_time(e["entered_at"]) < cutoff
            ]
            last = valid[-1] if valid else None
            value = last["value"] if last else None
            self.db.execute(
                "UPDATE event_metrics SET expected=?, expected_entered_at=?, expected_source=?, expected_quality=? "
                "WHERE event_id=? AND metric=?",
                (
                    value,
                    last["entered_at"] if value is not None else None,
                    last["source"] if value is not None else None,
                    "pre_release" if value is not None else None,
                    row["id"],
                    metric["metric"],
                ),
            )
            self.db.execute(
                "INSERT INTO metric_revisions (event_id, metric, field, old_value, new_value, observed_at) VALUES (?,?,?,?,?,?)",
                (
                    row["id"],
                    metric["metric"],
                    "expected_excluded",
                    metric["expected"],
                    value,
                    stamp,
                ),
            )

    @staticmethod
    def _release_time(row, first_seen_at, grace_hours, quality):
        scheduled = parse_time(row["scheduled_at"])
        seen = parse_time(first_seen_at)
        if scheduled is None:
            return None, None
        if seen is None:
            # Rows collected before first_seen tracking: the calendar is the only evidence.
            return (
                iso(scheduled),
                "schedule_rule_historical"
                if quality != "first_release"
                else "schedule_unconfirmed",
            )
        if seen < scheduled - timedelta(minutes=5):
            return None, "seen_before_schedule"
        if seen <= scheduled + timedelta(hours=grace_hours):
            return iso(scheduled), "schedule_confirmed"
        return None, "collected_late"

    # Statistics ----------------------------------------------------------------------------------
    def _score_event(self, eid, move_inputs=None):
        """Surprise columns for one event's metrics from released events strictly before it."""
        row = self.event(eid)
        min_history = self.config.get("statistics", {}).get("surprise_min_history", 8)
        for metric in self.db.execute(
            "SELECT * FROM event_metrics WHERE event_id=?", (eid,)
        ).fetchall():
            value, pct = stats.surprise(
                metric["actual"], metric["expected"], metric["basis"]
            )
            prior = [
                r[0]
                for r in self.db.execute(
                    "SELECT m.surprise_abs FROM event_metrics m JOIN events e ON e.id = m.event_id WHERE e.event_type=? AND m.metric=?"
                    " AND e.status='released' AND e.reference_period<? AND m.surprise_abs IS NOT NULL",
                    (row["event_type"], metric["metric"], row["reference_period"]),
                )
            ]
            z, percentile, n = (
                stats.surprise_stats(value, prior, min_history)
                if value is not None
                else (None, None, len(prior))
            )
            self.db.execute(
                "UPDATE event_metrics SET surprise_abs=?, surprise_pct=?, surprise_z=?, surprise_percentile=?,"
                " surprise_history_n=? WHERE event_id=? AND metric=?",
                (value, pct, z, percentile, n, eid, metric["metric"]),
            )
            if move_inputs and metric["metric"] in move_inputs:
                mz, mp, mn = move_inputs[metric["metric"]]
                self.db.execute(
                    "UPDATE event_metrics SET move_z=?, move_percentile=?, move_history_n=? WHERE event_id=? AND metric=?",
                    (mz, mp, mn, eid, metric["metric"]),
                )

    @_transaction
    def recompute_statistics(self, event_type, moves=None):
        """Re-score every event of a type in chronological order. moves: {event_id: {metric: (z, pct, n)}}.

        Computed in Python from one read of the type's metrics and written back with one set-based UPDATE (only rows
        whose values change): the same results as scoring event by event, where each event's prior surprises are the
        just-rescored surprises of the released events before it."""
        moves = moves or {}
        min_history = self.config.get("statistics", {}).get("surprise_min_history", 8)
        rows = self.db.execute(
            "SELECT e.id, e.status, m.metric, m.actual, m.expected, m.basis FROM events e JOIN event_metrics m ON m.event_id=e.id "
            "WHERE e.event_type=? ORDER BY e.reference_period, m.position NULLS LAST, m.rowid",
            (event_type,),
        ).fetchall()
        history, updates = {}, []
        for eid, status, metric, actual, expected, basis in rows:
            value, pct = stats.surprise(actual, expected, basis)
            prior = history.setdefault(metric, [])
            z, percentile, n = (
                stats.surprise_stats(value, prior, min_history)
                if value is not None
                else (None, None, len(prior))
            )
            move = (moves.get(eid) or {}).get(metric)
            updates.append(
                dict(
                    event_id=eid,
                    metric=metric,
                    surprise_abs=value,
                    surprise_pct=pct,
                    surprise_z=z,
                    surprise_percentile=percentile,
                    surprise_history_n=n,
                    has_move=move is not None,
                    move_z=move[0] if move else None,
                    move_percentile=move[1] if move else None,
                    move_history_n=move[2] if move else None,
                )
            )
            if status == "released" and value is not None:
                prior.append(
                    value
                )  # visible to the later events of this pass, as with the sequential UPDATEs
        if not updates:
            return
        frame = pa.Table.from_pylist(updates, schema=_SCORES)
        name = f"_event_scores_{next(_names)}"
        with self.db.write() as con:
            con.con.register(name, frame)
            try:
                columns = (
                    "surprise_abs",
                    "surprise_pct",
                    "surprise_z",
                    "surprise_percentile",
                    "surprise_history_n",
                )
                moved = ("move_z", "move_percentile", "move_history_n")
                changed = " OR ".join(
                    [f"t.{c} IS DISTINCT FROM s.{c}" for c in columns]
                    + [f"(s.has_move AND t.{c} IS DISTINCT FROM s.{c})" for c in moved]
                )
                assignments = ", ".join(
                    [f"{c}=s.{c}" for c in columns]
                    + [
                        f"{c}=CASE WHEN s.has_move THEN s.{c} ELSE t.{c} END"
                        for c in moved
                    ]
                )
                con.execute(
                    f"UPDATE event_metrics AS t SET {assignments} FROM {name} AS s "
                    f"WHERE t.event_id=s.event_id AND t.metric=s.metric AND ({changed})"
                )
            finally:
                con.con.unregister(name)

    # Reads ---------------------------------------------------------------------------------------
    def metrics(self, eid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT m.* EXCLUDE (position) FROM event_metrics m WHERE event_id=? ORDER BY position NULLS LAST, rowid",
                (eid,),
            )
        ]

    def expectation_log(self, eid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT metric, value, raw_input, source, note, entered_at, quality FROM expectation_entries WHERE event_id=? ORDER BY id",
                (eid,),
            )
        ]

    def revisions(self, eid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT metric, field, old_value, new_value, observed_at FROM metric_revisions WHERE event_id=? ORDER BY id",
                (eid,),
            )
        ]
