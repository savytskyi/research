"""Daily open-interest changes of one futures contract's options, contract by contract.

Two snapshot runs are compared only on the SAME option contract (IBKR option conId), never by strike alone, and
only when the base snapshot's trading date is earlier than the current one: exchange OI is published once per
trading day, so two snapshots of one trading date show the same OI and intraday volume says nothing about it.

Contracts present on one side only are never counted as OI added or removed:
  expired          in the base, absent now, and the option expiry's series last trading cutoff passed before the current
                   capture: the OI ended by expiration (exercise / assignment / abandonment), not by closing trades
  not_in_current   in the base, absent now, expiry still live: not collected (failed or narrowed expiry)
  no_base          in the current snapshot only: newly listed, or not collected in the base (narrowed base run)
A matched contract is excluded when either side has no OI (``oi_missing``) or the two observations came from
different IBKR market-data types (``source_mismatch``: live vs frozen / delayed). A NULL OI is never zero.

No sign is interpreted: a negative change is OI that left the contract (closing trades, or exercise /
assignment of American-style options), not a bearish trade and not customer liquidation.

Gamma exposure of a matched contract (``gex_*``) is the GROSS exposure |Γ|·OI·scale of each snapshot, in one unit:
  usd_1pct       scale = option point value · F² · move   (USD of delta notional per 1% move of F; gamma.UNITS;
                 point value = multiplier / IBKR priceMagnifier, formulas.py)
  futures_1usd   scale = option multiplier / futures multiplier   (futures contracts of delta per +1 USD/bbl)
F is the option's OWN underlying future price in that snapshot. Its change splits exactly into
  oi-driven      (OI_now − OI_base) · |Γ_now| · scale_now     (Greeks and F held at today's values)
  repricing      OI_base · (|Γ_now|·scale_now − |Γ_base|·scale_base)   (gamma / F moved on the base OI)
The gamma change is compared only when both sides have gamma from the same computation (IBKR model vs bid/ask
mean), the same multipliers and, in USD, an underlying price; otherwise ``gamma_status`` says why and the row keeps
its OI change only. The signed GEX proxy (calls +, puts −) is a positioning ASSUMPTION, never observed dealer gamma.
"""

from datetime import date, datetime, timedelta

from backend.markets.pricing import cme_calendar

from ..expiration import MONTHLY_CLASS, futures_last_trade, row_last_trade
from ..values import oi_trading_date
from . import comparison
from . import formulas as f
from .formulas import (
    canonical_greek_source_sql,
    canonical_greek_sql,
    price_magnifier_sql,
    volume_sql,
)
from .gamma_history import expiry_kind

RIGHTS = {"calls": "C", "puts": "P"}
SIDE_PREFIX = {"C": "call", "P": "put"}
UNITS = ("usd_1pct", "futures_1usd")
SORTS = ("gamma", "oi")
GEX_PARTS = (
    "gex_base",
    "gex_current",
    "gex_change",
    "gex_change_oi",
    "gex_change_reprice",
)


def contract_rows(db, run_id, future_con_id):
    """Option rows of one future in one run (usable expiries only), keyed by IBKR option conId."""
    sql = (
        f"SELECT c.con_id AS option_con_id, c.local_symbol, c.expiry_id, c.expiry AS option_expiry, "
        f"s.symbol, c.trading_class, c.strike, c.right, o.open_interest, {volume_sql('o')} AS volume, "
        f"o.market_data_type, o.status AS observation_status, o.captured_at, o.trading_date, c.underlying_con_id, "
        f"{price_magnifier_sql('c')} AS price_magnifier, "
        f"o.underlying_price AS future_price, {canonical_greek_sql('gamma', 'o', price_magnifier_sql('c'))} AS gamma, "
        f"{canonical_greek_source_sql('gamma', 'o')} AS gamma_source, "
        f"COALESCE(c.multiplier, e.multiplier, f.multiplier) AS multiplier, f.multiplier AS future_multiplier "
        f"FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
        f"JOIN option_contracts c ON c.expiry_id = s.expiry_id "
        f"JOIN option_observations o ON o.run_id = s.run_id AND o.option_contract_id = c.id "
        f"JOIN futures_contracts f ON f.con_id = c.underlying_con_id "
        f"WHERE s.run_id = ? AND s.usable = 1 AND s.underlying_con_id = ? ORDER BY c.expiry, c.strike, c.right"
    )
    return {
        r["option_con_id"]: dict(r) for r in db.execute(sql, (run_id, future_con_id))
    }


