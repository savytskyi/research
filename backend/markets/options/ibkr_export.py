"""Collector host: turn finished snapshot runs of the local collector database into wire rows (ibkr_wire).

One run becomes, in dependency order: its futures, option expiries and option contracts (identities by conId),
the run row, its underlying quotes, observations and events, then a ``run_complete`` marker with the row counts
so the dashboard host knows the run arrived whole. Rows reference each other by natural keys only.
"""

import math

from .ibkr_wire import project, run_key

LOCAL = ("id", "run_id", "expiry_id", "option_contract_id", "underlying_quote_id")


def clean_row(row, drop=LOCAL):
    """Row dict without host-local ids; a non-finite float (never expected: the collector stores NULL) is sent as
    null rather than breaking the JSON body."""
    return {
        k: (None if isinstance(v, float) and not math.isfinite(v) else v)
        for k, v in dict(row).items()
        if k not in drop
    }


def key_of(run):
    return run_key(run["symbol"], run["started_at"])


def catalog_rows(db, since=""):
    """[(kind, data)] for every identity with last_seen_at >= ``since``, plus the latest last_seen_at. A contract
    whose future or expiry was seen earlier still gets them queued (dependencies first; unchanged ones are skipped
    by the outbox hash)."""
    contracts = db.execute(
        "SELECT * FROM option_contracts WHERE last_seen_at >= ? ORDER BY id", (since,)
    ).fetchall()
    expiries = db.execute(
        "SELECT * FROM option_expiries WHERE last_seen_at >= ? OR id IN (SELECT expiry_id FROM "
        "option_contracts WHERE last_seen_at >= ?) ORDER BY id",
        (since, since),
    ).fetchall()
    futures = db.execute(
        "SELECT * FROM futures_contracts WHERE last_seen_at >= ? OR con_id IN (SELECT underlying_con_id "
        "FROM option_expiries WHERE last_seen_at >= ? OR id IN (SELECT expiry_id FROM option_contracts "
        "WHERE last_seen_at >= ?)) ORDER BY con_id",
        (since, since, since),
    ).fetchall()
    latest = max(
        (r["last_seen_at"] for r in (*futures, *expiries, *contracts)), default=None
    )
    rows = (
        [("future", clean_row(r)) for r in futures]
        + [("option_expiry", clean_row(r)) for r in expiries]
        + [("option_contract", clean_row(r)) for r in contracts]
    )
    return [(kind, project(kind, data)) for kind, data in rows], latest


def run_rows(db, run):
    """[(kind, data)] for one finished run."""
    rid, rk = run["id"], key_of(run)
    rows = []
    futures = db.execute(
        "SELECT * FROM futures_contracts WHERE con_id IN (SELECT underlying_con_id FROM option_observations WHERE "
        "run_id = ? UNION SELECT future_con_id FROM option_underlying_quotes WHERE run_id = ?) ORDER BY con_id",
        (rid, rid),
    ).fetchall()
    rows += [("future", clean_row(r)) for r in futures]
    expiries = db.execute(
        "SELECT * FROM option_expiries WHERE id IN (SELECT c.expiry_id FROM option_observations o JOIN option_contracts c "
        "ON c.id = o.option_contract_id WHERE o.run_id = ?) ORDER BY id",
        (rid,),
    ).fetchall()
    rows += [("option_expiry", clean_row(r)) for r in expiries]
    contracts = db.execute(
        "SELECT c.* FROM option_contracts c JOIN option_observations o ON o.option_contract_id = c.id WHERE o.run_id = ? "
        "ORDER BY c.id",
        (rid,),
    ).fetchall()
    rows += [("option_contract", clean_row(r)) for r in contracts]
    rows.append(("run", clean_row(run)))
    quotes = db.execute(
        "SELECT * FROM option_underlying_quotes WHERE run_id = ? ORDER BY id", (rid,)
    ).fetchall()
    rows += [
        ("underlying_quote", dict(run_key=rk, source_id=q["id"], **clean_row(q)))
        for q in quotes
    ]
    observations = db.execute(
        "SELECT o.*, c.con_id AS option_con_id FROM option_observations o JOIN option_contracts c "
        "ON c.id = o.option_contract_id WHERE o.run_id = ? ORDER BY o.id",
        (rid,),
    ).fetchall()
    for o in observations:
        data = clean_row(o)
        data["run_key"] = rk
        data["underlying_quote_source_id"] = o[
            "underlying_quote_id"
        ]  # the quote's source id is its local id
        rows.append(("observation", data))
    events = db.execute(
        "SELECT * FROM option_run_events WHERE run_id = ? ORDER BY id", (rid,)
    ).fetchall()
    rows += [
        ("run_event", dict(run_key=rk, source_id=e["id"], **clean_row(e)))
        for e in events
    ]
    rows.append(
        (
            "run_complete",
            dict(
                run_key=rk,
                status=run["status"],
                finished_at=run["finished_at"],
                observations=len(observations),
                underlying_quotes=len(quotes),
                run_events=len(events),
            ),
        )
    )
    return [(kind, project(kind, data)) for kind, data in rows]
