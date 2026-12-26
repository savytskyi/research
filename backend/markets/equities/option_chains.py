"""Bounded IBKR option-chain capture for equities and ETFs."""

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
import json
import logging
import os

from backend.common.common import atomic_write_json
from backend.markets.options import market_data_lock
from backend.markets.options.analytics.formulas import canonical_greek
from backend.markets.options.discovery import (
    parse_expiry,
    sample_strikes,
    within_strike_range,
)
from backend.markets.options.expiration import listed_expiration, next_cash_session
from backend.markets.options.standard_equity import occ_root
from backend.markets.options.ibkr import IbkrGateway, option_from_details
from backend.markets.options.models import GatewayError
from backend.markets.options.values import NEW_YORK, number, option_fields, option_price
from backend.markets.pricing.futures_history import options_lane_busy
from backend.storage import for_root
from backend.storage.locks import try_flock
from backend.common.testguard import under_test

from .broker import BrokerBudget
from .providers import Unavailable
from .sessions import regular_hours

log = logging.getLogger(__name__)
SCHEDULED_LINES_WAIT_SECONDS = 120
DEFAULT = dict(
    enabled=False, min_dte=3, max_dte=90, strike_pct=12, frequency_minutes=180
)
SETTINGS = tuple(DEFAULT)
WAIT = dict(min_wait=5, quiet=4, timeout=14)
MAX_EXPIRIES = 3
STRIKES_PER_EXPIRY = 9
METRICS = (
    "bid",
    "ask",
    "last",
    "underlying_price",
    "iv",
    "iv_source",
    "delta",
    "gamma",
    "theta",
    "vega",
    "volume",
    "open_interest",
)
OBSERVATION_COLUMNS = (
    "con_id",
    "expiry",
    "strike",
    "right",
    "local_symbol",
    "trading_class",
    "exchange",
    "multiplier",
    "tick_at",
    "market_data_type",
    "status",
    *METRICS,
    "errors",
)


def eligible(item):
    return item.kind in ("stock", "etf") and "ibkr" in item.references


def defaults(root):
    return json.loads((root / "config/equities.json").read_text()).get(
        "option_snapshots", {}
    )


def settings(con, config):
    policies = {
        key: dict(DEFAULT, enabled=True) for key in config.get("instruments", [])
    }
    for key, *values in con.execute(
        "SELECT instrument_id, enabled, min_dte, max_dte, strike_pct, "
        "frequency_minutes FROM equity_option_settings"
    ).fetchall():
        policies[key] = dict(zip(SETTINGS, values))
    return policies


def observation_status(result, has_data, in_session):
    if not has_data:
        return "unavailable"
    feed = (result.raw or {}).get("marketDataType")
    tick = datetime.fromisoformat(result.last_tick_at) if result.last_tick_at else None
    if (
        feed in (2, 4)
        or not in_session
        or tick is None
        or result.captured_at - tick > timedelta(seconds=60)
    ):
        return "stale"
    return {1: "real-time", 3: "delayed"}.get(feed, "unavailable")


def market_open(item, now):
    hours = regular_hours(item, now.astimezone(NEW_YORK).date())
    return bool(hours and hours[0] <= now < hours[1])