def _utc(iso):
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00"))


def dte(option_expiry, trading_date):
    """Calendar days from the trading date to the option expiry date."""
    return (
        date(int(option_expiry[:4]), int(option_expiry[4:6]), int(option_expiry[6:8]))
        - date.fromisoformat(str(trading_date)[:10])
    ).days


def expired_by(
    option_expiry, captured_at, symbol="CL", trading_class=MONTHLY_CLASS["CL"]
):
    cutoff = futures_last_trade(symbol, trading_class, option_expiry)
    return cutoff is not None and cutoff <= _utc(captured_at)


def compatibility(current_run, base_run):
    """(compatible, reason): the base must be an earlier trading date than the current snapshot."""
    if base_run is None:
        return False, "no comparison snapshot"
    if base_run["run_id"] == current_run["run_id"]:
        return False, "the comparison resolves to the current snapshot"
    if base_run["trading_date"] >= current_run["trading_date"]:
        return False, (
            f"the comparison snapshot has trading date {base_run['trading_date']}, not earlier than the current "
            f"{current_run['trading_date']}: exchange open interest is published once per trading day, so "
            f"snapshots of one trading date carry the same OI (pick Previous day, 1W or 1M)"
        )
    return True, None


def session_comparison(current, base, sessions):
    """Reason an OI delta is unavailable, including repeated exchange OI sessions."""
    if base is None:
        return "no_base"
    if base["captured_at"] >= current["captured_at"]:
        return "comparison_not_earlier"
    if sessions[base["run_id"]] >= sessions[current["run_id"]]:
        return "no_earlier_oi_session"
    return None


def observation_change(now, then, issue=None):
    if issue:
        return dict(change=None, pct=None, flag=issue)
    return f.oi_change(now, then)


def oi_sessions(db, runs):
    dates = {s["run_id"]: s["trading_date"] for s in runs if s}
    if not dates:
        return {}
    marks = ",".join("?" * len(dates))
    return {
        run_id: session or oi_trading_date(dates[run_id])
        for run_id, session in db.execute(
            f"SELECT id, oi_trading_date FROM option_snapshot_runs WHERE id IN ({marks})",
            list(dates),
        )
    }


def scale(row, unit, move=f.DEFAULT_GEX_MOVE):
    """Exposure per unit of |Γ|·OI for one observation (see the module docstring); None when an input is missing."""
    mult = row.get("multiplier")
    if unit == "futures_1usd":
        fut = row.get("future_multiplier")
        return mult / fut if mult is not None and fut else None
    usd = f.row_point_value(row)
    price = row.get("future_price")
    return usd * price * price * move if usd is not None and price is not None else None


def gex(row, unit, move=f.DEFAULT_GEX_MOVE):
    """Gross gamma exposure |Γ|·OI·scale of one observation; None when gamma, OI or the scale is missing."""
    k = scale(row, unit, move)
    if row.get("gamma") is None or row.get("open_interest") is None or k is None:
        return None
    return abs(row["gamma"]) * row["open_interest"] * k


