"""Equity options archive and analytics from observed contract quotes."""

from collections import defaultdict
from datetime import UTC, date, datetime
import json
from statistics import mean

from backend.markets.options.expiration import listed_expiration
from backend.markets.options.standard_equity import occ_root
from backend.markets.options.values import NEW_YORK, normalized_delta
from backend.markets.options.volatility.skew import wing_iv
from backend.storage import for_root

from . import option_chains as chains


def flow(rows, field):
    values = {
        right: [
            row[field]
            for row in rows
            if row["right"] == right and row[field] is not None
        ]
        for right in ("P", "C")
    }
    put, call = (sum(values[right]) if values[right] else None for right in ("P", "C"))
    return dict(
        put=put,
        call=call,
        ratio=put / call if put is not None and call else None,
        reported=sum(map(len, values.values())),
        sampled=len(rows),
    )


def expiry_summary(expiry, rows, reference, today):
    priced = [row for row in rows if row["iv"] is not None]
    atm = rr = strike = None
    if reference and priced:
        strike = min(
            {row["strike"] for row in priced},
            key=lambda value: (abs(value - reference), value),
        )
        atm = mean(row["iv"] for row in priced if row["strike"] == strike)
        wings = [
            row
            for row in priced
            if row["delta"] is not None
            and (
                (
                    row["right"] == "C"
                    and row["strike"] >= reference
                    and 0 < row["delta"] <= 1
                )
                or (
                    row["right"] == "P"
                    and row["strike"] <= reference
                    and -1 <= row["delta"] < 0
                )
            )
        ]
        call, _, _ = wing_iv(wings, "C", 0.25)
        put, _, _ = wing_iv(wings, "P", 0.25)
        if call is not None and put is not None:
            rr = call - put
    return dict(
        expiry=expiry,
        dte=(expiry - today).days,
        atm_iv=atm,
        atm_strike=strike,
        risk_reversal=rr,
        volume=flow(rows, "volume"),
        open_interest=flow(rows, "open_interest"),
    )


def snapshot(con, key, captured_at):
    header = con.execute(
        """
        SELECT captured_at, underlying_con_id, underlying_price, underlying_status
        FROM equity_option_snapshots WHERE instrument_id = ? AND captured_at = ?
    """,
        [key, captured_at],
    ).fetchone()
    if not header:
        return None
    at, underlying, price, status = header
    rows = []
    expirations = defaultdict(list)
    for record in con.execute(
        """
        SELECT con_id, expiry, strike, option_right, local_symbol, trading_class, exchange, multiplier, tick_at,
               market_data_type, status, bid, ask, last, underlying_price, iv, iv_source, delta, gamma, theta, vega,
               volume, open_interest, errors
        FROM equity_option_observations WHERE instrument_id = ? AND captured_at = ?
        ORDER BY expiry, strike, option_right, con_id
    """,
        [key, captured_at],
    ).fetchall():
        row = dict(zip(chains.OBSERVATION_COLUMNS, record))
        row["errors"] = json.loads(row["errors"])
        row["delta"] = normalized_delta(row["delta"])
        rows.append(row)
        expirations[row["expiry"]].append(row)
    day = at.astimezone(NEW_YORK).date()
    return dict(
        captured_at=at,
        session_date=day,
        underlying_con_id=underlying,
        underlying_price=price,
        underlying_status=status,
        rows=rows,
        term=[
            expiry_summary(expiry, contracts, price, day)
            for expiry, contracts in expirations.items()
        ],
        volume=flow(rows, "volume"),
        open_interest=flow(rows, "open_interest"),
    )


