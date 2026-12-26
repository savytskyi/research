"""IBKR listed futures -> canonical contract snapshots for pricing/contracts.py.

This adapter feeds the single contract pipeline; it has no curve or spread logic of its own.

  discover  reqContractDetails per configured root (CL, MCL, HO, RB, BZ) through the existing
            options.ibkr.IbkrGateway session handling. Identities are upserted into the shared
            IBKR ``futures_contracts`` table that the options collector also uses.
  reuse     a future the options collector quoted within ``reuse_option_quotes_seconds`` is
            taken from ``option_underlying_quotes`` instead of being requested again.
  quote     one market-data batch for the remaining contracts.
  retain    a live snapshot (intraday store) and the prior session's settlement curve taken
            from IBKR's ``close`` field (daily store, the basis of every statistic).

Missing entitlement for one product (IBKR 354/10089/...) leaves only that product's slots
unpriced with quote_status ``not_entitled``; every other product continues.

Canonical contract row (snapshot ``contracts[]``):
  product (root), exchange, contract_id (CLX26), local_symbol (CLX6), con_id, rank (1 = M1),
  delivery_month, expiration_date, expires_at, identity_source, unit, price, price_at,
  price_source (mid|last), quote_status, bid, ask, mid, last, close (prior settlement),
  volume, open_interest, bid_size, ask_size, market_data_type, origin
"""

from datetime import datetime, time, timedelta, timezone
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common.common import atomic_write_json
from backend.common.redaction import redact_sensitive_text
from backend.markets.ibkr_specs import future_request
from backend.markets.instruments import (
    FUTURES,
    NYMEX_ENERGY_CLOSE,
    futures_multiplier_conflict,
)
from backend.markets.options.discovery import future_expiry as last_trade_day
from backend.markets.options.models import GatewayError
from backend.markets.options.values import NEW_YORK, future_fields, iso

from . import cme_calendar
from .cme_calendar import SESSION_ROLLOVER_HOUR, globex_open as globex_open
from .contracts import (
    MONTH_CODES,
    PRODUCTS,
    daily,
    entitled,
    readable_envelopes,
    record_collector_health,
    retain,
    snapshot_provenance,
    source_config,
    store_directory,
    timestamp,
    validate_snapshot,
)

log = logging.getLogger("pricing.ibkr")
SOURCE_TYPE = "ibkr"
NOT_ENTITLED = {354, 10089, 10090, 10091, 10168, 10186}
COMPETING_SESSION = {10197}
# CL/HO/RB/BZ daily settlement window closes at 14:30 New York time.
# Between settlement and the 18:00 ET Globex open IBKR's close field may already show the
# new settlement or still the previous one: closes captured then are not attributed.
AMBIGUOUS_CLOSE_HOURS = range(14, 18)
# Globex energy halt on abbreviated exchange-holiday sessions (New York).
DEFAULT_WAIT = dict(min_wait_seconds=3, quiet_seconds=2, timeout_seconds=15)
BACKFILL_STATE = "state/contract_prices_backfill.json"
BACKFILL_LOOKBACK = timedelta(days=3)
# Market-data lines per request batch. IBKR accounts start at 100 simultaneous lines; the options collector holds none
# while this job runs (ibkr_sync.py runs them one after the other), so 40 leaves room for TWS's own windows.
DEFAULT_MAX_LINES = 40
# --if-due cadence: every 15 minutes while CME Globex trades, every 3 hours while it is closed (weekend, holidays,
# the daily break), which still picks up the settlement once the close field moves.
DEFAULT_SCHEDULE = dict(open_interval_minutes=15, closed_interval_minutes=180)
PROVENANCE = {
    "live": dict(method="futures_quote", quality="live"),
    "settlement": dict(method="futures_close", quality="settlement"),
    "backfill": dict(method="options_underlying_close", quality="derived_settlement"),
}


def ibkr_source(root):
    """(source config, primary?) of the configured IBKR source, or (None, False)."""
    config = source_config(root)
    source = next((s for s in config["sources"] if s.get("type") == SOURCE_TYPE), None)
    return source, bool(source and config.get("primary_source") == source["id"])


# Identity -----------------------------------------------------------------------------------
def contract_code(product, contract_month):
    """CLX26 from CL + 202611 (IBKR's own localSymbol is CLX6)."""
    text = str(contract_month or "")[:6]
    if len(text) != 6 or not text.isdigit() or not 1 <= int(text[4:]) <= 12:
        raise ValueError(f"IBKR contract month unavailable: {contract_month!r}")
    return f"{product}{MONTH_CODES[int(text[4:]) - 1]}{text[2:4]}"


