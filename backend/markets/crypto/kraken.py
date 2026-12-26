"""Kraken spot OHLC and linear perpetual chart, analytics and tickers APIs."""

from .http import PublicApi, Throttled
from .model import HOUR, MINUTE, bar, context, derivative, funding, interest, iso_ms

SPOT = "https://api.kraken.com/0/public"
FUTURES = "https://futures.kraken.com/derivatives/api/v3"
CHARTS = "https://futures.kraken.com/api/charts/v1"
DERIVATIVE_INTERVAL = 5 * MINUTE
ANALYTICS = {
    "account_ratio": "long-short-ratio",
    "top_accounts": "top-traders",
    "taker": "cvd",
    "liquidation_total": "liquidation-volume",
}


class Kraken(PublicApi):
    def __init__(self, session):
        super().__init__(session, {"spot": 1, "public": 0.25})
        self.tickers = None

    def get(self, url, **params):
        spot = url.startswith(SPOT)
        data = self.query(url, params=params, lane="spot" if spot else "public")
        error = data.get("error")
        if error or data.get("result") == "error":
            detail = f"Kraken rejected request to {url}: {error}"
            if any(word in str(error).lower() for word in ("throttl", "rate limit")):
                raise Throttled(detail)
            raise ValueError(detail)
        return data

    def pages(self, instrument, feed, start, end):
        symbol = instrument.symbol
        if instrument.market == "spot":
            data = self.get(
                SPOT + "/OHLC", pair=symbol, interval=1, since=start // 1000
            )["result"]
            rows = data[symbol]
            # Kraken always includes its current, provisional candle as the final row.
            yield [
                bar(int(row[0]) * 1000, *row[1:5], row[6])
                for row in rows[:-1]
                if start <= int(row[0]) * 1000 < end and int(row[7]) > 0
            ]
            return
        if feed == "funding":
            data = self.get(FUTURES + "/historical-funding-rates", symbol=symbol)
            yield [
                funding(t, row["relativeFundingRate"], interval=1)
                for row in data["rates"]
                if start <= (t := iso_ms(row["timestamp"])) < end
            ]
            return
        if feed in (*ANALYTICS, "mark", "index"):
            yield from self.derivative_pages(symbol, feed, start, end)
            return
        while start < end:
            stop = min(start + 8 * HOUR, end)
            if feed == "bars":
                data = self.get(
                    f"{CHARTS}/trade/{symbol}/1m",
                    **{"from": start // 1000, "to": stop // 1000},
                )
                observations = [
                    bar(
                        int(row["time"]),
                        *(
                            row[key]
                            for key in ("open", "high", "low", "close", "volume")
                        ),
                    )
                    for row in data["candles"]
                ]
                timestamps = [int(row["time"]) for row in data["candles"]]
                more = data["more_candles"]
            else:
                data = self.get(
                    f"{CHARTS}/analytics/{symbol}/open-interest",
                    since=start // 1000,
                    to=stop // 1000,
                    interval=60,
                )["result"]
                timestamps = [int(t) * 1000 for t in data["timestamp"]]
                observations = [
                    interest(t, value[-1] if isinstance(value, list) else value)
                    for t, value in zip(timestamps, data["data"], strict=True)
                    if value is not None
                    and (not isinstance(value, list) or value[-1] is not None)
                ]
                more = data["more"]
            yield [row for row in observations if start <= row.time_ms < stop]
            if more:
                next_start = max(
                    (t + MINUTE for t in timestamps if start <= t < stop), default=start
                )
                if next_start <= start:
                    raise ValueError(f"Kraken {feed} pagination did not advance")
                stop = min(stop, next_start)
            start = stop

    def derivative_pages(self, symbol, feed, start, end):
        step = DERIVATIVE_INTERVAL
        while start < end:
            stop = min(start + 480 * step, end)
            bounds = {"to": (stop - 1) // 1000}
            if feed in ("mark", "index"):
                kind = "mark" if feed == "mark" else "spot"
                data = self.get(
                    f"{CHARTS}/{kind}/{symbol}/5m", **{"from": start // 1000, **bounds}
                )
                parsed = [
                    derivative(int(row["time"]), row["close"])
                    for row in data["candles"]
                ]
                timestamps = [row.time_ms for row in parsed]
                more = data["more_candles"]
            else:
                data = self.get(
                    f"{CHARTS}/analytics/{symbol}/{ANALYTICS[feed]}",
                    since=start // 1000,
                    interval=step // 1000,
                    **bounds,
                )["result"]
                timestamps = [int(value) * 1000 for value in data["timestamp"]]
                values = data["data"]
                if feed == "top_accounts":
                    cohort = values["top20Percent"]
                    values = zip(
                        cohort["longCount"],
                        cohort["shortCount"],
                        cohort["openInterest"],
                        strict=True,
                    )
                    # Kraken's published ratio has different semantics from its account counts.
                    values = (
                        (
                            None
                            if not short or long is None
                            else round(long / short, 12),
                            oi,
                        )
                        for long, short, oi in values
                    )
                elif feed == "taker":
                    values = (
                        (buy, sell, None)
                        for buy, sell in zip(
                            values["buy_volume"], values["sell_volume"], strict=True
                        )
                    )
                else:
                    values = ((value,) for value in values)
                parsed = [
                    derivative(t, *row)
                    for t, row in zip(timestamps, values, strict=True)
                    if any(value is not None for value in row)
                ]
                more = data["more"]
            yield [
                row
                for row in parsed
                if start <= row.time_ms and row.time_ms + step <= end
            ]
            next_start = (
                max((t + step for t in timestamps if start <= t < stop), default=start)
                if more
                else stop
            )
            if next_start <= start:
                raise ValueError(f"Kraken {feed} pagination did not advance")
            start = next_start

    def derivative_snapshot(self, instrument, t):
        _, tickers = self.tickers
        return derivative(
            t, None, tickers[instrument.symbol].get("relativeFundingRatePrediction"), 1
        )

    def snapshot(self, instrument, received):
        if self.tickers is None:
            data = self.get(FUTURES + "/tickers")
            self.tickers = (received(), {row["symbol"]: row for row in data["tickers"]})
        t, tickers = self.tickers
        row = tickers[instrument.symbol]
        return context(
            t,
            row.get("markPrice"),
            row.get("indexPrice"),
            row.get("relativeFundingRatePrediction"),
            row.get("openInterest"),
        )


SPOT_RETENTION = 720 * MINUTE
