"""Shared IBKR historical-data requests, pacing and normalization."""

from collections import defaultdict, deque
from datetime import datetime, timezone
import logging
import time

from backend.markets.options.ibkr import IbkrGateway, future_from_details
from backend.markets.options.models import GatewayError
from .ibkr_futures import NOT_ENTITLED

log = logging.getLogger("pricing.ibkr_history")
PACING = "pacing violation"
NO_DATA = ("no data", "hmds query returned no data")


def filter_history_futures(futures, spec, *, at=None):
    """Filter ``history_only`` contracts by spec and reject ambiguous active months.

    If IBKR lists two distinct conIds for the same already-expired delivery month
    (e.g. a relisted historical contract), exclude that expired month rather than
    guessing between conIds or aborting every unambiguous active contract.
    """
    from backend.markets.pricing.ibkr_futures import expiry_moment, matches_futures_spec

    now = at or datetime.now(timezone.utc)
    unique = {
        future.con_id: future
        for future in futures
        if matches_futures_spec(future, spec)
    }
    by_month = defaultdict(list)
    for future in unique.values():
        by_month[str(future.contract_month)[:6]].append(future)

    selected = []
    excluded_expired = []
    for month, group in sorted(by_month.items()):
        if len(group) == 1:
            selected.append(group[0])
            continue
        active = False
        for future in group:
            try:
                if expiry_moment(future) > now:
                    active = True
                    break
            except ValueError:
                active = True
                break
        if active:
            raise GatewayError(
                f"{spec['symbol']}: multiple matching contracts for one delivery month"
            )
        excluded_expired.append((month, [future.con_id for future in group]))

    if excluded_expired:
        if not selected:
            raise GatewayError(
                f"{spec['symbol']}: multiple matching contracts for one delivery month"
            )
        details = ", ".join(
            f"{month} (conIds {con_ids})" for month, con_ids in excluded_expired
        )
        log.warning(
            "%s: excluded ambiguous expired delivery month(s): %s",
            spec["symbol"],
            details,
        )
    return selected


def iso(moment):
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class AmbiguousStockListing(GatewayError):
    def __init__(self, symbol, matches):
        super().__init__(
            f"{symbol}: expected one stock contract, IBKR listed {len(matches)}"
        )
        self.matches = matches


def stock_identity(details):
    contract = details.contract
    return dict(
        con_id=contract.conId,
        symbol=contract.symbol,
        primary_exchange=contract.primaryExchange,
        currency=contract.currency,
        long_name=details.longName,
        stock_type=details.stockType,
        time_zone=details.timeZoneId,
    )


class HistoryGateway(IbkrGateway):
    """IbkrGateway plus expired-contract discovery and historical bars."""

    def listed_futures(self, spec, include_expired=True):
        import ib_async

        identity_filters = {}
        if spec.get("history_only"):
            identity_filters = {
                "tradingClass": spec["trading_class"],
                "multiplier": str(spec["multiplier"]),
            }
        template = ib_async.Future(
            symbol=spec["symbol"],
            exchange=spec["exchange"],
            currency=spec["currency"],
            includeExpired=include_expired,
            **identity_filters,
        )
        details = (
            self._request(
                f"{spec['symbol']} futures details (expired included)",
                lambda: self.ib.reqContractDetailsAsync(template),
            )
            or []
        )
        result = []
        for d in details:
            if d.contract and d.contract.secType == "FUT":
                d.contract.includeExpired = (
                    True  # needed to request bars of an expired contract
                )
                self.contracts[d.contract.conId] = d.contract
                result.append(future_from_details(d))
        if spec.get("history_only"):
            return filter_history_futures(result, spec)
        return result

    def stock(self, spec):
        """The one listed stock/ETF matching ``spec`` (symbol, exchange, primary_exchange, currency), registered for
        historical requests. Returns its identity; raises GatewayError unless exactly one contract matches."""
        import ib_async

        template = ib_async.Stock(
            spec["symbol"],
            spec.get("exchange", "SMART"),
            spec.get("currency", "USD"),
            primaryExchange=spec.get("primary_exchange", ""),
            conId=spec.get("con_id", 0),
        )
        details = (
            self._request(
                f"{spec['symbol']} stock details",
                lambda: self.ib.reqContractDetailsAsync(template),
            )
            or []
        )
        matches = {
            d.contract.conId: d
            for d in details
            if d.contract
            and d.contract.secType == "STK"
            and (not spec.get("con_id") or d.contract.conId == spec["con_id"])
        }
        if not matches:
            raise GatewayError(f"{spec['symbol']}: no matching IBKR stock or ETF")
        if len(matches) > 1:
            raise AmbiguousStockListing(
                spec["symbol"], list(map(stock_identity, matches.values()))
            )
        d = next(iter(matches.values()))
        self.contracts[d.contract.conId] = d.contract
        return stock_identity(d)

    def historical_bars(
        self, con_id, end, duration, bar_size, what, timeout=90, use_rth=False
    ):
        """(bars, errors). bars: plain dicts with UTC ISO starts (date for daily bars). ``use_rth``: regular trading
        hours only (a stock's official 16:00 close); futures jobs keep the full Globex session."""
        self.ensure_connected()
        if (remaining := self._available()) is not None:
            timeout = min(timeout, remaining)
        contract = self.contracts[con_id]
        self.errors.pop(con_id, None)
        result = (
            self.ib.run(
                self.ib.reqHistoricalDataAsync(
                    contract,
                    endDateTime=end,
                    durationStr=duration,
                    barSizeSetting=bar_size,
                    whatToShow=what,
                    useRTH=use_rth,
                    formatDate=2,
                    timeout=timeout,
                )
            )
            or []
        )
        # 162 (no data, pacing) and a broken TWS -> IBKR server or data-farm link (backend.markets.pricing.futures_history.CONNECTIVITY)
        # explain an empty answer; other session messages are informational.
        errors = self.errors.pop(con_id, []) + [
            e
            for e in self.drain_session_errors()
            if e.get("code") in (162, 502, 504, 1100, 1300, 2103, 2105, 2110)
        ]
        return [bar_dict(b) for b in result], errors


