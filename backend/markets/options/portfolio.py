"""Manual CL/MCL options portfolio: hand-entered cross-broker positions and their net Greeks.

Positions live in ``portfolio_positions`` (migration 007) and point at real
IBKR contracts by conId; nothing is read from a broker account.

Units (verified on stored IBKR data): an IBKR option
computation describes ONE LONG option on ONE futures contract, per +1 USD/bbl of that future:
  delta  futures contracts of the option's own underlying (CL or MCL) per option, in [-1, 1]
  gamma  change of that delta per +1 USD/bbl
  theta  option price change over one calendar day, USD/bbl
  vega   option price change per +1 vol point (0.01), USD/bbl
The contract multiplier (barrels per contract: 1000 CL, 100 MCL, from IBKR metadata) is NOT inside
them, so it is applied exactly once, here. CL equivalents divide barrels by 1000.
"""

import json
from datetime import datetime, timedelta, timezone
from math import isfinite
from types import SimpleNamespace

from backend.markets.instruments import (
    FUTURES,
    futures_multiplier_conflict,
    futures_option_multiplier,
    multiplier_conflict,
)
from backend.markets.pricing.ibkr_futures import expiry_moment

from .analytics.formulas import (
    canonical_greek_sql,
    canonical_greek_with_source,
    canonical_iv,
    point_value,
    price_magnifier_sql,
)
from .discovery import FUTURE_EXPIRY_SQL
from .expiration import futures_last_trade
from .models import GatewayError
from .store import (
    EXPIRY_CONTRACT_TERMS_SQL,
    OPTION_UNDERLYING_MATCH,
    PUBLISHED_RUN_SQL,
    dump,
    now_iso,
)
from .values import (
    NEW_YORK,
    future_fields,
    greek,
    iso,
    normalized_delta,
    number,
    option_fields,
    reference_price,
    valid_number_sql,
)
from .values import option_price as premium

CL_BARRELS = float(FUTURES["CL"].multiplier)
GREEK_NAMES = ("delta", "gamma", "theta", "vega")
EXPOSURES = (
    "raw_delta",
    "barrel_delta",
    "cl_delta",
    "barrel_gamma",
    "cl_gamma",
    "theta_usd",
    "vega_usd",
)
# raw_delta counts contracts of each position's own underlying (CL or MCL): never summed across positions.
TOTALS = EXPOSURES[1:]
MONTH_CODES = "FGHJKMNQUVXZ"
UNVERIFIED_FUTURE_EXPIRY = "No verified futures expiry or last trading date"


# Exposure formulas -----------------------------------------------------------------------------
def exposure(quantity, multiplier, delta, gamma, theta, vega, cl_barrels=CL_BARRELS):
    """Signed position exposures from per-option (long) IBKR Greeks; a future is delta 1, gamma/theta/vega 0.

    raw_delta    = qty * delta                      contracts of the position's own underlying (CL or MCL)
    barrel_delta = qty * delta * multiplier          bbl
    cl_delta     = barrel_delta / 1000               CL contracts
    barrel_gamma = qty * gamma * multiplier          bbl of delta per +1 USD/bbl
    cl_gamma     = barrel_gamma / 1000               CL contracts of delta per +1 USD/bbl
    theta_usd    = qty * theta * multiplier          USD per calendar day
    vega_usd     = qty * vega * multiplier           USD per +1 vol point

    The sign comes only from quantity: never from call/put. A missing input gives a missing output.
    """

    def scaled(value, factor=1.0):
        if value is None or (factor is None):
            return None
        return (
            quantity * value * factor + 0.0
        )  # + 0.0: a short future's zero gamma is 0, not -0

    bbl = number(multiplier)
    if bbl is None or bbl <= 0:
        return dict.fromkeys(EXPOSURES)
    delta = normalized_delta(delta)
    barrel_delta = scaled(delta, bbl)
    barrel_gamma = scaled(premium(gamma), bbl)
    return dict(
        raw_delta=scaled(delta),
        barrel_delta=barrel_delta,
        cl_delta=None if barrel_delta is None else barrel_delta / cl_barrels,
        barrel_gamma=barrel_gamma,
        cl_gamma=None if barrel_gamma is None else barrel_gamma / cl_barrels,
        theta_usd=scaled(greek("theta", theta), bbl),
        vega_usd=scaled(greek("vega", vega), bbl),
    )


def option_price(row, magnifier=1.0):
    """(price, source): bid/ask midpoint, else last, else close, else IBKR model price."""
    bid, ask = premium(row.get("bid")), premium(row.get("ask"))
    if bid is not None and ask is not None and ask >= bid:
        return (bid + ask) / 2, "mid"
    for key, source in (
        ("last", "last"),
        ("close", "close"),
        ("model_opt_price", "model"),
    ):
        if (value := premium(row.get(key))) is not None:
            return (value * magnifier if source == "model" else value), source
    return None, None


