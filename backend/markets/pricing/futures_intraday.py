"""15-minute intraday bars of the front CL and BZ contracts for the weekly oil price panel (Market Pulse
"Oil Price This Week"; ``sync_options.py --job futures-intraday``, IBKR client id 69, read-only).

Contracts: per product, the contracts that were the front month (M+0) at any time in the retained window. The roll rule
is the one every other CL1 series uses (``pricing.ibkr_futures.select``): a contract is the front until its actual
last-trade moment, then the next delivery month takes over. Identities come from IBKR contract details of this run
(``listed_futures``, expired contracts included), never from a guessed symbol, and are upserted into
``futures_contracts``.

Requests (incremental): a contract without stored bars gets one request back to the start of the window (the start of
last week's first Globex session); afterwards only the time since its newest stored bar plus ``overlap_minutes``
(in whole days, at least ``1 D``: about 92 bars). A contract that has expired and whose bars reach its last trade
moment is complete and never asked again. In a normal 15-minute run that is one small request per product, spaced by
the shared Pacer (50 per 10 minutes, >= 3 s apart) and capped at ``max_requests_per_run``.

Only completed bars are stored (bar start + 15 min <= request time): IBKR's last bar is still forming and would
otherwise be stored as final. Bars starting at or after a contract's last-trade moment are dropped: IBKR repeats the
final price with no volume until the session ends (seen for CLX6 on 2026-10-20 after 14:30 New York). A stored bar that IBKR later returns with different values is updated and counted as
``revised``.

Retention: stored bars are historical market observations and are never deleted (research and backtesting,
2026-12-10). ``keep_from`` (Monday 00:00 New York of last calendar week minus one day) only bounds what a run
requests and accepts, so This Week and Last Week are always complete. Only the run log (``futures_intraday_runs``,
operational) is trimmed to ``RUN_HISTORY_DAYS`` after a successful run.

Due (``--if-due``, checked every 15 minutes by the ibkr_futures_intraday scheduler source):
- never within ``min_interval_minutes`` of the previous attempt;
- while Globex is closed, only if Globex has been open at some point since the last successful run started (so the
  final bars of a session are fetched once after the close, and nothing is requested over a weekend);
- yields (status ``not_due``, no IBKR contact) while the options lane is running a snapshot/settlements job, so a
  chart never competes with a time-critical options slot.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
import json
import logging
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.markets.options.models import GatewayError
from backend.markets.options.storage_map import IBKR
from backend.storage import ingest

log = logging.getLogger("pricing.futures_intraday")

STATE = "state/futures_intraday.json"
NEW_YORK = ZoneInfo("America/New_York")
BAR_MINUTES = 15
RUN_HISTORY_DAYS = 30
CHECKPOINT = "ibkr.futures_intraday_bars"  # _ingest_checkpoints of ibkr.duckdb, scope '<conId>:<bar size>:<basis>'


@dataclass
class IntradaySettings:
    client_id: int = 69
    products: tuple = ("CL", "BZ")
    bar_size: str = "15 mins"
    what_to_show: str = "TRADES"
    overlap_minutes: int = 60
    max_requests_per_run: int = 6
    min_interval_minutes: float = 14.0
    request_timeout_seconds: float = 60
    max_contracts_per_product: int = 3
    pacing: dict = field(default_factory=dict)

    @classmethod
    def from_source(cls, source):
        values = dict(source.get("intraday") or {})
        values["products"] = tuple(values.get("products") or cls.products)
        if values.get("bar_size", cls.bar_size) != "15 mins":
            raise ValueError("futures intraday: only 15 mins bars are supported")
        settings = cls(
            **{k: v for k, v in values.items() if k in cls.__dataclass_fields__}
        )
        specs = source.get("products", {})
        settings.products = tuple(
            product
            for product in settings.products
            if specs.get(product, {}).get("enabled", True)
        )
        if not settings.pacing:
            settings.pacing = dict((source.get("history") or {}).get("pacing") or {})
        return settings


def now_iso(at):
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value):
    at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


# Window -----------------------------------------------------------------------------------------------------
def keep_from(now):
    """Oldest bar kept: Monday 00:00 New York of last calendar week, minus one day (covers last week's Sunday-evening
    open). On any day of this week, last week is fully inside the window."""
    local = now.astimezone(NEW_YORK).date()
    monday = local - timedelta(days=local.weekday())
    start = datetime.combine(monday - timedelta(days=8), time(0), NEW_YORK)
    return start.astimezone(timezone.utc)


# Selection --------------------------------------------------------------------------------------------------
def front_contracts(listed, spec, since, now, limit=3):
    """[(future, front_from, front_until)] of the contracts that were M+0 at some moment in [since, now], oldest first.

    ``front_from`` is the previous contract's last-trade moment (None for the first one in the window),
    ``front_until`` the contract's own last-trade moment."""
    from backend.markets.pricing.ibkr_futures import expiry_moment, select

    ordered = select(
        listed, dict(spec, months=None), since
    )  # still trading at ``since``, by delivery month
    result, previous_expiry = [], None
    for future in ordered:
        if previous_expiry is not None and previous_expiry > now:
            break  # its front period starts after now
        result.append((future, previous_expiry, expiry_moment(future)))
        previous_expiry = expiry_moment(future)
        if len(result) >= limit:
            break
    return result


