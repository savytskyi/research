"""Listed futures forward curves (M+0 .. M+36) for Latest, 1 session, 1 week and 1 month ago, from stored daily bars,
and the Futures Curve Change view (same-contract outright and calendar-spread changes per maturity).

Published as ``curves.forward`` in data/derived/pricing/index.json (pricing/build.py) and served by
``/api/pricing?curve=forward``; Market Pulse draws it under the WTI price vs futures structure chart.

Inputs (read-only):
- ``futures_daily_bars`` (pricing/futures_history.py): IBKR historical daily bar closes per dated contract. CL keeps
  ``history.curve_months`` listed months (37 = M+0..M+36); other products their ``months``.
- ``futures_contracts``: the contract calendar (delivery month, actual last trade day) IBKR reported.
- retained settlement curves (data/clean/pricing/contracts/ibkr, pricing/contracts.py ``select_settlements``):
  only to cross-check a bar close against the settlement retained for the same contract and session.

Rules:
- A curve is one CME session. Its contracts are those whose last trade day is not before the session, ordered by
  delivery month (the curve job's roll rule): M+0 is the front contract through its last trade day.
- M+0 is proven only when the previous delivery month is a known contract that had expired before the session; the
  curve stops where a delivery month is missing from the contract calendar. Unknown contracts are never invented.
- A known contract without a bar for that session stays a point with ``price: null`` and a reason. No price from
  another session, another contract or today's curve is substituted; comparison sessions use the bars of that session.
- Every point says how it was obtained: ``captured`` (the bar was first stored by the day after the next CME session,
  i.e. recorded at the time) or ``backfilled`` (stored later from IBKR's historical bars; a reconstruction). A curve
  is ``captured``, ``reconstructed`` or ``mixed`` accordingly.
- Comparison targets: the previous CME session (1D, exact: a missing previous session makes 1D unavailable, it is never
  stretched to an older one), 7 calendar days and one calendar month (day clamped to month end) before the latest
  session; for 1W/1M the newest session on or before the target, at most four calendar days earlier, whose M+0 has a bar.
- Curve change (``changes[key]``, see ``curve_change``): one row per maturity of the latest curve, Latest − Historical
  close of the *same contract* (con_id) on the comparison session, read from that session's stored bar even when the
  contract was beyond the comparison curve's depth then. A contract that has expired since is listed under
  ``expired``, never matched to the contract now at its old tenor. No bar on either side = a row without a change and
  a status saying why. Calendar-spread changes (M+k − M+k+1 of the same two contracts) are reported separately from
  outright changes. Tenor spreads (M+0 − M+k) are compared by tenor and flagged when the front contract rolled.

The IBKR daily bar close of these contracts equals the exchange settlement in every session where both were retained
(cross-check on 2026-11-13: 176 of 176 CL contract-sessions); each point still names its own basis.
"""

from .front_month import front_is_proven, previous_delivery

from datetime import date, datetime, timedelta, timezone
import calendar
import logging
from pathlib import Path

import duckdb

from backend.markets.instruments import FUTURES

log = logging.getLogger("pricing.forward_curve")

MAX_TENOR = 36
SPREAD_TENORS = (1, 2, 3, 6, 12, 24, 36)
COMPARISONS = (
    ("latest", "Latest", None),
    ("day", "1 session ago", "day"),
    ("week", "1 week ago", "week"),
    ("month", "1 month ago", "month"),
)
CHANGE_KEYS = ("day", "week", "month")
# Curve segments for "where is the repricing": prompt half-year, rest of the first 18 months, and the back (to M+36).
SEGMENTS = (
    ("front", "Front", 0, 5),
    ("middle", "Middle", 6, 17),
    ("back", "Back", 18, 36),
)
FLAT_CHANGE = (
    0.05  # USD/bbl: a segment moving less than 5 cents on average has not repriced
)
PARALLEL_RATIO = (
    0.75  # smallest / largest segment |mean change| at or above this = a parallel shift
)
BASELINE_TOLERANCE_DAYS = 4
DAYS_PER_MONTH = 365.25 / 12
COVERAGE_SESSIONS = 60
NAMES = {"CL": "WTI crude (NYMEX CL)", "BZ": "Brent last day financial (NYMEX BZ)"}
PRODUCTS = ("CL", "BZ")
BASIS = (
    "IBKR historical daily bar close (TRADES, full Globex session) of each dated contract, per CME session. "
    "Cross-checked against retained IBKR settlements where both exist."
)


