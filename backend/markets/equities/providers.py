"""Provider-specific historical requests and normalization."""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
import os
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
import time as clock

from backend.markets.pricing.ibkr_history import Pacer, classify
from backend.common.http import get
from backend.markets.options.models import GatewayError

from backend.common.data_providers import collection_url, ProviderDisabled

UTC = timezone.utc
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
PRICE_FIELDS = ("open", "high", "low", "close")


class Unavailable(Exception):
    """The provider cannot satisfy this window. A lower-priority feed may be tried."""


@dataclass(frozen=True)
class Series:
    provider: str
    interval: str
    basis: str
    session: str


@dataclass(frozen=True)
class Window:
    start: date
    end: date  # exclusive


def windows(start, end, interval, daily_days=180, *, overlap_days=0):
    step = timedelta(days=daily_days if interval == "1d" else 1)
    overlap = timedelta(days=overlap_days)
    while start < end:
        stop = min(start + step, end)
        yield Window(start, stop)
        if stop == end:
            break
        start = stop - overlap


@dataclass(frozen=True)
class Bar:
    start_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    adjusted_close: float | None = None
    raw: dict | None = field(default=None, compare=False)


def midnight(day, zone=UTC):
    return datetime.combine(day, time.min, zone)


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if isfinite(result) and result >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def bar(at, prices, volume, adjusted_close=None, *, raw=None):
    o, h, low, c = values = tuple(map(number, prices))
    if None in values or min(values) <= 0 or low > min(o, c) or h < max(o, c):
        return None
    adjusted = number(adjusted_close)
    return Bar(at, o, h, low, c, number(volume), adjusted if adjusted else None, raw)


class HttpFeed:
    def __init__(self, http=get, *, timeout=30, retries=1):
        self.http = http
        self.timeout = timeout
        self.retries = retries
        self.blocked = None
        self.pacer = Pacer(min_interval_seconds=1)
        self.retry_after = 0

    def _http_error(self, status, response=None):
        reason = f"HTTP {status}"
        if status in (401, 429):
            self.blocked = reason
        if status == 401:
            self.retry_after = clock.time() + 900
        if status == 429:
            retry = (getattr(response, "headers", None) or {}).get("Retry-After", "900")
            try:
                delay = int(retry)
            except ValueError:
                from email.utils import parsedate_to_datetime

                try:
                    delay = parsedate_to_datetime(retry).timestamp() - clock.time()
                except (ValueError, TypeError, OverflowError):
                    delay = 900
            self.retry_after = clock.time() + max(900, delay)
        return reason

    def json(self, url, params):
        if self.blocked:
            raise Unavailable(self.blocked)
        try:
            collection_url(url)
        except ProviderDisabled as exc:
            raise Unavailable(str(exc)) from exc
        try:
            self.pacer.wait()
            response = self.http(
                url,
                params=params,
                timeout=self.timeout,
                retries=self.retries,
                allow_redirects=False,
                retry_rate_limited=False,
            )
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            reason = (
                self._http_error(status, exc.response) if status else type(exc).__name__
            )
            raise Unavailable(reason) from None
        if not 200 <= response.status_code < 300:
            raise Unavailable(self._http_error(response.status_code, response))
        try:
            return response.json()
        except ValueError:
            raise Unavailable("invalid JSON") from None


