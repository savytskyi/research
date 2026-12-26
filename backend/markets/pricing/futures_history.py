"""Incremental IBKR daily bars of the listed futures curve contracts (``sync_options.py --job futures-history``).

Products, trading classes, contract sizes and depth come from the IBKR source in config/contract_prices.json
(CL 12 listed months, MCL/HO/RB/BZ 6), selected exactly as the futures curve job selects them
(``pricing.ibkr_futures.select``: trading class and multiplier, ordered by delivery month, a contract leaves at
its actual last-trade moment). Contracts that expired in the last ``final_days`` and already have bars are
requested once more with includeExpired, so their final sessions are completed. For the products in
``backfill_expired``, every expired contract IBKR still lists (about two years back) that has no bars gets one
``initial_duration`` request ending at its last trade day; an answered contract is not asked again. Bars dated
after a contract's last trade day (IBKR repeats the final close with no volume) are not stored.

Storage (options DB, migration 012): ``futures_daily_bars`` per (conId, session, basis), with provenance
(source ``ibkr_historical_bars``, quality ``historical_bar``, request id, first/last fetch, revision count).
Bars are kept per listed contract; no continuous series is stitched, so no roll rule is applied to stored
data. ``continuous`` ranks contracts per session by delivery month from their expiration dates (M1 = nearest
contract not yet past its last trade day) and reads M1..Mn without storing them. Bars never enter the settlement
curves: settlements come from the futures job (IBKR close field) and the verified settlements job.

Incremental: a contract without bars gets ``initial_duration`` (1 Y); otherwise only the days since its last
stored session plus ``overlap_sessions``. Only completed sessions are stored (before the current CME session).

Forward-curve depth (``curve_months``, e.g. ``{"CL": 37}`` = M+0..M+36): listed months beyond the product's ``months`` are kept for
the forward curve only (pricing/forward_curve.py). They are requested after the core contracts, only while they lack the
newest completed session, and at most ``curve_requests_per_run`` of them per run (oldest-served first), so a run stays
inside one pacer window and the fast-tier lane is not held for minutes. A curve contract left for the next run is
counted as ``curve_deferred`` and does not make the run partial: the 12-hour run picks it up. A new curve contract's
first request is the ``initial_duration`` backfill, so the curves of the past year can be reconstructed from IBKR's
own bars for it (marked as backfilled, not captured at the time, by the forward curve).

IBKR limits: at most ``max_requests_per_run`` requests per run, spaced by the Pacer (50 per 10 minutes, >= 3 s
apart; IBKR allows 60 per 10 minutes); a pacing violation backs off and ends the run. Missing permission marks the
product ``not_entitled``; nothing is retried in a loop. A run also ends early when TWS reports its link to the IBKR
data servers broken (codes in ``CONNECTIVITY``) or ``max_consecutive_errors`` requests in a row get no answer, so a
data-farm outage costs a few requests, not the whole budget of 90 s timeouts.

Due (``--if-due``, checked every 15 minutes by the ibkr_futures_history scheduler source): never within
``retry_minutes`` of the previous run; otherwise when there is no successful run yet, when a CME session has
completed (the 18:00 New York rollover) since the last ``ok`` run started, when the last run was not ``ok``
(failed, partial, capped with deferred requests), or ``min_interval_hours`` after the last ``ok`` run. So the bar
of each session is requested shortly after it completes, and a run missed while TWS was unreachable is made up as
soon as it is back, filling every session since the last stored one (incremental duration below).

Every failed or partial run names ``error_kind``: network (TCP refused), handshake (TCP open but no API answer:
API disabled, untrusted IP, TWS logged out or a dialog open), client_id (326), account (paper/read-only guard),
entitlement, pacing, ibkr_connectivity (TWS lost the IBKR servers or the HMDS farm), timeout, api.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
import json
import os
import logging
from pathlib import Path

from backend.common.common import atomic_write_json
from backend.markets.options.storage_map import IBKR
from backend.storage import ingest
from backend.common.redaction import redact_sensitive_text
from backend.markets.options.models import GatewayError

from .front_month import front_is_proven, previous_delivery

from .ibkr_futures import (
    expiry_moment,
    identity,
    last_trade_day,
    matches_futures_spec,
    select,
    session_date,
)

log = logging.getLogger("pricing.futures_history")
STATE = "state/futures_history.json"
COMMODITY_STATE = "state/futures_commodity_history.json"
OIL_RUN = "COALESCE(json_extract_string(try_cast(summary AS JSON), '$._commodity_only'), '') <> 'true'"
# Three active contracts and an initial expired contract for each commodity root.
COMMODITY_REQUEST_CAP = 16
SOURCE = "ibkr_historical_bars"
BAR_FIELDS = ("open", "high", "low", "close", "volume", "wap", "trades")
CHECKPOINT = "ibkr.futures_daily_bars"  # _ingest_checkpoints of ibkr.duckdb, scope '<conId>:<basis>:<use_rth>'

# TWS -> IBKR server / data-farm link broken: a historical request cannot be answered until it is restored.
CONNECTIVITY = {502, 504, 1100, 1300, 2103, 2105, 2110}


@dataclass(frozen=True)
class HistorySettings:
    client_id: int | None = None
    what_to_show: str = "TRADES"
    use_rth: bool = False
    initial_duration: str = "1 Y"
    overlap_sessions: int = 3
    min_interval_hours: float = 12.0
    max_requests_per_run: int = 40
    retry_minutes: float = (
        30.0  # spacing of runs after a failed/partial run or a newly completed session
    )
    max_consecutive_errors: int = (
        3  # requests in a row without an IBKR answer before the run stops
    )
    final_days: int = 7
    backfill_expired: tuple = ()  # products whose expired contracts (as far back as IBKR lists them) are backfilled
    curve_months: dict = field(
        default_factory=dict
    )  # product -> listed months kept for the forward curve (>= months)
    curve_requests_per_run: int = (
        13  # curve-only contracts requested per run (core months are not counted here)
    )
    # Expired-contract backfill requests per run, or None for the original behaviour (backfills compete with the core
    # contracts, oldest-served first). With a number, backfills of the products in ``budgeted_backfill`` run after the
    # core and curve contracts, only from the budget those leave, and a deferred backfill never makes the run partial.
    backfill_requests_per_run: int | None = None
    budgeted_backfill: tuple = ()
    request_timeout_seconds: float = 90
    pacing: dict = field(default_factory=dict)

    @classmethod
    def from_source(cls, source):
        values = dict(source.get("history") or {})
        values["backfill_expired"] = tuple(values.get("backfill_expired") or ())
        values["budgeted_backfill"] = tuple(values.get("budgeted_backfill") or ())
        settings = cls(
            **{k: v for k, v in values.items() if k in cls.__dataclass_fields__}
        )
        if settings.use_rth:
            raise ValueError(
                "futures history: only use_rth=false (full Globex session bars) is supported"
            )
        return settings


def now_iso(at):
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


# Selection ------------------------------------------------------------------------------------------------
def recently_expired(listed, spec, at, days):
    """Contracts of the product (same class and size) whose last trade fell within ``days`` before ``at``
    (``days=None``: any time before ``at``)."""
    result = []
    for future in listed:
        if not matches_futures_spec(future, spec):
            continue
        try:
            if (
                days is None or at - timedelta(days=days) < expiry_moment(future)
            ) and expiry_moment(future) <= at:
                result.append(future)
        except ValueError:
            continue
    return result


def curve_only(listed, spec, depth, at, chosen):
    """Listed contracts beyond the core ``months`` up to ``depth`` months, for the forward curve only (none when
    ``depth`` is not deeper than ``months``)."""
    if not depth or depth <= (spec.get("months") or 0):
        return []
    core = {f.con_id for f in chosen}
    return [
        f for f in select(listed, dict(spec, months=depth), at) if f.con_id not in core
    ]


def backfill_pending(db, future, settings):
    """An expired contract still to backfill: no bars and no request IBKR answered with bars or 'no data'.
    Timeouts and refusals are asked again on the next run; an answered contract is never asked again."""
    if last_session(db, future.con_id, settings):
        return False
    return not db.execute(
        "SELECT 1 FROM futures_history_requests WHERE con_id=? AND status IN ('ok', 'empty')",
        (future.con_id,),
    ).fetchone()


def last_session(db, con_id, settings):
    row = db.execute(
        "SELECT MAX(session_date) FROM futures_daily_bars WHERE con_id=? AND what_to_show=? AND use_rth=?",
        (con_id, settings.what_to_show, int(settings.use_rth)),
    ).fetchone()
    return row[0] if row else None


def last_requested(db, con_id):
    row = db.execute(
        "SELECT MAX(requested_at) FROM futures_history_requests WHERE con_id=?",
        (con_id,),
    ).fetchone()
    return row[0] or ""


def duration_for(last, current, settings):
    """IBKR durationStr: the initial depth, or the calendar days since the last stored session plus the overlap."""
    if not last:
        return settings.initial_duration
    gap = (date.fromisoformat(current) - date.fromisoformat(last)).days
    return f"{max(gap + 2 * int(settings.overlap_sessions), 5)} D"  # 2x: weekends inside the overlap


# Storage --------------------------------------------------------------------------------------------------
def store_bars(db, ident, bars, settings, current, request_id, fetched_at):
    """Upsert completed session bars of one contract, set-based (ibkr.duckdb, inside the caller's transaction).
    Returns (inserted, revised): a stored bar whose values differ is revised (revisions + 1), an identical one only
    records the request that saw it again."""
    from backend.markets.options.duck import quote
    from backend.markets.options.store import registered, typed_table

    basis = (settings.what_to_show, int(settings.use_rth))
    latest = {}
    for bar in bars:
        session = str(bar["start"])[:10]
        if session >= current or bar.get("close") is None:
            continue  # the session still trading is not a completed bar
        if session > ident["expiration_date"]:
            continue  # IBKR repeats the final close, with no volume, on a session after the last trade day
        latest[session] = bar  # a session sent twice: the last one wins
    if not latest:
        return 0, 0
    sessions = sorted(latest)
    stored = {
        r[0]: tuple(r[1:])
        for r in db.execute(
            f"SELECT session_date, fetched_at, {', '.join(quote(n) for n in BAR_FIELDS)} FROM futures_daily_bars "
            f"WHERE con_id=? AND what_to_show=? AND use_rth=? AND session_date IN ({','.join('?' * len(sessions))})",
            (ident["con_id"], *basis, *sessions),
        )
    }
    from backend.markets.energy.pit import timestamp

    fetched = timestamp(fetched_at)
    new, revised, seen = [], [], []
    for session in sessions:
        bar = latest[session]
        row = dict(
            con_id=ident["con_id"],
            session_date=session,
            what_to_show=basis[0],
            use_rth=basis[1],
            product=ident["product"],
            local_symbol=ident["local_symbol"],
            contract_id=ident["contract_id"],
            delivery_month=ident["delivery_month"],
            expiration_date=ident["expiration_date"],
            source=SOURCE,
            first_fetched_at=fetched_at,
            fetched_at=fetched_at,
            request_id=request_id,
            **{name: bar.get(name) for name in BAR_FIELDS},
        )
        values = tuple(bar.get(name) for name in BAR_FIELDS)
        if session not in stored:
            new.append(row)
        elif fetched < timestamp(stored[session][0]):
            continue
        elif stored[session][1:] != values:
            revised.append(row)
        else:
            seen.append(row)
    key = "b.con_id = s.con_id AND b.session_date = s.session_date AND b.what_to_show = s.what_to_show AND b.use_rth = s.use_rth"
    columns = [
        "con_id",
        "session_date",
        "what_to_show",
        "use_rth",
        "product",
        "local_symbol",
        "contract_id",
        "delivery_month",
        "expiration_date",
        *BAR_FIELDS,
        "source",
        "first_fetched_at",
        "fetched_at",
        "request_id",
    ]
    names = ", ".join(quote(c) for c in columns)
    if new or revised:
        edition_columns = ", ".join(quote(c) for c in BAR_FIELDS)
        incoming_fields = ", ".join(f"s.{quote(c)}" for c in BAR_FIELDS)
        with registered(
            db, typed_table(db, "futures_daily_bars", new + revised, columns)
        ) as view:
            db.execute(
                f"""INSERT INTO futures_daily_bar_editions
                (con_id, session_date, what_to_show, use_rth, product, revision,
                 {edition_columns}, first_seen_at, request_id)
                SELECT s.con_id, s.session_date, s.what_to_show, s.use_rth, s.product,
                       coalesce(b.revisions + 1, 0), {incoming_fields}, s.fetched_at::TIMESTAMPTZ,
                       s.request_id
                FROM {view} s LEFT JOIN futures_daily_bars b ON {key}"""
            )
    if new:
        with registered(
            db, typed_table(db, "futures_daily_bars", new, columns)
        ) as view:
            db.execute(
                f"INSERT INTO futures_daily_bars ({names}) SELECT {names} FROM {view}"
            )
    if revised:
        with registered(
            db, typed_table(db, "futures_daily_bars", revised, columns)
        ) as view:
            db.execute(
                f"UPDATE futures_daily_bars b SET {', '.join(f'{quote(n)} = s.{quote(n)}' for n in BAR_FIELDS)}, "
                f"fetched_at = s.fetched_at, request_id = s.request_id, revisions = b.revisions + 1 "
                f"FROM {view} s WHERE {key} AND s.fetched_at::TIMESTAMPTZ >= b.fetched_at::TIMESTAMPTZ"
            )
    if seen:
        with registered(
            db, typed_table(db, "futures_daily_bars", seen, columns)
        ) as view:
            db.execute(
                f"UPDATE futures_daily_bars b SET fetched_at = s.fetched_at, request_id = s.request_id "
                f"FROM {view} s WHERE {key} AND s.fetched_at::TIMESTAMPTZ >= b.fetched_at::TIMESTAMPTZ"
            )
    return len(new), len(revised)


# Due / status ---------------------------------------------------------------------------------------------
def due(db, settings, now):
    """(due, reason) of an --if-due run; see the module docstring."""
    last = db.execute(
        "SELECT started_at, status FROM futures_history_runs WHERE status != 'running' AND "
        f"{OIL_RUN} ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if not last:
        return True, "no previous run"
    age = now - datetime.fromisoformat(last["started_at"])
    hours = f"{age.total_seconds() / 3600:.1f} h ago"
    if age < timedelta(minutes=settings.retry_minutes):
        return (
            False,
            f"last run ({last['status']}) {hours}; next after {settings.retry_minutes:g} min",
        )
    row = db.execute(
        "SELECT MAX(started_at) FROM futures_history_runs WHERE status = 'ok' AND "
        + OIL_RUN
    ).fetchone()
    if not row or not row[0]:
        return True, f"no successful run yet; last run ({last['status']}) {hours}"
    ok_at = datetime.fromisoformat(row[0])
    if session_date(ok_at) != session_date(now):
        return (
            True,
            f"session {previous_completed(now)} completed after the last successful run",
        )
    if last["status"] != "ok":
        return True, f"last run {last['status']} {hours}"
    ok_age = now - ok_at
    if ok_age >= timedelta(hours=settings.min_interval_hours):
        return True, f"last successful run {ok_age.total_seconds() / 3600:.1f} h ago"
    return (
        False,
        f"last run ok {hours}; next after the {previous_completed(now, after=True)} session completes",
    )


def commodity_due(db, root, settings, now):
    # The oil job goes first. Let its historical-data requests fall out of the account pacing window.
    last = db.execute(
        "SELECT MAX(COALESCE(finished_at, started_at)) FROM futures_history_runs"
    ).fetchone()[0]
    if last and now - datetime.fromisoformat(last) < timedelta(
        seconds=settings.pacing.get("window_seconds", 600)
    ):
        return False
    state = read_state(root, COMMODITY_STATE)
    if not state.get("started_at"):
        return True
    age = now - datetime.fromisoformat(state["started_at"])
    if age < timedelta(minutes=settings.retry_minutes):
        return False
    return (
        state.get("status") != "ok"
        or state.get("commodity_deferred")
        or state.get("backfill_deferred")
        or state.get("expected_session") != previous_completed(now)
        or age >= timedelta(hours=settings.min_interval_hours)
    )


def previous_completed(now, after=False):
    """The newest completed CME session at ``now`` (``after``: the session trading now, the next to complete)."""
    from backend.markets.pricing import cme_calendar

    current = date.fromisoformat(session_date(now))
    return (
        current.isoformat()
        if after
        else cme_calendar.previous_session(current).isoformat()
    )


def error_kind(status, error):
    """Category of a failed or partial run for the status page: network, handshake, client_id, account, entitlement,
    pacing, ibkr_connectivity, timeout, api (None when nothing failed)."""
    text = str(error or "").lower()
    if status in ("ok", "not_due", "running") and not text:
        return None
    if status == "not_entitled" or "not_entitled" in text or "permission" in text:
        return "entitlement"
    if "pacing" in text:
        return "pacing"
    if "error 326" in text or "client id" in text and "in use" in text:
        return "client_id"
    if "paper" in text or "read-only" in text or "readonly" in text:
        return "account"
    if "cannot connect" in text:
        return (
            "network"
            if any(k in text for k in ("refused", "unreachable", "no route", "oserror"))
            else "handshake"
        )
    if (
        "connectivity" in text
        or "farm" in text
        or any(f"{code}:" in text for code in CONNECTIVITY)
    ):
        return "ibkr_connectivity"
    if "timeout" in text or "no answer" in text:
        return "timeout"
    return "api"


def coverage(db, source, now=None):
    """Per product: listed contracts with bars, session span and whether the newest completed session is stored."""
    now = now or datetime.now(timezone.utc)
    from backend.markets.pricing import cme_calendar

    expected = cme_calendar.previous_session(
        date.fromisoformat(session_date(now))
    ).isoformat()
    result = {}
    for product, spec in (source.get("products") or {}).items():
        rows = db.execute(
            "SELECT arg_max(local_symbol, session_date) AS local_symbol, "
            "arg_max(expiration_date, session_date) AS expiration_date, COUNT(*) AS sessions, "
            "MIN(session_date) AS first, MAX(session_date) AS last FROM futures_daily_bars WHERE product=? "
            "GROUP BY con_id ORDER BY MIN(delivery_month), con_id",
            (product,),
        ).fetchall()
        live = [r for r in rows if r["expiration_date"] >= expected]
        result[product] = dict(
            months=spec.get("months"),
            contracts_with_bars=len(live),
            sessions=sum(r["sessions"] for r in rows),
            first_session=min((r["first"] for r in rows), default=None),
            last_session=max((r["last"] for r in rows), default=None),
            expected_session=expected,
            current=bool(live)
            and all(r["last"] >= expected for r in live[: spec.get("months") or None]),
            contracts=[
                dict(
                    contract=r["local_symbol"],
                    sessions=r["sessions"],
                    first=r["first"],
                    last=r["last"],
                )
                for r in live
            ],
        )
        if (
            not spec.get("history_only")
            and product in HistorySettings.from_source(source).backfill_expired
        ):
            span = continuous(db, product, spec)
            result[product]["continuous"] = dict(
                first_session=span["first_session"],
                last_session=span["last_session"],
                sessions=span["sessions"],
                gaps=span["gaps"][-10:],
                gap_count=len(span["gaps"]),
            )
    return result


month_before = previous_delivery


# Continuous view ------------------------------------------------------------------------------------------
def known_identities(db, product, spec, *, require_last_trade=False):
    """Every contract of the product (class and size as in ``spec``) in the shared IBKR contract table, expired ones
    included, as ``identity`` dicts ordered by delivery month.

    Research rolls require a full qualified last-trade date. Some other uses can
    fall back to the real expiration date, which can be a different day.
    """
    from backend.markets.pricing.contract_editions import qualified_identity

    known = [
        contract
        for row in db.execute(
            "SELECT * FROM futures_contracts WHERE symbol=? AND trading_class=?",
            (spec["symbol"], spec.get("trading_class") or spec["symbol"]),
        )
        if (contract := qualified_identity(row, product, spec, require_last_trade))
    ]
    return sorted(known, key=lambda contract: contract["delivery_month"])


def ranked_legs(contracts, by_month, session, ranks):
    """Select the listed curve legs and verify their delivery sequence."""
    legs = [c for c in contracts if c["expiration_date"] >= session][:ranks]
    if len(legs) < ranks:
        return legs, f"fewer than {ranks} contracts known"
    if not front_is_proven(legs[0], by_month, session):
        return (
            legs,
            f"front month unproven: contract before {legs[0]['contract_id']} is not known",
        )
    if any(
        previous_delivery(b["delivery_month"]) != a["delivery_month"]
        for a, b in zip(legs, legs[1:])
    ):
        return legs, "a delivery month between the ranked contracts is not known"
    return legs, None


def continuous(db, product, spec, ranks=2, settings=None):
    """M1..M<ranks> per CME session from the stored bars, with the curve's roll rule: contracts of the product
    (class and size as in ``spec``) ranked by delivery month among those whose last trade day is not before the
    session. Nothing is stitched, adjusted or filled; each row keeps its contracts, conIds and last trade days.

    The rank is proven only when the front contract's previous delivery month is a known contract that expired
    before the session (so no unknown contract could be the true front) and the ranked months are consecutive.
    Otherwise, or when a ranked contract has no bar, ``prices`` is None and ``reason`` says why.

    Returns dict(rows, first_session, last_session, sessions, gaps): the span and count of proven sessions and the
    unproven or incomplete sessions between them."""
    from backend.markets.pricing import cme_calendar

    settings = settings or HistorySettings()
    known = known_identities(db, product, spec)
    by_month = {c["delivery_month"]: c for c in known}
    closes = {}
    for r in db.execute(
        "SELECT con_id, session_date, close FROM futures_daily_bars WHERE product=? AND what_to_show=? "
        "AND use_rth=?",
        (product, settings.what_to_show, int(settings.use_rth)),
    ):
        closes[(r["con_id"], r["session_date"])] = r["close"]
    sessions = []  # every CME settlement session in the stored span, so a session without any bar is a gap too
    if closes:
        day, end = (date.fromisoformat(f(s for _, s in closes)) for f in (min, max))
        while (day := cme_calendar.next_session(day)) <= end:
            sessions.append(day.isoformat())
            day += timedelta(days=1)
    rows, front = [], None
    for session in sessions:
        legs, reason = ranked_legs(known, by_month, session, ranks)
        prices = [closes.get((c["con_id"], session)) for c in legs]
        if reason is None and None in prices:
            reason = "no bar for " + ", ".join(
                c["local_symbol"] for c, p in zip(legs, prices) if p is None
            )
        rows.append(
            dict(
                session_date=session,
                prices=None if reason else prices,
                reason=reason,
                contracts=[c["contract_id"] for c in legs],
                local_symbols=[c["local_symbol"] for c in legs],
                con_ids=[c["con_id"] for c in legs],
                expiration_dates=[c["expiration_date"] for c in legs],
                roll=front is not None and bool(legs) and legs[0]["con_id"] != front,
                source=SOURCE,
                quality="historical_bar",
            )
        )
        front = legs[0]["con_id"] if legs else front
    proven = [r["session_date"] for r in rows if r["prices"]]
    first, last = (proven[0], proven[-1]) if proven else (None, None)
    return dict(
        rows=rows,
        first_session=first,
        last_session=last,
        sessions=len(proven),
        gaps=[
            dict(session_date=r["session_date"], reason=r["reason"])
            for r in rows
            if first and first < r["session_date"] < last and not r["prices"]
        ],
    )


def published_spread(db, product, spec, settings=None, far=2):
    """The M1 − M<far> bar-close points published as ``contract_<p>1_<p><far>_bars`` (pricing/build.py), first to last
    proven session of ``continuous(ranks=far)``. ``value`` is M1 close − M<far> close (``m1`` and ``m<far>`` keep both
    closes); an unproven or incomplete session inside the span stays a point with null prices and its reason. Each point
    keeps every ranked contract, conId and last trade day (M1..M<far>); ``roll`` marks a front-contract change and
    ``rolledFrom`` names the contract before it (also when that session was unproven)."""
    span = continuous(db, product, spec, ranks=far, settings=settings)
    if not span["first_session"]:
        return []
    points, previous = [], None
    for row in span["rows"]:
        front = row["contracts"][0] if row["contracts"] else None
        if span["first_session"] <= row["session_date"] <= span["last_session"]:
            near, back = (
                (row["prices"][0], row["prices"][-1]) if row["prices"] else (None, None)
            )
            points.append(
                {
                    "date": row["session_date"],
                    "value": None if near is None else round(near - back, 6),
                    "m1": near,
                    f"m{far}": back,
                    "legs": row["contracts"],
                    "localSymbols": row["local_symbols"],
                    "conIds": row["con_ids"],
                    "expirations": row["expiration_dates"],
                    "roll": row["roll"],
                    "rolledFrom": previous if row["roll"] else None,
                    "reason": row["reason"],
                    "source": row["source"],
                    "quality": row["quality"],
                }
            )
        previous = front or previous
    return points


# Job ------------------------------------------------------------------------------------------------------
OPTIONS_LANE_PROGRESS = "state/sync_progress_fast_options.json"


def options_lane_busy(root):
    """What the options lane is running now (CL snapshot, settlements, ...), or None.

    Read from the lane's progress file (orchestration/run_status.py write_progress), never from its locks: probing the
    snapshot's flock would hold it for an instant, and a snapshot that finds its lock busy exits instead of waiting."""
    try:
        progress = json.loads(
            (Path(root) / OPTIONS_LANE_PROGRESS).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if progress.get("finished_at") or not progress.get("pid"):
        return None
    try:
        os.kill(int(progress["pid"]), 0)
    except ProcessLookupError:
        return None  # died without finishing
    except (PermissionError, ValueError, TypeError):
        pass
    step = next(
        (
            s.get("step")
            for s in progress.get("steps", [])
            if s.get("status") == "running"
        ),
        None,
    )
    return f"options lane running ({step or 'starting'}) since {progress.get('started_at')}"


def collect(
    gateway, store, source, root, *, clock=None, if_due=False, pacer=None, yield_to=None
):
    """``yield_to()`` returns a reason while optional requests (curve-only months 13+, budgeted expired backfill) must
    wait for another IBKR job; core contracts never wait. Checked before every optional request."""
    """Discover the listed contracts, request the missing bars and store them. Never raises for IBKR failures."""
    from backend.markets.pricing.ibkr_history import Pacer, classify

    clock = clock or (lambda: datetime.now(timezone.utc))
    settings = HistorySettings.from_source(source)
    started = clock()
    summary = dict(
        job="futures-history",
        started_at=now_iso(started),
        status="running",
        products={},
        requests=0,
        inserted=0,
        revised=0,
    )
    products = source["products"]
    commodity_only = False
    if if_due:
        optional_products = {
            p: spec
            for p, spec in products.items()
            if spec.get("history_only") and spec.get("enabled", True)
        }
        with store.read(IBKR) as db:
            ready, reason = due(db, settings, started)
            commodity_only = (
                not ready
                and bool(optional_products)
                and commodity_due(db, root, settings, started)
            )
        if not ready:
            mark_checked(root, started)
            if not commodity_only:
                return dict(summary, status="not_due", reason=reason)
            if yield_to is not None and (busy := yield_to()):
                return dict(
                    summary,
                    status="not_due",
                    reason=f"yielding to the options lane: {busy}",
                )
            products = optional_products
            settings = replace(
                settings,
                max_requests_per_run=min(
                    COMMODITY_REQUEST_CAP, settings.max_requests_per_run
                ),
            )
            summary["commodity_only"] = True
    pacer = pacer or Pacer(**settings.pacing)
    current = session_date(started)
    with store.write(IBKR, priority="bulk") as db:
        # A run killed by the step timeout never finished; it is not left 'running' (the job lock rules out a live one).
        db.execute(
            "UPDATE futures_history_runs SET status='failed', finished_at=?, error='interrupted before it "
            "finished (step timeout or crash)' WHERE status='running'",
            (summary["started_at"],),
        )
        run_id = db.execute(
            "INSERT INTO futures_history_runs(started_at, status, summary) VALUES (?, 'running', ?) RETURNING id",
            (
                summary["started_at"],
                '{"_commodity_only": true}' if commodity_only else None,
            ),
        ).fetchone()[0]
    summary["run_id"] = run_id
    plan, curve_plan, backfill_plan, commodity_plan, commodity_backfill = (
        [],
        [],
        [],
        [],
        [],
    )
    try:
        gateway.connect()
        summary["account_mode"] = gateway.account_mode
        for product, spec in products.items():
            if not spec.get("enabled", True):
                continue
            optional = spec.get("history_only", False)
            if optional and yield_to is not None and (busy := yield_to()):
                summary["yielded"] = busy
                summary["products"][product] = dict(status="deferred")
                summary["commodity_deferred"] = summary.get("commodity_deferred", 0) + 1
                continue
            try:
                listed = gateway.listed_futures(spec, include_expired=True)
            except GatewayError as exc:
                summary["products"][product] = dict(
                    status="failed", error=redact_sensitive_text(exc)
                )
                continue
            chosen = select(listed, spec, started)
            with store.read(IBKR) as db:
                finals = [
                    f
                    for f in recently_expired(
                        listed, spec, started, settings.final_days
                    )
                    if last_session(db, f.con_id, settings)
                ]
                backfills = (
                    [
                        f
                        for f in recently_expired(listed, spec, started, None)
                        if backfill_pending(db, f, settings)
                    ]
                    if product in settings.backfill_expired
                    else []
                )
            if not chosen:
                summary["products"][product] = dict(
                    status="failed", error=f"No unexpired {product} futures listed"
                )
                continue
            curve = curve_only(
                listed, spec, settings.curve_months.get(product), started, chosen
            )
            store.upsert_futures(
                chosen + finals + backfills + curve,
                now_iso(clock()),
                priority="normal",
            )
            summary["products"][product] = dict(
                status="ok",
                contracts=[f.local_symbol for f in chosen],
                expired_final=[f.local_symbol for f in finals],
                expired_backfill=[f.local_symbol for f in backfills],
                requested=0,
                bars=0,
            )
            # An expired contract's year of bars ends at its last trade day, not today.
            core = commodity_plan if optional else plan
            if commodity_only:
                expected = previous_completed(started)
                with store.read(IBKR) as db:
                    missing = [
                        f
                        for f in chosen
                        if (last_session(db, f.con_id, settings) or "") < expected
                    ]
                    missing += [
                        f
                        for f in finals
                        if (last_session(db, f.con_id, settings) or "")
                        < last_trade_day(f).isoformat()
                    ]
                core.extend((product, f, "") for f in missing)
            else:
                core.extend((product, f, "") for f in chosen + finals)
            backfill_items = [
                (product, f, f"{last_trade_day(f):%Y%m%d}-23:59:59") for f in backfills
            ]
            if optional:
                commodity_backfill += backfill_items
            elif (
                product in settings.budgeted_backfill
                and settings.backfill_requests_per_run is not None
            ):
                backfill_plan += backfill_items  # separately paced (see HistorySettings.backfill_requests_per_run)
            else:
                plan += backfill_items
            if curve:
                newest = previous_completed(started)
                with store.read(IBKR) as db:
                    stale = [
                        f
                        for f in curve
                        if (last_session(db, f.con_id, settings) or "") < newest
                    ]
                    stale.sort(key=lambda f: last_requested(db, f.con_id))
                summary["products"][product].update(
                    curve_contracts=[f.local_symbol for f in curve],
                    curve_current=len(curve) - len(stale),
                )
                curve_plan += [(product, f, "") for f in stale]
        # Oldest-served first, so a capped run continues where the previous one stopped. Curve-only contracts follow
        # the core contracts under their own budget.
        with store.read(IBKR) as db:
            plan.sort(key=lambda item: last_requested(db, item[1].con_id))
            commodity_plan.sort(key=lambda item: last_requested(db, item[1].con_id))
            # Budgeted backfills come last (newest delivery month first, so the history grows back from today
            # without gaps).
            for pending in (backfill_plan, commodity_backfill):
                pending.sort(
                    key=lambda item: str(item[1].contract_month or ""), reverse=True
                )
                pending.sort(key=lambda item: last_requested(db, item[1].con_id))
        if commodity_only:
            # Start each root's roll history before requesting deeper expired months of any root.
            next_expiry = {}
            for product, future, _ in commodity_backfill:
                next_expiry.setdefault(product, future.con_id)
            commodity_backfill.sort(
                key=lambda item: next_expiry[item[0]] != item[1].con_id
            )
        backfill_budget = settings.backfill_requests_per_run or 0
        oil_backfills = backfill_plan[:backfill_budget]
        commodity_budget = backfill_budget - len(oil_backfills)
        plan = (
            [(*item, "deferred") for item in plan]
            + [
                (*item, "curve_deferred")
                for item in curve_plan[: settings.curve_requests_per_run]
            ]
            + [(*item, "backfill_deferred") for item in oil_backfills]
            + [(*item, "commodity_deferred") for item in commodity_plan]
            + [
                (*item, "backfill_deferred")
                for item in commodity_backfill[:commodity_budget]
            ]
        )
        for key, rest in (
            ("curve_deferred", curve_plan[settings.curve_requests_per_run :]),
            (
                "backfill_deferred",
                backfill_plan[backfill_budget:] + commodity_backfill[commodity_budget:],
            ),
        ):
            for product, future, _ in rest:
                summary[key] = summary.get(key, 0) + 1
                summary["products"][product][key] = (
                    summary["products"][product].get(key, 0) + 1
                )
        blocked, consecutive = set(), 0
        for product, future, end, deferred_key in plan:
            if product in blocked:
                continue
            yielded = deferred_key != "deferred" and yield_to is not None and yield_to()
            if yielded:
                summary["yielded"] = (
                    yielded  # optional history waits for the next run; the snapshot goes first
                )
            if summary["requests"] >= settings.max_requests_per_run or yielded:
                summary[deferred_key] = summary.get(deferred_key, 0) + 1
                if deferred_key != "deferred":
                    item = summary["products"][product]
                    item[deferred_key] = item.get(deferred_key, 0) + 1
                continue
            ident = identity(future, product)
            with store.read(IBKR) as db:
                duration = duration_for(
                    last_session(db, future.con_id, settings), current, settings
                )
            pacer.wait()
            requested_at = now_iso(clock())
            try:
                bars, errors = gateway.historical_bars(
                    future.con_id,
                    end,
                    duration,
                    "1 day",
                    settings.what_to_show,
                    timeout=settings.request_timeout_seconds,
                )
            except (GatewayError, ConnectionError) as exc:
                summary.update(
                    status="partial",
                    error=f"IBKR session lost: {redact_sensitive_text(exc)}",
                )
                break
            fetched_at = now_iso(clock())
            status, message = classify(bars, errors)
            if not bars and any(e.get("code") in CONNECTIVITY for e in errors):
                status = "connectivity"
            summary["requests"] += 1
            # One bounded 'bulk' transaction per request (recoverable backfill): urgent option captures go first.
            # The contract's bar checkpoint commits with its bars.
            with store.write(IBKR, priority="bulk") as db:
                request_id = db.execute(
                    "INSERT INTO futures_history_requests(run_id, requested_at, con_id, product, local_symbol, duration, "
                    "what_to_show, use_rth, status, bars, error) VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                    (
                        run_id,
                        requested_at,
                        future.con_id,
                        product,
                        future.local_symbol,
                        duration,
                        settings.what_to_show,
                        int(settings.use_rth),
                        status,
                        len(bars),
                        message,
                    ),
                ).fetchone()[0]
                inserted = revised = 0
                if status == "ok":
                    inserted, revised = store_bars(
                        db, ident, bars, settings, current, request_id, fetched_at
                    )
                    db.execute(
                        "UPDATE futures_history_requests SET inserted=?, revised=? WHERE id=?",
                        (inserted, revised, request_id),
                    )
                    ingest.set_checkpoint(
                        db.raw,
                        CHECKPOINT,
                        dict(
                            last_session=last_session(db, future.con_id, settings),
                            request_id=request_id,
                        ),
                        scope=f"{future.con_id}:{settings.what_to_show}:{int(settings.use_rth)}",
                        rows=inserted + revised,
                        mode="incremental",
                        run_id=str(run_id),
                    )
            item = summary["products"][product]
            item["requested"] += 1
            item["bars"] += inserted
            summary["inserted"] += inserted
            summary["revised"] += revised
            if status == "not_entitled":
                item.update(status="not_entitled", error=message)
                blocked.add(product)
            elif status == "pacing":
                pacer.violation()
                item.update(status="partial", error=message)
                summary.update(
                    status="partial",
                    error="IBKR pacing violation; the rest waits for the next run",
                )
                break
            elif status == "connectivity":
                item.update(status="partial", error=message)
                summary.update(
                    status="partial",
                    error=f"IBKR connectivity: {message}; the rest waits for the next run",
                )
                break
            elif status == "error":
                item.update(status="partial", error=message)
                consecutive += 1
                if consecutive >= settings.max_consecutive_errors:
                    summary.update(
                        status="partial",
                        error=f"{consecutive} requests in a row without an IBKR answer "
                        f"(timeout); the rest waits for the next run ({message})",
                    )
                    break
            if status != "error":
                consecutive = 0
    except GatewayError as exc:
        summary.update(status="failed", error=redact_sensitive_text(exc))
    finally:
        gateway.close()
    if summary["status"] == "running":
        states = {
            item["status"]
            for product, item in summary["products"].items()
            if not source["products"][product].get("history_only")
        }
        # Keep the existing oil retry cadence. Optional product-specific refusals remain visible in their own status.
        if not states:
            states = {item["status"] for item in summary["products"].values()}
        summary["status"] = (
            "failed"
            if not states or states == {"failed"}
            else "not_entitled"
            if states == {"not_entitled"}
            else "ok"
            if states <= {"ok", "deferred"}
            else "partial"
        )
        if summary["status"] == "ok" and summary.get("deferred"):
            # Capped: the deferred requests are made by the next run (oldest-served first), 30 min later.
            summary.update(
                status="partial",
                error=f"{summary['deferred']} requests deferred by the per-run cap "
                f"({settings.max_requests_per_run})",
            )
    return finish(store, root, summary, run_id, clock)


def read_state(root, state_path=STATE):
    try:
        return json.loads((Path(root) / state_path).read_text())
    except (OSError, ValueError):
        return {}


def mark_checked(root, at):
    """A not-due check keeps the last run's state and records only when the job was last looked at."""
    state = read_state(root)
    state["checked_at"] = now_iso(at)
    atomic_write_json(state, Path(root) / STATE)


def last_sessions(db):
    """Newest stored session per product, and the expected one: what /api/health judges staleness by."""
    return {
        r[0]: r[1]
        for r in db.execute(
            "SELECT product, MAX(session_date) FROM futures_daily_bars GROUP BY product"
        )
    }


def finish(store, root, summary, run_id, clock):
    summary["finished_at"] = now_iso(clock())
    summary["error_kind"] = error_kind(
        summary["status"],
        summary.get("error")
        or " ".join(
            str(p.get("error") or "")
            for p in summary["products"].values()
            if p.get("status") != "ok"
        ),
    )
    products = dict(summary["products"])
    commodity_only = summary.get("commodity_only", False)
    if commodity_only:
        products["_commodity_only"] = True
    with store.write(IBKR, priority="bulk") as db:
        db.execute(
            "UPDATE futures_history_runs SET finished_at=?, status=?, account_mode=?, requests=?, "
            "bars_inserted=?, bars_revised=?, summary=?, error=? WHERE id=?",
            (
                summary["finished_at"],
                summary["status"],
                summary.get("account_mode"),
                summary["requests"],
                summary["inserted"],
                summary["revised"],
                json.dumps(products, sort_keys=True),
                summary.get("error"),
                run_id,
            ),
        )
    state_path = COMMODITY_STATE if commodity_only else STATE
    path = Path(root) / state_path
    previous = read_state(root, state_path)
    ok = summary["status"] in ("ok", "partial")
    with store.read(IBKR) as db:
        sessions = last_sessions(db)
    summary.update(
        last_sessions=sessions,
        expected_session=previous_completed(
            datetime.fromisoformat(summary["finished_at"])
        ),
    )
    atomic_write_json(
        dict(
            summary,
            last_ok_at=summary["finished_at"] if ok else previous.get("last_ok_at"),
            checked_at=summary["finished_at"],
        ),
        path,
    )
    return summary
