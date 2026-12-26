"""Snapshot catalog and resolution: which stored snapshot answers "current", "1 week ago", ...

A snapshot of an option expiry is one collection run's observations of that expiry. It is
*completed* (``usable``) when the run finished ``ok``/``partial`` and at least one of the expiry's
rows carries market data. Imported runs also require a validated completion marker.
Running, failed and aborted runs, and runs where the expiry got no data,
are never used. History is never fabricated: when nothing qualifies the result is ``no_data``.
"""

import calendar
from bisect import bisect_left
from datetime import date, datetime, time, timedelta, timezone

from ..expiration import futures_last_trade
from ..store import PUBLISHED_RUN_SQL, now_iso
from ..values import NEW_YORK
from .formulas import (
    canonical_greek_sql,
    canonical_iv_sql,
    has_data_sql,
    price_magnifier_sql,
    volume_sql,
)
from .session import derived

PRESETS = ("current", "prior", "previous", "1w", "1m")
SNAPSHOT_COLUMNS = (
    "run_id",
    "expiry_id",
    "trading_date",
    "captured_at",
    "future_price",
    "contracts",
    "with_data",
    "with_oi",
    "with_volume",
    "with_iv",
    "with_gamma",
)


# Catalog -------------------------------------------------------------------------------------
# Stored in option_catalog_runs.expiration_policy. Bump when eligibility rules change.
CATALOG_POLICY = 3


def _pending_catalog(db):
    return db.execute(
        f"""
        WITH runs AS (
            SELECT r.id, r.status, r.finished_at,
                   r.status <> 'running' AND {PUBLISHED_RUN_SQL} AS published
            FROM option_snapshot_runs r
        )
        SELECT r.id, r.status, r.finished_at, r.published
        FROM runs r LEFT JOIN option_catalog_runs k ON k.run_id = r.id
        WHERE (NOT r.published AND k.run_id IS NOT NULL)
           OR (r.published AND (
               k.run_id IS NULL OR k.expiration_policy IS DISTINCT FROM ?
               OR k.run_status IS DISTINCT FROM r.status
               OR k.finished_at IS DISTINCT FROM r.finished_at
           ))
        """,
        (CATALOG_POLICY,),
    ).fetchall()


def invalidate_catalog(db, run_ids):
    """Discard affected summaries inside the transaction that changes the run."""
    params = (sorted(set(run_ids)),)
    for table in ("option_expiry_snapshots", "option_catalog_runs"):
        db.execute(
            f"DELETE FROM {table} WHERE run_id IN (SELECT unnest(?::BIGINT[]))", params
        )


def refresh_catalog(db):
    """Refresh changed runs, keeping the read-only fast path for a current catalog."""
    refreshed = 0
    while _pending_catalog(db):
        # The read lock is released to acquire the write lock. Recheck eligibility in the
        # write transaction, then recheck on the reader that will serve the request.
        with derived(db) as con:
            runs = _pending_catalog(con)
            _refresh_runs(con, runs)
            refreshed += len(runs)
    return refreshed


def _refresh_runs(con, runs):
    if not runs:
        return
    invalidate_catalog(con, (row[0] for row in runs))
    has_data = has_data_sql("o")
    for run_id, status, finished_at, published in runs:
        if published:
            con.execute(
                f"INSERT INTO option_expiry_snapshots(run_id, expiry_id, underlying_con_id, symbol, run_status, "
                f"trading_date, captured_at, first_captured_at, future_price, contracts, with_data, with_oi, "
                f"with_volume, with_iv, with_gamma, usable) "
                f"SELECT o.run_id, c.expiry_id, c.underlying_con_id, r.symbol, r.status, MAX(o.trading_date), "
                f"COALESCE(MAX(CASE WHEN {has_data} THEN o.captured_at END), MAX(o.captured_at)), MIN(o.captured_at), "
                f"COALESCE(AVG(CASE WHEN {has_data} THEN o.underlying_price END), AVG(o.underlying_price)), "
                f"COUNT(*), SUM({has_data}), SUM(o.open_interest IS NOT NULL), SUM({volume_sql('o')} IS NOT NULL), "
                f"SUM({canonical_iv_sql('o')} IS NOT NULL), SUM({canonical_greek_sql('gamma', 'o')} IS NOT NULL), "
                f"r.status IN ('ok', 'partial') AND SUM({has_data}) > 0 "
                f"FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id "
                f"JOIN option_snapshot_runs r ON r.id = o.run_id WHERE o.run_id = ? "
                f"GROUP BY o.run_id, c.expiry_id, c.underlying_con_id, r.symbol, r.status",
                (run_id,),
            )
            _drop_expired(con, run_id)
            con.execute(
                "INSERT OR REPLACE INTO option_catalog_runs(run_id, run_status, finished_at, catalogued_at, expiration_policy) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, status, finished_at, now_iso(), CATALOG_POLICY),
            )