def expiry_moment(future):
    """Last-trade moment in UTC from IBKR's last trade date, last trade time and time zone.

    Without a time the contract trades through its last trading day (end of day, New York)."""
    day = last_trade_day(future)
    clock = str(future.last_trade_time or "").strip()
    try:
        zone_name = {"CST": "America/Chicago", "EST": "America/New_York"}.get(
            future.time_zone, future.time_zone
        )
        zone = ZoneInfo(zone_name) if zone_name else NEW_YORK
    except (KeyError, ValueError):
        zone = NEW_YORK
    if len(clock) >= 5 and ":" in clock:
        hour, minute, *rest = (int(part) for part in clock.split(":"))
        moment = datetime.combine(day, time(hour, minute, rest[0] if rest else 0), zone)
    else:
        moment = datetime.combine(day + timedelta(days=1), time(0), NEW_YORK)
    return moment.astimezone(timezone.utc)


def identity(future, product):
    spec = FUTURES[product]
    # Preserve the unit spelling in existing grain futures snapshots.
    unit = spec.quote_unit.replace("US cents/", "US¢/")
    expires = expiry_moment(future)
    multiplier = (
        float(future.multiplier) if future.multiplier not in (None, "") else None
    )
    delivery = str(future.contract_month)[:6]
    expiry_day = last_trade_day(future)
    return dict(
        product=product,
        exchange=spec.exchange,
        contract_id=contract_code(product, future.contract_month),
        local_symbol=future.local_symbol,
        con_id=future.con_id,
        delivery_month=f"{delivery[:4]}-{delivery[4:]}",
        expiration_date=expiry_day.isoformat(),
        expires_at=iso(expires),
        unit=unit,
        multiplier=multiplier,
        identity_source=f"IBKR contract details: conId {future.con_id}, {future.local_symbol}, last trade "
        f"{expiry_day:%Y%m%d} {future.last_trade_time or ''} {future.time_zone or ''}".strip()
        + (
            f", real expiration {future.real_expiration_date}"
            if future.real_expiration_date
            and future.real_expiration_date != f"{expiry_day:%Y%m%d}"
            else ""
        ),
    )


def matches_futures_spec(future, spec):
    if spec.get("trading_class") and future.trading_class != spec["trading_class"]:
        return False
    if futures_multiplier_conflict(future.symbol, future.multiplier):
        return False
    size = spec.get("multiplier")
    if spec.get("history_only"):
        if (future.symbol, future.exchange, future.currency) != (
            spec["symbol"],
            spec["exchange"],
            spec["currency"],
        ):
            return False
        if future.multiplier in (None, "") or future.con_id <= 0:
            return False
        delivery = str(future.contract_month or "")[:6]
        last_trade = str(future.last_trade_date or "").strip()[:8]
        if (
            len(delivery) != 6
            or not delivery.isdigit()
            or not 1 <= int(delivery[4:]) <= 12
        ):
            return False
        # The real expiration can follow the last trading day. Require the actual day for new roots.
        if len(last_trade) != 8 or not last_trade.isdigit():
            return False
    return (
        size is None
        or future.multiplier in (None, "")
        or float(future.multiplier) == float(size)
    )


def select(futures, spec, at):
    """First ``months`` listed contracts still trading at ``at``, ordered by delivery month.

    A contract leaves the curve at its actual last-trade moment, not at the start of its
    expiry date: until then it is M1. Synthetic continuous symbols are never used."""
    unique = {}
    for future in futures:
        if not matches_futures_spec(future, spec):
            continue
        try:
            if expiry_moment(future) > at and len(str(future.contract_month)) >= 6:
                unique.setdefault(future.con_id, future)
        except ValueError:
            continue
    ordered = sorted(
        unique.values(),
        key=lambda f: (str(f.contract_month)[:6], expiry_moment(f), f.con_id),
    )
    return ordered[: spec.get("months") or None]


