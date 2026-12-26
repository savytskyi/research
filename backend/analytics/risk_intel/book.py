"""The risk book: the manual CL/MCL portfolio (options/portfolio.py) plus the model inputs needed to reprice it.

Positions, quantities, IBKR Greeks and CL-equivalent exposures come from
``options.portfolio.evaluate``. The risk book checks reviewed
contract sizes again before using those inputs for stress tests. It also attaches:

* the current futures price of the position's own underlying (latest stored quote, or the cached live quote when
  ``source=live``; the option snapshot's underlying price only as a labelled fallback);
* time to expiry at the configured cut-off, and the implied volatility used for repricing:
  1. Black-76 IV of the option's own bid/ask midpoint, solved at the futures price and time of that same snapshot
     (so the model reproduces the observed mid exactly);
  2. else IBKR's canonical IV for that exact conId (labelled);
  3. else none: the position is **unpriced**, listed with the reason, and excluded from scenario totals.
* Black-76 Greeks from the same pricer, for a model-vs-IBKR cross-check.

Expired positions and positions with unverified expiry, unverified multiplier or unusable model inputs are excluded.
"""

import math
from datetime import date, datetime, timezone

from backend.markets.instruments import (
    FUTURES,
    futures_multiplier_conflict,
    futures_option_multiplier,
    multiplier_conflict,
)
from backend.markets.options import portfolio
from backend.markets.options.rates import rate_at
from backend.markets.options.values import trading_date

from . import pricing

CL_BARRELS = portfolio.CL_BARRELS
SESSION_ROLLOVER_HOUR = FUTURES["CL"].rollover_hour_et


def _moment(stamp):
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _age_hours(stamp, now):
    moment = _moment(stamp)
    return None if moment is None else round((now - moment).total_seconds() / 3600.0, 2)


def sessions_behind(stamp, now):
    """CME settlement sessions between the trading date of ``stamp`` and the current one (18:00 ET rollover,
    excluding weekends and CME exchange holidays)."""
    moment = _moment(stamp)
    if moment is None:
        return None
    from backend.markets.pricing import cme_calendar

    day = date.fromisoformat(trading_date(moment, SESSION_ROLLOVER_HOUR))
    end = date.fromisoformat(trading_date(now, SESSION_ROLLOVER_HOUR))
    return cme_calendar.sessions_between(day, end)


def _rate(provider, now):
    if provider is None:
        return dict(rate=0.0, source="none", as_of=None, fallback=True)
    try:
        snapshot = getattr(provider, "snapshot", None)
        quote = rate_at(snapshot() if snapshot else provider, now, 0.25)
    except Exception as error:  # documented fallback, never a silent zero
        return dict(
            rate=0.0, source=f"unavailable ({error})", as_of=None, fallback=True
        )
    return dict(
        rate=quote.rate, source=quote.source, as_of=quote.as_of, fallback=quote.fallback
    )


def _iv(row, values, data, forward_snapshot, expiry, discounting, rate):
    """(decimal IV, source, note). Mid-implied first, then IBKR canonical IV for this conId, else None."""
    price, kind = values.get("price"), values.get("price_source")
    captured = data.get("captured_at")
    if kind == "mid" and price is not None and forward_snapshot and captured:
        at = _moment(captured)
        if at and expiry and expiry > at:
            iv = pricing.implied_vol(
                price,
                forward_snapshot,
                row["strike"],
                pricing.years_between(at, expiry),
                row["right"],
                discounting,
                rate,
            )
            if iv is not None:
                return iv, "black76_mid", None
    if values.get("iv") is not None and values["iv"] > 0:
        note = (
            None
            if kind == "mid"
            else f"option price is {kind or 'missing'}, not a two-sided quote"
        )
        return float(values["iv"]), f"ibkr_{values.get('iv_source') or 'iv'}", note
    return (
        None,
        None,
        "no two-sided quote to imply volatility from and no IBKR implied volatility for this conId",
    )


def evaluate(db, options_config, risk_config, source, now):
    """Load portfolio rows and the exact underlying quotes used to evaluate them."""
    settings = options_config.get("portfolio", {})
    return portfolio.evaluate(
        db,
        source,
        now=now,
        live_max_age_minutes=risk_config["portfolio"].get(
            "live_max_age_minutes", settings.get("live_max_age_minutes", 30)
        ),
        cl_barrels=float(settings.get("cl_equivalent_barrels", CL_BARRELS)),
        include_forward=True,
    )