def market_values(row):
    """Per-option values from an observation-like row (option_observations columns or option_fields output)."""
    row = dict(row, **{k: premium(row.get(k)) for k in ("bid", "ask", "last", "close")})
    price, price_source = option_price(row, row.get("price_magnifier", 1.0))
    iv, iv_source = canonical_iv(row)
    delta, source = canonical_greek_with_source(row, "delta")
    greeks = {
        name: canonical_greek_with_source(row, name, long_option=True)[0]
        for name in GREEK_NAMES
        if name != "delta"
    }
    return dict(
        bid=row.get("bid"),
        ask=row.get("ask"),
        last=row.get("last"),
        close=row.get("close"),
        price=price,
        price_source=price_source,
        iv=iv,
        iv_source=iv_source,
        greek_source=source,
        delta=delta,
        **greeks,
    )


def has_greeks(values):
    return values is not None and any(
        values.get(name) is not None for name in ("delta", "gamma", "theta")
    )


# Labels ------------------------------------------------------------------------------------------
def future_code(symbol, contract_month, local_symbol):
    """CLX26 from CL + 202611 (IBKR's local symbol is CLX6)."""
    month = str(contract_month or "")
    if symbol and len(month) == 6 and month.isdigit():
        return f"{symbol}{MONTH_CODES[int(month[4:]) - 1]}{month[2:4]}"
    return local_symbol


def strike_text(value):
    return f"{value:g}"


def dashed(yyyymmdd):
    text = str(yyyymmdd or "")
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}" if len(text) >= 8 else text