# Quotes -------------------------------------------------------------------------------------
def classify(quote, errors, settings):
    """(price, price_source, quote_status). Prices come only from current two-sided markets
    unless ``allow_last_fallback``; a prior close is never presented as a current price."""
    codes = {e.get("code") for e in errors or []}
    if codes & NOT_ENTITLED:
        return None, None, "not_entitled"
    if codes & COMPETING_SESSION:
        return None, None, "competing_session"
    kind = quote.get("market_data_type")
    if kind in (3, 4):
        return None, None, "delayed"
    if kind == 2:
        return None, None, "frozen"
    bid, ask = quote.get("bid"), quote.get("ask")
    status = "no_quote"
    if bid is not None and ask is not None:
        mid = (bid + ask) / 2
        limit = settings.get("max_relative_spread", 0.02)
        if ask < bid:
            status = "crossed"
        elif mid and (ask - bid) / abs(mid) > limit:
            status = "wide"
        else:
            return mid, "mid", "two_sided"
    if settings.get("allow_last_fallback") and quote.get("last") is not None:
        return quote["last"], "last", "last_only"
    if status == "no_quote" and codes:
        status = "error"
    return None, None, status


def quote_row(ident, quote, captured_at, errors, origin, settings):
    quote = quote or {}
    price, source, status = classify(quote, errors, settings)
    bid, ask = quote.get("bid"), quote.get("ask")
    row = {k: v for k, v in ident.items()}
    row.update(
        price=price,
        price_at=iso(captured_at),
        price_source=source,
        quote_status=status,
        bid=bid,
        ask=ask,
        mid=(bid + ask) / 2
        if bid is not None and ask is not None and ask >= bid
        else None,
        last=quote.get("last"),
        close=quote.get("close"),
        volume=quote.get("volume"),
        open_interest=quote.get("open_interest"),
        bid_size=quote.get("bid_size"),
        ask_size=quote.get("ask_size"),
        market_data_type=quote.get("market_data_type"),
        origin=origin,
    )
    if errors:
        row["errors"] = sorted(
            {f"{e.get('code')}: {e.get('message', '')}"[:200] for e in errors}
        )
    return row


def fresh_option_quotes(db, con_ids, now, max_age_seconds):
    """Latest two-sided underlying quote per future already stored by the options collector."""
    if not con_ids or not max_age_seconds or max_age_seconds <= 0:
        return {}
    cutoff = iso(now - timedelta(seconds=max_age_seconds))
    marks = ",".join("?" * len(con_ids))
    rows = db.execute(
        f"SELECT * FROM option_underlying_quotes WHERE future_con_id IN ({marks}) AND captured_at >= ? "
        f"AND captured_at <= ? ORDER BY captured_at DESC, id DESC",
        (*con_ids, cutoff, iso(now)),
    ).fetchall()
    result = {}
    for row in rows:
        row = dict(row)
        if (
            row["future_con_id"] not in result
            and row["bid"] is not None
            and row["ask"] is not None
        ):
            result[row["future_con_id"]] = row
    return result


def reuse_window(source, wait, skew):
    """Reuse age limit, capped so a reused leg stays within the spread tolerance of a leg requested in the
    same run: fresh quotes arrive up to the snapshot timeout after the request."""
    limit = max(0.0, float(skew) - float(wait["timeout_seconds"]))
    return min(float(source.get("reuse_option_quotes_seconds", limit)), limit)


def reuse_skipped(db, con_ids, now, window):
    """Why nothing was reused: no options-collector quote for these futures, or how old the newest one was."""
    marks = ",".join("?" * len(con_ids))
    newest = (
        db.execute(
            f"SELECT MAX(captured_at) FROM option_underlying_quotes WHERE future_con_id IN ({marks}) "
            f"AND bid IS NOT NULL AND ask IS NOT NULL AND captured_at <= ?",
            (*con_ids, iso(now)),
        ).fetchone()[0]
        if con_ids
        else None
    )
    if newest is None:
        return "No two-sided options-collector quote for these futures"
    return f"Newest options-collector quote was {(now - timestamp(newest)).total_seconds():.0f} s old (limit {window:.0f} s)"


# Snapshots ----------------------------------------------------------------------------------
def rank_rows(rows):
    ordered = sorted(rows, key=lambda r: r["delivery_month"])
    for number, row in enumerate(ordered, 1):
        row["rank"] = number
    return ordered


def product_status(rows, failure=None):
    if failure:
        return dict(status="failed", reason=failure, requested=0, priced=0)
    priced = sum(r["price"] is not None for r in rows)
    statuses = sorted({r["quote_status"] for r in rows if r["price"] is None})
    status = (
        "ok"
        if rows and priced == len(rows)
        else "partial"
        if priced
        else "not_entitled"
        if statuses == ["not_entitled"]
        else "unavailable"
    )
    return dict(
        status=status,
        requested=len(rows),
        priced=priced,
        reason=None
        if status == "ok"
        else "Unpriced contracts: " + ", ".join(statuses)
        if statuses
        else "No contracts",
    )


