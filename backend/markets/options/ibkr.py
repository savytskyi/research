"""Thin live-IBKR gateway over ib_async: one read-only TWS/Gateway connection per run.

Everything above this module works with plain models/dicts, so tests mock this class.
"""

import asyncio
from collections import defaultdict
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import logging
import math
import time

from .availability import CLOSED, connection_window
from .models import (
    FutureContract,
    GatewayConnectError,
    GatewayError,
    MarketDataResult,
    OptionContract,
    PaperAccountError,
)
from .readonly import connect_options, harden, require_readonly
from .values import normalized_delta

from backend.common.data_providers import require

log = logging.getLogger("options.ibkr")

# Informational farm/status messages (2100-2199 except data warnings) and cancel races.
IGNORED_CODES = {300, 2104, 2106, 2107, 2108, 2119, 2158}
CONNECTIVITY_CODES = {502, 504, 1100, 1300}
CLIENT_ID_IN_USE = 326
TICKER_FIELDS = (
    "marketDataType",
    "minTick",
    "bid",
    "bidSize",
    "bidExchange",
    "ask",
    "askSize",
    "askExchange",
    "last",
    "lastSize",
    "lastExchange",
    "prevBid",
    "prevAsk",
    "prevLast",
    "volume",
    "open",
    "high",
    "low",
    "close",
    "vwap",
    "markPrice",
    "halted",
    "avVolume",
    "futuresOpenInterest",
    "openInterest",
    "callOpenInterest",
    "putOpenInterest",
    "callVolume",
    "putVolume",
    "avOptionVolume",
    "histVolatility",
    "impliedVolatility",
    "rtHistVolatility",
    "bboExchange",
    "snapshotPermissions",
)
GREEK_ATTRIBUTES = ("modelGreeks", "bidGreeks", "askGreeks", "lastGreeks", "custGreeks")
DETAIL_FIELDS = (
    "marketName",
    "minTick",
    "validExchanges",
    "priceMagnifier",
    "underConId",
    "underSymbol",
    "underSecType",
    "longName",
    "contractMonth",
    "realExpirationDate",
    "lastTradeTime",
    "timeZoneId",
    "evRule",
    "evMultiplier",
    "aggGroup",
    "marketRuleIds",
    "minSize",
    "sizeIncrement",
)