# Dates ------------------------------------------------------------------------------------------------------
def month_back(day):
    """The same day one calendar month earlier, clamped to that month's last day (03-31 -> 02-28)."""
    year, month = (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def target_for(latest, key):
    day = date.fromisoformat(latest)
    if key == "day":
        from backend.markets.pricing import cme_calendar

        return cme_calendar.previous_session(day).isoformat()
    return (day - timedelta(days=7) if key == "week" else month_back(day)).isoformat()


def capture_deadline(session):
    """Latest date a bar can first be stored and still count as recorded at the time: one day after the next CME
    session (a Friday bar fetched on Monday or Tuesday is captured; one fetched weeks later is backfilled)."""
    from backend.markets.pricing import cme_calendar

    following = cme_calendar.next_session(
        date.fromisoformat(session) + timedelta(days=1)
    )
    return (following + timedelta(days=1)).isoformat()


# Inputs -----------------------------------------------------------------------------------------------------
def load_bars(db, product, settings):
    """{(con_id, session): row} of the product's stored bars on the collector's basis."""
    rows = db.execute(
        "SELECT con_id, session_date, close, volume, first_fetched_at, fetched_at, revisions FROM futures_daily_bars "
        "WHERE product=? AND what_to_show=? AND use_rth=?",
        (product, settings.what_to_show, int(settings.use_rth)),
    ).fetchall()
    return {
        (r["con_id"], r["session_date"]): dict(
            close=r["close"],
            volume=r["volume"],
            first_fetched_at=r["first_fetched_at"],
            fetched_at=r["fetched_at"],
            revisions=r["revisions"],
        )
        for r in rows
    }


def load_settlements(root, source_id="ibkr"):
    """{(session, contract_id): settlement row} from the retained settlement curves; {} when none are readable."""
    from backend.markets.pricing.contracts import (
        readable_envelopes,
        retained_paths,
        select_settlements,
    )

    envelopes = []
    paths = retained_paths(root, source_id, intraday_days=0)
    for _, envelope in readable_envelopes(root, paths):
        if envelope["snapshot"].get("price_type") == "settlement":
            envelopes.append(envelope)
    result = {}
    for curve in select_settlements(envelopes):
        captured = {
            p: v.get("capturedAt")
            for p, v in ((curve.get("provenance") or {}).get("products") or {}).items()
        }
        for row in curve["contracts"]:
            if row.get("price") is not None:
                result[(curve["trading_date"], row["contract_id"])] = dict(
                    price=row["price"],
                    quality=row.get("quality"),
                    captured_at=captured.get(row["product"]),
                )
    return result


# One session ------------------------------------------------------------------------------------------------
def first_sessions(bars):
    """{con_id: first stored session}."""
    first = {}
    for con_id, session in bars:
        if con_id not in first or session < first[con_id]:
            first[con_id] = session
    return first


def session_curve(
    known,
    bars,
    session,
    depth,
    settlements=None,
    newest=None,
    first_bars=None,
    *,
    product="CL",
):
    """The curve of one CME session: points M+0..M+<depth-1> of the known contracts still trading that session.

    Returns dict(session, points, front_proven, front_note, end_reason, kind, captured, backfilled, priced, listed,
    settlement_check). ``newest`` is the newest stored session of the product: a contract whose bar for it is not
    stored yet is reported as pending collection, not as missing."""
    settlements = settlements or {}
    first_bars = first_bars if first_bars is not None else first_sessions(bars)
    by_month = {c["delivery_month"]: c for c in known}
    listed = [c for c in known if c["expiration_date"] >= session]
    front_note = None
    if not listed:
        return dict(
            session=session,
            points=[],
            front_proven=False,
            front_note="no known contract trading on this session",
            end_reason=None,
            kind=None,
            captured=0,
            backfilled=0,
            priced=0,
            listed=0,
            settlement_check=dict(compared=0, matched=0),
        )
    front_proven = front_is_proven(listed[0], by_month, session)
    if not front_proven:
        front_note = (
            f"M+0 unproven: the contract before {listed[0]['contract_id']} is not in the IBKR contract table, so "
            "an earlier front month cannot be ruled out"
        )
    points, end_reason, deadline = [], None, capture_deadline(session)
    for tenor, contract in enumerate(listed):
        if tenor >= depth:
            end_reason = f"collection depth: {depth} listed months (M+0..M+{depth - 1})"
            break
        if (
            tenor
            and previous_delivery(contract["delivery_month"])
            != listed[tenor - 1]["delivery_month"]
        ):
            end_reason = (
                f"delivery month after {listed[tenor - 1]['contract_id']} is not in the IBKR contract table; "
                f"the curve stops at M+{tenor - 1}"
            )
            break
        bar = bars.get((contract["con_id"], session))
        days = (
            date.fromisoformat(contract["expiration_date"])
            - date.fromisoformat(session)
        ).days
        point = dict(
            tenor=tenor,
            label=f"M+{tenor}",
            contract_id=contract["contract_id"],
            local_symbol=contract["local_symbol"],
            con_id=contract["con_id"],
            delivery_month=contract["delivery_month"],
            expiration_date=contract["expiration_date"],
            expires_at=contract.get("expires_at"),
            days_to_expiry=days,
            months_to_expiry=round(days / DAYS_PER_MONTH, 3),
            session=session,
            price=None,
            basis=None,
            volume=None,
            fetched_at=None,
            capture=None,
            revisions=None,
            settlement=None,
            settlement_quality=None,
            settlement_captured_at=None,
            reason=None,
        )
        if bar:
            captured = bar["first_fetched_at"][:10] <= deadline
            # volume 0: no trade that session; the close is IBKR's daily value without a trade (not a traded price).
            point.update(
                price=bar["close"],
                volume=bar.get("volume"),
                basis="historical_bar_close",
                fetched_at=bar["first_fetched_at"],
                capture="captured" if captured else "backfilled",
                revisions=bar["revisions"],
            )
        else:
            first = first_bars.get(contract["con_id"])
            if first is None:
                point["reason"] = f"no bars stored for {contract['local_symbol']} yet"
            elif first > session:
                point["reason"] = (
                    f"stored IBKR history for {contract['local_symbol']} starts {first}"
                )
            elif (
                newest
                and session == newest
                and bars.get(
                    (
                        contract["con_id"],
                        previous_stored(bars, contract["con_id"], session),
                    )
                )
            ):
                point["reason"] = (
                    f"{contract['local_symbol']} bar for {session} not collected yet (next history run)"
                )
            else:
                point["reason"] = (
                    f"no bar for {contract['local_symbol']} on {session} (no trade reported or not collected)"
                )
        settled = settlements.get((session, contract["contract_id"]))
        if settled:
            point.update(
                settlement=settled["price"],
                settlement_quality=settled["quality"],
                settlement_captured_at=settled["captured_at"],
            )
        points.append(point)
    if end_reason is None and len(points) < depth:
        end_reason = (
            f"only {len(points)} listed months (M+0..M+{len(points) - 1}) are in the IBKR contract table for this "
            f"session; deeper months were not collected, so the curve ends there"
        )
    priced = [p for p in points if p["price"] is not None]
    captured = sum(p["capture"] == "captured" for p in priced)
    backfilled = len(priced) - captured
    kind = (
        None
        if not priced
        else "captured"
        if not backfilled
        else "reconstructed"
        if not captured
        else "mixed"
    )
    compared = [p for p in priced if p["settlement"] is not None]
    return dict(
        session=session,
        points=points,
        front_proven=front_proven,
        front_note=front_note,
        end_reason=end_reason,
        kind=kind,
        captured=captured,
        backfilled=backfilled,
        priced=len(priced),
        listed=len(points),
        settlement_check=dict(
            compared=len(compared),
            matched=sum(
                abs(p["price"] - p["settlement"]) < FUTURES[product].tick_size / 2
                for p in compared
            ),
        ),
    )


def previous_stored(bars, con_id, session):
    earlier = [s for (c, s) in bars if c == con_id and s < session]
    return max(earlier) if earlier else None


# Metrics ----------------------------------------------------------------------------------------------------
def regime(value):
    if value is None:
        return None
    return (
        "flat" if abs(value) < 0.005 else "backwardation" if value > 0 else "contango"
    )


def metrics(points):
    """Front-to-back spreads (M+0 − M+k, positive = backwardation) and the curve shape from adjacent pairs."""
    by_tenor = {p["tenor"]: p for p in points}
    front = by_tenor.get(0)
    spreads = []
    for k in SPREAD_TENORS:
        far = by_tenor.get(k)
        value = None
        if front and far and front["price"] is not None and far["price"] is not None:
            value = round(front["price"] - far["price"], 6)
        spreads.append(
            dict(
                id=f"m0_m{k}",
                label=f"M+0 − M+{k}",
                tenor=k,
                near=front["contract_id"] if front else None,
                far=far["contract_id"] if far else None,
                value=value,
                regime=regime(value),
                reason=None
                if value is not None
                else "M+{} not listed".format(k)
                if not far
                else "a leg has no bar for this session",
            )
        )
    pairs = []
    for a, b in zip(points, points[1:]):
        if a["price"] is not None and b["price"] is not None:
            pairs.append(
                dict(
                    near=a["contract_id"],
                    far=b["contract_id"],
                    tenor=a["tenor"],
                    value=round(a["price"] - b["price"], 6),
                )
            )
    states = [regime(p["value"]) for p in pairs]
    back, cont, flat = (
        states.count("backwardation"),
        states.count("contango"),
        states.count("flat"),
    )
    shape = (
        "unknown"
        if not pairs
        else "backwardation"
        if not cont and back
        else "contango"
        if not back and cont
        else "flat"
        if not back and not cont
        else "mixed"
    )
    flip = None
    signs = [s for s in states if s != "flat"]
    if signs:
        for pair, state in zip(pairs, states):
            if state not in ("flat", signs[0]):
                flip = dict(
                    tenor=pair["tenor"], near=pair["near"], far=pair["far"], to=state
                )
                break
    priced = [p for p in points if p["price"] is not None]
    back_end = priced[-1] if priced else None
    full = None
    if front and front["price"] is not None and back_end and back_end["tenor"] > 0:
        full = dict(
            far=back_end["contract_id"],
            tenor=back_end["tenor"],
            value=round(front["price"] - back_end["price"], 6),
            per_month=round(
                (front["price"] - back_end["price"]) / back_end["tenor"], 6
            ),
        )
    return dict(
        spreads=spreads,
        shape=shape,
        front_regime=next((s["regime"] for s in spreads if s["tenor"] == 1), None),
        pairs=dict(backwardation=back, contango=cont, flat=flat, total=len(pairs)),
        flip=flip,
        front_to_back=full,
        adjacent=pairs,
    )


def _pct(change, baseline):
    return (
        round(change / baseline * 100, 4)
        if change is not None
        and baseline is not None
        and baseline > 0
        and baseline + change > 0
        else None
    )


def curve_change(latest, baseline, bars, known, first_bars):
    """Futures Curve Change between two curves: Latest − Historical close of the same contract at every latest maturity.

    ``latest``/``baseline`` are ``session_curve`` results; ``bars`` the product's stored bars ({(con_id, session): row}).
    The historical close is the contract's own bar on the baseline session (looked up by con_id, so a contract that was
    beyond the baseline curve's collected depth still compares when its bar exists). Returns rows, calendar-spread
    changes, contracts that expired in between, and where along the curve the repricing sits."""
    session = baseline["session"]
    listed_then = [c for c in known if c["expiration_date"] >= session]
    tenor_then = {c["con_id"]: i for i, c in enumerate(listed_then)}
    # Retained settlement of the baseline session, where the baseline curve carries one for that contract.
    settled_then = {
        p["con_id"]: p["settlement"]
        for p in baseline["points"]
        if p.get("settlement") is not None
    }
    rows = []
    for p in latest["points"]:
        bar = bars.get((p["con_id"], session))
        then = bar["close"] if bar else None
        change = (
            round(p["price"] - then, 6)
            if p["price"] is not None and then is not None
            else None
        )
        if p["price"] is None:
            status, reason = (
                "no_latest_bar",
                p["reason"] or f"no bar for {p['local_symbol']} on {p['session']}",
            )
        elif then is None:
            first = first_bars.get(p["con_id"])
            if first is not None and first > session:
                status, reason = (
                    "history_starts_later",
                    f"stored IBKR history for {p['local_symbol']} starts {first}, after {session}",
                )
            else:
                status, reason = (
                    "no_baseline_bar",
                    f"{p['contract_id']} has no bar on {session}",
                )
        else:
            status, reason = "ok", None
        captured = None
        if bar:
            captured = (
                "captured"
                if bar["first_fetched_at"][:10] <= capture_deadline(session)
                else "backfilled"
            )
        rows.append(
            dict(
                tenor=p["tenor"],
                label=p["label"],
                contract_id=p["contract_id"],
                local_symbol=p["local_symbol"],
                con_id=p["con_id"],
                delivery_month=p["delivery_month"],
                expiration_date=p["expiration_date"],
                months_to_expiry=p["months_to_expiry"],
                latest=p["price"],
                latest_session=p["session"],
                latest_fetched_at=p["fetched_at"],
                latest_capture=p["capture"],
                latest_volume=p.get("volume"),
                latest_settlement=p.get("settlement"),
                baseline=then,
                baseline_session=session,
                baseline_fetched_at=bar["first_fetched_at"] if bar else None,
                baseline_capture=captured,
                baseline_tenor=tenor_then.get(p["con_id"]),
                # Session volume of each side (0 = no trade that session: IBKR's close without a trade, kept, not dropped).
                baseline_volume=bar.get("volume") if bar else None,
                baseline_settlement=settled_then.get(p["con_id"]),
                change=change,
                pct_change=_pct(change, then),
                status=status,
                reason=reason,
            )
        )
    now_ids = {p["con_id"] for p in latest["points"]}
    expired = [
        dict(
            contract_id=p["contract_id"],
            local_symbol=p["local_symbol"],
            expiration_date=p["expiration_date"],
            baseline=p["price"],
            baseline_tenor=p["tenor"],
        )
        for p in baseline["points"]
        if p["con_id"] not in now_ids and p["expiration_date"] < latest["session"]
    ]
    return dict(
        session=session,
        latest_session=latest["session"],
        rows=rows,
        spreads=spread_changes(rows),
        expired=expired,
        concentration=concentration(rows),
        front_to_back=front_to_back_change(rows),
        compared=sum(r["change"] is not None for r in rows),
        listed=len(rows),
    )


def spread_changes(rows):
    """Adjacent calendar spreads (near − far of the same two contracts, positive = backwardation) then and now.

    The spread change equals near change − far change: it is what an outright bar cannot show, the slope between
    two neighbouring maturities. Missing either leg on either session leaves the spread change empty."""
    out = []
    for a, b in zip(rows, rows[1:]):
        now = (
            round(a["latest"] - b["latest"], 6)
            if a["latest"] is not None and b["latest"] is not None
            else None
        )
        then = (
            round(a["baseline"] - b["baseline"], 6)
            if a["baseline"] is not None and b["baseline"] is not None
            else None
        )
        change = round(now - then, 6) if now is not None and then is not None else None
        out.append(
            dict(
                tenor=a["tenor"],
                label=f"M+{a['tenor']}/M+{b['tenor']}",
                near=a["contract_id"],
                far=b["contract_id"],
                latest=now,
                baseline=then,
                change=change,
                reason=None
                if change is not None
                else next(
                    f"{leg['contract_id']}: {leg['reason']}"
                    for leg in (a, b)
                    if leg["change"] is None
                ),
            )
        )
    return out


def front_to_back_change(rows):
    """Change of M+0 − deepest compared maturity, same two contracts on both sessions (None if M+0 has no change)."""
    front = rows[0] if rows and rows[0]["change"] is not None else None
    back = next((r for r in reversed(rows) if r["change"] is not None), None)
    if not front or not back or back is front:
        return None
    return dict(
        near=front["contract_id"],
        far=back["contract_id"],
        tenor=back["tenor"],
        latest=round(front["latest"] - back["latest"], 6),
        baseline=round(front["baseline"] - back["baseline"], 6),
        change=round(front["change"] - back["change"], 6),
    )


def concentration(rows):
    """Mean same-contract change per curve segment and where the repricing sits.

    ``pattern``: ``front``/``middle``/``back`` (that segment moved most, same direction elsewhere), ``parallel``
    (every compared segment moved within ``PARALLEL_RATIO`` of the largest), ``twist`` (segments moved in opposite
    directions by more than ``FLAT_CHANGE``), ``flat`` (no segment moved ``FLAT_CHANGE``) or ``insufficient`` (fewer
    than two segments with a compared maturity). Segments without data are listed with ``n: 0``, never estimated."""
    segments = []
    for key, label, lo, hi in SEGMENTS:
        values = [
            r["change"]
            for r in rows
            if lo <= r["tenor"] <= hi and r["change"] is not None
        ]
        listed = [r for r in rows if lo <= r["tenor"] <= hi]
        segments.append(
            dict(
                key=key,
                label=label,
                first_tenor=lo,
                last_tenor=hi,
                listed=len(listed),
                n=len(values),
                mean=round(sum(values) / len(values), 6) if values else None,
                min=min(values) if values else None,
                max=max(values) if values else None,
            )
        )
    have = [s for s in segments if s["mean"] is not None]
    result = dict(
        segments=segments,
        pattern="insufficient",
        leader=None,
        missing=[s["key"] for s in segments if s["mean"] is None],
    )
    if len(have) < 2:
        return result
    largest = max(have, key=lambda s: abs(s["mean"]))
    moved = [s for s in have if abs(s["mean"]) >= FLAT_CHANGE]
    if not moved:
        result["pattern"] = "flat"
    elif len({s["mean"] > 0 for s in moved}) > 1:
        result.update(pattern="twist", leader=largest["key"])
    elif (
        len({s["mean"] > 0 for s in have}) == 1
        and min(abs(s["mean"]) for s in have) / abs(largest["mean"]) >= PARALLEL_RATIO
    ):
        result.update(pattern="parallel", leader=largest["key"])
    else:
        result.update(pattern=largest["key"], leader=largest["key"])
    return result


# Product ----------------------------------------------------------------------------------------------------
def pick_session(sessions_with_front, target, tolerance=BASELINE_TOLERANCE_DAYS):
    """Newest session on or before ``target`` and at most ``tolerance`` days earlier (0 = exactly ``target``)."""
    floor = (date.fromisoformat(target) - timedelta(days=tolerance)).isoformat()
    eligible = [s for s in sessions_with_front if floor <= s <= target]
    return eligible[-1] if eligible else None


def build_product(db, product, spec, settings, depth, settlements):
    from backend.markets.pricing.futures_history import known_identities

    known = known_identities(db, product, spec)
    bars = load_bars(db, product, settings)
    base = dict(
        product=product,
        name=NAMES.get(product, product),
        unit="USD/barrel",
        depth=depth,
        core_months=spec.get("months"),
        max_tenor=depth - 1,
    )
    if not bars or not known:
        return dict(
            base,
            available=False,
            reason=f"No {product} daily bars stored (sync_options.py --job futures-history)",
            curves=[],
            changes={},
            coverage=None,
        )
    first_bars = first_sessions(bars)
    sessions = sorted({s for (_, s) in bars})
    newest = sessions[-1]

    def front_has_bar(session):
        listed = [c for c in known if c["expiration_date"] >= session]
        return bool(listed) and (listed[0]["con_id"], session) in bars

    with_front = [s for s in sessions if front_has_bar(s)]
    if not with_front:
        return dict(
            base,
            available=False,
            reason=f"No session with a bar for the {product} front contract",
            curves=[],
            changes={},
            coverage=None,
        )
    latest_session = with_front[-1]
    curves, by_key = [], {}
    for key, label, kind in COMPARISONS:
        target = latest_session if kind is None else target_for(latest_session, kind)
        tolerance = 0 if kind == "day" else BASELINE_TOLERANCE_DAYS
        session = (
            latest_session
            if kind is None
            else pick_session(with_front, target, tolerance)
        )
        entry = dict(key=key, label=label, target=target)
        if session is None:
            reason = (
                (
                    f"No stored {product} bar for the front contract on the previous CME session {target}; "
                    "an older session is not substituted"
                )
                if kind == "day"
                else (
                    f"No stored {product} session between {(date.fromisoformat(target) - timedelta(days=BASELINE_TOLERANCE_DAYS)).isoformat()} "
                    f"and {target} with a bar for the front contract; nothing is substituted"
                )
            )
            entry.update(
                available=False, session=None, points=[], metrics=None, reason=reason
            )
        else:
            curve = session_curve(
                known,
                bars,
                session,
                depth,
                settlements,
                newest=newest,
                first_bars=first_bars,
                product=product,
            )
            entry.update(
                available=True, reason=None, **curve, metrics=metrics(curve["points"])
            )
        curves.append(entry)
        by_key[key] = entry
    latest = by_key["latest"]
    changes, rolls = {}, {}
    for key in CHANGE_KEYS:
        other = by_key[key]
        if other["available"]:
            changes[key] = curve_change(latest, other, bars, known, first_bars)
            front_now, front_then = (
                latest["points"][0]["contract_id"],
                other["points"][0]["contract_id"] if other["points"] else None,
            )
            rolls[key] = dict(
                rolled=front_now != front_then,
                from_contract=front_then,
                to_contract=front_now,
            )
    recent = []
    for session in sessions[-COVERAGE_SESSIONS:]:
        c = session_curve(known, bars, session, depth, None, first_bars=first_bars)
        recent.append(
            dict(
                session=session, priced=c["priced"], listed=c["listed"], kind=c["kind"]
            )
        )
    coverage = dict(
        first_session=sessions[0],
        last_session=newest,
        sessions=len(sessions),
        contracts_known=len([c for c in known if c["expiration_date"] >= newest]),
        recent=recent,
    )
    return dict(
        base,
        available=True,
        reason=None,
        latest_session=latest_session,
        curves=curves,
        changes=changes,
        rolls=rolls,
        coverage=coverage,
    )


def build(root, now=None):
    """The ``curves.forward`` payload. Never raises for missing inputs: a product without data is ``available: false``."""
    from backend.markets.options import store as options_store
    from backend.markets.options.store import default_path
    from backend.markets.options.storage_map import IBKR
    from backend.markets.pricing.futures_history import HistorySettings
    from backend.markets.pricing.ibkr_futures import ibkr_source

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    payload = dict(
        version=1,
        generatedAt=now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        basis=BASIS,
        maxTenor=MAX_TENOR,
        products={},
        reason=None,
    )
    source, _ = ibkr_source(root)
    products = (source or {}).get("products") or {}
    if not products or not options_store.exists(default_path(root), IBKR):
        payload["reason"] = "No IBKR futures source or options database"
        return payload
    settings = HistorySettings.from_source(source)
    try:
        settlements = load_settlements(root, source.get("id", "ibkr"))
    except Exception as exc:  # a settlement cross-check must never block the curve
        log.warning("forward curve: settlements unreadable: %s", exc)
        settlements = {}
    # Bars and futures identities: ibkr.duckdb, read-only (default_path(root) is the root's legacy locator).
    with options_store.read_existing(default_path(root), IBKR) as db:
        if db is None:
            payload["reason"] = "No IBKR futures source or options database"
            return payload
        try:
            for product in PRODUCTS:
                spec = products.get(product)
                if not spec:
                    continue
                depth = min(
                    max(
                        settings.curve_months.get(product) or 0, spec.get("months") or 0
                    ),
                    MAX_TENOR + 1,
                )
                payload["products"][product] = build_product(
                    db, product, spec, settings, depth, settlements
                )
        except duckdb.Error as exc:
            payload["reason"] = f"Futures bar history unreadable: {exc}"
    return payload