class Ibkr:
    def __init__(self, gateway, pacer=None, before_request=None, *, timeout=35):
        self.gateway = gateway
        self.timeout = timeout
        self.before_request = before_request or (lambda key: None)
        self.pacer = pacer or Pacer(min_interval_seconds=3)
        self.blocked = None
        self.retry_after = 0
        self.history_requests = 0
        self.history_seconds = 0.0

    def series(self, item, interval):
        if item.kind != "index":
            yield Series("ibkr", interval, "split_adjusted", "regular")
        else:
            yield Series("ibkr", interval, "index_level", "regular")

    def contract(self, item, ref):
        import ib_async

        con_id = int(ref.value)
        self.gateway.contracts[con_id] = ib_async.Contract(
            conId=con_id,
            exchange=ref.exchange,
            currency=item.currency,
            secType="IND" if item.kind == "index" else "STK",
        )
        return con_id

    def request(self, key):
        if self.blocked:
            raise Unavailable(self.blocked)
        self.pacer.wait()
        self.before_request(key)

    def head(self, item, ref):
        import asyncio
        from ib_async.wrapper import RequestError

        con_id = self.contract(item, ref)
        self.request((con_id, "head"))
        gateway = self.gateway
        try:
            gateway.ensure_connected()
            ib = gateway.ib
            ib.RaiseRequestErrors = True
            return ib.run(
                asyncio.wait_for(
                    ib.reqHeadTimeStampAsync(
                        gateway.contracts[con_id], "TRADES", True, 2
                    ),
                    20,
                )
            )
        except RequestError as exc:
            if "pacing" in str(exc).lower():
                self.blocked = "pacing"
                self.retry_after = clock.time() + 600
            raise Unavailable(
                f"IBKR head timestamp rejected (code {exc.code})"
            ) from None
        except (GatewayError, ConnectionError, TimeoutError, ValueError):
            gateway.close()  # Also cancels a head request whose response timed out.
            self.blocked = "IBKR head timestamp unavailable"
            raise Unavailable(self.blocked) from None
        finally:
            if gateway.ib is not None:
                gateway.ib.RaiseRequestErrors = False

    def fetch(self, item, ref, series, window, now):
        return self.history(item, ref, window, now, interval=series.interval)

    def history(
        self, item, ref, window, now, *, interval="1d", what="TRADES", duration=None
    ):
        con_id = self.contract(item, ref)
        zone = ZoneInfo(item.timezone)
        end = min(midnight(window.end, zone), now)
        days = (window.end - window.start).days
        if duration is None:
            duration = (
                "1 Y"
                if days >= 360
                else f"{(days + 6) // 7} W"
                if days > 30
                else f"{days} D"
            )
        key = (con_id, interval, str(end), duration)
        self.request(key if what == "TRADES" else (*key, what))
        started = clock.monotonic()
        self.history_requests += 1
        try:
            rows, errors = self.gateway.historical_bars(
                con_id,
                end,
                duration,
                "1 day" if interval == "1d" else "1 min",
                what,
                use_rth=True,
                timeout=self.timeout,
            )
        except (GatewayError, ConnectionError, TimeoutError):
            self.gateway.close()
            self.blocked = "gateway unavailable"
            raise Unavailable(self.blocked) from None
        finally:
            self.history_seconds += clock.monotonic() - started
        status, _ = classify(rows, errors)
        messages = [str(error.get("message", "")).lower() for error in errors]
        if any(
            "permission" in message or "subscription" in message for message in messages
        ):
            status = "not_entitled"
        codes = sorted({e["code"] for e in errors if isinstance(e.get("code"), int)})
        if set(codes) & {502, 504, 1100, 1300, 2103, 2105, 2110}:
            self.gateway.close()
            self.blocked = "gateway connectivity lost"
            raise Unavailable(self.blocked)
        if status == "empty":
            return []
        if status != "ok":
            if status == "error" and not codes:
                self.gateway.close()
                self.blocked = "IBKR historical request timed out"
                raise Unavailable(self.blocked)
            if status == "pacing":
                self.blocked = status
                self.retry_after = clock.time() + 600
            suffix = f" (IBKR codes {', '.join(map(str, codes))})" if codes else ""
            reason = next(
                (
                    error.get("message")
                    for error in errors
                    if error.get("code") in codes
                ),
                None,
            )
            raise Unavailable(
                status + suffix + (f": {reason}" if reason and what != "TRADES" else "")
            )
        result = []
        for row in rows:
            at = datetime.fromisoformat(row["start"])
            if interval == "1d":
                at = midnight(at.date())
            elif at.utcoffset() is None:
                raise Unavailable("missing offset in minute timestamp")
            volume = (
                row.get("volume") if item.kind != "index" and what == "TRADES" else None
            )
            value = bar(at, (row[k] for k in PRICE_FIELDS), volume, raw=row)
            if value:
                result.append(value)
        return result