def select_expirations(expirations, today, policy, selected=None):
    if selected:
        return [selected] if selected in expirations else []
    dates = sorted(
        day
        for day in expirations
        if policy["min_dte"] <= (day - today).days <= policy["max_dte"]
    )
    if len(dates) > MAX_EXPIRIES:
        dates = [dates[0], dates[len(dates) // 2], dates[-1]]
    # Same-day and next-session expiries are kept in addition to the sampled range.
    short_dated = {
        day for day in expirations if today <= day <= next_cash_session(today)
    }
    return sorted(short_dated.union(dates))


def normalize(contract, result, underlying_price, in_session):
    raw = result.raw or {}
    fields = option_fields(raw, contract.right)
    model_iv = fields["model_iv"]
    bid_iv, ask_iv = fields["bid_iv"], fields["ask_iv"]
    if model_iv is not None and model_iv > 0:
        source = "model"
    elif bid_iv is not None and ask_iv is not None and bid_iv > 0 and ask_iv > 0:
        source = "mid"
    else:
        source = None
    row = {k: fields[k] for k in ("bid", "ask", "last", "volume", "open_interest")}
    if row["volume"] is None:
        row["volume"] = fields["option_volume"]
    if source == "model":
        row.update(
            {name: fields[f"model_{name}"] for name in ("iv", "gamma", "theta", "vega")}
        )
    elif source == "mid":
        row["iv"] = (bid_iv + ask_iv) / 2.0
        for name in ("gamma", "theta", "vega"):
            bid_val, ask_val = fields[f"bid_{name}"], fields[f"ask_{name}"]
            row[name] = (
                (bid_val + ask_val) / 2.0
                if bid_val is not None and ask_val is not None
                else None
            )
    else:
        for name in ("iv", "gamma", "theta", "vega"):
            row[name] = None
    row["delta"] = canonical_greek(fields, "delta")
    row["iv_source"] = source
    model_underlying = fields["model_und_price"]
    if not (model_underlying and model_underlying > 0):
        bid_u, ask_u = fields["bid_und_price"], fields["ask_und_price"]
        if bid_u and ask_u and bid_u > 0 and ask_u > 0:
            model_underlying = (bid_u + ask_u) / 2.0
    row["underlying_price"] = (
        model_underlying if (model_underlying or 0) > 0 else underlying_price
    )
    status = observation_status(
        result,
        any(
            row[k] is not None
            for k in METRICS
            if k not in ("underlying_price", "iv_source")
        ),
        in_session,
    )
    return dict(
        row,
        con_id=contract.con_id,
        expiry=parse_expiry(contract.expiry),
        strike=contract.strike,
        right=contract.right,
        local_symbol=contract.local_symbol,
        trading_class=contract.trading_class,
        exchange=contract.exchange,
        multiplier=contract.multiplier,
        tick_at=result.last_tick_at,
        market_data_type=raw.get("marketDataType") if status != "unavailable" else None,
        status=status,
        errors=json.dumps(result.errors),
    )


def gateway_for(root, config, in_session):
    from backend.markets.pricing.equity_history import require_unique_client_id
    from backend.markets.pricing.ibkr_futures import require_source
    from backend.markets.options.config import equity_client_id_peers, load_config

    config_options = load_config(root)
    source, _ = require_source(root)
    peers = equity_client_id_peers(config_options, source, root)
    peers.update(
        {
            key: (source.get(key) or {}).get("client_id")
            for key in ("equity_history", "intraday")
        }
    )
    peers.update(
        {
            key: int(os.environ[key])
            for key in ("EQUITIES_IBKR_CLIENT_ID", "EQUITIES_STREAM_IBKR_CLIENT_ID")
            if os.environ.get(key)
        }
    )
    client_id = int(
        os.environ.get("EQUITIES_OPTIONS_IBKR_CLIENT_ID", config.get("client_id", 77))
    )
    if client_id <= 0:
        raise ValueError("Equity options client ID must be positive")
    require_unique_client_id(client_id, peers)
    return IbkrGateway(
        dict(
            config_options["ibkr"],
            client_id=client_id,
            market_data_type=3 if in_session else 4,
            connect_attempts=1,
            connect_timeout_seconds=6,
            request_timeout_seconds=14,
            request_attempts=1,
        )
    )


def option_definitions(gateway, underlying):
    return gateway._request(
        "listed option definitions",
        lambda: gateway.ib.reqSecDefOptParamsAsync(
            underlying.symbol, "", underlying.secType, underlying.conId
        ),
    )


def discover(gateway, underlying):
    definitions = option_definitions(gateway, underlying)
    standard = [chain for chain in definitions if chain.multiplier == "100"]
    canonical = [chain for chain in standard if chain.tradingClass == underlying.symbol]
    if canonical:
        standard = canonical
    return sorted(
        standard, key=lambda chain: (chain.exchange != "SMART", -len(chain.expirations))
    )


def expiry_contracts(gateway, underlying, chains, expirations, spot, policy, selected):
    from ib_async import Option

    pct = policy["strike_pct"] / 100
    templates = []
    for expiry in expirations:
        text = expiry.strftime("%Y%m%d")
        chain = next(chain for chain in chains if text in chain.expirations)
        # Security definitions are a strike union. Resolve only exact candidates and keep the pairs IBKR lists.
        candidates = [
            Option(
                underlying.symbol,
                text,
                strike,
                right,
                exchange=chain.exchange,
                currency=underlying.currency,
                multiplier=chain.multiplier,
                tradingClass=chain.tradingClass,
            )
            for strike in sorted(chain.strikes)
            if (number(strike) or 0) > 0
            for right in ("C", "P")
        ]
        strikes = within_strike_range(candidates, spot, pct)
        templates.extend(
            sample_strikes(strikes, spot, 27 if selected else STRIKES_PER_EXPIRY, pct)
        )

    contracts, _ = qualify_listed_options(gateway, underlying, templates)
    # This capture samples standard chains. Check the returned terms against
    # the particular chain requested before retaining the contract.
    sizes = {
        (template.lastTradeDateOrContractMonth, template.tradingClass): number(
            template.multiplier
        )
        for template in templates
    }
    qualified = []
    for contract in contracts:
        expected = sizes.get((contract.expiry, contract.trading_class))
        if expected is not None and contract.multiplier == expected:
            qualified.append(contract)
        else:
            log.warning(
                "Rejected equity option conId %s with multiplier %s (requested %s)",
                contract.con_id,
                contract.multiplier,
                expected,
            )
    return qualified


def qualify_listed_options(gateway, underlying, templates, *, security_type="OPT"):
    """Keep only listed option contracts linked to the qualified underlying."""

    async def details():
        async def fetch(template):
            return await asyncio.wait_for(
                gateway.ib.reqContractDetailsAsync(template), timeout=12
            )

        return await asyncio.gather(
            *(fetch(template) for template in templates), return_exceptions=True
        )

    batches = (
        gateway._request("sampled option contract details", details)
        if templates
        else []
    )
    if batches and all(isinstance(batch, Exception) for batch in batches):
        log.warning(
            "IBKR did not return sampled contract details for %s: %r",
            underlying.symbol,
            batches[0],
        )
    contracts = {}
    for batch in batches:
        if isinstance(batch, Exception):
            continue
        for details in batch:
            contract = details.contract
            if (
                details.underConId != underlying.conId
                or contract.secType != security_type
                or contract.conId <= 0
                or contract.right not in ("C", "P")
            ):
                continue
            contracts[contract.conId] = option_from_details(details)
            gateway.contracts[contract.conId] = contract
    return list(contracts.values()), sum(
        isinstance(batch, Exception) for batch in batches
    )


def collect(gateway, item, policy, now, selected=None, yield_to=lambda: None):
    from ib_async import Stock

    ref = item.references["ibkr"]
    gateway.connect()
    try:
        # Keep the canonical listing identity; the broker supplies its own symbol and currency.
        underlying = Stock(exchange=ref.exchange or "SMART", conId=int(ref.value))
        qualified = gateway._request(
            "equity underlying", lambda: gateway.ib.qualifyContractsAsync(underlying)
        )
        underlying = next(
            (
                contract
                for contract in qualified
                if getattr(contract, "conId", 0) == int(ref.value)
            ),
            None,
        )
        if underlying is None:
            raise GatewayError("IBKR did not qualify the mapped listing")
        if reason := yield_to():
            raise Unavailable(reason)
        chains = discover(gateway, underlying)
        today = now.astimezone(NEW_YORK).date()
        if not chains:
            return dict(
                reason="IBKR returned no standard option chains for this listing"
            )
        listed_dates = {
            parse_expiry(text)
            for chain in chains
            for text in chain.expirations
            if len(text) == 8 and text.isdigit()
        }
        expiration_dates = sorted(
            day
            for day in listed_dates
            if (
                timing := listed_expiration(
                    "OPRA", occ_root(item.symbol), day, kind=item.kind
                )
            )
            is not None
            and now < timing.last_trade
        )
        ranges = dict(
            expirations=expiration_dates,
            strikes=sorted(
                {
                    strike
                    for chain in chains
                    for strike in chain.strikes
                    if (number(strike) or 0) > 0
                }
            ),
        )
        selections = select_expirations(expiration_dates, today, policy, selected)
        if reason := yield_to():
            raise Unavailable(reason)
        gateway.contracts[underlying.conId] = underlying
        gateway.start_underlyings([underlying.conId], "", 4)
        quote = gateway.underlying_quotes()[underlying.conId]
        raw = quote.raw or {}
        bid, ask = option_price(raw.get("bid")), option_price(raw.get("ask"))
        price = (
            (bid + ask) / 2
            if bid and ask and ask >= bid
            else option_price(raw.get("last"))
        )
        in_session = market_open(item, quote.captured_at)
        status = observation_status(quote, bool(price), in_session)
        if not price and (close := option_price(raw.get("close"))):
            price, status = close, "stale"
        rows = []
        if price and selections:
            contracts = expiry_contracts(
                gateway, underlying, chains, selections, price, policy, selected
            )
            if reason := yield_to():
                raise Unavailable(reason)
            if contracts:
                quotes = gateway.snapshot(
                    [contract.con_id for contract in contracts], "100,101", WAIT
                )
                rows = [
                    normalize(contract, quotes[contract.con_id], price, in_session)
                    for contract in contracts
                ]
        reason = None
        if not price:
            reason = "IBKR supplied no underlying reference price"
        elif not selections:
            reason = "No listed expirations in the requested range"
        elif not rows:
            reason = (
                "IBKR did not qualify sampled contracts in the configured strike range"
            )
        elif not any(row["status"] != "unavailable" for row in rows):
            reason = (
                "IBKR supplied no quote or analytics fields for the sampled contracts"
            )
        return dict(
            captured_at=datetime.now(UTC),
            underlying_con_id=underlying.conId,
            underlying_price=price,
            underlying_status=status,
            discovery=ranges,
            observations=rows,
            reason=reason,
        )
    finally:
        gateway.close()


def save(con, item, now, result, status, reason):
    con.execute(
        "INSERT OR REPLACE INTO equity_option_attempts VALUES (?, ?, ?, ?)",
        [item.id, now, status, reason],
    )
    if "captured_at" not in result:
        return
    stamp = [item.id, result["captured_at"]]
    con.execute(
        "INSERT INTO equity_option_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        [
            *stamp,
            result["underlying_con_id"],
            result["underlying_price"],
            result["underlying_status"],
            json.dumps(result["discovery"], default=str),
        ],
    )
    rows = result["observations"]
    if rows:
        marks = ", ".join("?" for _ in range(len(OBSERVATION_COLUMNS) + 2))
        con.executemany(
            f"INSERT INTO equity_option_observations VALUES ({marks})",
            [[*stamp, *(row[key] for key in OBSERVATION_COLUMNS)] for row in rows],
        )


def publish(root, con, now):
    count, first, last = con.execute("""
        SELECT count(*), min(captured_at), max(captured_at) FROM equity_option_observations
        WHERE status <> 'unavailable'
    """).fetchone()
    rows = con.execute(
        "SELECT instrument_id, checked_at, status, reason FROM equity_option_attempts"
    ).fetchall()
    checked = dict(
        checked_at=now,
        data_through=last,
        records=count,
        records_label="Stored contract observations",
        first=first,
        last=last,
        status="ok" if count else "unavailable",
        errors=[
            dict(item=key, error=reason)
            for key, _, status, reason in rows
            if reason and status == "unavailable"
        ],
        instruments={
            key: dict(checked_at=at, status=status, reason=reason)
            for key, at, status, reason in rows
        },
    )
    atomic_write_json(
        json.loads(json.dumps(checked, default=str)), root / "state/equity_options.json"
    )


def run(root, catalog, *, instrument_id=None, expiry=None, now=None):
    if under_test():
        raise RuntimeError(
            "Test option collection with an isolated store and fake gateway"
        )
    now = now or datetime.now(UTC)
    config = defaults(root)
    storage = for_root(root)
    db = storage.database_for("equities")
    lock = try_flock(storage.settings.lock_dir / "equity_options.lock", exclusive=True)
    if lock is None:
        return dict(
            status="deferred", reason="An equity options capture is already running"
        )
    try:
        with db.read() as con:
            if not db.table_exists("equity_option_snapshots", con=con):
                return dict(
                    status="unavailable",
                    reason="Equity options storage migration is pending",
                )
            policies = settings(con, config)
            attempts = {
                key: (checked_at, status)
                for key, checked_at, status in con.execute(
                    "SELECT instrument_id, checked_at, status FROM equity_option_attempts"
                ).fetchall()
            }
        if instrument_id:
            item = catalog[instrument_id]
        else:
            due = [
                catalog[key]
                for key, policy in policies.items()
                if key in catalog
                and eligible(catalog[key])
                and policy["enabled"]
                and market_open(catalog[key], now)
                and (
                    key not in attempts
                    or now - attempts[key][0]
                    >= timedelta(
                        minutes=min(30, policy["frequency_minutes"])
                        if attempts[key][1] == "unavailable"
                        else policy["frequency_minutes"]
                    )
                )
            ]
            if not due:
                return dict(status="not_due")
            item = min(
                due,
                key=lambda option: (
                    attempts.get(option.id, (datetime.min.replace(tzinfo=UTC),))[0],
                    option.id,
                ),
            )
        policy = policies.get(item.id, DEFAULT)
        if reason := options_lane_busy(root):
            return dict(status="deferred", reason=reason)
        if (
            instrument_id
            and item.id in attempts
            and now - attempts[item.id][0] < timedelta(seconds=30)
        ):
            return dict(
                status="deferred",
                reason="This instrument was checked less than 30 seconds ago",
            )
        # Scheduled captures start on the same quarter hour as the futures curve job,
        # which holds the lines for a few minutes. Interactive captures do not wait.
        # Reserve the request budget only once this run holds the lines.
        wait = 0 if instrument_id else SCHEDULED_LINES_WAIT_SECONDS
        with market_data_lock.hold(root, "equity options", wait_seconds=wait) as permit:
            if not permit.acquired:
                return dict(
                    status="deferred",
                    reason=f"IBKR market-data lines held by {permit.describe()}",
                )
            try:
                BrokerBudget(root, storage.settings.lock_dir)(
                    ("options", item.id, str(expiry or "surface"))
                )
            except Unavailable as exc:
                return dict(status="deferred", reason=str(exc))
            try:
                result = collect(
                    gateway_for(root, config, market_open(item, now)),
                    item,
                    policy,
                    now,
                    expiry,
                    yield_to=lambda: options_lane_busy(root),
                )
            except Unavailable as exc:
                return dict(status="deferred", reason=str(exc))
            except (GatewayError, ValueError, OSError) as exc:
                log.warning("Equity options capture for %s: %s", item.symbol, exc)
                result = dict(reason=str(exc))
        rows = result.get("observations", [])
        counts = Counter(row["status"] for row in rows)
        fields = (
            "bid",
            "ask",
            "iv",
            "delta",
            "gamma",
            "theta",
            "vega",
            "volume",
            "open_interest",
        )
        if result["reason"]:
            status = "unavailable"
        else:
            status = (
                "ok"
                if all(row[field] is not None for row in rows for field in fields)
                else "partial"
            )
        with db.write() as con:
            save(con, item, now, result, status, result["reason"])
        with db.read() as con:
            publish(root, con, now)
        return dict(
            status=status,
            reason=result["reason"],
            instrument_id=item.id,
            counts=dict(counts),
            captured_at=result.get("captured_at"),
        )
    finally:
        lock.release()