def newest_bar(db, con_id, settings):
    row = db.execute(
        "SELECT MAX(bar_time) FROM futures_intraday_bars WHERE con_id=? AND bar_size=? AND what_to_show=?",
        (con_id, settings.bar_size, settings.what_to_show),
    ).fetchone()
    return parse_iso(row[0]) if row and row[0] else None


def request_plan(future, front_from, front_until, newest, since, now, settings):
    """(end, duration) of the request for one contract, or None when its bars are complete."""
    start = max(since, front_from) if front_from else since
    if newest is not None:
        if front_until <= now and newest + timedelta(
            minutes=BAR_MINUTES
        ) >= front_until - timedelta(minutes=BAR_MINUTES):
            return None  # expired and stored through its last trade moment
        start = max(start, newest - timedelta(minutes=settings.overlap_minutes))
    end_at = min(now, front_until)
    if end_at <= start:
        return None
    days = max(1, math.ceil((end_at - start).total_seconds() / 86400))
    end = (
        ""
        if front_until > now
        else front_until.astimezone(timezone.utc).strftime("%Y%m%d-%H:%M:%S")
    )
    return end, f"{days} D"


# Storage ----------------------------------------------------------------------------------------------------
def completed(bars, request_at, since, until=None):
    """Bars that had finished when they were requested, fall inside the retention window and start before the
    contract's last-trade moment ``until`` (after it IBKR repeats the final price with no volume; those are not bars)."""
    result = []
    for bar in bars:
        if bar.get("start") is None or bar.get("close") is None:
            continue
        start = parse_iso(bar["start"])
        if (
            start < since
            or start + timedelta(minutes=BAR_MINUTES) > request_at
            or (until is not None and start >= until)
        ):
            continue
        result.append(dict(bar, start=now_iso(start)))
    return result