def live_snapshot(source_id, rows_by_product, statuses, observed_at):
    contracts, fronts = [], {}
    for product, rows in rows_by_product.items():
        ordered = rank_rows(rows)
        if ordered:
            fronts[product] = ordered[0]["delivery_month"]
        contracts += ordered
    return dict(
        source=source_id,
        observed_at=iso(observed_at),
        trading_date=session_date(observed_at),
        price_type="live",
        price_field="mark",
        delay_seconds=0,
        front_months=fronts,
        contracts=contracts,
        indicators=[],
        products=statuses,
        provenance=PROVENANCE["live"],
        quote_basis="Midpoint of a two-sided IBKR quote within the relative-spread limit; close is the prior "
        "session settlement and is never used as the current price.",
    )


def session_date(at):
    """CME trading date of a live quote: 18:00 New York rolls to the next day, and weekends and exchange
    holidays roll to the next session (a holiday's abbreviated trading counts toward the next date)."""
    return cme_calendar.trading_date(at, SESSION_ROLLOVER_HOUR).isoformat()


def previous_session(day):
    """Prior settlement session: skips weekends and CME exchange holidays. An unchanged curve is
    still skipped as a guard for an unscheduled closure."""
    return cme_calendar.previous_session(day)


def settlement_snapshot(live, known, captured_at, limits):
    """Prior-session settlement curve from the close field of one live capture.

    ``known`` maps product -> identity rows from the shared contract table, so a contract that
    expired at the end of that session keeps its front slot (unpriced) instead of silently
    promoting M2. Returns (snapshot or None, reason)."""
    local = captured_at.astimezone(NEW_YORK)
    if local.hour in AMBIGUOUS_CLOSE_HOURS:
        return (
            None,
            "Close captured between settlement and the evening session is not attributed",
        )
    session = previous_session(daily(live["trading_date"]))
    settled_at = datetime.combine(session, NYMEX_ENERGY_CLOSE, NEW_YORK).astimezone(
        timezone.utc
    )
    contracts, fronts = [], {}
    for product in sorted({r["product"] for r in live["contracts"]}):
        rows = {
            r["contract_id"]: r for r in live["contracts"] if r["product"] == product
        }
        if not any(r.get("close") is not None for r in rows.values()):
            continue  # no entitlement or no data: the product is absent, not zero
        for ident in known.get(product, []):
            if (
                ident["contract_id"] not in rows
                and session.isoformat() <= ident["expiration_date"]
                and timestamp(ident["expires_at"]) <= captured_at
            ):
                rows[ident["contract_id"]] = dict(ident, close=None)
        ordered = sorted(rows.values(), key=lambda r: r["delivery_month"])[
            : limits.get(product) or None
        ]
        settled = []
        for row in ordered:
            item = {
                k: row[k]
                for k in (
                    "product",
                    "exchange",
                    "contract_id",
                    "local_symbol",
                    "con_id",
                    "delivery_month",
                    "expiration_date",
                    "expires_at",
                    "identity_source",
                    "unit",
                    "multiplier",
                )
                if k in row
            }
            item.update(
                price=row.get("close"),
                price_at=iso(settled_at),
                close=row.get("close"),
                quote_status="settlement",
                origin="ibkr_close",
            )
            settled.append(item)
        if settled:
            fronts[product] = rank_rows(settled)[0]["delivery_month"]
            contracts += settled
    if not contracts:
        return None, "No prior settlements reported"
    return dict(
        source=live["source"],
        observed_at=iso(settled_at),
        trading_date=session.isoformat(),
        price_type="settlement",
        price_field="settlement",
        settlement_status="final",
        delay_seconds=0,
        front_months=fronts,
        contracts=contracts,
        indicators=[],
        provenance=PROVENANCE["settlement"],
        settlement_basis="IBKR close field: the prior session settlement reported per listed contract",
    ), None


def previous_settlement(root, source_id, before):
    latest = None
    paths = store_directory(root, source_id).glob("*.json")
    for _, envelope in readable_envelopes(root, paths):
        snapshot = envelope["snapshot"]
        if (
            snapshot["price_type"] == "settlement"
            and snapshot["trading_date"] < before
            and (latest is None or snapshot["trading_date"] > latest["trading_date"])
        ):
            latest = snapshot
    return latest