def get(root, catalog, params):
    db = for_root(root).database_for("equities")
    config = chains.defaults(root)
    key = params.get("id")
    if key and (key not in catalog or not chains.eligible(catalog[key])):
        return 404, {"error": "Choose an IBKR-mapped stock or ETF"}
    dates = {}
    try:
        for field in ("at", "compare"):
            if value := params.get(field):
                if not key:
                    raise ValueError
                timestamp = datetime.fromisoformat(value)
                if timestamp.tzinfo is None:
                    raise ValueError
                dates[field] = timestamp
    except ValueError:
        return 400, {"error": "Choose an archived observation timestamp"}
    if not db.path.exists():
        return 503, {"error": "Equity options storage has not been initialized"}
    with db.read() as con:
        if not db.table_exists("equity_option_snapshots", con=con):
            return 503, {"error": "Equity options storage migration is pending"}
        policies = chains.settings(con, config)
        if not key:
            coverage = {
                item: (count, first, last)
                for item, count, first, last in con.execute("""
                SELECT instrument_id, count(*), min(captured_at), max(captured_at)
                FROM equity_option_observations WHERE status <> 'unavailable' GROUP BY instrument_id
            """).fetchall()
            }
            attempts = {
                item: dict(checked_at=at, status=status, reason=reason)
                for item, at, status, reason in con.execute(
                    "SELECT * FROM equity_option_attempts"
                ).fetchall()
            }
            result = []
            for item in dict.fromkeys([*policies, *coverage, *attempts]):
                if item in catalog and chains.eligible(catalog[item]):
                    count, first, last = coverage.get(item, (0, None, None))
                    result.append(
                        dict(
                            id=item,
                            symbol=catalog[item].symbol,
                            settings=policies.get(item, chains.DEFAULT),
                            attempt=attempts.get(item),
                            count=count,
                            first=first,
                            last=last,
                        )
                    )
            return 200, {"instruments": result}
        archive = con.execute(
            """
            SELECT captured_at, bool_or(status <> 'unavailable') FROM equity_option_observations
            WHERE instrument_id = ? GROUP BY captured_at ORDER BY captured_at DESC
        """,
            [key],
        ).fetchall()
        stamps = [at for at, _ in archive]
        newest = next(
            (at for at, usable in archive if usable), stamps[0] if stamps else None
        )
        latest = con.execute(
            """
            SELECT discovery FROM equity_option_snapshots WHERE instrument_id = ? ORDER BY captured_at DESC LIMIT 1
        """,
            [key],
        ).fetchone()
        attempt = con.execute(
            "SELECT checked_at, status, reason FROM equity_option_attempts WHERE instrument_id = ?",
            [key],
        ).fetchone()
        current = snapshot(con, key, dates.get("at", newest)) if stamps else None
        comparison = (
            snapshot(con, key, dates["compare"]) if "compare" in dates else None
        )
        if ("at" in dates and not current) or ("compare" in dates and not comparison):
            return 404, {"error": "Archived snapshot not found"}
    return 200, dict(
        id=key,
        symbol=catalog[key].symbol,
        currency=catalog[key].currency,
        stamps=stamps,
        current=current,
        comparison=comparison,
        discovery=json.loads(latest[0]) if latest else None,
        settings=policies.get(key, chains.DEFAULT),
        attempt=dict(zip(("checked_at", "status", "reason"), attempt))
        if attempt
        else None,
    )


def manage(root, catalog, item, body):
    if not chains.eligible(item):
        return 400, {"error": "Equity options require an IBKR-mapped stock or ETF"}
    if body["action"] == "options-settings" and set(body) == {
        "id",
        "action",
        *chains.SETTINGS,
    }:
        settings = {key: body[key] for key in chains.SETTINGS}
        if (
            type(settings["enabled"]) is not bool
            or any(
                type(settings[key]) is not int
                for key in chains.SETTINGS
                if key != "enabled"
            )
            or not 0 <= settings["min_dte"] <= settings["max_dte"] <= 730
            or not 1 <= settings["strike_pct"] <= 60
            or not 15 <= settings["frequency_minutes"] <= 1440
        ):
            return 400, {
                "error": "Use 0–730 days to expiration, 1–60% strike distance and 15–1440 minutes"
            }
        with for_root(root).database_for("equities").write() as con:
            con.execute(
                "INSERT OR REPLACE INTO equity_option_settings VALUES (?, ?, ?, ?, ?, ?)",
                [item.id, *settings.values()],
            )
        return 200, {"settings": settings}
    if body["action"] == "options-capture" and set(body) <= {"id", "action", "expiry"}:
        try:
            expiry = date.fromisoformat(body["expiry"]) if "expiry" in body else None
            if expiry:
                timing = listed_expiration(
                    "OPRA", occ_root(item.symbol), expiry, kind=item.kind
                )
                if timing is None or datetime.now(UTC) >= timing.last_trade:
                    raise ValueError
        except (ValueError, TypeError):
            return 400, {"error": "Choose a current expiration date"}
        result = chains.run(root, catalog, instrument_id=item.id, expiry=expiry)
        return (409 if result["status"] == "deferred" else 200), result
    return 400, {"error": "Unknown or incomplete options action"}
