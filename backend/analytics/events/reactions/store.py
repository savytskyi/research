"""Reaction metrics in the event database, independent of the raw bars.

Tables live beside events/event_metrics in fundamentals.duckdb (formerly data/events/events.sqlite3) so studies join them by
event id without touching the bar cache:

  event_reactions        one row per (event, instrument): status, contracts used, reference price
  event_reaction_points  one row per (event, instrument, point): price, change vs reference, %

compute_all() rebuilds rows from the bar cache only (no IBKR); it is cheap and deterministic, so it
runs on every events sync. Rows for events outside the current IBKR window are kept, not deleted.
"""

from bisect import bisect_left
from contextlib import nullcontext
from datetime import timedelta
import json

import pyarrow as pa

from .bars import iso
from .compute import INSTRUMENTS, METHOD_VERSION, event_reactions
from .contracts import SelectionError, select_legs
from .history import anchor_of
from .sessions import ROLLOVER, parse_clock, session_end, trading_session, wall

# Schema: storage/schema/fundamentals/events/0001_events.sql (event_reactions, event_reaction_points).

REACTION_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("instrument", pa.string()),
        ("status", pa.string()),
        ("reason", pa.string()),
        ("anchor_at", pa.string()),
        ("anchor_basis", pa.string()),
        ("session_date", pa.string()),
        ("settle_session", pa.string()),
        ("next_settle_session", pa.string()),
        ("legs", pa.string()),
        ("front_days_to_expiry", pa.float64()),
        ("ref_price", pa.float64()),
        ("ref_at", pa.string()),
        ("timing_ratio", pa.float64()),
        ("method_version", pa.int64()),
        ("computed_at", pa.string()),
    ]
)

POINT_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("instrument", pa.string()),
        ("point", pa.string()),
        ("offset_minutes", pa.int64()),
        ("target_at", pa.string()),
        ("price", pa.float64()),
        ("observed_at", pa.string()),
        ("change", pa.float64()),
        ("pct", pa.float64()),
        ("stale_minutes", pa.float64()),
        ("source", pa.string()),
        ("status", pa.string()),
    ]
)

KEY_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("instrument", pa.string()),
    ]
)


def _reaction_tuple(event_id, anchor, basis, record, now):
    legs = record.get("legs") or []
    return (
        event_id,
        record["instrument"],
        record["status"],
        record.get("reason"),
        iso(anchor),
        basis,
        _day(record.get("session_date")),
        _day(record.get("settle_session")),
        _day(record.get("next_settle_session")),
        json.dumps(legs, separators=(",", ":")),
        record.get("front_days_to_expiry"),
        record.get("ref_price"),
        iso(record["ref_at"]) if record.get("ref_at") else None,
        record.get("timing_ratio"),
        METHOD_VERSION,
        iso(now),
    )


def _point_tuples(event_id, record):
    return [
        (
            event_id,
            record["instrument"],
            p["point"],
            p["offset_minutes"],
            iso(p["target_at"]) if p.get("target_at") else None,
            p["price"],
            iso(p["observed_at"]) if p.get("observed_at") else None,
            p["change"],
            p["pct"],
            p["stale_minutes"],
            p["source"],
            p["status"],
        )
        for p in record.get("points", [])
    ]


