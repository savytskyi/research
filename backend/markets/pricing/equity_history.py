"""Daily adjusted closes of a few listed ETFs from IBKR (``sync_options.py --job equity-history``).

Only for the WTI vs oil-equities comparison (pricing/wti_xop.py); not an equity analytics feed. Symbols come from
``equity_history`` of the IBKR source in config/contract_prices.json (XOP: SPDR S&P Oil & Gas Exploration &
Production ETF, NYSE Arca).

Basis: IBKR ``ADJUSTED_LAST`` daily bars, regular trading hours only (``use_rth``), so each close is the official
16:00 New York close and earlier closes are scaled back for distributions and splits. A return between two adjusted
closes is therefore a total return (distributions reinvested). The newest close is the actual traded close.
IBKR recomputes the whole adjusted history after each distribution, and ADJUSTED_LAST only accepts an open end date,
so every run requests the full ``duration`` (2 Y, one request per symbol) and replaces the symbol's snapshot file
``data/clean/pricing/equities/ibkr/<SYMBOL>.json`` atomically. A failed request leaves the previous snapshot in place;
an answer whose newest session is older than the stored one is refused (kept: the stored snapshot).

A bar dated today (New York) is kept only from ``close_delay_minutes`` after the 16:00 close: before that it is the
session still trading. Read-only: contract details and historical bars only (options/readonly.py).

Due (``--if-due``, checked every 15 minutes by the ibkr_equities scheduler source): never within ``retry_minutes`` of
the previous run; otherwise when no run succeeded yet, when the last run was not ``ok``, or when a weekday close
(16:00 New York + ``close_delay_minutes``) has passed since the last successful run started. NYSE holidays are not
modelled: a holiday costs one request that returns no new session, which is not an error.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common.common import atomic_write_json
from backend.common.redaction import redact_sensitive_text
from backend.markets.options.models import GatewayError

log = logging.getLogger("pricing.equity_history")
STATE = "state/equity_history.json"
SNAPSHOTS = "data/clean/pricing/equities/ibkr"
SOURCE = "ibkr_historical_bars"
NEW_YORK = ZoneInfo("America/New_York")
CLOSE = time(16, 0)


@dataclass(frozen=True)
class EquitySettings:
    client_id: int | None = None
    what_to_show: str = "ADJUSTED_LAST"
    use_rth: bool = True
    duration: str = "2 Y"
    close_delay_minutes: float = 30.0
    retry_minutes: float = 30.0
    request_timeout_seconds: float = 90
    symbols: dict = field(default_factory=dict)
    pacing: dict = field(default_factory=dict)

    @classmethod
    def from_source(cls, source):
        values = dict(source.get("equity_history") or {})
        settings = cls(
            **{k: v for k, v in values.items() if k in cls.__dataclass_fields__}
        )
        if not settings.use_rth:
            raise ValueError(
                "equity history: use_rth must be true (official exchange close)"
            )
        # No fallback to another job's id: TWS refuses a second session on an id in use (error 326), so a shared id would
        # disconnect the options collector (61). Each IBKR job has its own explicitly configured id.
        cid = settings.client_id
        if isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0:
            raise ValueError(
                "equity history: config/contract_prices.json equity_history.client_id must be set to a unique "
                f"positive IBKR client id (68 is assigned), got {cid!r}"
            )
        return settings


def require_unique_client_id(client_id, others):
    """Refuse an equity-history client id that another IBKR job uses. ``others``: {job name: client id or None}."""
    clash = sorted(
        name
        for name, other in others.items()
        if other is not None and other == client_id
    )
    if clash:
        raise ValueError(
            f"equity history: IBKR client id {client_id} is already used by {', '.join(clash)}; "
            "configure a unique equity_history.client_id in config/contract_prices.json"
        )


def now_iso(at):
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def snapshot_path(root, symbol):
    return Path(root) / SNAPSHOTS / f"{symbol.upper()}.json"


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def read_snapshot(root, symbol):
    return read_json(snapshot_path(root, symbol), None)


# Sessions -------------------------------------------------------------------------------------------------
def close_moment(day, settings):
    """UTC instant from which the ``day`` (New York date) close is final enough to store."""
    return (
        datetime.combine(day, CLOSE, NEW_YORK)
        + timedelta(minutes=settings.close_delay_minutes)
    ).astimezone(timezone.utc)


def latest_close(now, settings):
    """The newest weekday whose close moment is at or before ``now`` (NYSE holidays not modelled)."""
    day = now.astimezone(NEW_YORK).date()
    while day.weekday() >= 5 or close_moment(day, settings) > now:
        day -= timedelta(days=1)
    return day


def completed(bars, now, settings):
    """Bars of completed sessions: anything before today (New York), today only after its close moment."""
    today = now.astimezone(NEW_YORK).date()
    keep = []
    for bar in bars:
        day = date.fromisoformat(str(bar["start"])[:10])
        if (
            bar.get("close") is None
            or day > today
            or (day == today and now < close_moment(day, settings))
        ):
            continue
        keep.append(bar)
    return keep


# Due ------------------------------------------------------------------------------------------------------
def due(state, settings, now):
    """(due, reason) of an --if-due run; see the module docstring."""
    started = state.get("started_at")
    if not started:
        return True, "no previous run"
    age = now - datetime.fromisoformat(started)
    hours = f"{age.total_seconds() / 3600:.1f} h ago"
    if age < timedelta(minutes=settings.retry_minutes):
        return (
            False,
            f"last run ({state.get('status')}) {hours}; next after {settings.retry_minutes:g} min",
        )
    if not state.get("last_ok_started_at"):
        return True, f"no successful run yet; last run ({state.get('status')}) {hours}"
    if state.get("status") != "ok":
        return True, f"last run {state.get('status')} {hours}"
    close = latest_close(now, settings)
    if datetime.fromisoformat(state["last_ok_started_at"]) < close_moment(
        close, settings
    ):
        return True, f"the {close} close completed after the last successful run"
    return False, f"last run ok {hours}; next after the next weekday close"


# Snapshot -------------------------------------------------------------------------------------------------
def build_snapshot(identity, bars, settings, spec, fetched_at, previous=None):
    """The stored document for one symbol. ``adjusted_revisions``: earlier sessions whose adjusted close changed
    since the previous snapshot (a distribution or split rescales the whole history)."""
    rows = [
        dict(date=str(b["start"])[:10], close=b["close"], volume=b.get("volume"))
        for b in bars
    ]
    rows.sort(key=lambda r: r["date"])
    before = {r["date"]: r["close"] for r in (previous or {}).get("bars", [])}
    revised = sum(
        1
        for r in rows
        if r["date"] in before and abs(before[r["date"]] - r["close"]) > 1e-9
    )
    return dict(
        symbol=identity["symbol"],
        name=spec.get("name") or identity.get("long_name"),
        con_id=identity["con_id"],
        primary_exchange=identity.get("primary_exchange"),
        currency=identity.get("currency"),
        stock_type=identity.get("stock_type"),
        time_zone=identity.get("time_zone"),
        source=SOURCE,
        what_to_show=settings.what_to_show,
        use_rth=settings.use_rth,
        bar_size="1 day",
        duration=settings.duration,
        basis="Closes adjusted for distributions and splits (IBKR ADJUSTED_LAST, regular trading hours: official "
        "16:00 New York close). Returns between adjusted closes are total returns; the newest close is the "
        "actual traded close.",
        fetched_at=fetched_at,
        first_session=rows[0]["date"] if rows else None,
        last_session=rows[-1]["date"] if rows else None,
        sessions=len(rows),
        adjusted_revisions=revised,
        bars=rows,
    )


# Job ------------------------------------------------------------------------------------------------------
def collect(gateway, source, root, *, clock=None, if_due=False, pacer=None):
    """Request each configured symbol's adjusted daily history and replace its snapshot. Never raises for IBKR
    failures; the previous snapshot stays when a request fails."""
    from backend.markets.pricing.ibkr_history import Pacer, classify

    clock = clock or (lambda: datetime.now(timezone.utc))
    settings = EquitySettings.from_source(source)
    started = clock()
    state = read_json(Path(root) / STATE, {})
    summary = dict(
        job="equity-history",
        started_at=now_iso(started),
        status="running",
        symbols={},
        requests=0,
    )
    if if_due:
        ready, reason = due(state, settings, started)
        if not ready:
            atomic_write_json(
                dict(state, checked_at=now_iso(started)), Path(root) / STATE
            )
            return dict(summary, status="not_due", reason=reason)
    if not settings.symbols:
        return finish(
            root,
            dict(
                summary, status="failed", error="no equity_history.symbols configured"
            ),
            state,
            clock,
            settings,
        )
    pacer = pacer or Pacer(**settings.pacing)
    try:
        gateway.connect()
        summary["account_mode"] = gateway.account_mode
        for symbol, spec in settings.symbols.items():
            item = summary["symbols"][symbol] = dict(status="running")
            try:
                identity = gateway.stock(dict(spec, symbol=symbol))
            except GatewayError as exc:
                item.update(status="failed", error=redact_sensitive_text(exc))
                continue
            pacer.wait()
            try:
                bars, errors = gateway.historical_bars(
                    identity["con_id"],
                    "",
                    settings.duration,
                    "1 day",
                    settings.what_to_show,
                    timeout=settings.request_timeout_seconds,
                    use_rth=settings.use_rth,
                )
            except (GatewayError, ConnectionError) as exc:
                item.update(
                    status="failed",
                    error=f"IBKR session lost: {redact_sensitive_text(exc)}",
                )
                break
            summary["requests"] += 1
            status, message = classify(bars, errors)
            if status != "ok":
                if status == "pacing":
                    pacer.violation()
                item.update(
                    status="not_entitled" if status == "not_entitled" else "failed",
                    error=message or f"IBKR answered {status}",
                )
                continue
            kept = completed(bars, clock(), settings)
            previous = read_snapshot(root, symbol)
            snapshot = build_snapshot(
                identity, kept, settings, spec, now_iso(clock()), previous
            )
            if not kept:
                item.update(status="failed", error="IBKR returned no completed session")
                continue
            if (
                previous
                and previous.get("last_session")
                and snapshot["last_session"] < previous["last_session"]
            ):
                item.update(
                    status="failed",
                    error=f"IBKR history ends {snapshot['last_session']}, before the stored "
                    f"{previous['last_session']}; stored snapshot kept",
                )
                continue
            atomic_write_json(snapshot, snapshot_path(root, symbol))
            item.update(
                status="ok",
                con_id=identity["con_id"],
                first_session=snapshot["first_session"],
                last_session=snapshot["last_session"],
                sessions=snapshot["sessions"],
                new_sessions=sum(
                    1
                    for r in snapshot["bars"]
                    if r["date"] > ((previous or {}).get("last_session") or "")
                ),
                adjusted_revisions=snapshot["adjusted_revisions"],
            )
    except GatewayError as exc:
        summary.update(status="failed", error=redact_sensitive_text(exc))
    finally:
        gateway.close()
    if summary["status"] == "running":
        states = {i["status"] for i in summary["symbols"].values()}
        summary["status"] = (
            "ok"
            if states == {"ok"}
            else "not_entitled"
            if states == {"not_entitled"}
            else "failed"
            if not states & {"ok"}
            else "partial"
        )
    return finish(root, summary, state, clock, settings)


def error_kind(summary):
    from backend.markets.pricing.futures_history import error_kind as kind

    return kind(
        summary["status"],
        summary.get("error")
        or " ".join(
            str(i.get("error") or "")
            for i in summary["symbols"].values()
            if i.get("status") != "ok"
        ),
    )


def finish(root, summary, previous, clock, settings):
    summary["finished_at"] = now_iso(clock())
    summary["error_kind"] = error_kind(summary)
    ok = summary["status"] == "ok"
    last_sessions = {}
    for symbol in (previous.get("last_sessions") or {}) | summary["symbols"]:
        snap = read_snapshot(root, symbol)
        if snap:
            last_sessions[symbol] = snap.get("last_session")
    expected = latest_close(datetime.fromisoformat(summary["finished_at"]), settings)
    state = dict(
        summary,
        last_sessions=last_sessions,
        expected_session=expected.isoformat(),
        last_session=min(last_sessions.values()) if last_sessions else None,
        last_ok_at=summary["finished_at"] if ok else previous.get("last_ok_at"),
        last_ok_started_at=summary["started_at"]
        if ok
        else previous.get("last_ok_started_at"),
        checked_at=summary["finished_at"],
    )
    atomic_write_json(state, Path(root) / STATE)
    return state