def store_bars(db, ident, bars, settings, fetched_at):
    """Upsert bars set-based (ibkr.duckdb, inside the caller's transaction); returns (inserted, revised). An unchanged
    bar is left as it is."""
    from backend.markets.options.store import registered, typed_table

    latest = {bar["start"]: bar for bar in bars}  # a bar sent twice: the last one wins
    if not latest:
        return 0, 0
    times = sorted(latest)
    stored = {
        r[0]: tuple(r[1:])
        for r in db.execute(
            'SELECT bar_time, "open", high, low, "close", volume, wap, trades FROM futures_intraday_bars WHERE con_id=? AND '
            f"bar_size=? AND what_to_show=? AND bar_time IN ({','.join('?' * len(times))})",
            (ident["con_id"], settings.bar_size, settings.what_to_show, *times),
        )
    }
    new, revised = [], []
    for start in times:
        bar = latest[start]
        values = (
            bar.get("open"),
            bar.get("high"),
            bar.get("low"),
            bar["close"],
            bar.get("volume"),
            bar.get("wap"),
            bar.get("trades"),
        )
        row = dict(
            con_id=ident["con_id"],
            bar_time=start,
            bar_size=settings.bar_size,
            what_to_show=settings.what_to_show,
            product=ident["product"],
            local_symbol=ident["local_symbol"],
            contract_id=ident["contract_id"],
            delivery_month=ident["delivery_month"],
            expiration_date=ident["expiration_date"],
            **dict(zip(BAR_VALUES, values)),
            fetched_at=fetched_at,
        )
        if start not in stored:
            new.append(row)
        elif stored[start] != values:
            revised.append(row)
    columns = [
        "con_id",
        "bar_time",
        "bar_size",
        "what_to_show",
        "product",
        "local_symbol",
        "contract_id",
        "delivery_month",
        "expiration_date",
        *BAR_VALUES,
        "fetched_at",
    ]
    names = ", ".join(f'"{c}"' for c in columns)
    if new:
        with registered(
            db, typed_table(db, "futures_intraday_bars", new, columns)
        ) as view:
            db.execute(
                f"INSERT INTO futures_intraday_bars ({names}) SELECT {names} FROM {view}"
            )
    if revised:
        with registered(
            db, typed_table(db, "futures_intraday_bars", revised, columns)
        ) as view:
            db.execute(
                "UPDATE futures_intraday_bars b SET "
                + ", ".join(f'"{c}" = s."{c}"' for c in BAR_VALUES)
                + f", fetched_at = s.fetched_at FROM {view} s WHERE b.con_id = s.con_id AND "
                "b.bar_time = s.bar_time AND b.bar_size = s.bar_size AND b.what_to_show = s.what_to_show"
            )
    return len(new), len(revised)


BAR_VALUES = ("open", "high", "low", "close", "volume", "wap", "trades")


def prune(db, now):
    """Trim the run log (operational). Bars are never deleted: they are the historical record."""
    return db.execute(
        "DELETE FROM futures_intraday_runs WHERE started_at < ? AND status != 'running'",
        (now_iso(now - timedelta(days=RUN_HISTORY_DAYS)),),
    ).rowcount


