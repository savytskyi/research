"""Wire format between the IBKR collector host and the dashboard host.

A batch is ``{"schema": 1, "origin": "<collector host>", "rows": [{"kind", "key", "data"}, ...]}``. Schema 2 adds the
listed futures-curve kinds (``futures_run``, ``futures_curve``); the options kinds keep their schema-1 fields, and a
client sends them as schema-1 batches so an older dashboard keeps accepting them. Every row
carries natural keys only (IBKR conIds, run symbol + start time, the collector's quote/event id scoped to its
run); local row ids of either database never cross hosts. ``event_key`` is derived from ``data`` the same way on
both sides: the client deduplicates its outbox by it and the server rejects a row whose key does not match.
"""

import hashlib
import json

WIRE_SCHEMA = 1  # what this client sends for the options kinds
CURVE_WIRE_SCHEMA = 2  # what this client sends for the futures-curve kinds
SUPPORTED_SCHEMAS = (1, 2)  # what this server accepts
CURVE_VERSIONS = (
    1,
)  # futures_curve.curve_version: the snapshot format (pricing/contracts.py) it carries
CURVE_VERSION = 1

# Wire schema 1: the exact ``data`` fields per kind, frozen. It does NOT follow the local table columns, so the two
# machines may run different commits: a column added to these tables later is neither sent by a client nor
# required by a server until a new wire schema adds it (the server then accepts both). Every field is optional
# except the keys in ``REQUIRED``; an absent field is left unchanged on update and takes the column default on
# insert. Changing this list, the kinds or the keys means a new WIRE_SCHEMA.
_SEEN = ("first_seen_at", "last_seen_at")
_QUOTE = (
    "bid",
    "ask",
    "last",
    "close",
    "mark_price",
    "bid_size",
    "ask_size",
    "volume",
    "open_interest",
)
_GREEKS = tuple(
    f"{source}_{name}"
    for source in ("model", "bid", "ask", "last")
    for name in (
        "iv",
        "delta",
        "gamma",
        "vega",
        "theta",
        "opt_price",
        "pv_dividend",
        "und_price",
    )
)
FIELDS = {
    "future": (
        "con_id",
        "symbol",
        "local_symbol",
        "exchange",
        "currency",
        "sec_type",
        "contract_month",
        "last_trade_date",
        "real_expiration_date",
        "last_trade_time",
        "time_zone",
        "multiplier",
        "trading_class",
        "details",
    )
    + _SEEN,
    "option_expiry": (
        "underlying_con_id",
        "trading_class",
        "expiry",
        "exchange",
        "multiplier",
        "declared_strike_count",
    )
    + _SEEN,
    "option_contract": (
        "con_id",
        "underlying_con_id",
        "symbol",
        "local_symbol",
        "trading_class",
        "exchange",
        "currency",
        "expiry",
        "strike",
        "right",
        "multiplier",
        "underlying_month",
        "last_trade_time",
        "time_zone",
        "details",
    )
    + _SEEN,
    "run": (
        "symbol",
        "exchange",
        "started_at",
        "finished_at",
        "trading_date",
        "status",
        "account_mode",
        "market_data_type",
        "config",
        "selected_futures",
        "futures_count",
        "expiries_count",
        "strike_universe_count",
        "contracts_discovered",
        "contracts_qualified",
        "contracts_requested",
        "complete_count",
        "partial_count",
        "failed_count",
        "bid_ask_coverage",
        "iv_coverage",
        "greeks_coverage",
        "oi_coverage",
        "volume_coverage",
        "error",
    ),
    "underlying_quote": (
        "run_key",
        "source_id",
        "future_con_id",
        "captured_at",
        "market_data_type",
    )
    + _QUOTE
    + ("raw",),
    "observation": (
        "run_key",
        "option_con_id",
        "underlying_quote_source_id",
        "captured_at",
        "trading_date",
        "underlying_con_id",
        "underlying_price",
        "underlying_price_source",
        "status",
        "missing",
        "error_codes",
        "error_message",
        "attempts",
        "market_data_type",
        "last_tick_at",
        "bid",
        "ask",
        "last",
        "close",
        "open",
        "high",
        "low",
        "mark_price",
        "midpoint",
        "bid_size",
        "ask_size",
        "last_size",
        "volume",
        "avg_volume",
        "option_volume",
        "call_volume",
        "put_volume",
        "open_interest",
        "call_open_interest",
        "put_open_interest",
        "implied_volatility",
        "hist_volatility",
    )
    + _GREEKS
    + ("raw",),
    "run_event": (
        "run_key",
        "source_id",
        "recorded_at",
        "stage",
        "level",
        "con_id",
        "code",
        "message",
        "context",
    ),
    "run_complete": (
        "run_key",
        "status",
        "finished_at",
        "observations",
        "underlying_quotes",
        "run_events",
    ),
}
REQUIRED = {
    "future": ("con_id",),
    "option_expiry": ("underlying_con_id", "trading_class", "expiry"),
    "option_contract": (
        "con_id",
        "underlying_con_id",
        "trading_class",
        "expiry",
        "strike",
        "right",
    ),
    "run": ("symbol", "started_at"),
    "underlying_quote": ("run_key", "source_id", "future_con_id"),
    "observation": ("run_key", "option_con_id"),
    "run_event": ("run_key", "source_id"),
    "run_complete": (
        "run_key",
        "status",
        "observations",
        "underlying_quotes",
        "run_events",
    ),
}