def write(db, event_id, anchor, basis, record, now):
    row = _reaction_tuple(event_id, anchor, basis, record, now)
    points = _point_tuples(event_id, record)
    with db:
        db.execute(
            "DELETE FROM event_reaction_points WHERE event_id=? AND instrument=?",
            (event_id, record["instrument"]),
        )
        db.execute(
            "INSERT OR REPLACE INTO event_reactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
        db.executemany(
            "INSERT INTO event_reaction_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            points,
        )


def _day(value):
    return (
        value.isoformat()
        if value is not None and hasattr(value, "isoformat")
        else value
    )


def _norm_float(value):
    return None if value is None else float(value)


def _reaction_signature(row):
    # All columns except computed_at (index 15).
    return (
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
        row[6],
        row[7],
        row[8],
        row[9],
        _norm_float(row[10]),
        _norm_float(row[11]),
        row[12],
        _norm_float(row[13]),
        int(row[14]),
    )


def _point_signature(row):
    return (
        row[2],
        None if row[3] is None else int(row[3]),
        row[4],
        _norm_float(row[5]),
        row[6],
        _norm_float(row[7]),
        _norm_float(row[8]),
        _norm_float(row[9]),
        row[10],
        row[11],
    )


def _load_existing(db, event_ids):
    reactions = {}
    points = {}
    if not event_ids:
        return reactions, points
    for r in db.execute(
        "SELECT event_id, instrument, status, reason, anchor_at, anchor_basis, "
        "session_date, settle_session, next_settle_session, legs, "
        "front_days_to_expiry, ref_price, ref_at, timing_ratio, method_version, computed_at "
        "FROM event_reactions WHERE event_id = ANY(?::VARCHAR[])",
        (event_ids,),
    ):
        reactions[(r[0], r[1])] = _reaction_signature(tuple(r))
    for r in db.execute(
        "SELECT event_id, instrument, point, offset_minutes, target_at, price, "
        "observed_at, change, pct, stale_minutes, source, status "
        "FROM event_reaction_points WHERE event_id = ANY(?::VARCHAR[]) "
        "ORDER BY event_id, instrument, point",
        (event_ids,),
    ):
        points.setdefault((r[0], r[1]), []).append(_point_signature(tuple(r)))
    return reactions, points


def _write_batch(db, reaction_rows, point_rows):
    if not reaction_rows:
        return
    keys_table = pa.Table.from_pylist(
        [{"event_id": r[0], "instrument": r[1]} for r in reaction_rows],
        schema=KEY_SCHEMA,
    )
    reactions_table = pa.Table.from_pylist(
        [dict(zip(REACTION_SCHEMA.names, r)) for r in reaction_rows],
        schema=REACTION_SCHEMA,
    )
    points_table = (
        pa.Table.from_pylist(
            [dict(zip(POINT_SCHEMA.names, p)) for p in point_rows],
            schema=POINT_SCHEMA,
        )
        if point_rows
        else None
    )
    with db.write() as con:
        con.con.register("_er_keys", keys_table)
        con.con.register("_er_rows", reactions_table)
        if points_table is not None:
            con.con.register("_er_points", points_table)
        try:
            con.con.execute(
                "DELETE FROM event_reaction_points USING _er_keys k "
                "WHERE event_reaction_points.event_id = k.event_id "
                "AND event_reaction_points.instrument = k.instrument"
            )
            con.con.execute(
                "DELETE FROM event_reactions USING _er_keys k "
                "WHERE event_reactions.event_id = k.event_id "
                "AND event_reactions.instrument = k.instrument"
            )
            con.con.execute("INSERT INTO event_reactions SELECT * FROM _er_rows")
            if points_table is not None:
                con.con.execute(
                    "INSERT INTO event_reaction_points SELECT * FROM _er_points"
                )
        finally:
            if points_table is not None:
                con.con.unregister("_er_points")
            con.con.unregister("_er_rows")
            con.con.unregister("_er_keys")


def _slice_intraday(bars_list, times, start, end):
    if not bars_list:
        return []
    lo = bisect_left(times, start)
    hi = bisect_left(times, end, lo)
    return bars_list[lo:hi]


def candidate_events(db, cfg, now, event_type=None, since=None):
    """Released events of enabled types whose T0 is inside the IBKR expired-futures window (or ``since``)."""
    types = [
        name
        for name, spec in cfg["events"].items()
        if spec.get("enabled") and (event_type in (None, name))
    ]
    if not types:
        return []
    start = since or (now - timedelta(days=cfg["bars"]["history_limit_days"]))
    marks = ",".join("?" * len(types))
    rows = db.execute(
        f"SELECT id, event_type, reference_period, scheduled_at, released_at FROM events "
        f"WHERE status='released' AND event_type IN ({marks}) ORDER BY reference_period",
        types,
    ).fetchall()
    result = []
    for row in rows:
        anchor, _ = anchor_of(row, cfg["reaction"]["anchor"])
        if anchor is not None and start <= anchor <= now:
            result.append(row)
    return result


def compute_all(db, cache, cfg, now, *, event_type=None, since=None):
    """Recompute reactions for candidate events from cached bars. Returns a status count."""
    bars, params = cfg["bars"], dict(cfg["reaction"])
    params["settlement_clock"] = parse_clock(params.get("settlement_time", "14:30"))
    params["settle_delay_minutes"] = bars.get("settle_delay_minutes", 30)

    # Read candidate events, contract catalog, bars, and existing reactions in one read pass
    # without holding a database slot during reaction computation or interleaving reads/writes.
    same_db = getattr(cache.db, "storage", None) is getattr(
        db, "storage", None
    ) and getattr(cache.db, "name", None) == getattr(db, "name", None)
    read_db = db.reading if hasattr(db, "reading") else nullcontext
    read_cache = cache.db.reading if hasattr(cache.db, "reading") else nullcontext

    if same_db:
        with read_db():
            events = candidate_events(db, cfg, now, event_type, since)
            catalog = cache.catalog()
            existing_reactions, existing_points = _load_existing(
                db, [row["id"] for row in events]
            )
            plan, con_ids, min_start, max_end = _plan_events(events, catalog, cfg)
            intraday_all = (
                cache.intraday_many(
                    con_ids,
                    bars["intraday_size"],
                    bars["what_to_show"],
                    min_start,
                    max_end,
                )
                if con_ids and min_start is not None
                else {}
            )
            daily_all = (
                cache.daily_many(con_ids, bars["daily_size"], bars["what_to_show"])
                if con_ids
                else {}
            )
    else:
        with read_db():
            events = candidate_events(db, cfg, now, event_type, since)
            existing_reactions, existing_points = _load_existing(
                db, [row["id"] for row in events]
            )
        with read_cache():
            catalog = cache.catalog()
            plan, con_ids, min_start, max_end = _plan_events(events, catalog, cfg)
            intraday_all = (
                cache.intraday_many(
                    con_ids,
                    bars["intraday_size"],
                    bars["what_to_show"],
                    min_start,
                    max_end,
                )
                if con_ids and min_start is not None
                else {}
            )
            daily_all = (
                cache.daily_many(con_ids, bars["daily_size"], bars["what_to_show"])
                if con_ids
                else {}
            )

    intraday_times = {
        cid: [bar[0] for bar in series] for cid, series in intraday_all.items()
    }
    counts = {}
    changed_reactions = []
    changed_points = []
    for item in plan:
        event_id, anchor, basis = item["event_id"], item["anchor"], item["basis"]
        if item["error"] is not None:
            error = item["error"]
            records = [
                dict(
                    instrument=name,
                    status=error.reason,
                    reason=str(error),
                    session_date=trading_session(anchor),
                )
                for name in INSTRUMENTS
            ]
        else:
            legs = item["legs"]
            start, end = item["start"], item["end"]
            intraday = {
                leg["con_id"]: _slice_intraday(
                    intraday_all.get(leg["con_id"], ()),
                    intraday_times.get(leg["con_id"], ()),
                    start,
                    end,
                )
                for leg in legs.values()
            }
            daily = {
                leg["con_id"]: daily_all.get(leg["con_id"], {}) for leg in legs.values()
            }
            records = event_reactions(legs, intraday, daily, anchor, now, params)

        for record in records:
            counts[record["status"]] = counts.get(record["status"], 0) + 1
            row_tuple = _reaction_tuple(event_id, anchor, basis, record, now)
            point_tuples = _point_tuples(event_id, record)
            key = (event_id, record["instrument"])
            new_sig = _reaction_signature(row_tuple)
            new_pts = sorted(_point_signature(p) for p in point_tuples)
            if (
                existing_reactions.get(key) == new_sig
                and existing_points.get(key, []) == new_pts
            ):
                continue
            changed_reactions.append(row_tuple)
            changed_points.extend(point_tuples)

    _write_batch(db, changed_reactions, changed_points)
    return counts


def _plan_events(events, catalog, cfg):
    plan = []
    con_ids = set()
    min_start = None
    max_end = None
    for row in events:
        anchor, basis = anchor_of(row, cfg["reaction"]["anchor"])
        try:
            legs = select_legs(catalog, cfg["products"], anchor)
        except SelectionError as error:
            plan.append(
                dict(
                    event_id=row["id"],
                    anchor=anchor,
                    basis=basis,
                    error=error,
                    legs=None,
                    start=None,
                    end=None,
                )
            )
            continue
        session = trading_session(anchor)
        start = wall(session - timedelta(days=1), ROLLOVER) - timedelta(
            days=3
        )  # covers a Sunday-evening open
        end = session_end(session)
        min_start = start if min_start is None or start < min_start else min_start
        max_end = end if max_end is None or end > max_end else max_end
        for leg in legs.values():
            con_ids.add(leg["con_id"])
        plan.append(
            dict(
                event_id=row["id"],
                anchor=anchor,
                basis=basis,
                error=None,
                legs=legs,
                start=start,
                end=end,
            )
        )
    return plan, con_ids, min_start, max_end