def today_ny(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(NEW_YORK).strftime("%Y%m%d")


def _future_cutoff(day, clock, zone):
    # The general IBKR parser also accepts a delivery month. That is not an expiry date.
    if not day or len(day) != 8 or not day.isdigit():
        return None
    try:
        return expiry_moment(
            SimpleNamespace(
                last_trade_date=day,
                last_trade_time=clock,
                time_zone=zone,
                real_expiration_date="",
            )
        )
    except (ValueError, OverflowError):
        return None


def _future_eligibility_issue(row, now):
    if row["sec_type"] != "FUT" or row["trading_class"] != row["symbol"]:
        return "Future trading class does not match the portfolio product"
    if warning := futures_multiplier_conflict(row["symbol"], row["multiplier"]):
        return warning
    cutoff = _future_cutoff(row["expiry"], row["last_trade_time"], row["time_zone"])
    if cutoff is None:
        return UNVERIFIED_FUTURE_EXPIRY
    if now >= cutoff:
        return "Future has expired"


# Positions -----------------------------------------------------------------------------------------
POSITION_SQL = (
    "SELECT p.id, p.instrument_type, p.underlying, p.future_con_id, p.option_con_id, p.quantity, p.broker, p.note, "
    "p.created_at, p.updated_at, f.sec_type AS future_type, f.trading_class AS future_class, f.symbol AS future_symbol, f.local_symbol AS future_local_symbol, "
    f"f.contract_month, f.exchange AS future_exchange, f.last_trade_time, f.time_zone, {FUTURE_EXPIRY_SQL} AS "
    "future_expiry, f.multiplier AS future_multiplier, c.id AS option_row_id, c.local_symbol AS option_local_symbol, "
    "c.trading_class, c.exchange AS option_exchange, c.expiry AS option_expiry, c.strike, c.right, "
    "c.multiplier AS option_multiplier, e.multiplier AS expiry_multiplier, f.currency AS future_currency, c.currency AS option_currency, "
    "t.multiplier AS accepted_multiplier, t.has_multiplier AS has_accepted_multiplier, "
    f"(({OPTION_UNDERLYING_MATCH}) AND p.underlying = f.symbol) AS option_underlying_verified, "
    f"CASE WHEN c.id IS NULL THEN {price_magnifier_sql('f')} ELSE {price_magnifier_sql('c')} END AS price_magnifier "
    "FROM portfolio_positions p LEFT JOIN futures_contracts f ON f.con_id = p.future_con_id "
    "LEFT JOIN option_contracts c ON c.con_id = p.option_con_id LEFT JOIN option_expiries e ON e.id = c.expiry_id "
    f"LEFT JOIN LATERAL ({EXPIRY_CONTRACT_TERMS_SQL}) t ON true "
)


def positions(db):
    return [dict(r) for r in db.execute(POSITION_SQL + "ORDER BY p.id")]


def position(db, position_id):
    row = db.execute(POSITION_SQL + "WHERE p.id = ?", (position_id,)).fetchone()
    return dict(row) if row else None


def add_position(
    db,
    instrument_type,
    quantity,
    *,
    future_con_id=None,
    option_con_id=None,
    broker=None,
    note=None,
    products=("CL", "MCL"),
    now=None,
):
    """Insert one position. The underlying future and product always come from the stored IBKR contract."""
    if instrument_type == "OPTION":
        row = db.execute(
            "SELECT c.underlying_con_id, f.symbol FROM option_contracts c JOIN futures_contracts f "
            "ON f.con_id = c.underlying_con_id WHERE c.con_id = ?",
            (option_con_id,),
        ).fetchone()
        if row is None:
            raise LookupError(
                f"Unknown option conId {option_con_id}: not in the stored IBKR option contracts"
            )
        future_con_id, symbol = row
    elif instrument_type == "FUTURE":
        row = db.execute(
            f"SELECT f.symbol, f.trading_class, f.sec_type, f.multiplier, {FUTURE_EXPIRY_SQL} AS expiry, "
            "f.last_trade_time, f.time_zone FROM futures_contracts f WHERE f.con_id = ?",
            (future_con_id,),
        ).fetchone()
        if row is None:
            raise LookupError(
                f"Unknown future conId {future_con_id}: not in the stored IBKR futures contracts"
            )
        symbol, option_con_id = row[0], None
    else:
        raise ValueError(
            f"instrument_type must be FUTURE or OPTION, not {instrument_type!r}"
        )
    if symbol not in products:
        raise ValueError(f"{symbol} is not a portfolio product ({', '.join(products)})")
    if instrument_type == "FUTURE" and (
        issue := _future_eligibility_issue(row, now or datetime.now(timezone.utc))
    ):
        raise ValueError(f"Future conId {future_con_id}: {issue}")
    _check_quantity(quantity)
    stamp = now_iso()
    return db.execute(
        "INSERT INTO portfolio_positions(instrument_type, underlying, future_con_id, option_con_id, quantity, broker, "
        "note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?) RETURNING id",
        (
            instrument_type,
            symbol,
            future_con_id,
            option_con_id,
            int(quantity),
            broker,
            note,
            stamp,
            stamp,
        ),
    ).fetchone()[0]


def update_position(db, position_id, **fields):
    """Change quantity / broker / note. The contract itself is fixed: delete and re-add to change it."""
    allowed = {k: v for k, v in fields.items() if k in ("quantity", "broker", "note")}
    if "quantity" in allowed:
        _check_quantity(allowed["quantity"])
        allowed["quantity"] = int(allowed["quantity"])
    if not allowed:
        found = db.execute(
            "SELECT 1 FROM portfolio_positions WHERE id = ?", (position_id,)
        ).fetchone()
    else:
        found = db.execute(
            f"UPDATE portfolio_positions SET {', '.join(f'{k} = ?' for k in allowed)}, updated_at = ? "
            "WHERE id = ?",
            (*allowed.values(), now_iso(), position_id),
        ).rowcount
    if not found:
        raise LookupError(f"Position {position_id} not found")


def delete_position(db, position_id):
    if not db.execute(
        "DELETE FROM portfolio_positions WHERE id = ?", (position_id,)
    ).rowcount:
        raise LookupError(f"Position {position_id} not found")


def _check_quantity(quantity):
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity == 0:
        raise ValueError("quantity must be a non-zero signed integer (+ long, - short)")


# Stored market data --------------------------------------------------------------------------------
def _available_quote(alias):
    return (
        f"r.status IN ('ok','partial') AND {PUBLISHED_RUN_SQL} "
        f"AND TRY_CAST({alias}.captured_at AS TIMESTAMPTZ) <= ? "
        "AND (r.finished_at IS NULL OR TRY_CAST(r.finished_at AS TIMESTAMPTZ) <= ?) "
    )


def _placeholders(items):
    return ",".join("?" * len(items))


def latest_option_snapshots(db, option_row_ids, *, now=None):
    """Latest stored observation WITH Greeks of each exact option contract (option_contracts.id), from a
    usable (ok/partial) collection run only, like every other reader of snapshots. Never another strike or
    expiry: a contract without one is simply absent."""
    now = now or datetime.now(timezone.utc)
    ids = sorted(set(option_row_ids))
    if not ids:
        return {}
    has = " OR ".join(
        f"{canonical_greek_sql(g, long_option=True)} IS NOT NULL"
        for g in ("delta", "gamma", "theta")
    )
    rows = db.execute(
        f"SELECT * FROM (SELECT o.*, {price_magnifier_sql()} AS price_magnifier, ROW_NUMBER() OVER (PARTITION BY o.option_contract_id "
        f"ORDER BY TRY_CAST(o.captured_at AS TIMESTAMPTZ) DESC, o.id DESC) AS rn FROM option_observations o "
        f"JOIN option_contracts c ON c.id = o.option_contract_id "
        "JOIN option_snapshot_runs r ON r.id = o.run_id "
        f"WHERE {_available_quote('o')} AND o.underlying_con_id=c.underlying_con_id AND o.status != 'failed' "
        f"AND o.option_contract_id IN ({_placeholders(ids)}) AND ({has})) WHERE rn = 1",
        [now, now, *ids],
    ).fetchall()
    out = {}
    for r in rows:
        row = dict(r)
        values = market_values(row)
        values.update(
            captured_at=row["captured_at"],
            run_id=row["run_id"],
            underlying_price=number(row["underlying_price"]),
        )
        out[row["option_contract_id"]] = values
    return out


def latest_future_quotes(db, con_ids, *, now=None):
    """Latest stored underlying quote (collection runs) per future conId: reference price and time."""
    ids = sorted(set(con_ids))
    if not ids:
        return {}
    now = now or datetime.now(timezone.utc)
    valid_price = " OR ".join(
        [
            f"({valid_number_sql('q.bid')} AND {valid_number_sql('q.ask')} AND q.ask >= q.bid)",
            *(valid_number_sql(f"q.{key}") for key in ("last", "mark_price", "close")),
        ]
    )
    rows = db.execute(
        f"SELECT * FROM (SELECT q.*, ROW_NUMBER() OVER (PARTITION BY q.future_con_id ORDER BY TRY_CAST(q.captured_at AS TIMESTAMPTZ) DESC, "
        f"q.id DESC) AS rn FROM option_underlying_quotes q JOIN option_snapshot_runs r ON r.id = q.run_id "
        f"WHERE {_available_quote('q')} AND ({valid_price}) "
        f"AND q.future_con_id IN ({_placeholders(ids)})) "
        f"WHERE rn = 1",
        [now, now, *ids],
    ).fetchall()
    out = {}
    for r in rows:
        price, source = reference_price(dict(r))
        if price is not None:
            out[r["future_con_id"]] = dict(
                price=price, price_source=source, captured_at=r["captured_at"]
            )
    return out


def live_quotes(db, con_ids, max_age_minutes, now=None):
    """Cached live values younger than ``max_age_minutes``; older entries are not live any more."""
    ids = sorted(set(con_ids))
    if not ids:
        return {}
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        f"SELECT * FROM portfolio_live_quotes WHERE con_id IN ({_placeholders(ids)}) "
        "AND TRY_CAST(captured_at AS TIMESTAMPTZ) BETWEEN ? AND ?",
        (*ids, now - timedelta(minutes=max_age_minutes), now),
    ).fetchall()
    out = {}
    for row in rows:
        values = dict(row, errors=json.loads(row["errors"] or "[]"))
        raw = json.loads(values["raw"] or "{}")
        if not isinstance(raw, dict):
            continue
        if values["sec_type"] == "FOP":
            # Use the same candidate checks as a fresh refresh. Right only selects OI/volume.
            fields = option_fields(raw, None)
            values.update(
                market_values(fields), underlying_price=fields["model_und_price"]
            )
        else:
            values["price"], values["price_source"] = reference_price(
                future_fields(raw)
            )
        out[row["con_id"]] = values
    return out