# Wire schema 2: listed futures curves (pricing/curve_sync.py). Self-contained records, no references to other rows.
#   futures_run    one collector run of ``sync_options.py --job futures`` (its health summary, also when nothing was
#                  retained: market closed, not entitled), keyed by source + started_at
#   futures_curve  one retained, content-addressed curve snapshot (canonical JSON in ``snapshot``), keyed by its
#                  sha256; the header fields repeat the snapshot's own values so the server can check them
CURVE_FIELDS = {
    "futures_run": (
        "source",
        "started_at",
        "finished_at",
        "status",
        "account_mode",
        "summary",
    ),
    "futures_curve": (
        "curve_version",
        "source",
        "sha256",
        "captured_at",
        "price_type",
        "trading_date",
        "observed_at",
        "method",
        "quality",
        "snapshot",
    ),
}
CURVE_REQUIRED = {
    "futures_run": ("source", "started_at", "status"),
    "futures_curve": (
        "curve_version",
        "source",
        "sha256",
        "captured_at",
        "price_type",
        "trading_date",
        "observed_at",
        "method",
        "quality",
        "snapshot",
    ),
}
SCHEMA_FIELDS = {1: FIELDS, 2: {**FIELDS, **CURVE_FIELDS}}
SCHEMA_REQUIRED = {1: REQUIRED, 2: {**REQUIRED, **CURVE_REQUIRED}}

# Dependency order: a row only references rows of earlier kinds (the client queues and uploads in this order).
KINDS = (
    "future",
    "option_expiry",
    "option_contract",
    "run",
    "underlying_quote",
    "observation",
    "run_event",
    "run_complete",
)
CURVE_KINDS = ("futures_run", "futures_curve")


def schema_of(kind):
    """The wire schema a client sends ``kind`` with (the lowest that defines it)."""
    return CURVE_WIRE_SCHEMA if kind in CURVE_KINDS else WIRE_SCHEMA


# Bookkeeping fields excluded from the outbox content hash: an identity seen again by a later run only moves
# last_seen_at, which the server derives from that run's observations and quotes, so it is not re-sent each run.
SEEN = ("first_seen_at", "last_seen_at")
UNHASHED = {"future": SEEN, "option_expiry": SEEN, "option_contract": SEEN}


def run_key(symbol, started_at):
    return f"{symbol}|{started_at}"


def event_key(kind, data):
    if kind == "future":
        return f"future:{data['con_id']}"
    if kind == "option_expiry":
        return f"option_expiry:{data['underlying_con_id']}:{data['trading_class']}:{data['expiry']}"
    if kind == "option_contract":
        return f"option_contract:{data['con_id']}"
    if kind == "run":
        return f"run:{run_key(data['symbol'], data['started_at'])}"
    if kind == "underlying_quote":
        return f"underlying_quote:{data['run_key']}:{data['source_id']}"
    if kind == "observation":
        return f"observation:{data['run_key']}:{data['option_con_id']}"
    if kind == "run_event":
        return f"run_event:{data['run_key']}:{data['source_id']}"
    if kind == "run_complete":
        return f"run_complete:{data['run_key']}"
    if kind == "futures_run":
        return f"futures_run:{data['source']}:{data['started_at']}"
    if kind == "futures_curve":
        return f"futures_curve:{data['source']}:{data['sha256']}"
    raise ValueError(f"unknown row kind: {kind}")


def project(kind, data):
    """Only the wire fields of a row (local-only columns of a newer collector are never sent)."""
    row = {
        name: data[name]
        for name in SCHEMA_FIELDS[schema_of(kind)][kind]
        if name in data
    }
    if (
        kind in ("future", "option_contract")
        and (observed := data.get("metadata_observed_at")) is not None
    ):
        row["last_seen_at"] = observed.isoformat()
    return row


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def content_hash(kind, data):
    skip = UNHASHED.get(kind, ())
    return hashlib.sha256(
        canonical({k: v for k, v in data.items() if k not in skip}).encode()
    ).hexdigest()