def retained_session(root, source_id, trading_date, method="futures_close"):
    """The latest captured retained settlement curve of one session and collection method, or None. Only the same
    method merges: a derived backfill never copies direct settlements into itself, nor the reverse."""
    latest = None
    paths = store_directory(root, source_id).glob("*.json")
    for _, envelope in readable_envelopes(root, paths):
        snapshot = envelope["snapshot"]
        key = (envelope["capturedAt"], envelope["sha256"])
        if (
            snapshot["price_type"] == "settlement"
            and snapshot["trading_date"] == trading_date
            and snapshot_provenance(snapshot)[0] == method
            and (latest is None or key > latest[0])
        ):
            latest = (key, snapshot)
    return latest[1] if latest else None


def keep_retained(settled, retained):
    """A later capture of the same session replaces the earlier one in presentation (same observed_at), so a
    degraded capture (product not entitled this time, a missing close) must not drop settlements already
    retained: unpriced contracts and absent products keep their retained values."""
    if not retained:
        return settled
    before = {r["contract_id"]: r for r in retained["contracts"]}
    products = {r["product"] for r in settled["contracts"]}
    rows = []
    for row in settled["contracts"]:
        previous = before.get(row["contract_id"])
        if row["price"] is None and previous and previous["price"] is not None:
            row = dict(row, price=previous["price"], close=previous["price"])
        rows.append(row)
    rows += [r for r in retained["contracts"] if r["product"] not in products]
    fronts = {
        **{p: m for p, m in retained["front_months"].items() if p not in products},
        **settled["front_months"],
    }
    return dict(settled, contracts=rows, front_months=fronts)


def unchanged(snapshot, previous):
    """Holiday guard: identical prices for every shared priced contract means no new settlement."""
    if not previous:
        return False
    before = {
        r["contract_id"]: r["price"]
        for r in previous["contracts"]
        if r["price"] is not None
    }
    shared = [
        (r["price"], before[r["contract_id"]])
        for r in snapshot["contracts"]
        if r["price"] is not None and r["contract_id"] in before
    ]
    return len(shared) >= 2 and all(a == b for a, b in shared)