def gamma_change(now, then, unit, move=f.DEFAULT_GEX_MOVE):
    """(gamma_status, parts) of a contract matched for OI. Parts: gex_base, gex_current, gex_change and its split
    into gex_change_oi (OI change at today's Greeks and F) + gex_change_reprice (the rest). Not comparable -> None."""
    if issue := comparison.field_issue(now, then, "gamma"):
        return issue, None
    k_now, k_then = scale(now, unit, move), scale(then, unit, move)
    if k_now is None or k_then is None:
        return (
            "price_missing"
            if unit == "usd_1pct" and now.get("multiplier") is not None
            else "spec_missing"
        ), None
    per_now, per_then = abs(now["gamma"]) * k_now, abs(then["gamma"]) * k_then
    oi_now, oi_then = now["open_interest"], then["open_interest"]
    parts = dict(
        gex_base=oi_then * per_then,
        gex_current=oi_now * per_now,
        gex_change_oi=(oi_now - oi_then) * per_now,
        gex_change_reprice=oi_then * (per_now - per_then),
    )
    parts["gex_change"] = parts["gex_current"] - parts["gex_base"]
    return "ok", parts


def match(current, base, current_run, unit="usd_1pct", move=f.DEFAULT_GEX_MOVE):
    """Every contract of either side with its status, OI change, gamma exposure change (``unit``) and both volumes."""
    rows = []
    current_expiries = {r["expiry_id"] for r in current.values()}
    base_expiries = {r["expiry_id"] for r in base.values()}
    for con_id in sorted(
        set(current) | set(base), key=lambda k: _key(current.get(k) or base.get(k))
    ):
        now, then = current.get(con_id), base.get(con_id)
        ref = now or then
        row = dict(
            option_con_id=con_id,
            local_symbol=ref["local_symbol"],
            expiry_id=ref["expiry_id"],
            option_expiry=ref["option_expiry"],
            trading_class=ref["trading_class"],
            expiry_kind=expiry_kind(ref["trading_class"]),
            strike=ref["strike"],
            right=ref["right"],
            dte=dte(ref["option_expiry"], current_run["trading_date"]),
            oi_base=then and then["open_interest"],
            oi_current=now and now["open_interest"],
            volume_current=now and now["volume"],
            volume_base=then and then["volume"],
            oi_change=None,
            oi_change_pct=None,
            flag=None,
            gamma_base=then and then.get("gamma"),
            gamma_current=now and now.get("gamma"),
            future_price_base=then and then.get("future_price"),
            future_price_current=now and now.get("future_price"),
            gamma_status=None,
            **dict.fromkeys(GEX_PARTS),
        )
        if now is None:
            row["status"] = (
                "expired"
                if (cutoff := row_last_trade(ref, "CL")) is not None
                and cutoff <= _utc(current_run["captured_at"])
                else "not_observed"
                if ref["expiry_id"] in current_expiries
                else "not_in_current"
            )
        elif then is None:
            row["status"] = (
                "no_base" if ref["expiry_id"] in base_expiries else "expiry_not_in_base"
            )
        elif now["open_interest"] is None or then["open_interest"] is None:
            row["status"] = "oi_missing"
        elif now["market_data_type"] != then["market_data_type"]:
            row["status"] = "source_mismatch"
        else:
            change = f.oi_change(now["open_interest"], then["open_interest"])
            row.update(
                status="matched",
                oi_change=change["change"],
                oi_change_pct=change["pct"],
                flag=change["flag"],
            )
            row["gamma_status"], parts = gamma_change(now, then, unit, move)
            row.update(parts or {})
        if row["status"] == "expired":
            row["gex_base"] = gex(
                then, unit, move
            )  # gamma that left by expiration, never a decrease
        elif row["status"] in ("no_base", "expiry_not_in_base"):
            row["gex_current"] = gex(
                now, unit, move
            )  # gamma without a base, never an increase
        rows.append(row)
    return rows


def _key(r):
    return (r["option_expiry"], r["trading_class"], r["strike"], r["right"])