# Portfolio calculation -----------------------------------------------------------------------------
def _instrument(p):
    code = future_code(
        p["future_symbol"], p["contract_month"], p["future_local_symbol"]
    )
    if p["instrument_type"] == "FUTURE":
        return dict(
            future_code=code,
            label=f"{code} FUT",
            detail=f"expires {dashed(p['future_expiry'])}",
        )
    return dict(
        future_code=code,
        label=(
            f"{code} {strike_text(p['strike'])}{p['right']}"
            if p["option_row_id"] is not None
            else f"Option {p['option_con_id']}"
        ),
        detail=f"{p['trading_class']} · exp {dashed(p['option_expiry'])}",
    )


def _cl_exposure_supported(symbol, currency, magnifier):
    spec = FUTURES.get(symbol)
    cl = FUTURES["CL"]
    return (
        spec is not None
        and spec.quote_unit == cl.quote_unit
        and currency == cl.currency
        and magnifier == cl.price_magnifier
    )


def _multiplier(p):
    """Return a multiplier only when qualified stored terms support it."""
    if p["future_type"] != "FUT" or p["future_class"] != p["future_symbol"]:
        return None, "Future identity is unverified"
    future = p["future_multiplier"]
    if warning := futures_multiplier_conflict(p["future_symbol"], future):
        return None, warning
    if p["instrument_type"] == "FUTURE":
        if p["future_symbol"] != p["underlying"]:
            return None, "Future identity is unverified"
        if future is not None and isfinite(future) and future > 0:
            return future, None
        return None, "No verified IBKR multiplier for the future"
    if (
        not p["option_underlying_verified"]
        or p["right"] not in ("C", "P")
        or number(p["strike"]) is None
    ):
        return None, "Option underlying identity is unverified"
    mult = p["accepted_multiplier"]
    if mult is None:
        if p["has_accepted_multiplier"]:
            return (
                None,
                "Accepted option multipliers are invalid or conflicting for this expiry",
            )
        return None, "No verified IBKR multiplier on an accepted option in this expiry"
    if warning := multiplier_conflict(
        mult, futures_option_multiplier(p["future_symbol"], p["trading_class"])
    ):
        return None, warning
    for label, other in (
        ("contract", p["option_multiplier"]),
        ("expiry", p["expiry_multiplier"]),
        ("underlying future", future),
    ):
        if other is not None and (
            not isfinite(other) or other <= 0 or abs(mult - other) > 1e-9
        ):
            return (
                None,
                f"Option multiplier {mult:g} conflicts with the {label} multiplier ({other:g})",
            )
    return mult, None