def reprice(evaluated, options_config, risk_config, now, rates):
    """Attach model inputs after releasing the options reader."""
    discounting = options_config.get("volatility", {}).get(
        "discounting", "premium_paid_upfront"
    )
    cl_barrels = evaluated["cl_equivalent_barrels"]
    stale_sessions = risk_config["portfolio"].get("stale_after_sessions", 1)
    floor = risk_config["pricing"].get("min_vol", 0.03)
    bump = risk_config["pricing"].get("delta_bump", 0.05)
    rate = None
    out, checked = [], []
    for r in evaluated["positions"]:
        option = r["instrument_type"] == "OPTION"
        warning = (
            multiplier_conflict(
                r["multiplier"],
                futures_option_multiplier(r["underlying"], r["trading_class"]),
            )
            if option
            else futures_multiplier_conflict(r["underlying"], r["multiplier"])
        )
        if warning:
            r = dict(
                r,
                multiplier=None,
                multiplier_warning=warning,
                warnings=[*r["warnings"], warning],
                exposure=dict.fromkeys(portfolio.EXPOSURES),
                status="expired" if r["expired"] else "partial",
            )
        expiry = _moment(
            r["option_last_trade_at"] if option else r["future_expires_at"]
        )
        unresolved_future = _moment(r["future_expires_at"]) is None and not r["expired"]
        if unresolved_future:
            warning = portfolio.UNVERIFIED_FUTURE_EXPIRY
            r = dict(
                r,
                warnings=list(dict.fromkeys([*r["warnings"], warning])),
                exposure=dict.fromkeys(portfolio.EXPOSURES),
                status="unverified_expiration",
            )
        checked.append(r)
        values, data = r["values"], r["data"]
        quote = r["forward_quote"]
        forward, forward_from, forward_at = (
            (quote["price"], quote["source"], quote["captured_at"])
            if quote
            else (
                values.get("underlying_price"),
                "option_snapshot"
                if values.get("underlying_price") is not None
                else None,
                data.get("captured_at"),
            )
        )
        years = pricing.years_between(now, expiry) if expiry else None
        item = dict(
            id=r["id"],
            label=r["label"],
            detail=r["detail"],
            instrument_type=r["instrument_type"],
            underlying=r["underlying"],
            future_code=r["future_code"],
            future_con_id=r["future_con_id"],
            option_con_id=r["option_con_id"],
            right=r["right"],
            strike=r["strike"],
            quantity=r["quantity"],
            multiplier=r["multiplier"],
            cl_per_contract=None
            if not r["multiplier"] or r["status"] == "unsupported_exposure_units"
            else r["multiplier"] / cl_barrels,
            expiry=portfolio.dashed(
                r["option_expiry"] if option else r["future_expiry"]
            ),
            future_expiry=portfolio.dashed(r["future_expiry"]),
            expires_at=expiry.isoformat() if expiry else None,
            dte=None if years is None else round(years * 365.0, 2),
            expired=r["expired"],
            expires_today=r["expires_today"],
            broker=r["broker"],
            status=r["status"],
            exposure=r["exposure"],
            ibkr=dict(
                {g: values.get(g) for g in portfolio.GREEK_NAMES},
                greek_source=values.get("greek_source"),
            ),
            market=dict(
                price=values.get("price"),
                price_source=values.get("price_source"),
                bid=values.get("bid"),
                ask=values.get("ask"),
                iv=values.get("iv"),
                iv_source=values.get("iv_source"),
            ),
            data=dict(
                data,
                age_hours=_age_hours(data.get("captured_at"), now),
                sessions_behind=sessions_behind(data.get("captured_at"), now),
            ),
            warnings=list(r["warnings"]),
            forward=forward,
            forward_source=forward_from,
            forward_age_hours=_age_hours(forward_at, now),
            forward_sessions_behind=sessions_behind(forward_at, now),
            priced=False,
            unpriced_reason=None,
            model=None,
        )
        item["stale"] = any(
            n is not None and n > stale_sessions
            for n in (item["data"]["sessions_behind"], item["forward_sessions_behind"])
        )
        if forward_from == "option_snapshot":
            item["warnings"].append(
                "no stored futures quote: using the option snapshot's underlying price"
            )
        if item["expired"]:
            item["unpriced_reason"] = "expired: excluded from every total"
        elif unresolved_future:
            item["unpriced_reason"] = portfolio.UNVERIFIED_FUTURE_EXPIRY
        elif r["multiplier"] is None or r["multiplier_warning"]:
            item["unpriced_reason"] = (
                r["multiplier_warning"] or "No verified multiplier"
            )
        elif r["status"] == "unsupported_exposure_units":
            item["unpriced_reason"] = "CL scenarios require USD per barrel"
        elif not option:
            # A future's scenario P/L is qty * price change * multiplier: it needs no price level, so a future
            # without a stored quote (e.g. MCL, whose chain is not collected) is still valued, never given a borrowed price.
            if forward is None:
                item["warnings"].append(
                    "no stored price for this future: scenario P/L uses only the price change"
                )
            item.update(
                priced=True,
                model=dict(
                    iv=None,
                    iv_source=None,
                    years=years,
                    value=forward,
                    greeks=dict(delta=1.0, gamma=0.0, theta=0.0, vega=0.0),
                ),
            )
        elif years is None:
            item["unpriced_reason"] = "no usable option expiration"
        elif forward is None:
            item["unpriced_reason"] = "no futures price for the underlying"
        elif forward <= 0 or (r["strike"] is not None and r["strike"] <= 0):
            item["unpriced_reason"] = (
                "Black–76 requires a strictly positive futures price and strike"
            )
        else:
            if rate is None:
                rate = _rate(rates, now)
            iv, iv_source, note = _iv(
                r,
                values,
                data,
                values.get("underlying_price"),
                expiry,
                discounting,
                rate["rate"],
            )
            if note:
                item["warnings"].append(note)
            if iv is None:
                item["unpriced_reason"] = note
            else:
                if iv < floor:
                    item["warnings"].append(f"model IV floored at {floor * 100:g}%")
                greeks = pricing.model_greeks(
                    forward,
                    r["strike"],
                    years,
                    max(iv, floor),
                    r["right"],
                    discounting,
                    rate["rate"],
                    bump,
                )
                if greeks is None:
                    item["unpriced_reason"] = "Black-76 inputs unusable"
                else:
                    value = greeks.pop("value")
                    item.update(
                        priced=True,
                        model=dict(
                            iv=iv,
                            iv_source=iv_source,
                            years=years,
                            value=value,
                            greeks=greeks,
                        ),
                    )
                    if years > 0:
                        sd = iv * math.sqrt(years)
                        item["moneyness_pct"] = (r["strike"] / forward - 1.0) * 100.0
                        item["sigma_distance"] = (
                            math.log(r["strike"] / forward) / sd if sd > 0 else None
                        )
                    ibkr_delta = values.get("delta")
                    if ibkr_delta is not None:
                        item["model"]["delta_vs_ibkr"] = greeks["delta"] - ibkr_delta
        if item["priced"]:
            mult, q = r["multiplier"], r["quantity"]
            g = item["model"]["greeks"]
            item["model"].update(
                value_usd=q * item["model"]["value"] * mult if option else None,
                mark_usd=q * values["price"] * mult
                if option and values.get("price") is not None
                else None,
                exposure=dict(
                    cl_delta=q * g["delta"] * mult / cl_barrels,
                    cl_gamma=q * g["gamma"] * mult / cl_barrels,
                    barrel_delta=q * g["delta"] * mult,
                    barrel_gamma=q * g["gamma"] * mult,
                    theta_usd=None if g["theta"] is None else q * g["theta"] * mult,
                    vega_usd=None if g["vega"] is None else q * g["vega"] * mult,
                ),
            )
            if (
                item["model"]["value_usd"] is not None
                and item["model"]["mark_usd"] is not None
            ):
                item["model"]["model_minus_mark_usd"] = (
                    item["model"]["value_usd"] - item["model"]["mark_usd"]
                )
        out.append(item)
    active = [p for p in out if not p["expired"]]
    summary = portfolio.summarize(checked, evaluated["source"])
    quality = dict(
        summary["quality"],
        priced=sum(p["priced"] for p in active),
        unpriced=[
            dict(id=p["id"], label=p["label"], reason=p["unpriced_reason"])
            for p in active
            if not p["priced"]
        ],
        stale=[
            dict(
                id=p["id"],
                label=p["label"],
                age_hours=p["data"]["age_hours"],
                sessions_behind=p["data"]["sessions_behind"],
            )
            for p in active
            if p["stale"]
        ],
        stale_after_sessions=stale_sessions,
    )
    quality["exposure_complete"] = summary["quality"]["complete"]
    quality["complete"] = bool(active) and not quality["unpriced"]
    return dict(
        source=evaluated["source"],
        as_of=evaluated["as_of"],
        today=evaluated["today"],
        positions=out,
        totals=summary["totals"],
        breakdown=summary["breakdown"],
        units=evaluated["units"],
        quality=quality,
        rate=rate or dict(rate=0.0, source="not_required", as_of=None, fallback=False),
        discounting=discounting,
        expiry_cutoff="Last trading time by contract",
        cl_equivalent_barrels=cl_barrels,
        vol_floor=floor,
        delta_bump=bump,
        now=now,
    )


def priced(book):
    return [p for p in book["positions"] if p["priced"] and not p["expired"]]