def bar_dict(bar):
    start = bar.date
    start = iso(start) if isinstance(start, datetime) else start.isoformat()
    number = lambda v: None if v is None or v != v or v == -1 else float(v)  # noqa: E731 - NaN / IBKR unset
    return dict(
        start=start,
        open=number(bar.open),
        high=number(bar.high),
        low=number(bar.low),
        close=float(bar.close),
        volume=number(bar.volume),
        wap=number(getattr(bar, "average", None)),
        trades=int(bar.barCount)
        if getattr(bar, "barCount", None) not in (None, -1)
        else None,
    )


def classify(bars, errors):
    """(status, message) of one historical request outcome."""
    codes = {e.get("code") for e in errors}
    text = " | ".join(f"{e.get('code')}: {e.get('message', '')}"[:200] for e in errors)
    if any(
        e.get("code") == 162 and PACING in str(e.get("message", "")).lower()
        for e in errors
    ):
        return "pacing", text
    if codes & NOT_ENTITLED:
        return "not_entitled", text
    if bars:
        return "ok", text or None
    if any(
        e.get("code") == 162
        and any(k in str(e.get("message", "")).lower() for k in NO_DATA)
        for e in errors
    ):
        return "empty", text
    # No bars and no "no data" answer: a timeout or dropped request. Not cached; retried next run.
    return "error", text or "no bars and no IBKR answer (timeout)"


class Pacer:
    """IBKR historical-data pacing guard.

    IBKR allows at most 60 historical requests per 10 minutes, no identical request within 15 s
    and no more than 6 requests for one contract within 2 s. The defaults stay under that
    (50 per 600 s, >= 3 s apart); identical requests never happen because completed keys are cached.
    A pacing violation (code 162 "pacing violation") pauses for violation_backoff_seconds."""

    def __init__(
        self,
        max_requests=50,
        window_seconds=600,
        min_interval_seconds=3,
        violation_backoff_seconds=75,
        clock=time.monotonic,
        sleep=time.sleep,
        **_,
    ):
        self.max_requests, self.window, self.min_interval = (
            int(max_requests),
            float(window_seconds),
            float(min_interval_seconds),
        )
        self.backoff = float(violation_backoff_seconds)
        self.clock, self.sleep = clock, sleep
        self.sent = deque()
        self.waited = 0.0

    def _pause(self, seconds):
        if seconds > 0:
            self.waited += seconds
            self.sleep(seconds)

    def wait(self):
        now = self.clock()
        while self.sent and now - self.sent[0] >= self.window:
            self.sent.popleft()
        if len(self.sent) >= self.max_requests:
            self._pause(self.sent[0] + self.window - now)
            now = self.clock()
            while self.sent and now - self.sent[0] >= self.window:
                self.sent.popleft()
        if self.sent and now - self.sent[-1] < self.min_interval:
            self._pause(self.sent[-1] + self.min_interval - now)
        self.sent.append(self.clock())

    def violation(self):
        self._pause(self.backoff)