def select(rows, expiry=None, trading_class=None, side="all"):
    right = RIGHTS.get(side)
    return [
        r
        for r in rows
        if (
            expiry is None
            or (r["option_expiry"] == expiry and r["trading_class"] == trading_class)
        )
        and (right is None or r["right"] == right)
    ]


def top(rows, direction, limit, sort="oi"):
    """Largest increases (direction 'increase') or decreases ('decrease') among matched contracts, by OI change
    (sort 'oi') or by gross gamma exposure change (sort 'gamma', gamma-comparable contracts only)."""
    field = "gex_change" if sort == "gamma" else "oi_change"
    sign = 1 if direction == "increase" else -1
    picked = sorted(
        (
            r
            for r in rows
            if r["status"] == "matched" and r[field] is not None and sign * r[field] > 0
        ),
        key=lambda r: (-sign * r[field], _key(r)),
    )
    return [dict(r, rank=i + 1) for i, r in enumerate(picked[:limit])]


def _blank():
    out = dict(matched=0, call_matched=0, put_matched=0, oi_current=0.0, oi_base=0.0)
    for side in ("call", "put"):
        out.update({f"{side}_added": 0.0, f"{side}_removed": 0.0, f"{side}_net": 0.0})
    out.update(
        added=0.0,
        removed=0.0,
        net=0.0,
        expired_contracts=0,
        expired_oi=0.0,
        no_base_contracts=0,
        no_base_oi=0.0,
        not_in_current_contracts=0,
        excluded_oi_missing=0,
        excluded_source_mismatch=0,
    )
    # gross gamma exposure of gamma-comparable matched contracts, per side; signed proxy = calls − puts
    out.update(
        gamma_compared=0,
        call_gamma_compared=0,
        put_gamma_compared=0,
        gamma_excluded={},
        expired_gex=0.0,
        no_base_gex=0.0,
    )
    for side in ("call", "put", "gross", "signed"):
        out.update({f"{side}_{k}": 0.0 for k in GEX_PARTS})
    return out


def _add_gex(acc, r, prefixes):
    for prefix, sign in prefixes:
        for k in GEX_PARTS:
            acc[f"{prefix}_{k}"] += sign * r[k]


def _add(acc, r):
    status, side = r["status"], SIDE_PREFIX[r["right"]]
    if status == "matched":
        change = r["oi_change"]
        acc["matched"] += 1
        acc[f"{side}_matched"] += 1
        acc["oi_current"] += r["oi_current"]
        acc["oi_base"] += r["oi_base"]
        acc[f"{side}_net"] += change
        acc["net"] += change
        if change > 0:
            acc[f"{side}_added"] += change
            acc["added"] += change
        elif change < 0:
            acc[f"{side}_removed"] -= change
            acc["removed"] -= change
        if r["gamma_status"] == "ok":
            acc["gamma_compared"] += 1
            acc[f"{side}_gamma_compared"] += 1
            _add_gex(
                acc,
                r,
                ((side, 1), ("gross", 1), ("signed", 1 if side == "call" else -1)),
            )
        else:
            acc["gamma_excluded"][r["gamma_status"]] = (
                acc["gamma_excluded"].get(r["gamma_status"], 0) + 1
            )
    elif status == "expired":
        acc["expired_contracts"] += 1
        acc["expired_oi"] += r["oi_base"] or 0.0
        acc["expired_gex"] += r["gex_base"] or 0.0
    elif status in ("no_base", "expiry_not_in_base"):
        acc["no_base_contracts"] += 1
        acc["no_base_oi"] += r["oi_current"] or 0.0
        acc["no_base_gex"] += r["gex_current"] or 0.0
    elif status in ("not_in_current", "not_observed"):
        acc["not_in_current_contracts"] += 1
    elif status == "oi_missing":
        acc["excluded_oi_missing"] += 1
    elif status == "source_mismatch":
        acc["excluded_source_mismatch"] += 1