def _cutoffs(p):
    future = _future_cutoff(p["future_expiry"], p["last_trade_time"], p["time_zone"])
    option = None
    if p["instrument_type"] == "OPTION":
        option = futures_last_trade(
            p["future_symbol"], p["trading_class"], p["option_expiry"]
        )
    return future, option


def evaluate(
    db,
    source="latest",
    *,
    now=None,
    live_max_age_minutes=30,
    cl_barrels=CL_BARRELS,
    include_forward=False,
):
    """Every position with its per-unit market data, contributions, and the aggregated Greeks.

    source='latest': latest stored snapshot of each exact option conId.
    source='live': the cached live IBKR values (refresh_live) younger than ``live_max_age_minutes``; an option
    without live Greeks falls back to its latest snapshot and is labelled as such.
    """
    if source not in ("latest", "live"):
        raise ValueError("source must be latest or live")
    now = now or datetime.now(timezone.utc)
    today = today_ny(now)
    rows = positions(db)
    snaps = latest_option_snapshots(
        db, [p["option_row_id"] for p in rows if p["option_row_id"]], now=now
    )
    future_ids = {p["future_con_id"] for p in rows}
    stored_futures = latest_future_quotes(db, future_ids, now=now)
    live = (
        live_quotes(
            db,
            future_ids | {p["option_con_id"] for p in rows if p["option_con_id"]},
            live_max_age_minutes,
            now,
        )
        if source == "live"
        else {}
    )
    same = {}
    for p in rows:
        same.setdefault(p["option_con_id"] or p["future_con_id"], []).append(p)
    out = []
    for p in rows:
        mult, warning = _multiplier(p)
        option = p["instrument_type"] == "OPTION"
        currency = p["option_currency"] if option else p["future_currency"]
        cl_exposure_supported = (
            _cl_exposure_supported(p["future_symbol"], currency, p["price_magnifier"])
            and currency == p["future_currency"]
        )
        future_cutoff, last_trade = _cutoffs(p)
        expired = (future_cutoff is not None and now >= future_cutoff) or (
            last_trade is not None and now >= last_trade
        )
        future_quote = live.get(p["future_con_id"]) if source == "live" else None
        if future_quote and future_quote["sec_type"] != "FUT":
            future_quote = None
        future_price = (
            dict(
                price=future_quote["price"],
                price_source=future_quote["price_source"],
                captured_at=future_quote["captured_at"],
                source="live",
            )
            if future_quote and future_quote["price"] is not None
            else (
                dict(stored_futures[p["future_con_id"]], source="snapshot")
                if p["future_con_id"] in stored_futures
                else None
            )
        )
        row = dict(
            id=p["id"],
            instrument_type=p["instrument_type"],
            underlying=p["underlying"],
            future_con_id=p["future_con_id"],
            option_con_id=p["option_con_id"],
            quantity=p["quantity"],
            broker=p["broker"],
            note=p["note"],
            created_at=p["created_at"],
            updated_at=p["updated_at"],
            right=p["right"],
            strike=p["strike"],
            trading_class=p["trading_class"],
            option_expiry=p["option_expiry"],
            future_expiry=p["future_expiry"],
            future_last_trade_time=p["last_trade_time"],
            future_time_zone=p["time_zone"],
            future_expires_at=future_cutoff.isoformat() if future_cutoff else None,
            local_symbol=p["option_local_symbol"] or p["future_local_symbol"],
            multiplier=mult,
            price_magnifier=p["price_magnifier"],
            point_value=point_value(mult, p["price_magnifier"]),
            currency=currency,
            expired=expired,
            option_last_trade_at=last_trade.isoformat() if last_trade else None,
            expires_today=(p["option_expiry"] if option else p["future_expiry"])
            == today,
            multiplier_warning=warning,
            warnings=[warning] if warning else [],
            **_instrument(p),
        )
        group = same[p["option_con_id"] or p["future_con_id"]]
        if include_forward:
            row["forward_quote"] = future_price
        row["same_contract"] = (
            dict(rows=len(group), net_quantity=sum(g["quantity"] for g in group))
            if len(group) > 1
            else None
        )
        if not option:
            values = dict(
                price=future_price and future_price["price"],
                price_source=future_price and future_price["price_source"],
                underlying_price=future_price and future_price["price"],
                delta=1.0,
                gamma=0.0,
                theta=0.0,
                vega=0.0,
                iv=None,
                bid=None,
                ask=None,
            )
            data = dict(
                source="exact",
                fallback=False,
                captured_at=future_price and future_price["captured_at"],
                price_from=future_price and future_price["source"],
            )
        else:
            cached = live.get(p["option_con_id"])
            if cached and cached["sec_type"] == "FOP" and has_greeks(cached):
                values = {
                    k: cached[k]
                    for k in (
                        "bid",
                        "ask",
                        "last",
                        "close",
                        "price",
                        "price_source",
                        "iv",
                        "iv_source",
                        "greek_source",
                        *GREEK_NAMES,
                    )
                }
                # The live cache stores IBKR computation prices in native units.
                magnifier = p["price_magnifier"]
                if values["price_source"] == "model":
                    values["price"] *= magnifier
                cached_underlying = cached["underlying_price"]
                values["underlying_price"] = (
                    future_price["price"]
                    if future_price and future_price["source"] == "live"
                    else cached_underlying * magnifier
                    if cached_underlying is not None
                    else None
                )
                data = dict(
                    source="live", fallback=False, captured_at=cached["captured_at"]
                )
            elif p["option_row_id"] in snaps:
                values = dict(snaps[p["option_row_id"]])
                data = dict(
                    source="snapshot",
                    fallback=source == "live",
                    captured_at=values.pop("captured_at"),
                    run_id=values.pop("run_id"),
                )
                if source == "live":
                    reason = (cached or {}).get("errors") or []
                    data["fallback_reason"] = "; ".join(
                        e.get("message", "") for e in reason
                    )[:300] or (
                        "no live Greeks returned"
                        if cached
                        else "not in the last live refresh"
                    )
            else:
                values = dict(
                    price=None,
                    iv=None,
                    underlying_price=future_price and future_price["price"],
                    **{g: None for g in GREEK_NAMES},
                )
                data = dict(source="none", fallback=False, captured_at=None)
        row.update(values=values, data=data)
        missing = [g for g in GREEK_NAMES if values.get(g) is None]
        row["missing"] = missing
        if option and last_trade is None:
            row["warnings"].append("Option last trading time is unverified")
            row["status"] = "unverified_expiration"
            row["exposure"] = dict.fromkeys(EXPOSURES)
        elif expired:
            row["status"] = "expired"
            row["exposure"] = dict.fromkeys(EXPOSURES)
        elif future_cutoff is None:
            row["detail"] = "Expiry date unverified"
            row["warnings"].append(UNVERIFIED_FUTURE_EXPIRY)
            row["status"] = "unverified_expiration"
            row["exposure"] = dict.fromkeys(EXPOSURES)
        elif not cl_exposure_supported:
            row["status"] = "unsupported_exposure_units"
            row["exposure"] = dict.fromkeys(EXPOSURES)
            row["warnings"].append("CL-equivalent exposure requires USD per barrel")
        elif mult is None:
            row["status"] = "partial"
            row["exposure"] = dict.fromkeys(EXPOSURES)
        else:
            row["status"] = (
                "no_data"
                if data["source"] == "none"
                else "partial"
                if missing
                else "ok"
            )
            row["exposure"] = exposure(
                p["quantity"],
                mult,
                values.get("delta"),
                values.get("gamma"),
                values.get("theta"),
                values.get("vega"),
                cl_barrels,
            )
        out.append(row)
    return dict(
        source=source,
        as_of=now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        today=dashed(today),
        cl_equivalent_barrels=cl_barrels,
        positions=out,
        **summarize(out, source),
        units=UNITS,
    )