# Due --------------------------------------------------------------------------------------------------------
def read_state(root):
    try:
        return json.loads((Path(root) / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(root, state):
    from backend.common.common import atomic_write_json

    atomic_write_json(state, Path(root) / STATE)


def open_since(start, now, step=timedelta(minutes=15)):
    """Was Globex open at any 15-minute step in (start, now]?"""
    from backend.markets.pricing.ibkr_futures import globex_open

    at = now
    while at > start:
        if globex_open(at):
            return True
        at -= step
    return False


def due(root, settings, now):
    """(due, reason) of an --if-due run; see the module docstring."""
    from backend.markets.pricing.ibkr_futures import globex_open

    state = read_state(root)
    if state.get("last_at"):
        age = now - parse_iso(state["last_at"])
        if age < timedelta(minutes=settings.min_interval_minutes):
            return (
                False,
                f"last run ({state.get('status')}) {age.total_seconds() / 60:.0f} min ago",
            )
    if not state.get("last_ok_at"):
        return True, "no successful run yet"
    if state.get("status") not in ("ok", "not_due"):
        return True, f"last run {state.get('status')}"
    last_ok = parse_iso(state["last_ok_at"])
    if globex_open(now):
        return True, "Globex open"
    if open_since(last_ok, now):
        return (
            True,
            "Globex closed since the last successful run: final bars of the session",
        )
    return False, "Globex closed; bars are complete through the close"


# Run --------------------------------------------------------------------------------------------------------
def _finish(store, root, summary, run_id, settings, clock):
    summary["finished_at"] = now_iso(clock())
    with store.write(IBKR) as db:
        db.execute(
            "UPDATE futures_intraday_runs SET finished_at=?, status=?, bars_inserted=?, bars_revised=?, summary=?, "
            "error=? WHERE id=?",
            (
                summary["finished_at"],
                summary["status"],
                summary["bars_inserted"],
                summary["bars_revised"],
                json.dumps(summary),
                summary.get("error"),
                run_id,
            ),
        )
    previous = read_state(root)
    with store.read(IBKR) as db:
        through = {
            p: r[0]
            for p, r in (
                (
                    p,
                    db.execute(
                        "SELECT MAX(bar_time) FROM futures_intraday_bars WHERE product=? AND bar_size=? AND what_to_show=?",
                        (p, settings.bar_size, settings.what_to_show),
                    ).fetchone(),
                )
                for p in settings.products
            )
            if r and r[0]
        }
    last_attempt = dict(previous.get("last_attempt_by_product", {}))
    for product, item in summary["products"].items():
        if item.get("requests") or item.get("status") in ("failed", "not_entitled"):
            last_attempt[product] = summary["started_at"]
    state = dict(
        job="futures-intraday",
        last_at=summary["started_at"],
        status=summary["status"],
        last_ok_at=summary["started_at"]
        if summary["status"] == "ok"
        else previous.get("last_ok_at"),
        checked_at=summary["finished_at"],
        bars_inserted=summary["bars_inserted"],
        bars_revised=summary["bars_revised"],
        requests=summary["requests"],
        products=summary["products"],
        data_through_by_product=through,
        last_attempt_by_product=last_attempt,
        error=summary.get("error"),
    )
    if through.get("CL"):
        # The scheduler's "data through" is the end of the newest stored CL bar.
        state["data_through"] = now_iso(
            parse_iso(through["CL"]) + timedelta(minutes=BAR_MINUTES)
        )
    write_state(root, state)
    return summary


def collect(
    gateway, store, source, root, *, clock=None, if_due=False, pacer=None, yield_to=None
):
    """Collect 15-min bars of the front CL/BZ contracts. Never raises for IBKR failures."""
    from backend.markets.pricing.ibkr_history import Pacer, classify
    from backend.common.redaction import redact_sensitive_text
    from backend.markets.pricing.futures_history import CONNECTIVITY
    from backend.markets.pricing.ibkr_futures import identity

    clock = clock or (lambda: datetime.now(timezone.utc))
    settings = IntradaySettings.from_source(source)
    started = clock()
    summary = dict(
        job="futures-intraday",
        started_at=now_iso(started),
        status="running",
        products={},
        requests=0,
        bars_inserted=0,
        bars_revised=0,
    )
    if if_due:
        ready, reason = due(root, settings, started)
        if not ready:
            write_state(root, dict(read_state(root), checked_at=now_iso(started)))
            return dict(summary, status="not_due", reason=reason)
    busy = yield_to() if yield_to is not None else None
    if busy:
        write_state(root, dict(read_state(root), checked_at=now_iso(started)))
        return dict(
            summary, status="not_due", reason=f"yielding to the options lane: {busy}"
        )
    pacer = pacer or Pacer(**settings.pacing)
    since = keep_from(started)
    with store.write(IBKR) as db:
        db.execute(
            "UPDATE futures_intraday_runs SET status='failed', finished_at=?, error='interrupted before it "
            "finished (step timeout or crash)' WHERE status='running'",
            (summary["started_at"],),
        )
        run_id = db.execute(
            "INSERT INTO futures_intraday_runs(started_at, status) VALUES (?, 'running') RETURNING id",
            (summary["started_at"],),
        ).fetchone()[0]
    summary["run_id"] = run_id
    products = source.get("products") or {}
    stop = False
    # Leave CL/BZ first. At a roll there may be fewer spare requests than enabled products.
    prior_attempts = read_state(root).get("last_attempt_by_product", {})
    primary = [
        p for p in settings.products if not products.get(p, {}).get("history_only")
    ]
    optional = [p for p in settings.products if products.get(p, {}).get("history_only")]
    optional.sort(key=lambda product: prior_attempts.get(product, ""))
    try:
        gateway.connect()
        summary["account_mode"] = getattr(gateway, "account_mode", None)
        for product in primary + optional:
            spec = products.get(product)
            if not spec:
                summary["products"][product] = dict(status="not_configured")
                continue
            if spec.get("history_only") and (
                summary["requests"] >= settings.max_requests_per_run
                or (yield_to is not None and yield_to())
            ):
                summary["products"][product] = dict(status="deferred")
                continue
            try:
                listed = gateway.listed_futures(spec, include_expired=True)
            except GatewayError as exc:
                summary["products"][product] = dict(
                    status="failed", error=redact_sensitive_text(exc)
                )
                continue
            fronts = front_contracts(
                listed, spec, since, started, settings.max_contracts_per_product
            )
            if not fronts:
                summary["products"][product] = dict(
                    status="failed",
                    error=f"No {product} contract listed for the window",
                )
                continue
            store.upsert_futures(
                [f for f, _, _ in fronts], now_iso(clock()), priority="normal"
            )
            item = summary["products"][product] = dict(
                status="ok",
                requests=0,
                bars_inserted=0,
                bars_revised=0,
                contracts=[
                    dict(
                        local_symbol=f.local_symbol,
                        con_id=f.con_id,
                        front_from=now_iso(a) if a else None,
                        front_until=now_iso(b),
                    )
                    for f, a, b in fronts
                ],
            )
            for future, front_from, front_until in fronts:
                ident = identity(future, product)
                with store.read(IBKR) as db:
                    newest = newest_bar(db, future.con_id, settings)
                plan = request_plan(
                    future, front_from, front_until, newest, since, started, settings
                )
                if plan is None:
                    continue
                if summary["requests"] >= settings.max_requests_per_run:
                    item["deferred"] = item.get("deferred", 0) + 1
                    item["status"] = "partial"
                    continue
                end, duration = plan
                pacer.wait()
                request_at = clock()
                try:
                    bars, errors = gateway.historical_bars(
                        future.con_id,
                        end,
                        duration,
                        settings.bar_size,
                        settings.what_to_show,
                        timeout=settings.request_timeout_seconds,
                    )
                except (GatewayError, ConnectionError) as exc:
                    summary.update(
                        status="partial",
                        error=f"IBKR session lost: {redact_sensitive_text(exc)}",
                    )
                    stop = True
                    break
                summary["requests"] += 1
                item["requests"] += 1
                status, message = classify(bars, errors)
                if not bars and any(e.get("code") in CONNECTIVITY for e in errors):
                    status = "connectivity"
                if status == "ok":
                    keep = completed(bars, request_at, since, front_until)
                    with store.write(IBKR) as db:  # one transaction per request
                        inserted, revised = store_bars(
                            db, ident, keep, settings, now_iso(request_at)
                        )
                        if keep:
                            ingest.set_checkpoint(
                                db.raw,
                                CHECKPOINT,
                                dict(last_bar=max(b["start"] for b in keep)),
                                scope=f"{future.con_id}:{settings.bar_size}:{settings.what_to_show}",
                                rows=inserted + revised,
                                run_id=str(run_id),
                            )
                    item["bars_inserted"] += inserted
                    item["bars_revised"] += revised
                    summary["bars_inserted"] += inserted
                    summary["bars_revised"] += revised
                elif status == "empty":
                    item.setdefault("empty", []).append(future.local_symbol)
                elif status == "not_entitled":
                    item.update(status="not_entitled", error=message)
                    break
                elif status == "pacing":
                    pacer.violation()
                    item.update(status="partial", error=message)
                    summary.update(
                        status="partial",
                        error="IBKR pacing violation; the rest waits for the next run",
                    )
                    stop = True
                    break
                else:  # error / connectivity
                    item.update(status="partial", error=message)
            if stop:
                break
    except GatewayError as exc:
        summary.update(status="failed", error=redact_sensitive_text(exc))
    finally:
        gateway.close()
    if summary["status"] == "running":
        states = {
            item["status"]
            for product, item in summary["products"].items()
            if not products.get(product, {}).get("history_only")
        }
        if not states:
            states = {item["status"] for item in summary["products"].values()}
        summary["status"] = (
            "failed"
            if not states or states == {"failed"}
            else "not_entitled"
            if states == {"not_entitled"}
            else "ok"
            if states <= {"ok", "not_configured", "deferred"}
            else "partial"
        )
    if summary["status"] == "ok":
        with store.write(IBKR) as db:
            summary["runs_pruned"] = prune(db, started)
    return _finish(store, root, summary, run_id, settings, clock)