# Expiry identity -----------------------------------------------------------------------------
def _drop_expired(db, run_id):
    """Exclude snapshots with an unresolved cutoff or a capture at or after last trade."""
    rows = db.execute(
        "SELECT s.expiry_id, e.expiry, s.captured_at, s.symbol, e.trading_class FROM option_expiry_snapshots s "
        "JOIN option_expiries e ON e.id = s.expiry_id WHERE s.run_id = ? AND s.usable = 1",
        (run_id,),
    ).fetchall()
    for expiry_id, expiry, captured_at, symbol, series in rows:
        cutoff = futures_last_trade(symbol, series, expiry)
        if cutoff is None or utc_timestamp(captured_at) >= utc_timestamp(cutoff):
            db.execute(
                "UPDATE option_expiry_snapshots SET usable = 0 WHERE run_id = ? AND expiry_id = ?",
                (run_id, expiry_id),
            )


def resolve_expiry(db, future, expiry, trading_class=None):
    """Option expiry row for (future conId or local symbol, YYYYMMDD expiry[, trading class])."""
    key = (
        "f.con_id"
        if isinstance(future, int) or str(future).isdigit()
        else "f.local_symbol"
    )
    sql = (
        f"SELECT e.id, e.underlying_con_id, f.local_symbol AS future, f.symbol, f.last_trade_date AS future_expiry, "
        f"f.currency AS future_currency, {price_magnifier_sql('f')} AS future_price_magnifier, "
        f"e.trading_class, e.expiry, f.multiplier AS future_multiplier, COALESCE(e.multiplier, f.multiplier) AS multiplier FROM option_expiries e "
        f"JOIN futures_contracts f ON f.con_id = e.underlying_con_id WHERE {key} = ? AND e.expiry = ?"
    )
    params = [int(future) if key == "f.con_id" else str(future), str(expiry)]
    if trading_class:
        sql += " AND e.trading_class = ?"
        params.append(trading_class)
    rows = [dict(r) for r in db.execute(sql, params)]
    if not rows:
        raise LookupError(
            f"No option expiry {expiry} on future {future}"
            + (f" (class {trading_class})" if trading_class else "")
        )
    if len(rows) > 1:
        raise LookupError(
            f"Expiry {expiry} on {future} is ambiguous; trading classes: "
            + ", ".join(r["trading_class"] for r in rows)
        )
    return rows[0]


def resolve_future(db, future):
    """Futures row for a conId or local symbol."""
    key = (
        "con_id" if isinstance(future, int) or str(future).isdigit() else "local_symbol"
    )
    row = db.execute(
        f"SELECT con_id, symbol, local_symbol, contract_month, last_trade_date, multiplier, trading_class "
        f"FROM futures_contracts WHERE {key} = ?",
        (int(future) if key == "con_id" else str(future),),
    ).fetchone()
    if row is None:
        raise LookupError(f"No future {future}")
    return dict(row)


# Resolution ----------------------------------------------------------------------------------
def minus_months(day, months):
    """Calendar months back, clamped to month end (2026-03-31 - 1M = 2026-02-28)."""
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _snapshot(row):
    return {k: row[k] for k in SNAPSHOT_COLUMNS} if row else None


def _query(db, where, params, order="captured_at DESC, run_id DESC"):
    return db.execute(
        f"SELECT {', '.join(SNAPSHOT_COLUMNS)} FROM option_expiry_snapshots WHERE expiry_id = ? "
        f"AND usable = 1 AND {where} ORDER BY {order} LIMIT 1",
        params,
    ).fetchone()


