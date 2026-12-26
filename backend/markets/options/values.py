"""IBKR sentinel handling and snapshot field extraction.

NULL means IBKR did not provide a value; 0 is only stored when IBKR reported 0.
"""

import math
from datetime import date, timezone

from backend.markets.pricing import cme_calendar

NEW_YORK = cme_calendar.NEW_YORK
# TWS API "unset" markers (Double.MAX_VALUE, Integer.MAX_VALUE, Long.MAX_VALUE).
UNSET_VALUES = {1.7976931348623157e308, float(2**31 - 1), float(2**63 - 1)}
# tickOptionComputation: -1 = impliedVol/optPrice/pvDividend/undPrice unavailable,
# -2 = delta/gamma/vega/theta unavailable. ib_async only maps some of them to None.
GREEK_SENTINELS = {
    "impliedVol": -1.0,
    "optPrice": -1.0,
    "pvDividend": -1.0,
    "undPrice": -1.0,
    "delta": -2.0,
    "gamma": -2.0,
    "vega": -2.0,
    "theta": -2.0,
}
GREEK_FIELDS = (
    "impliedVol",
    "delta",
    "gamma",
    "vega",
    "theta",
    "optPrice",
    "pvDividend",
    "undPrice",
)
GREEK_COLUMNS = {
    "impliedVol": "iv",
    "delta": "delta",
    "gamma": "gamma",
    "vega": "vega",
    "theta": "theta",
    "optPrice": "opt_price",
    "pvDividend": "pv_dividend",
    "undPrice": "und_price",
}
COMPUTATIONS = {
    "model": "modelGreeks",
    "bid": "bidGreeks",
    "ask": "askGreeks",
    "last": "lastGreeks",
}
OPTION_PRICE_FIELDS = {
    "bid": "bid",
    "ask": "ask",
    "last": "last",
    "close": "close",
    "open": "open",
    "high": "high",
    "low": "low",
    "mark_price": "markPrice",
}
SIZE_FIELDS = {
    "bid_size": "bidSize",
    "ask_size": "askSize",
    "last_size": "lastSize",
    "volume": "volume",
    "avg_volume": "avVolume",
}
COMPLETENESS_GROUPS = ("bid_ask", "iv", "greeks", "open_interest", "volume")


def number(value):
    """Plain float, or None for missing/NaN/infinite/TWS-unset values. Zero is preserved."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result) or result in UNSET_VALUES:
        return None
    return result


def valid_number_sql(column):
    """SQL twin of number for stored numeric columns."""
    unset = ", ".join(map(str, sorted(UNSET_VALUES)))
    return f"(isfinite({column}) AND {column} NOT IN ({unset}))"


def option_price(value):
    """Option premium: IBKR uses -1 for "no price". Real option premiums are never negative."""
    result = number(value)
    return None if result is not None and result < 0 else result


def size(value):
    """Sizes/volume/OI: negative values are IBKR "unavailable" markers; 0 is a real zero."""
    result = number(value)
    return None if result is not None and result < 0 else result


def normalized_delta(value):
    """Delta of one option per unit of its underlying, inclusive of zero and both endpoints."""
    result = number(value)
    return result if result is not None and -1 <= result <= 1 else None


def greek(field, value):
    if field in ("vega", "optPrice"):
        return option_price(value)
    if field == "delta":
        return normalized_delta(value)
    result = number(value)
    return None if result is not None and result == GREEK_SENTINELS[field] else result


def greeks(prefix, computation):
    computation = computation or {}
    return {
        f"{prefix}_{GREEK_COLUMNS[field]}": greek(field, computation.get(field))
        for field in GREEK_FIELDS
    }


def trading_date(captured_at, rollover_hour=None):
    """Exchange-local calendar label, or CME energy trade date when a rollover is configured."""
    day = (
        cme_calendar.exchange_date(captured_at)
        if rollover_hour is None
        else cme_calendar.trading_date(captured_at, rollover_hour)
    )
    return day.isoformat()


def oi_trading_date(trading_date_iso):
    """Session whose open interest a snapshot of ``trading_date_iso`` carries: the CME session before it.

    IBKR option OI (generic tick 101) is the exchange's figure for the prior settled session. Stored snapshots show
    it changing only overnight (already new at 05:17 and 07:15 ET, then identical through 14:45 ET), never within a
    trading date. CME holidays (pricing/cme_calendar.py) have no settlement and publish no new OI, so they are
    skipped: a snapshot of the day after Thanksgiving carries Wednesday's OI, one of the Tuesday after MLK Day
    Friday's. Trades of a holiday's abbreviated session count toward the next trading date's OI."""
    return cme_calendar.previous_session(
        date.fromisoformat(str(trading_date_iso)[:10])
    ).isoformat()


def iso(moment):
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
        if moment
        else None
    )


def empty_quote(raw, side):
    """IBKR "no quote" on one side: price -1 with size 0 (ib_async's default emptyPrice/emptySize)."""
    price, quantity = number(raw.get(side)), number(raw.get(side + "Size"))
    return price == -1 and quantity in (0, None)