UNITS = dict(
    raw_delta="contracts of the position's own underlying (CL or MCL)",
    barrel_delta="bbl",
    cl_delta="CL contracts (1 CL = 1,000 bbl; 1 MCL = 0.1 CL)",
    barrel_gamma="bbl of delta per +1 USD/bbl",
    cl_gamma="CL contracts of delta per +1 USD/bbl",
    theta_usd="USD per calendar day",
    vega_usd="USD per +1 vol point",
    option_greeks="IBKR per ONE long option: delta in futures contracts, gamma per +1 USD/bbl, theta USD/bbl per "
    "calendar day, vega USD/bbl per vol point; multiplier applied once",
)


def summarize(rows, source):
    return dict(
        totals=_totals(rows),
        breakdown=_breakdown(rows),
        quality=_quality(rows, source),
    )


def _totals(rows):
    """Sums of the non-expired positions that have the value; ``missing`` counts the ones without it."""
    active = [r for r in rows if not r["expired"]]
    totals = {}
    missing = {}
    for key in TOTALS:
        values = [r["exposure"][key] for r in active if r["exposure"][key] is not None]
        totals[key] = sum(values) if values or not active else None
        missing[key] = len(active) - len(values)
    totals["missing"] = missing
    totals["positions"] = len(active)
    return totals


def _breakdown(rows):
    kinds = {
        "futures": lambda r: r["instrument_type"] == "FUTURE",
        "calls": lambda r: r["right"] == "C",
        "puts": lambda r: r["right"] == "P",
    }
    by_kind = [
        dict(key=k, **_totals([r for r in rows if test(r)]))
        for k, test in kinds.items()
    ]
    by_future = {}
    for r in rows:
        by_future.setdefault(r["future_con_id"], []).append(r)
    futures = sorted(
        by_future.values(),
        key=lambda g: (g[0]["future_expiry"] or "", g[0]["underlying"]),
    )
    return dict(
        by_kind=by_kind + [dict(key="total", **_totals(rows))],
        by_future=[
            dict(
                future_con_id=g[0]["future_con_id"],
                future_code=g[0]["future_code"],
                underlying=g[0]["underlying"],
                future_expiry=g[0]["future_expiry"],
                expired=all(r["expired"] for r in g),
                **_totals(g),
            )
            for g in futures
        ],
    )