def latest_snapshot(db, expiry_id, as_of=None):
    """Most recent completed snapshot, optionally at or before ``as_of`` (ISO timestamp, UTC)."""
    if as_of is None:
        return _snapshot(_query(db, "1", (expiry_id,)))
    return _snapshot(_query(db, "captured_at <= ?", (expiry_id, utc_timestamp(as_of))))


def snapshot_before(db, expiry_id, snapshot):
    """Completed snapshot immediately before ``snapshot`` (may be on the same trading date)."""
    return _snapshot(
        _query(
            db,
            "(captured_at < ? OR (captured_at = ? AND run_id < ?))",
            (
                expiry_id,
                snapshot["captured_at"],
                snapshot["captured_at"],
                snapshot["run_id"],
            ),
        )
    )


def previous_session(db, expiry_id, snapshot):
    """Latest completed snapshot of an earlier trading date than ``snapshot`` (the prior session)."""
    return _snapshot(
        _query(
            db,
            "trading_date < ?",
            (expiry_id, snapshot["trading_date"]),
            order="trading_date DESC, captured_at DESC, run_id DESC",
        )
    )


def snapshot_on_or_before(db, expiry_id, day):
    """Latest completed snapshot whose trading date is at or before ``day``."""
    return _snapshot(
        _query(
            db,
            "trading_date <= ?",
            (expiry_id, str(day)),
            order="trading_date DESC, captured_at DESC, run_id DESC",
        )
    )


def utc_timestamp(value):
    """Any ISO datetime / datetime -> the stored captured_at format (UTC, milliseconds, 'Z'), so
    string comparison with captured_at is chronological. Naive values are UTC."""
    moment = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _result(preset, snapshot, requested_date=None, requested_at=None, reason=None):
    return dict(
        preset=preset,
        status="ok" if snapshot else "no_data",
        requested_date=requested_date,
        requested_at=requested_at,
        snapshot=snapshot,
        reason=None
        if snapshot
        else reason or "no completed snapshot at or before the requested date",
    )


def after_current(candidate, current):
    """Compare capture order, including distinct runs stamped at the same instant."""
    return (candidate["captured_at"], candidate["run_id"]) > (
        current["captured_at"],
        current["run_id"],
    )


def resolve(db, expiry_id, preset="current", *, as_of=None, current=None):
    """Resolve one preset, or a target date ('YYYY-MM-DD') / datetime for an expiry.

    ``current`` = most recent completed snapshot (at or before ``as_of`` when given).
    ``prior`` = the completed snapshot immediately before current (same trading date allowed: intraday
    changes; OI is daily, so its change against an intraday prior is usually zero).
    ``previous`` = latest completed snapshot of the previous trading date (prior session; CME OI
    changes once per day, so a same-day snapshot would show no OI change). ``1w`` / ``1m`` = latest completed snapshot
    with trading date at or before current trading date - 7 days / - 1 calendar month.
    A date target uses trading dates; a datetime target uses capture times.
    """
    if current is None:
        current = latest_snapshot(db, expiry_id, as_of)
    if preset == "current":
        return _result(
            "current",
            current,
            requested_at=utc_timestamp(as_of) if as_of else "latest",
            reason="no completed snapshot for this expiry",
        )
    if current is None:
        return _result(preset, None, reason="no current snapshot")
    if preset not in PRESETS:
        result = _resolve_target(db, expiry_id, preset)
        if result["snapshot"] and after_current(result["snapshot"], current):
            result.update(
                status="no_data",
                snapshot=None,
                reason="The requested comparison resolves to a capture after the current snapshot.",
            )
        return result
    if preset == "prior":
        return _result(
            "prior",
            snapshot_before(db, expiry_id, current),
            requested_at=current["captured_at"],
            reason="no completed snapshot before the current one",
        )
    if preset == "previous":
        return _result(
            "previous",
            previous_session(db, expiry_id, current),
            requested_date=current["trading_date"],
            reason="no completed snapshot on a trading date before the current one",
        )
    day = date.fromisoformat(current["trading_date"])
    target = day - timedelta(days=7) if preset == "1w" else minus_months(day, 1)
    return _result(
        preset,
        snapshot_on_or_before(db, expiry_id, target),
        requested_date=target.isoformat(),
    )