def option_fields(raw, right):
    """Map one raw ticker dictionary (see ibkr.ticker_dict) to observation columns."""
    row = {
        column: option_price(raw.get(key))
        for column, key in OPTION_PRICE_FIELDS.items()
    }
    row.update({column: size(raw.get(key)) for column, key in SIZE_FIELDS.items()})
    for side in (
        "bid",
        "ask",
    ):  # the 0 size of an empty quote is part of the sentinel, not a real size
        if row[side] is None:
            row[side + "_size"] = None
    row["call_open_interest"] = size(raw.get("callOpenInterest"))
    row["put_open_interest"] = size(raw.get("putOpenInterest"))
    row["call_volume"] = size(raw.get("callVolume"))
    row["put_volume"] = size(raw.get("putVolume"))
    # IBKR sends option OI as tick 27 (call) or 28 (put) according to the option's right.
    row["open_interest"] = (
        row["call_open_interest"] if right == "C" else row["put_open_interest"]
    )
    row["option_volume"] = row["call_volume"] if right == "C" else row["put_volume"]
    row["implied_volatility"] = number(raw.get("impliedVolatility"))
    row["hist_volatility"] = number(raw.get("histVolatility"))
    for prefix, key in COMPUTATIONS.items():
        row.update(greeks(prefix, raw.get(key)))
    row["midpoint"] = (
        (row["bid"] + row["ask"]) / 2
        if row["bid"] is not None and row["ask"] is not None
        else None
    )
    row["market_data_type"] = raw.get("marketDataType")
    return row


# Raw ticker keys option_fields maps to observation columns (with GREEK_FIELDS inside COMPUTATIONS).
PARSED_KEYS = (
    frozenset(OPTION_PRICE_FIELDS.values())
    | frozenset(SIZE_FIELDS.values())
    | {
        "callOpenInterest",
        "putOpenInterest",
        "callVolume",
        "putVolume",
        "impliedVolatility",
        "histVolatility",
        "marketDataType",
    }
)


def residual_raw(raw):
    """The part of a raw ticker that option_fields does not store in columns (tick time, minTick, prevBid,
    exchanges, Greek tickAttrib, ...). Rejected option computation values also stay in raw for diagnostics."""
    out = {}
    for key, value in (raw or {}).items():
        if key in PARSED_KEYS:
            continue
        if key in COMPUTATIONS.values() and isinstance(value, dict):
            value = {
                k: v
                for k, v in value.items()
                if k not in GREEK_FIELDS or (v is not None and greek(k, v) is None)
            }
            if not value:
                continue
        out[key] = value
    return out


def future_fields(raw):
    """Futures prices may legitimately be negative (CLK20); only unset markers and the -1/0 empty-quote
    pair are NULL."""
    row = {
        key: number(raw.get(field))
        for key, field in (
            ("bid", "bid"),
            ("ask", "ask"),
            ("last", "last"),
            ("close", "close"),
            ("mark_price", "markPrice"),
        )
    }
    row.update(
        {
            key: size(raw.get(field))
            for key, field in (
                ("bid_size", "bidSize"),
                ("ask_size", "askSize"),
                ("volume", "volume"),
                ("open_interest", "futuresOpenInterest"),
            )
        }
    )
    for side in ("bid", "ask"):
        if empty_quote(raw, side):
            row[side] = row[side + "_size"] = None
    row["market_data_type"] = raw.get("marketDataType")
    return row


def reference_price(quote):
    """Underlying price used for the snapshot: midpoint, else last, else close; source is recorded."""
    if not quote:
        return None, None
    quote = {
        key: number(quote.get(key))
        for key in ("bid", "ask", "last", "mark_price", "close")
    }
    if (
        quote.get("bid") is not None
        and quote.get("ask") is not None
        and quote["ask"] >= quote["bid"]
    ):
        return (quote["bid"] + quote["ask"]) / 2, "midpoint"
    for key in ("last", "mark_price", "close"):
        if quote.get(key) is not None:
            return quote[key], key
    return None, None


def coverage(row):
    any_iv = any(
        row.get(k) is not None
        for k in ("model_iv", "bid_iv", "ask_iv", "last_iv", "implied_volatility")
    )
    greeks_ok = any(
        all(
            greek(g, row.get(f"{p}_{g}")) is not None
            for g in ("delta", "gamma", "theta", "vega")
        )
        for p in COMPUTATIONS
    )
    delta_ok = normalized_delta(row.get("model_delta")) is not None or all(
        normalized_delta(row.get(f"{side}_delta")) is not None
        for side in ("bid", "ask")
    )
    return {
        "bid_ask": row.get("bid") is not None and row.get("ask") is not None,
        "iv": any_iv,
        "greeks": greeks_ok and delta_ok,
        "open_interest": row.get("open_interest") is not None,
        "volume": row.get("volume") is not None or row.get("option_volume") is not None,
    }


def completeness(row):
    """complete = every group present; partial = at least one market value; failed = nothing."""
    groups = coverage(row)
    missing = [g for g in COMPLETENESS_GROUPS if not groups[g]]
    if not missing:
        return "complete", missing
    market_keys = [k for k in row if k not in ("market_data_type", "midpoint")]
    return (
        "partial" if any(row.get(k) is not None for k in market_keys) else "failed"
    ), missing