class Fmp(HttpFeed):
    BASE = "https://financialmodelingprep.com/stable"

    def __init__(self, key, http=get, **options):
        super().__init__(http, **options)
        self.key = key

    def batch_quotes(self, symbols):
        rows = self.json(
            f"{self.BASE}/batch-quote",
            {"symbols": ",".join(symbols), "apikey": self.key},
        )
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise Unavailable("unexpected FMP batch quote response")
        return rows

    def series(self, item, interval):
        if item.kind == "index":
            yield Series("fmp", interval, "index_level", "publisher")
            return
        yield Series("fmp", interval, "split_adjusted", "publisher")
        if interval == "1d":
            yield Series("fmp", interval, "unadjusted", "publisher")

    def fetch(self, item, ref, series, window, now):
        endpoint = "historical-chart/1min"
        fields = PRICE_FIELDS
        if series.interval == "1d":
            endpoint = "historical-price-eod/full"
            if series.basis == "unadjusted":
                endpoint = "historical-price-eod/non-split-adjusted"
                fields = ("adjOpen", "adjHigh", "adjLow", "adjClose")
        rows = self.json(
            f"{self.BASE}/{endpoint}",
            {
                "symbol": ref.value,
                "apikey": self.key,
                "from": window.start.isoformat(),
                "to": (window.end - DAY).isoformat(),
                **(
                    {"nonadjusted": "false", "extended": "false"}
                    if series.interval == "1m" and item.kind != "index"
                    else {}
                ),
            },
        )
        if not isinstance(rows, list):
            raise Unavailable("unexpected FMP response or subscription unavailable")
        zone = ZoneInfo(ref.timezone or item.timezone)
        result = []
        for row in rows:
            if row.get("symbol", ref.value) != ref.value:
                raise Unavailable("FMP response symbol does not match the catalog")
            if series.interval == "1m":
                at = datetime.fromisoformat(row["date"])
                if at.utcoffset() is None:
                    at = at.replace(tzinfo=zone)
                    if at.utcoffset() != at.replace(fold=1).utcoffset():
                        raise Unavailable("ambiguous exchange timestamp")
            else:
                at = midnight(date.fromisoformat(row["date"]))
            adjusted = (
                row.get("adjClose")
                if series.interval == "1d" and series.basis == "split_adjusted"
                else None
            )
            volume = row.get("volume") if item.kind != "index" else None
            value = bar(at, (row.get(k) for k in fields), volume, adjusted, raw=row)
            if value:
                result.append(value)
        return result


class Yahoo(HttpFeed):
    def json(self, url, params):
        if not os.environ.get("EQUITIES_YAHOO_PERMISSION_REF", "").strip():
            raise Unavailable(
                "yahoo automated collection requires a permission reference"
            )
        return super().json(url, params)

    def series(self, item, interval):
        if interval == "1d":
            yield Series(
                "yahoo",
                interval,
                "index_level" if item.kind == "index" else "split_adjusted",
                "regular",
            )

    def fetch(self, item, ref, series, window, now):
        zone = ZoneInfo(ref.timezone or item.timezone)
        payload = self.json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ref.value, safe='')}",
            {
                "period1": int(midnight(window.start, zone).timestamp()),
                "period2": int(midnight(window.end, zone).timestamp()),
                "interval": "1d",
                "includePrePost": "false",
                "includeAdjustedClose": "true",
            },
        )
        chart = payload["chart"]
        if chart.get("error") or not chart.get("result"):
            raise Unavailable("Yahoo chart unavailable")
        [result] = chart["result"]
        meta = result["meta"]
        exchanges = (
            {"NMS", "NGM", "NCM"} if ref.exchange == "NASDAQ" else {ref.exchange}
        )
        expected_kind = {"stock": "EQUITY", "etf": "ETF", "index": "INDEX"}[item.kind]
        if (
            meta["symbol"] != ref.value
            or meta["exchangeName"] not in exchanges
            or meta["currency"] != item.currency
            or meta["instrumentType"] != expected_kind
            or meta["exchangeTimezoneName"] != zone.key
            or meta["dataGranularity"] != "1d"
        ):
            raise Unavailable(
                "Yahoo response identity or interval does not match the catalog"
            )
        timestamps = result.get("timestamp") or []
        if not timestamps:
            return []
        indicators = result["indicators"]
        [columns] = indicators["quote"]
        adjusted = indicators.get("adjclose")
        missing = [None] * len(timestamps)
        closes = missing
        if adjusted and item.kind != "index":
            [group] = adjusted
            closes = group["adjclose"]
        volumes = columns.get("volume")
        vectors = [columns[k] for k in PRICE_FIELDS] + [
            missing if volumes is None else volumes,
            closes,
        ]
        return [
            value
            for epoch, o, h, low, c, volume, adj in zip(
                timestamps, *vectors, strict=True
            )
            if (
                value := bar(
                    midnight(datetime.fromtimestamp(epoch, zone).date()),
                    (o, h, low, c),
                    volume if item.kind != "index" else None,
                    adj,
                    raw=dict(
                        timestamp=epoch,
                        open=o,
                        high=h,
                        low=low,
                        close=c,
                        volume=volume,
                        adjclose=adj,
                    ),
                )
            )
        ]