def _resolve_target(db, expiry_id, target):
    if isinstance(target, date) and not isinstance(target, datetime):
        target = target.isoformat()
    if isinstance(target, str) and len(target) == 10:
        day = date.fromisoformat(target)
        return _result(
            target,
            snapshot_on_or_before(db, expiry_id, day),
            requested_date=day.isoformat(),
        )
    at = utc_timestamp(target)
    return _result(at, latest_snapshot(db, expiry_id, at), requested_at=at)


def resolve_presets(db, expiry_id, *, as_of=None, presets=PRESETS):
    """{preset: resolution}; current is resolved once and reused."""
    current = latest_snapshot(db, expiry_id, as_of)
    return {p: resolve(db, expiry_id, p, as_of=as_of, current=current) for p in presets}


def daily_snapshots(db, expiry_id, *, before=None, start=None, end=None, limit=None):
    """Latest completed snapshot per trading date, newest first."""
    where, params = ["expiry_id = ?", "usable = 1"], [expiry_id]
    for clause, value in (
        ("trading_date < ?", before),
        ("trading_date >= ?", start),
        ("trading_date <= ?", end),
    ):
        if value is not None:
            where.append(clause)
            params.append(str(value))
    sql = (
        f"SELECT {', '.join(SNAPSHOT_COLUMNS)} FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY trading_date "
        f"ORDER BY captured_at DESC, run_id DESC) AS rn FROM option_expiry_snapshots WHERE {' AND '.join(where)}) "
        f"WHERE rn = 1 ORDER BY trading_date DESC"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [_snapshot(r) for r in db.execute(sql, params)]


# Volume baseline -----------------------------------------------------------------------------
def session_close(trading_date, close="17:00"):
    """UTC close of a trading date's Globex session (``close`` = HH:MM America/New_York)."""
    local = datetime.combine(
        date.fromisoformat(str(trading_date)), time.fromisoformat(close), NEW_YORK
    )
    return local.astimezone(timezone.utc)


def seconds_to_close(snapshot, close="17:00"):
    """How far before its session close a snapshot was captured (0 at or after the close)."""
    captured = datetime.fromisoformat(snapshot["captured_at"].replace("Z", "+00:00"))
    return max(
        (session_close(snapshot["trading_date"], close) - captured).total_seconds(), 0.0
    )


def by_trading_date(snaps, close="17:00"):
    """(ascending trading dates, {date: [(seconds_to_close, snapshot)]}) for matched_baseline."""
    grouped = {}
    for s in snaps:
        grouped.setdefault(s["trading_date"], []).append(
            (seconds_to_close(s, close), s)
        )
    return sorted(grouped), grouped


def matched_baseline(
    current, dates, grouped, *, lookback, tolerance_minutes, close="17:00"
):
    """Session-time-matched volume baseline of ``current``: for each of the ``lookback`` trading
    dates before current's, the snapshot captured nearest the same time before the session close,
    within ``tolerance_minutes`` (None = any). Volume is cumulative per session, so an intraday
    snapshot is compared with prior sessions at the same point; a snapshot at/after the close with
    full sessions. Returns (snapshots newest first, trading dates without a match)."""
    end = bisect_left(dates, current["trading_date"])
    target = seconds_to_close(current, close)
    limit = None if tolerance_minutes is None else tolerance_minutes * 60
    matched, skipped = [], []
    for day in reversed(dates[max(0, end - lookback) : end]):
        # Nearest in session time; on a tie the earlier capture (less accumulated volume).
        best = min(grouped[day], key=lambda item: (abs(item[0] - target), -item[0]))
        if limit is None or abs(best[0] - target) <= limit:
            matched.append(best[1])
        else:
            skipped.append(day)
    return matched, skipped


def volume_baseline(
    db, expiry_id, current, *, lookback, tolerance_minutes, close="17:00"
):
    """matched_baseline over the completed snapshots of the ``lookback`` trading dates before current."""
    sql = (
        f"SELECT {', '.join(SNAPSHOT_COLUMNS)} FROM option_expiry_snapshots WHERE expiry_id = ? AND usable = 1 "
        f"AND trading_date < ? AND trading_date >= (SELECT COALESCE(MIN(trading_date), '') FROM ("
        f"SELECT DISTINCT trading_date FROM option_expiry_snapshots WHERE expiry_id = ? AND usable = 1 "
        f"AND trading_date < ? ORDER BY trading_date DESC LIMIT ?))"
    )
    day = current["trading_date"]
    snaps = [
        _snapshot(r)
        for r in db.execute(sql, (expiry_id, day, expiry_id, day, int(lookback)))
    ]
    dates, grouped = by_trading_date(snaps, close)
    return matched_baseline(
        current,
        dates,
        grouped,
        lookback=lookback,
        tolerance_minutes=tolerance_minutes,
        close=close,
    )


def all_snapshots(db, expiry_id, *, start=None, end=None):
    where, params = ["expiry_id = ?", "usable = 1"], [expiry_id]
    for clause, value in (("trading_date >= ?", start), ("trading_date <= ?", end)):
        if value is not None:
            where.append(clause)
            params.append(str(value))
    return [
        _snapshot(r)
        for r in db.execute(
            f"SELECT {', '.join(SNAPSHOT_COLUMNS)} FROM option_expiry_snapshots WHERE {' AND '.join(where)} "
            f"ORDER BY captured_at DESC, run_id DESC",
            params,
        )
    ]


def completeness(snapshot):
    """Share of the snapshot's observation rows carrying each kind of value (0..1)."""
    if not snapshot:
        return None
    n = snapshot["contracts"]
    return {
        k: (snapshot[f"with_{k}"] / n if n else None)
        for k in ("data", "oi", "volume", "iv", "gamma")
    }


RUN_COLUMNS = (
    "started_at",
    "finished_at",
    "contracts_requested",
    "complete_count",
    "partial_count",
    "failed_count",
    "market_data_type",
    "bid_ask_coverage",
    "iv_coverage",
    "greeks_coverage",
    "oi_coverage",
    "volume_coverage",
    "error",
)


def history_bounds(db, expiry_id, as_of):
    cutoff = utc_timestamp(as_of) if as_of else None
    row = db.execute(
        "SELECT COUNT(*) AS captures, COUNT(DISTINCT trading_date) AS sessions, "
        "MIN(trading_date) AS first_session, MAX(trading_date) AS last_session "
        "FROM option_expiry_snapshots WHERE expiry_id = ? AND usable = 1 "
        "AND (? IS NULL OR captured_at <= ?)",
        (expiry_id, cutoff, cutoff),
    ).fetchone()
    return dict(row)


def list_snapshots(
    db,
    expiry_id,
    *,
    as_of=None,
    start=None,
    end=None,
    before=None,
    limit=100,
    include_unusable=False,
):
    """Catalogued snapshots of an expiry with their collection run, newest first.

    ``before`` = (captured_at, run_id) keyset cursor. Unusable snapshots (failed/aborted runs or
    no market data for the expiry) are listed only with ``include_unusable``.
    """
    # usable = 1 (equality) lets expiry_snapshots_by_time return rows in page order without a sort.
    where, params = (
        ["s.expiry_id = ?"] + ([] if include_unusable else ["s.usable = 1"]),
        [expiry_id],
    )
    for clause, value in (("s.trading_date >= ?", start), ("s.trading_date <= ?", end)):
        if value is not None:
            where.append(clause)
            params.append(str(value))
    if as_of is not None:
        where.append("s.captured_at <= ?")
        params.append(utc_timestamp(as_of))
    if before is not None:
        where.append("(s.captured_at < ? OR (s.captured_at = ? AND s.run_id < ?))")
        params += [before[0], before[0], int(before[1])]
    columns = ", ".join(
        [f"s.{c}" for c in SNAPSHOT_COLUMNS]
        + ["s.first_captured_at", "s.usable", "s.run_status"]
        + [f"r.{c} AS run_{c}" for c in RUN_COLUMNS]
    )
    rows = db.execute(
        f"SELECT {columns} FROM option_expiry_snapshots s JOIN option_snapshot_runs r ON r.id = s.run_id "
        f"WHERE {' AND '.join(where)} ORDER BY s.captured_at DESC, s.run_id DESC LIMIT ?",
        [*params, int(limit)],
    )
    out = []
    for r in rows:
        row = dict(r)
        run = {c: row.pop(f"run_{c}") for c in RUN_COLUMNS}
        run["status"] = row.pop("run_status")
        row.update(usable=bool(row["usable"]), completeness=completeness(row), run=run)
        out.append(row)
    return out