def summarize(rows):
    """Totals over ``rows``: OI added / removed on matched contracts (removed as a positive amount), plus what
    is kept apart (expired, no base, not collected, excluded)."""
    acc = _blank()
    for r in rows:
        _add(acc, r)
    return acc


def by_expiry(rows, current_run):
    """One summary per option expiry, nearest first. ``state``: live (in the current snapshot), expired
    (every base contract expired before the current capture), not_in_current, or no_base (new since the base)."""
    groups = {}
    for r in rows:
        groups.setdefault((r["option_expiry"], r["trading_class"]), []).append(r)
    out = []
    for (expiry, trading_class), items in sorted(groups.items()):
        statuses = {r["status"] for r in items}
        state = (
            "expired"
            if statuses == {"expired"}
            else "not_in_current"
            if statuses <= {"not_in_current"}
            else "no_base"
            if statuses <= {"no_base", "expiry_not_in_base"}
            else "live"
        )
        out.append(
            dict(
                option_expiry=expiry,
                trading_class=trading_class,
                expiry_kind=expiry_kind(trading_class),
                dte=dte(expiry, current_run["trading_date"]),
                state=state,
                contracts=len(items),
                **summarize(items),
            )
        )
    return out


def by_strike(rows):
    """Per strike (all selected expiries summed; one future = one price axis): call / put net, added, removed."""
    strikes = {}
    for r in rows:
        if r["status"] != "matched":
            continue
        s = strikes.setdefault(
            r["strike"],
            dict(
                strike=r["strike"],
                call_contracts=0,
                put_contracts=0,
                call_net=0.0,
                put_net=0.0,
                call_added=0.0,
                call_removed=0.0,
                put_added=0.0,
                put_removed=0.0,
                call_gamma_contracts=0,
                put_gamma_contracts=0,
                **{
                    f"{p}_{k}": 0.0
                    for p in ("call", "put", "signed")
                    for k in GEX_PARTS
                },
            ),
        )
        side, change = SIDE_PREFIX[r["right"]], r["oi_change"]
        s[f"{side}_contracts"] += 1
        if r["gamma_status"] == "ok":
            s[f"{side}_gamma_contracts"] += 1
            _add_gex(s, r, ((side, 1), ("signed", 1 if side == "call" else -1)))
        s[f"{side}_net"] += change
        if change > 0:
            s[f"{side}_added"] += change
        elif change < 0:
            s[f"{side}_removed"] -= change
    out = []
    for strike in sorted(strikes):
        s = strikes[strike]
        for side in ("call", "put"):
            if not s[f"{side}_contracts"]:
                for k in ("net", "added", "removed"):
                    s[f"{side}_{k}"] = None
            if not s[
                f"{side}_gamma_contracts"
            ]:  # no comparable gamma on this side: no value, not zero
                for k in GEX_PARTS:
                    s[f"{side}_{k}"] = None
        if not s["call_gamma_contracts"] and not s["put_gamma_contracts"]:
            for k in GEX_PARTS:
                s[f"signed_{k}"] = None
        out.append(s)
    return out


# Daily OI coverage ------------------------------------------------------------------------------
def oi_session(db, run):
    """The session whose OI the run carries: stored per run (option_snapshot_runs.oi_trading_date), else derived
    from its trading date."""
    return oi_sessions(db, [run])[run["run_id"]]


def _weekdays_back(last, days):
    out, day = [], date.fromisoformat(last)
    while len(out) < days:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day -= timedelta(days=1)
    return out