def plain(value):
    """JSON-safe raw value: NaN/inf become None, everything else is left as IBKR sent it."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return {k: plain(v) for k, v in asdict(value).items()}
    if isinstance(value, (int, str, bool)) or value is None:
        return value
    try:
        return float(value)  # Decimal sizes
    except (TypeError, ValueError):
        return str(value)


def ticker_dict(ticker):
    raw = {name: plain(getattr(ticker, name, None)) for name in TICKER_FIELDS}
    for name in GREEK_ATTRIBUTES:
        computation = getattr(ticker, name, None)
        raw[name] = plain(computation)
        delta = getattr(computation, "delta", None)
        if (
            isinstance(raw[name], dict)
            and isinstance(delta, float)
            and not math.isfinite(delta)
        ):
            # Keep rejected deltas in JSON-safe diagnostic form.
            raw[name]["delta"] = str(delta)
    raw["time"] = plain(getattr(ticker, "time", None))
    return {k: v for k, v in raw.items() if v is not None and v != ""}


def number_or_none(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def normalize_right(value):
    text = str(value or "").upper()
    return {"C": "C", "CALL": "C", "P": "P", "PUT": "P"}.get(text, text)


def detail_dict(details):
    return {name: plain(getattr(details, name, None)) for name in DETAIL_FIELDS}


def future_from_details(details):
    c = details.contract
    return FutureContract(
        con_id=c.conId,
        symbol=c.symbol,
        local_symbol=c.localSymbol,
        exchange=c.exchange,
        currency=c.currency,
        contract_month=details.contractMonth,
        last_trade_date=c.lastTradeDateOrContractMonth,
        multiplier=number_or_none(c.multiplier),
        trading_class=c.tradingClass,
        real_expiration_date=details.realExpirationDate,
        last_trade_time=details.lastTradeTime,
        time_zone=details.timeZoneId,
        details=detail_dict(details),
    )


def option_from_details(details):
    c = details.contract
    return OptionContract(
        con_id=c.conId,
        underlying_con_id=details.underConId,
        symbol=c.symbol,
        local_symbol=c.localSymbol,
        trading_class=c.tradingClass,
        exchange=c.exchange,
        currency=c.currency,
        expiry=str(c.lastTradeDateOrContractMonth)[:8],
        strike=float(c.strike),
        right=normalize_right(c.right),
        multiplier=number_or_none(c.multiplier),
        underlying_month=details.contractMonth,
        last_trade_time=details.lastTradeTime,
        time_zone=details.timeZoneId,
        details=detail_dict(details),
    )


class IbkrGateway:
    def __init__(self, settings):
        self.settings = settings
        self.ib = None
        self.account_mode = None
        self.accounts = []
        self.errors = defaultdict(list)  # conId -> [{code, message}]
        self.session_errors = []
        self.contracts = {}  # conId -> ib_async Contract, for market data requests
        self.reconnects_left = int(settings.get("connect_attempts", 3))

    def _new_session(self, ib_async, *, allow_option_previews=False):
        return harden(ib_async.IB(), allow_option_previews=allow_option_previews)

    # Connection ----------------------------------------------------------------
    def _available(self):
        now = datetime.now(timezone.utc)
        window = connection_window(now=now)
        if window is None:
            return None
        start, end = window
        if now < start:
            raise GatewayConnectError(CLOSED)
        return (end - now).total_seconds()

    def connect(self):
        require("ibkr")
        import ib_async

        require_readonly(
            self.settings
        )  # fail closed before any socket is opened (options/readonly.py)
        # Refuse a known paper endpoint before opening a socket; the account check below
        # still catches a paper session served on a non-standard port.
        if self.settings.get("require_live_account", True) and int(
            self.settings["port"]
        ) in {int(p) for p in self.settings.get("paper_ports", (7497, 4002))}:
            raise PaperAccountError(
                f"Port {self.settings['port']} is a paper-trading endpoint but LIVE IBKR is "
                "required (ibkr.require_live_account)"
            )
        last_error = None
        attempts = max(1, int(self.settings.get("connect_attempts", 3)))
        for attempt in range(1, attempts + 1):
            remaining = self._available()
            self.ib = self._new_session(ib_async)
            self.ib.errorEvent += self._on_error
            try:
                self.ib.connect(
                    self.settings["host"],
                    int(self.settings["port"]),
                    clientId=int(self.settings["client_id"]),
                    timeout=min(
                        float(self.settings.get("connect_timeout_seconds", 10)),
                        remaining or float("inf"),
                    ),
                    **connect_options(),
                )
                break
            except Exception as exc:  # ConnectionRefusedError, TimeoutError, API errors
                last_error = exc
                log.warning(
                    "IBKR connect attempt %s/%s failed: %s", attempt, attempts, exc
                )
                self._drop()
                if attempt < attempts:
                    time.sleep(min(2**attempt, 15))
        else:
            if any(e.get("code") == CLIENT_ID_IN_USE for e in self.session_errors):
                raise GatewayError(
                    f"IBKR client id {self.settings['client_id']} is already in use at "
                    f"{self.settings['host']}:{self.settings['port']} (error 326): another API session "
                    "(a second collector?) holds it"
                )
            raise GatewayConnectError(
                f"Cannot connect to TWS/Gateway at {self.settings['host']}:{self.settings['port']}: "
                f"{last_error!r}"
            )
        self.accounts = list(self.ib.managedAccounts())
        paper = [a for a in self.accounts if a.upper().startswith(("DU", "DF"))]
        self.account_mode = "paper" if paper or not self.accounts else "live"
        if (
            self.settings.get("require_live_account", True)
            and self.account_mode != "live"
        ):
            self.close()
            raise PaperAccountError(
                "Connected session is a paper/unknown account; LIVE IBKR is required "
                "(set ibkr.require_live_account=false only for testing)"
            )
        self.ib.reqMarketDataType(int(self.settings.get("market_data_type", 1)))

    def _drop(self):
        try:
            if self.ib is not None:
                self.ib.disconnect()
        except Exception:
            pass

    def close(self):
        self._drop()
        self.ib = None

    def reconnect(self):
        """Fresh API session (same client id). Recovers a session that silently stopped delivering market
        data; the underlying futures are resubscribed by the next underlying_quotes()."""
        self.close()
        time.sleep(1)
        self.connect()

    def is_connected(self):
        return self.ib is not None and self.ib.isConnected()

    def ensure_connected(self):
        require("ibkr")
        self._available()
        if self.is_connected():
            return
        while self.reconnects_left > 0:
            self.reconnects_left -= 1
            log.warning(
                "IBKR disconnected; reconnecting (%s attempts left)",
                self.reconnects_left,
            )
            try:
                self.connect()
                return
            except PaperAccountError:
                raise
            except GatewayError as exc:
                log.warning("Reconnect failed: %s", exc)
        raise GatewayError("IBKR connection lost and reconnect attempts exhausted")

    def _on_error(self, req_id, code, message, contract):
        if code in IGNORED_CODES:
            return
        entry = {"code": code, "message": message, "req_id": req_id}
        con_id = getattr(contract, "conId", 0) if contract is not None else 0
        if con_id:
            self.errors[con_id].append(entry)
        else:
            self.session_errors.append(entry)
        log.debug("IBKR error %s (req %s, conId %s): %s", code, req_id, con_id, message)

    def _request(self, label, factory):
        attempts = max(1, int(self.settings.get("request_attempts", 3)))
        timeout = float(self.settings.get("request_timeout_seconds", 45))
        last_error = None
        for attempt in range(1, attempts + 1):
            self.ensure_connected()
            try:
                remaining = self._available()
                return self.ib.run(
                    asyncio.wait_for(factory(), min(timeout, remaining or timeout))
                )
            except (asyncio.TimeoutError, TimeoutError) as exc:
                last_error = exc
                log.warning("%s timed out (attempt %s/%s)", label, attempt, attempts)
            except ConnectionError as exc:
                last_error = exc
                log.warning(
                    "%s connection error (attempt %s/%s): %s",
                    label,
                    attempt,
                    attempts,
                    exc,
                )
            if attempt < attempts:
                self.ib.sleep(
                    min(2**attempt, 10)
                ) if self.is_connected() else time.sleep(min(2**attempt, 10))
        raise GatewayError(f"{label} failed after {attempts} attempts: {last_error!r}")

    # Discovery -----------------------------------------------------------------
    def futures(self, spec):
        import ib_async

        template = ib_async.Future(
            symbol=spec["symbol"], exchange=spec["exchange"], currency=spec["currency"]
        )
        details = (
            self._request(
                f"{spec['symbol']} futures details",
                lambda: self.ib.reqContractDetailsAsync(template),
            )
            or []
        )
        result = []
        for d in details:
            if d.contract and d.contract.secType == "FUT":
                self.contracts[d.contract.conId] = d.contract
                result.append(future_from_details(d))
        return result

    def option_contracts(self, spec, month, *, trading_classes=None):
        """Every listed FOP for one IBKR contract-month key: one reqContractDetails without
        expiry/strike/right. (reqSecDefOptParams returns error 322 for NYMEX CL FOPs.)"""
        import ib_async

        classes = (
            trading_classes
            if trading_classes is not None
            else spec.get("option_trading_classes")
            if "snapshot_windows" in spec
            else None
        )
        result = []
        for trading_class in classes or ("",):
            template = ib_async.FuturesOption(
                symbol=spec["symbol"],
                lastTradeDateOrContractMonth=month,
                exchange=spec["exchange"],
                currency=spec["currency"],
                tradingClass=trading_class,
            )
            error_start = len(self.session_errors)
            label = " ".join(
                filter(None, (spec["symbol"], month, trading_class, "option details"))
            )
            details = (
                self._request(label, lambda: self.ib.reqContractDetailsAsync(template))
                or []
            )
            if not details and (classes or trading_classes is not None):
                self.session_errors[error_start:] = [
                    entry
                    for entry in self.session_errors[error_start:]
                    if entry["code"] != 200
                ]
            for d in details:
                if d.contract and d.contract.secType == "FOP":
                    self.contracts[d.contract.conId] = d.contract
                    result.append(option_from_details(d))
        return result

    def qualify(self, exchanges):
        """Register already-known contracts ({conId: exchange}) for market data, without chain discovery.
        Returns the conIds IBKR resolved; an unknown/delisted conId is simply absent."""
        import ib_async

        templates = [
            ib_async.Contract(conId=con_id, exchange=exchange)
            for con_id, exchange in exchanges.items()
        ]
        result = (
            self._request(
                f"qualify {len(templates)} contracts",
                lambda: self.ib.qualifyContractsAsync(*templates),
            )
            or []
        )
        resolved = []
        for contract in result:
            if isinstance(contract, ib_async.Contract) and contract.conId in exchanges:
                self.contracts[contract.conId] = contract
                resolved.append(contract.conId)
        return resolved

    # Historical data ---------------------------------------------------------------
    def daily_bars(self, con_id, duration, what_to_show="TRADES", use_rth=False):
        """Daily bars of one qualified contract, oldest first: [{date: 'YYYY-MM-DD', close}]."""
        contract = self.contracts[con_id]
        bars = (
            self._request(
                f"{getattr(contract, 'localSymbol', con_id)} daily bars",
                lambda: self.ib.reqHistoricalDataAsync(
                    contract,
                    endDateTime="",
                    durationStr=duration,
                    barSizeSetting="1 day",
                    whatToShow=what_to_show,
                    useRTH=use_rth,
                    formatDate=1,
                ),
            )
            or []
        )
        return [
            dict(
                date=b.date.isoformat()[:10]
                if hasattr(b.date, "isoformat")
                else str(b.date)[:10],
                close=number_or_none(b.close),
            )
            for b in bars
        ]

    # Market data -----------------------------------------------------------------
    def subscribe(self, con_ids, generic_ticks):
        self.ensure_connected()
        tickers = {}
        for con_id in con_ids:
            tickers[con_id] = self.ib.reqMktData(
                self.contracts[con_id], generic_ticks, False, False
            )
        return tickers

    def cancel(self, con_ids):
        if not self.is_connected():
            return
        for con_id in con_ids:
            try:
                self.ib.cancelMktData(self.contracts[con_id])
            except Exception as exc:
                log.debug("cancelMktData %s: %s", con_id, exc)

    def read(self, tickers):
        captured_at = datetime.now(timezone.utc)
        return {
            con_id: MarketDataResult(
                con_id,
                ticker_dict(t),
                self.errors.pop(con_id, []),
                captured_at,
                plain(getattr(t, "time", None)),
            )
            for con_id, t in tickers.items()
        }

    def snapshot(self, con_ids, generic_ticks, wait):
        """Subscribe a batch, wait until coverage stops improving or timeout, read, always cancel.

        The quiet rule applies only once some ticker has data: TWS can take several seconds to start
        delivering a batch, and an empty batch cut at ``min_wait`` read as a silent data stop (2026-10-15)."""
        try:
            tickers = self.subscribe(con_ids, generic_ticks)
            start = time.monotonic()
            last_gain, signature = start, None
            while True:
                self._available()
                if not self.is_connected():
                    raise GatewayError("IBKR disconnected during market-data batch")
                self.ib.sleep(0.25)
                now = time.monotonic()
                current = tuple(coverage_signature(t) for t in tickers.values())
                if current != signature:
                    signature, last_gain = current, now
                elapsed = now - start
                if elapsed >= wait["timeout"]:
                    break
                started = any(any(group) for group in current)
                if elapsed >= wait["min_wait"] and (
                    all(satisfied(t) for t in tickers.values())
                    or started
                    and now - last_gain >= wait["quiet"]
                ):
                    break
                if any(
                    e["code"] in CONNECTIVITY_CODES for e in self.session_errors[-5:]
                ):
                    raise GatewayError(
                        f"IBKR connectivity error: {self.session_errors[-1]}"
                    )
            return self.read(tickers)
        finally:
            self.cancel(con_ids)

    # Underlying futures stay subscribed for the whole run (a handful of lines).
    def start_underlyings(self, con_ids, generic_ticks, settle_seconds):
        self.underlying_ids, self.underlying_ticks = list(con_ids), generic_ticks
        self.underlying_tickers = self.subscribe(self.underlying_ids, generic_ticks)
        self.underlying_session = id(self.ib)
        self.ib.sleep(settle_seconds)

    def underlying_quotes(self):
        if id(self.ib) != getattr(
            self, "underlying_session", None
        ):  # reconnected: resubscribe
            self.start_underlyings(self.underlying_ids, self.underlying_ticks, 2)
        result = self.read(self.underlying_tickers)
        for item in result.values():
            item.errors = []  # futures errors are logged as session events, not contract failures
        return result

    def stop_underlyings(self):
        self.cancel(getattr(self, "underlying_ids", []))

    def drain_session_errors(self):
        errors, self.session_errors = self.session_errors, []
        return errors


def _has(value):
    return value is not None and not (isinstance(value, float) and math.isnan(value))


def _quote(value):
    return _has(value) and value != -1  # -1 = IBKR empty quote


def coverage_signature(t):
    model = t.modelGreeks
    return (
        _quote(t.bid),
        _quote(t.ask),
        _quote(t.last),
        _has(t.close),
        _has(t.volume),
        _has(t.callOpenInterest),
        _has(t.putOpenInterest),
        _has(t.impliedVolatility),
        model is not None and _has(model.impliedVol),
        model is not None and normalized_delta(model.delta) is not None,
        t.bidGreeks is not None,
        t.askGreeks is not None,
        t.lastGreeks is not None,
    )


def satisfied(t):
    oi = (
        t.callOpenInterest
        if normalize_right(getattr(t.contract, "right", "")) == "C"
        else t.putOpenInterest
    )
    model = t.modelGreeks
    return (
        _quote(t.bid)
        and _quote(t.ask)
        and _has(t.volume)
        and _has(oi)
        and model is not None
        and _has(model.impliedVol)
        and normalized_delta(model.delta) is not None
    )