# Collection ---------------------------------------------------------------------------------
def collect(gateway, store, options_config, source, root, *, clock=None, dry_run=False):
    """Discover, reuse/quote, validate and retain. Never raises for gateway or product failures."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    root = Path(root)
    started = clock()
    summary = dict(
        job="futures",
        source=source["id"],
        started_at=iso(started),
        dry_run=dry_run,
        status="running",
        products={},
        reused=0,
        requested=0,
        written=0,
    )
    products = {
        p: spec
        for p, spec in source["products"].items()
        if not spec.get("history_only") and spec.get("enabled", True)
    }
    selected, rows_by_product = {}, {}
    try:
        gateway.connect()
        summary["account_mode"] = gateway.account_mode
        for product, spec in products.items():
            try:
                listed = gateway.futures(spec)
                chosen = select(listed, spec, started)
                if not chosen:
                    raise GatewayError(
                        f"No unexpired {spec['symbol']} futures listed on {spec['exchange']}"
                    )
                selected[product] = chosen
            except (GatewayError, ValueError) as exc:
                summary["products"][product] = product_status(
                    [], redact_sensitive_text(exc)
                )
        summary["contracts"] = {
            p: [f.local_symbol for f in fs] for p, fs in selected.items()
        }
        if dry_run:
            summary["status"] = "dry_run"
            return summary
        for futures in selected.values():
            store.upsert_futures(futures, iso(clock()))
        needed = [f.con_id for fs in selected.values() for f in fs]
        # Judged at request time: discovery of several roots can take longer than the reuse window.
        wait = {**DEFAULT_WAIT, **source.get("wait", {})}
        window = reuse_window(
            source, wait, source_config(root).get("max_quote_skew_seconds", 60)
        )
        now = clock()
        with (
            store.read() as db
        ):  # the options collector's underlying quotes (backend.markets.options.duckdb)
            reused = fresh_option_quotes(db, needed, now, window)
            request = [c for c in needed if c not in reused]
            summary.update(
                reused=len(reused), requested=len(request), reuse_window_seconds=window
            )
            if not reused:
                summary["reuse_skipped"] = reuse_skipped(db, needed, now, window)
        ticks = source.get(
            "generic_ticks",
            options_config.get("collection", {}).get("future_generic_ticks", "588"),
        )
        lines = max(1, int(source.get("max_market_data_lines", DEFAULT_MAX_LINES)))
        results = {}
        for start in range(
            0, len(request), lines
        ):  # pacing: never more than ``lines`` subscriptions at once
            results.update(
                gateway.snapshot(
                    request[start : start + lines],
                    ticks,
                    dict(
                        min_wait=wait["min_wait_seconds"],
                        quiet=wait["quiet_seconds"],
                        timeout=wait["timeout_seconds"],
                    ),
                )
            )
        summary["request_batches"] = -(-len(request) // lines)
        for error in gateway.drain_session_errors():
            log.warning(
                "IBKR session message %s: %s", error.get("code"), error.get("message")
            )
    except GatewayError as exc:
        summary.update(status="failed", error=redact_sensitive_text(exc))
        return finish(root, source, summary, clock)
    finally:
        gateway.close()
    observed = started
    for product, futures in selected.items():
        rows = []
        for future in futures:
            ident = identity(future, product)
            if future.con_id in reused:
                stored = reused[future.con_id]
                at = timestamp(stored["captured_at"])
                rows.append(
                    quote_row(ident, stored, at, [], "ibkr_options_underlying", source)
                )
            else:
                result = results.get(future.con_id)
                at = result.captured_at if result and result.captured_at else clock()
                rows.append(
                    quote_row(
                        ident,
                        future_fields(result.raw or {}) if result else {},
                        at,
                        result.errors
                        if result
                        else [{"code": None, "message": "no market data returned"}],
                        "ibkr_futures",
                        source,
                    )
                )
            observed = max(observed, at)
        rows_by_product[product] = rows
        summary["products"][product] = product_status(rows)
    if not any(
        r["price"] is not None or r.get("close") is not None
        for rows in rows_by_product.values()
        for r in rows
    ):
        summary.update(
            status="no_quotes",
            error="No prices or settlements returned for any product",
        )
        return finish(root, source, summary, clock)
    live = live_snapshot(source["id"], rows_by_product, summary["products"], observed)
    try:
        if not globex_open(observed):
            summary["live_skipped"] = "CME Globex closed: quotes are not current prices"
        elif any(r["price"] is not None for r in live["contracts"]):
            validate_snapshot(live, source["id"], clock() + timedelta(seconds=1))
            summary["written"] += retain(root, source["id"], live, intraday=True)
            summary["live_trading_date"] = live["trading_date"]
        known = {
            p: [identity(f, p) for f in store_futures(store, products[p])]
            for p in rows_by_product
        }
        limits = {p: spec.get("months") for p, spec in products.items()}
        settled, reason = settlement_snapshot(live, known, observed, limits)
        if settled and unchanged(
            settled, previous_settlement(root, source["id"], settled["trading_date"])
        ):
            settled, reason = (
                None,
                "Closes unchanged from the previous retained session (holiday or no new settlement)",
            )
        if settled:
            settled = keep_retained(
                settled, retained_session(root, source["id"], settled["trading_date"])
            )
            validate_snapshot(settled, source["id"], clock() + timedelta(seconds=1))
            summary["written"] += retain(root, source["id"], settled)
            summary["settlement_date"] = settled["trading_date"]
        else:
            summary["settlement_skipped"] = reason
    except ValueError as exc:
        summary.update(
            status="failed", error=f"Snapshot rejected: {redact_sensitive_text(exc)}"
        )
        return finish(root, source, summary, clock)
    summary["curve"] = [
        dict(
            rank=r["rank"],
            contract=r["contract_id"],
            local=r["local_symbol"],
            bid=r["bid"],
            ask=r["ask"],
            price=r["price"],
            close=r["close"],
            status=r["quote_status"],
            origin=r["origin"],
        )
        for r in live["contracts"]
    ]
    summary["status"] = (
        "market_closed"
        if summary.get("live_skipped")
        else "ok"
        if all(s["status"] == "ok" for s in summary["products"].values())
        else "partial"
    )
    return finish(root, source, summary, clock)


def backfill_option_closes(store, source, root, *, clock=None, full=False):
    """Prior-session settlement curves from closes the options collector already retained.

    ``option_underlying_quotes`` keeps IBKR's close field (the prior session settlement) for every
    future the options collector quoted. Each capture becomes at most one settlement curve through
    the same ``settlement_snapshot`` rules as a live run (session attribution, ambiguous-hour skip,
    unchanged-curve guard, retained-session merge, validation). Known listed contracts that the
    options collector did not quote stay as unpriced slots up to the farthest quoted month, so a
    missing front is never promoted. No live/intraday snapshot is written: these are historical.

    Incremental: ``state/contract_prices_backfill.json`` keeps the newest capture processed, and a run reads
    captures from BACKFILL_LOOKBACK before it, so runs imported late from the collector host
    are still picked up. Reprocessing is idempotent. ``full=True`` rereads everything."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    root = Path(root)
    products = {
        p: spec
        for p, spec in source["products"].items()
        if not spec.get("history_only") and spec.get("enabled", True)
    }
    summary = dict(
        job="futures-backfill",
        source=source["id"],
        started_at=iso(clock()),
        captures=0,
        written=0,
        sessions=[],
        skipped={},
        status="running",
    )
    known = {
        p: [identity(f, p) for f in store_futures(store, spec)]
        for p, spec in products.items()
    }
    by_con = {
        ident["con_id"]: (p, ident) for p, idents in known.items() for ident in idents
    }
    limits = {p: spec.get("months") for p, spec in products.items()}
    state_path = root / BACKFILL_STATE
    try:
        watermark = (
            None if full else json.loads(state_path.read_text()).get("newest_capture")
        )
    except (FileNotFoundError, json.JSONDecodeError):
        watermark = None
    since = iso(timestamp(watermark) - BACKFILL_LOOKBACK) if watermark else ""
    summary["since"] = since or None
    with store.read() as db:
        rows = db.execute(
            "SELECT * FROM option_underlying_quotes WHERE close IS NOT NULL AND captured_at >= ? "
            "ORDER BY captured_at, id",
            (since,),
        ).fetchall()
    runs = {}
    for row in rows:
        row = dict(row)
        if row["future_con_id"] in by_con:
            runs.setdefault(row["run_id"], []).append(row)
    for run_rows in sorted(runs.values(), key=lambda rs: rs[-1]["captured_at"]):
        captured = max(timestamp(r["captured_at"]) for r in run_rows)
        session = previous_session(daily(session_date(captured))).isoformat()
        rows_by_product = {}
        for quote in run_rows:
            product, ident = by_con[quote["future_con_id"]]
            rows_by_product.setdefault(product, {})[ident["contract_id"]] = quote_row(
                ident,
                quote,
                timestamp(quote["captured_at"]),
                [],
                "ibkr_options_underlying",
                source,
            )
        for product, quoted in rows_by_product.items():
            farthest = max(r["delivery_month"] for r in quoted.values())
            for ident in known[product]:
                if (
                    ident["contract_id"] not in quoted
                    and session <= ident["expiration_date"]
                    and ident["delivery_month"] <= farthest
                ):
                    quoted[ident["contract_id"]] = dict(ident, close=None)
        live = live_snapshot(
            source["id"],
            {p: list(r.values()) for p, r in rows_by_product.items()},
            {},
            captured,
        )
        summary["captures"] += 1
        settled, reason = settlement_snapshot(live, known, captured, limits)
        if settled and unchanged(
            settled, previous_settlement(root, source["id"], settled["trading_date"])
        ):
            settled, reason = (
                None,
                "Closes unchanged from the previous retained session",
            )
        if not settled:
            summary["skipped"][reason] = summary["skipped"].get(reason, 0) + 1
            continue
        retained = retained_session(
            root,
            source["id"],
            settled["trading_date"],
            PROVENANCE["backfill"]["method"],
        )
        settled = dict(
            keep_retained(settled, retained),
            provenance=PROVENANCE["backfill"],
            settlement_basis="IBKR close field reported with options-collector underlying quotes "
            "(backfill of the prior session settlement per listed contract)",
        )
        try:
            validate_snapshot(settled, source["id"], clock() + timedelta(seconds=1))
        except ValueError as exc:
            key = f"Snapshot rejected: {redact_sensitive_text(exc)}"
            summary["skipped"][key] = summary["skipped"].get(key, 0) + 1
            continue
        if retain(root, source["id"], settled):
            summary["written"] += 1
            if settled["trading_date"] not in summary["sessions"]:
                summary["sessions"].append(settled["trading_date"])
    summary["sessions"].sort()
    newest = max((r["captured_at"] for r in rows), default=None)
    if newest and (not watermark or newest > watermark):
        atomic_write_json(
            dict(newest_capture=newest, updated_at=iso(clock())), state_path
        )
    summary.update(
        status="ok"
        if summary["written"]
        else "not_needed"
        if summary["captures"] or watermark
        else "no_quotes",
        finished_at=iso(clock()),
    )
    return summary