def coverage(db, runs, future_con_id, days):
    """Daily OI coverage of one future's options over the last ``days`` weekdays (newest first), from what the
    collector recorded; nothing is requested from IBKR and a missing OI is never counted as zero. A weekday CME
    holiday without a snapshot is ``state = holiday`` (no settlement, no new OI, nothing expected), not a gap;
    ``holiday`` names the holiday on every row of one.

    Per trading date the latest usable run is used (the one a 'previous' comparison resolves to). Expected
    expiries: every option expiry of the future the catalog knew at that capture and whose series last trading cutoff had
    not passed. Expected contracts per expiry: IBKR's declared strikes × 2 rights (the listed chain), or the
    contracts requested when more. Captured = contracts with an OI value; missing = expected − captured."""
    expiries = [
        dict(r)
        for r in db.execute(
            "SELECT e.id AS expiry_id, e.expiry AS option_expiry, e.trading_class, e.first_seen_at, "
            "f.symbol, e.declared_strike_count, (SELECT COUNT(*) FROM option_contracts c WHERE c.expiry_id = e.id) AS known "
            "FROM option_expiries e JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
            "WHERE e.underlying_con_id = ? ORDER BY e.expiry, e.trading_class",
            (future_con_id,),
        )
    ]
    by_date = {}
    for run in runs:  # newest first: the first run of a trading date is its latest
        by_date.setdefault(run["trading_date"], run)
    if not by_date:
        return []
    out = []
    for day in _weekdays_back(max(by_date), days):
        run = by_date.get(day)
        holiday = cme_calendar.holiday(date.fromisoformat(day))
        if run is None:
            out.append(
                dict(
                    trading_date=day,
                    holiday=holiday,
                    oi_trading_date=None if holiday else oi_trading_date(day),
                    run_id=None,
                    captured_at=None,
                    full_chain=None,
                    state="holiday" if holiday else "no_snapshot",
                    expected_expiries=None,
                    collected_expiries=0,
                    expected=None,
                    requested=0,
                    captured=0,
                    missing=None,
                    coverage=None,
                    expiries=[],
                )
            )
            continue
        snaps = {
            r["expiry_id"]: dict(r)
            for r in db.execute(
                "SELECT expiry_id, contracts, with_oi, usable FROM option_expiry_snapshots WHERE run_id = ? "
                "AND underlying_con_id = ?",
                (run["run_id"], future_con_id),
            )
        }
        rows = []
        for e in expiries:
            snap = snaps.get(e["expiry_id"])
            cutoff = row_last_trade(e, None)
            live = (
                cutoff is not None
                and _utc(run["captured_at"]) < cutoff
                and e["first_seen_at"] <= run["captured_at"]
            )
            if not live and not (snap and snap["usable"]):
                continue
            requested = snap["contracts"] if snap else 0
            captured = snap["with_oi"] if snap and snap["usable"] else 0
            listed = (
                2 * e["declared_strike_count"]
                if e["declared_strike_count"]
                else e["known"]
            )
            expected = max(listed or 0, requested)
            rows.append(
                dict(
                    option_expiry=e["option_expiry"],
                    trading_class=e["trading_class"],
                    expiry_kind=expiry_kind(e["trading_class"]),
                    dte=dte(e["option_expiry"], day),
                    state="collected" if snap and snap["usable"] else "not_collected",
                    expected=expected,
                    requested=requested,
                    captured=captured,
                    missing=max(expected - captured, 0),
                    coverage=round(captured / expected, 4) if expected else None,
                )
            )
        expected = sum(r["expected"] for r in rows)
        captured = sum(r["captured"] for r in rows)
        collected = sum(r["state"] == "collected" for r in rows)
        out.append(
            dict(
                trading_date=day,
                holiday=holiday,
                oi_trading_date=oi_session(db, run),
                run_id=run["run_id"],
                captured_at=run["captured_at"],
                full_chain=run["scope"]["full_chain"],
                state="complete" if collected == len(rows) else "partial",
                expected_expiries=len(rows),
                collected_expiries=collected,
                expected=expected,
                requested=sum(r["requested"] for r in rows),
                captured=captured,
                missing=max(expected - captured, 0),
                coverage=round(captured / expected, 4) if expected else None,
                expiries=rows,
            )
        )
    return out