def _quality(rows, source):
    active = [r for r in rows if not r["expired"]]
    options = [r for r in active if r["instrument_type"] == "OPTION"]
    times = sorted(
        {r["data"]["captured_at"] for r in options if r["data"]["source"] == "snapshot"}
    )
    live_times = sorted(
        {r["data"]["captured_at"] for r in options if r["data"]["source"] == "live"}
    )
    return dict(
        source=source,
        positions=len(rows),
        active=len(active),
        expired=len(rows) - len(active),
        futures=len(active) - len(options),
        options=len(options),
        live=sum(r["data"]["source"] == "live" for r in options),
        snapshot=sum(
            r["data"]["source"] == "snapshot" and not r["data"]["fallback"]
            for r in options
        ),
        fallback=sum(r["data"]["fallback"] for r in options),
        no_data=sum(r["data"]["source"] == "none" for r in options),
        partial=sum(r["status"] not in ("ok", "no_data") for r in active),
        complete=bool(active) and all(r["status"] == "ok" for r in active),
        snapshot_times=times,
        mixed_snapshot_times=len(times) > 1,
        oldest=times[0] if times else None,
        newest=times[-1] if times else None,
        live_at=live_times[-1] if live_times else None,
    )


# Live IBKR --------------------------------------------------------------------------------------------
def gateway_settings(config):
    """The configured IBKR session with the portfolio's own client id and fail-fast attempts."""
    portfolio = config.get("portfolio", {})
    settings = dict(config["ibkr"])
    for key in (
        "client_id",
        "connect_attempts",
        "request_attempts",
        "connect_timeout_seconds",
        "request_timeout_seconds",
    ):
        if key in portfolio:
            settings[key] = portfolio[key]
    return settings