def store_futures(store, spec):
    """Known identities of one root from the IBKR contract table (includes expired ones; the options.duckdb copy,
    which every futures and options job upserts)."""
    from backend.markets.options.models import FutureContract

    with store.read() as db:
        rows = db.execute(
            "SELECT * FROM futures_contracts WHERE symbol=? AND exchange=? AND sec_type=? ORDER BY con_id",
            (spec["symbol"], spec["exchange"], "FUT"),
        ).fetchall()
    result = []
    for r in rows:
        if spec.get("trading_class") and r["trading_class"] != spec["trading_class"]:
            continue
        try:
            future = FutureContract(
                con_id=r["con_id"],
                symbol=r["symbol"],
                local_symbol=r["local_symbol"],
                exchange=r["exchange"],
                currency=r["currency"],
                contract_month=r["contract_month"],
                last_trade_date=r["last_trade_date"],
                multiplier=r["multiplier"],
                trading_class=r["trading_class"],
                real_expiration_date=r["real_expiration_date"] or "",
                last_trade_time=r["last_trade_time"] or "",
                time_zone=r["time_zone"] or "",
            )
            contract_code(spec["symbol"], future.contract_month)
            result.append(future)
        except ValueError:
            continue
    return result


def due(root, source, now):
    """(due?, reason) for ``--job futures --if-due``: the cadence of DEFAULT_SCHEDULE, measured from the last attempt
    recorded in this source's health state (a failed run waits its interval too, so IBKR is never hammered)."""
    schedule = {**DEFAULT_SCHEDULE, **source.get("schedule", {})}
    minutes = (
        schedule["open_interval_minutes"]
        if globex_open(now)
        else schedule["closed_interval_minutes"]
    )
    try:
        last = json.loads(
            (
                Path(root) / f"state/contract_prices_{source['id']}_health.json"
            ).read_text()
        ).get("started_at")
    except (FileNotFoundError, json.JSONDecodeError):
        last = None
    if not last:
        return True, "no previous run"
    age = (now - timestamp(last)).total_seconds() / 60
    if (
        age >= minutes - 0.5
    ):  # half a minute of slack: a 5-minute scheduler would otherwise skip every third slot
        return True, f"last run {age:.0f} min ago"
    # One capture per clock slot (:00/:15/:30/:45 while Globex trades; the scheduler aligns ibkr_futures to them), so
    # a late run does not push every later one back. At least half an interval apart.
    slot = lambda at: int(at.timestamp() // (minutes * 60))
    if slot(now) != slot(timestamp(last)) and age >= minutes / 2:
        return True, f"last run {age:.0f} min ago, in the previous {minutes}-min slot"
    return (
        False,
        f"last run {age:.0f} min ago; next after {minutes} min ({'Globex open' if globex_open(now) else 'Globex closed'})",
    )


def finish(root, source, summary, clock):
    summary["finished_at"] = iso(clock())
    if not summary.get("dry_run"):
        path = Path(root) / f"state/contract_prices_{source['id']}_health.json"
        try:
            previous = json.loads(path.read_text()).get("last_ok_at")
        except (FileNotFoundError, json.JSONDecodeError):
            previous = None
        ok = summary.get("status") in (
            "ok",
            "partial",
            "market_closed",
        )  # the last run that reached IBKR's data
        health = {k: v for k, v in summary.items() if k != "curve"}
        atomic_write_json(
            dict(health, last_ok_at=summary["finished_at"] if ok else previous), path
        )
        record_collector_health(root)
    return summary


def require_source(root):
    source, primary = ibkr_source(root)
    if not source:
        raise ValueError('config/contract_prices.json has no source of type "ibkr"')
    if not source.get("enabled"):
        raise ValueError(f"IBKR contract source {source['id']} is disabled")
    if not entitled(source):
        raise ValueError(
            f"IBKR contract source {source['id']} has unverified display/storage/derived rights"
        )
    unknown = [p for p in source.get("products", {}) if p not in FUTURES]
    if unknown:
        raise ValueError(f"Unsupported contract products: {', '.join(unknown)}")
    wrong = [
        p
        for p, spec in source.get("products", {}).items()
        if spec.get("multiplier") is not None
        and float(spec["multiplier"]) != future_request(p)["multiplier"]
    ]
    if wrong:
        raise ValueError(
            f"Configured multiplier differs from the contract size: {', '.join(wrong)}"
        )
    for product, spec in source.get("products", {}).items():
        if product in PRODUCTS:
            continue
        expected = future_request(product)
        actual = {key: spec.get(key) for key in expected}
        if actual["multiplier"] is not None:
            actual["multiplier"] = float(actual["multiplier"])
        if not spec.get("history_only") or actual != expected:
            raise ValueError(f"Invalid historical contract specification for {product}")
    return source, primary
