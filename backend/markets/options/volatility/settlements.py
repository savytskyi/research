"""Gap filling for the realized-volatility settlement series from IBKR daily bars (verified, never canonical).

RV needs consecutive CME sessions of one contract's final settlements. The canonical history
(pricing.contracts) only has the sessions the IBKR futures job captured, so a day without a capture
breaks RV for a whole window. This job requests daily bars of the listed curve contracts and keeps them
in ``settlement_backfill`` (options DB), used by RV only, never by /pricing:

* verification: a bar basis (whatToShow / RTH) is trusted only when its closes match EVERY overlapping
  canonical settlement within ``tolerance`` (half a tick by default), with at least ``min_overlap`` pairs.
  The first basis that verifies is used; when none does nothing is stored (status ``unverified``).
* canonical wins: a backfilled value is used only on a session the canonical history lacks.
* bars of the current, unsettled session and non-sessions are never stored.
* cost: IBKR is contacted only when a listed contract misses a session in the RV lookback (the most
  recent session excluded: the futures job captures it) and no attempt ran within ``min_interval_hours``.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math

from backend.markets.instruments import FUTURES
from backend.markets.pricing.cme_calendar import is_session, previous_session

from ..analytics.session import Session
from .metrics_settings import MetricsSettings

log = logging.getLogger("options.volatility")


@dataclass(frozen=True)
class BackfillSettings:
    enabled: bool = True
    product: str = "CL"
    contracts: int = 7  # listed curve contracts (volatility contracts + spare)
    lookback_sessions: int = 61  # RV60 needs 61 settlements
    duration: str = "1 Y"
    bases: tuple = (("TRADES", False), ("TRADES", True))
    tolerance: float = FUTURES["CL"].tick_size / 2
    min_overlap: int = 5
    min_interval_hours: float = 12.0

    @classmethod
    def from_config(cls, volatility):
        values = dict((volatility or {}).get("settlement_backfill") or {})
        if "tolerance" not in values and (
            spec := FUTURES.get(values.get("product", "CL"))
        ):
            values["tolerance"] = spec.tick_size / 2
        if "bases" in values:
            values["bases"] = tuple(
                (b["what_to_show"], bool(b["use_rth"])) for b in values["bases"]
            )
        return cls(**{k: v for k, v in values.items() if k in cls.__dataclass_fields__})


def basis_label(basis):
    return f"{basis[0]}/{'RTH' if basis[1] else 'ETH'}"


# Pure ----------------------------------------------------------------------------------------------------
def sessions_back(end, count):
    """``count`` CME sessions ending at ``end`` (inclusive, ISO dates), oldest first."""
    day = date.fromisoformat(end)
    if not is_session(day):
        day = previous_session(day)
    days = []
    while len(days) < count:
        days.append(day.isoformat())
        day = previous_session(day)
    return days[::-1]


def missing_sessions(window, *dated):
    have = set().union(*[set(d) for d in dated])
    return [d for d in window if d not in have]


def usable_bars(bars, last_settled):
    """{date: close} of settled sessions only: finite closes on CME sessions up to ``last_settled``."""
    return {
        b["date"]: b["close"]
        for b in bars
        if b.get("close") is not None
        and math.isfinite(b["close"])
        and b["date"] <= last_settled
        and is_session(date.fromisoformat(b["date"]))
    }


def verify(bars, canonical, tolerance, min_overlap):
    """Compare bar closes with canonical settlements on every shared (contract, date)."""
    diffs = [
        (symbol, day, close, dict(canonical.get(symbol, ())).get(day))
        for symbol, closes in bars.items()
        for day, close in closes.items()
    ]
    pairs = [(s, d, c, ref) for s, d, c, ref in diffs if ref is not None]
    worst = max((abs(c - ref) for _, _, c, ref in pairs), default=None)
    mismatches = [
        dict(contract=s, date=d, bar=c, settlement=ref)
        for s, d, c, ref in pairs
        if abs(c - ref) > tolerance
    ]
    status = (
        "mismatch"
        if mismatches
        else "insufficient_overlap"
        if len(pairs) < min_overlap
        else "verified"
    )
    return dict(
        status=status,
        overlap=len(pairs),
        required=min_overlap,
        maxDifference=worst,
        mismatches=mismatches[:5],
        tolerance=tolerance,
    )


def merge(canonical, backfill):
    """Canonical {symbol: [(date, price)]} with backfilled sessions added where canonical has none.
    Returns (series, {symbol: set of backfilled dates used})."""
    series, used = {}, {}
    for symbol in set(canonical) | set(backfill):
        own = dict(canonical.get(symbol, ()))
        extra = {d: p for d, p in backfill.get(symbol, {}).items() if d not in own}
        series[symbol] = sorted({**own, **extra}.items())
        if extra:
            used[symbol] = set(extra)
    return series, used


# Storage -------------------------------------------------------------------------------------------------
def stored(db, product):
    """{local symbol: {date: settlement}} of backfilled rows."""
    result = {}
    for symbol, day, value in db.execute(
        "SELECT local_symbol, trading_date, settlement FROM settlement_backfill "
        "WHERE product=? ORDER BY trading_date",
        (product,),
    ):
        result.setdefault(symbol, {})[day] = value
    return result


def listed_contracts(db, product, today, count):
    rows = db.execute(
        "SELECT con_id, local_symbol, exchange FROM futures_contracts WHERE symbol=? AND "
        "last_trade_date >= ? ORDER BY last_trade_date LIMIT ?",
        (product, today.replace("-", ""), count),
    ).fetchall()
    return [dict(con_id=r[0], local_symbol=r[1], exchange=r[2]) for r in rows]


def last_attempt(db, product):
    row = db.execute(
        "SELECT started_at FROM settlement_backfill_runs WHERE product=? ORDER BY started_at DESC "
        "LIMIT 1",
        (product,),
    ).fetchone()
    return datetime.fromisoformat(row[0]) if row else None


# Job -----------------------------------------------------------------------------------------------------
def local_symbol(contract_id):
    """Canonical pricing id CLX26 -> IBKR local symbol CLX6 (one decade is unambiguous for listed months)."""
    return contract_id[:-2] + contract_id[-1]


def settlement_series(root, product):
    """{IBKR local symbol: [(date, settlement)]} of each dated contract (pricing.contracts history)."""
    from backend.markets.pricing.contracts import (
        settlement_history,
    )  # imports backend.common.common; only needed when publishing

    series = {}
    for row in settlement_history(root, product):
        series.setdefault(local_symbol(row["contract_id"]), []).append(
            (row["date"], row["settlement"])
        )
    return series


def run_settlement_backfill(make_gateway, options_store, config, root, *, now=None):
    from backend.markets.pricing.ibkr_futures import session_date

    settings = BackfillSettings.from_config(config.get("volatility"))
    product = settings.product
    summary = dict(job="settlements", product=product)
    if not settings.enabled:
        return dict(summary, status="disabled")
    now = now or datetime.now(timezone.utc)
    # Collected data (IBKR settlements): writes keep the default 'data' commit channel. Reads never hold a
    # connection between statements (the gateway work below runs without any database lock).
    db = Session(options_store, hold=False)
    today = session_date(now)  # current (unsettled) session
    last_settled = previous_session(date.fromisoformat(today)).isoformat()
    # The latest settled session is the futures job's; a gap is anything older inside the RV lookback.
    lookback = max(
        settings.lookback_sessions,
        max(MetricsSettings.from_config(config.get("volatility")).rv_windows) + 1,
    )
    window = sessions_back(
        previous_session(date.fromisoformat(last_settled)).isoformat(), lookback - 1
    )
    contracts = listed_contracts(db, product, today, settings.contracts)
    canonical = settlement_series(root, product)
    filled = stored(db, product)
    gaps = {
        c["local_symbol"]: missing_sessions(
            window,
            dict(canonical.get(c["local_symbol"], ())),
            filled.get(c["local_symbol"], {}),
        )
        for c in contracts
    }
    gaps = {k: v for k, v in gaps.items() if v}
    summary.update(
        contracts=[c["local_symbol"] for c in contracts],
        gaps={k: len(v) for k, v in gaps.items()},
    )
    if not contracts:
        return dict(summary, status="no_contracts")
    if not gaps:
        return dict(summary, status="not_needed")
    previous = last_attempt(db, product)
    if previous and now - previous < timedelta(hours=settings.min_interval_hours):
        return dict(summary, status="not_due", last_attempt=previous.isoformat())
    with db:
        run_id = db.execute(
            "INSERT INTO settlement_backfill_runs(product, started_at, status) VALUES (?, ?, 'running') "
            "RETURNING id",
            (product, now.isoformat()),
        ).fetchone()[0]
    summary["run_id"] = run_id
    status, basis, written, checks = "failed", None, 0, []
    gateway = None
    try:
        gateway = make_gateway()
        resolved = set(gateway.qualify({c["con_id"]: c["exchange"] for c in contracts}))
        contracts = [c for c in contracts if c["con_id"] in resolved]
        bars = None
        for candidate in settings.bases:
            fetched = {
                c["local_symbol"]: usable_bars(
                    gateway.daily_bars(c["con_id"], settings.duration, *candidate),
                    last_settled,
                )
                for c in contracts
            }
            check = dict(
                basis=basis_label(candidate),
                **verify(fetched, canonical, settings.tolerance, settings.min_overlap),
            )
            checks.append(check)
            log.info(
                "Settlement backfill %s: %s (%s overlapping settlements, max difference %s)",
                check["basis"],
                check["status"],
                check["overlap"],
                check["maxDifference"],
            )
            if check["status"] == "verified":
                basis, bars = check["basis"], fetched
                break
        if bars is None:
            status = "unverified"
        else:
            rows = [
                (run_id, product, c["con_id"], c["local_symbol"], day, close, basis)
                for c in contracts
                for day, close in bars[c["local_symbol"]].items()
                if day not in dict(canonical.get(c["local_symbol"], ()))
            ]
            count = "SELECT COUNT(*) FROM settlement_backfill"
            with db:
                before = db.execute(count).fetchone()[0]
                db.executemany(
                    "INSERT OR IGNORE INTO settlement_backfill(run_id, product, con_id, local_symbol, "
                    "trading_date, settlement, basis) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                written = db.execute(count).fetchone()[0] - before
            status = "ok"
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        log.error("Settlement backfill failed: %s", summary["error"])
    finally:
        if gateway is not None:
            gateway.close()
        summary.update(status=status, basis=basis, written=written, verification=checks)
        with db:
            db.execute(
                "UPDATE settlement_backfill_runs SET finished_at=?, status=?, basis=?, summary=? WHERE id=?",
                (
                    datetime.now(timezone.utc).isoformat(),
                    status,
                    basis,
                    json.dumps(
                        {k: v for k, v in summary.items() if k != "run_id"}, default=str
                    ),
                    run_id,
                ),
            )
    return summary


def latest_status(db, product):
    """Last backfill attempt for the published JSON (None before the first one)."""
    row = db.execute(
        "SELECT started_at, status, basis, summary FROM settlement_backfill_runs WHERE product=? "
        "ORDER BY started_at DESC LIMIT 1",
        (product,),
    ).fetchone()
    if row is None:
        return None
    detail = json.loads(row[3] or "{}")
    check = next((c for c in reversed(detail.get("verification") or [])), None)
    return dict(
        attemptedAt=row[0],
        status=row[1],
        basis=row[2],
        written=detail.get("written", 0),
        verification=check
        and {k: check[k] for k in ("basis", "status", "overlap", "maxDifference")},
    )