def refresh_live(store, config, gateway_factory, *, now=None):
    """Request current market data for the held contracts only (non-expired options + their futures), store
    it in portfolio_live_quotes, and always cancel the subscriptions (IbkrGateway.snapshot). ``store``: the
    OptionsStore; no database lock is held while IBKR is queried."""
    portfolio = config.get("portfolio", {})
    now = now or datetime.now(timezone.utc)
    with store.read() as db:
        stored = positions(db)
    held = []
    for p in stored:
        future_cutoff, cutoff = _cutoffs(p)
        if future_cutoff is None or now >= future_cutoff:
            continue
        if p["instrument_type"] == "OPTION" and (cutoff is None or now >= cutoff):
            continue
        held.append(p)
    options = {p["option_con_id"]: p for p in held if p["option_con_id"]}
    futures = {p["future_con_id"]: p for p in held}
    exchanges = {
        **{
            c: p["future_exchange"] or FUTURES["CL"].exchange
            for c, p in futures.items()
        },
        **{
            c: p["option_exchange"] or FUTURES["CL"].exchange
            for c, p in options.items()
        },
    }
    summary = dict(
        status="ok",
        requested=len(exchanges),
        options=len(options),
        futures=len(futures),
        received_greeks=0,
        errors=[],
        refreshed_at=None,
    )
    # The cache holds only the latest refresh: a failed or partial refresh must never leave older rows that
    # would still read as LIVE (they fall back to labelled snapshots instead).
    with store.write() as db:
        db.execute("DELETE FROM portfolio_live_quotes")
    if not exchanges:
        summary["status"] = "empty"
        return summary
    gateway = gateway_factory(gateway_settings(config))
    wait = portfolio.get("wait", {})
    wait = dict(
        min_wait=wait.get("min_wait_seconds", 2),
        quiet=wait.get("quiet_seconds", 1.5),
        timeout=wait.get("timeout_seconds", 10),
    )
    try:
        gateway.connect()
        resolved = gateway.qualify(exchanges)
        for con_id in sorted(set(exchanges) - set(resolved)):
            summary["errors"].append(
                dict(
                    con_id=con_id,
                    message="IBKR did not resolve this conId (expired or "
                    "no longer listed?)",
                )
            )
        results = {}
        batch = int(config.get("collection", {}).get("batch_size", 80))
        for start in range(0, len(resolved), batch):
            results.update(
                gateway.snapshot(
                    resolved[start : start + batch],
                    portfolio.get("generic_ticks", ""),
                    wait,
                )
            )
    except GatewayError as exc:
        summary.update(status="failed", error=str(exc))
        return summary
    finally:
        gateway.close()
    captured = now_iso()
    rows = []
    for con_id, result in results.items():
        raw = result.raw or {}
        errors = [
            dict(code=e.get("code"), message=str(e.get("message", "")))
            for e in result.errors
        ]
        if con_id in options:
            fields = option_fields(raw, options[con_id]["right"])
            values = market_values(fields)
            values["underlying_price"] = fields.get("model_und_price")
            sec_type = "FOP"
            summary["received_greeks"] += has_greeks(values)
        else:
            quote = future_fields(raw)
            price, source = reference_price(quote)
            values = dict(
                bid=quote["bid"],
                ask=quote["ask"],
                last=quote["last"],
                close=quote["close"],
                price=price,
                price_source=source,
                underlying_price=price,
            )
            sec_type = "FUT"
        rows.append(
            (
                con_id,
                sec_type,
                iso(result.captured_at) if result.captured_at else captured,
                raw.get("marketDataType"),
                values.get("bid"),
                values.get("ask"),
                values.get("last"),
                values.get("close"),
                values.get("price"),
                values.get("price_source"),
                values.get("underlying_price"),
                values.get("iv"),
                values.get("iv_source"),
                *(values.get(g) for g in GREEK_NAMES),
                values.get("greek_source"),
                dump(errors),
                dump(raw),
            )
        )
        for e in errors:
            summary["errors"].append(
                dict(con_id=con_id, code=e["code"], message=e["message"])
            )
    with store.write() as db:
        db.executemany(
            "INSERT OR REPLACE INTO portfolio_live_quotes(con_id, sec_type, captured_at, market_data_type, "
            "bid, ask, last, close, price, price_source, underlying_price, iv, iv_source, delta, gamma, "
            "theta, vega, greek_source, errors, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    summary["refreshed_at"] = captured
    if summary["received_greeks"] < len(options) or summary["errors"]:
        summary["status"] = "partial"
    return summary


# Contract selectors -----------------------------------------------------------------------------------
def futures_catalog(db, product, *, now=None):
    """Stored futures of a product (CL / MCL), nearest first, unexpired, with their listed option expiries."""
    now = now or datetime.now(timezone.utc)
    today = today_ny(now)
    rows = db.execute(
        f"SELECT f.con_id, f.symbol, f.trading_class, f.sec_type, f.local_symbol, f.contract_month, {FUTURE_EXPIRY_SQL} AS expiry, f.multiplier, "
        "f.last_trade_time, f.time_zone, "
        "(SELECT COUNT(*) FROM option_expiries e WHERE e.underlying_con_id = f.con_id AND e.expiry >= ?) AS option_expiries "
        "FROM futures_contracts f "
        "WHERE f.symbol = ? AND f.trading_class = ? "
        "ORDER BY expiry, f.con_id",
        (today, product, product),
    ).fetchall()
    active = []
    for r in rows:
        row = dict(r)
        if _future_eligibility_issue(row, now):
            continue
        for key in ("trading_class", "sec_type", "last_trade_time", "time_zone"):
            del row[key]
        row["code"] = future_code(
            row["symbol"], row["contract_month"], row["local_symbol"]
        )
        active.append(row)
    return active


def expiries_catalog(db, future_con_id, *, now=None):
    """Unexpired option expiries (every trading class) of one stored future."""
    now = now or datetime.now(timezone.utc)
    today = today_ny(now)
    rows = db.execute(
        "SELECT e.id, e.trading_class, e.expiry, f.symbol, COALESCE(e.multiplier, f.multiplier) AS multiplier, "
        "COUNT(c.id) AS contracts FROM option_expiries e JOIN futures_contracts f ON f.con_id = e.underlying_con_id "
        "LEFT JOIN option_contracts c ON c.expiry_id = e.id WHERE e.underlying_con_id = ? AND e.expiry >= ? "
        "GROUP BY e.id, e.trading_class, e.expiry, f.symbol, e.multiplier, f.multiplier ORDER BY e.expiry, e.trading_class",
        (future_con_id, today),
    ).fetchall()
    return [
        dict(r)
        for r in rows
        if (cutoff := futures_last_trade(r["symbol"], r["trading_class"], r["expiry"]))
        is not None
        and now < cutoff
        and not multiplier_conflict(
            r["multiplier"], futures_option_multiplier(r["symbol"], r["trading_class"])
        )
    ]


def strikes_catalog(db, expiry_id, right):
    """Real option contracts (conIds) of one expiry and right, with the latest stored delta when there is one."""
    rows = db.execute(
        "SELECT id, con_id, local_symbol, strike, multiplier, symbol, trading_class FROM option_contracts "
        'WHERE expiry_id = ? AND "right" = ? '
        "ORDER BY strike",
        (expiry_id, right),
    ).fetchall()
    qualified = [
        r
        for r in rows
        if not multiplier_conflict(
            r["multiplier"], futures_option_multiplier(r["symbol"], r["trading_class"])
        )
    ]
    snaps = latest_option_snapshots(db, [r["id"] for r in qualified])
    return [
        dict(
            con_id=r["con_id"],
            local_symbol=r["local_symbol"],
            strike=r["strike"],
            delta=(snaps.get(r["id"]) or {}).get("delta"),
        )
        for r in qualified
    ]
