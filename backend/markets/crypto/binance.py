"""Binance spot, USD-M and COIN-M perpetuals."""

from .http import PublicApi
from .model import DAY, MINUTE, bar, context, derivative, funding, interest

SPOT = "https://api.binance.com"
FUTURES = "https://fapi.binance.com"
COIN = "https://dapi.binance.com"
METRICS = {
    "account_ratio": "globalLongShortAccountRatio",
    "top_accounts": "topLongShortAccountRatio",
    "top_positions": "topLongShortPositionRatio",
    "taker": "takerlongshortRatio",
}
PRICE_KLINES = {
    "mark": "markPriceKlines",
    "index": "indexPriceKlines",
    "premium": "premiumIndexKlines",
}


class Binance(PublicApi):
    def __init__(self, session):
        super().__init__(session, {"public": 0.65})
        self.indicated_funding = {}

    def pages(self, instrument, feed, start, end):
        symbol = instrument.symbol
        base = COIN + "/dapi/v1" if instrument.inverse else FUTURES + "/fapi/v1"
        key = {"symbol": symbol}
        if feed == "bars":
            url = (
                SPOT + "/api/v3/klines"
                if instrument.market == "spot"
                else base + "/klines"
            )
            params, width, limit = {"interval": "1m"}, 1000 * MINUTE, 1000

            def parse(row):
                return bar(int(row[0]), *row[1:6])
        elif feed == "funding":
            url = base + "/fundingRate"
            params, width, limit = {}, 180 * DAY, 1000

            def parse(row):
                return funding(
                    int(row["fundingTime"]),
                    row["fundingRate"],
                    row.get("markPrice") or None,
                )
        elif feed in PRICE_KLINES:
            url = base + "/" + PRICE_KLINES[feed]
            if feed == "index":
                key = {"pair": symbol.removesuffix("_PERP")}
            params, width, limit = {"interval": "5m"}, 1000 * 5 * MINUTE, 1000

            def parse(row):
                return derivative(int(row[0]), row[4])
        else:
            endpoint = METRICS.get(feed, "openInterestHist")
            if instrument.inverse and feed == "taker":
                endpoint = "takerBuySellVol"
            url = (
                (COIN if instrument.inverse else FUTURES) + "/futures/data/" + endpoint
            )
            if instrument.inverse:
                key = {
                    "pair": symbol.removesuffix("_PERP"),
                    "contractType": "PERPETUAL",
                }
            params, width, limit = {"period": "5m"}, 500 * 5 * MINUTE, 500

            def parse(row):
                t = int(row["timestamp"])
                if feed == "oi":
                    return interest(t, row["sumOpenInterest"])
                if feed == "interest_value":
                    return derivative(t, row["sumOpenInterestValue"])
                if feed == "taker":
                    if instrument.inverse:
                        return derivative(
                            t, row["takerBuyVol"], row["takerSellVol"], None
                        )
                    return derivative(
                        t, row["buyVol"], row["sellVol"], row.get("buySellRatio")
                    )
                return derivative(
                    t,
                    row["longShortRatio"],
                    *([None] if feed == "top_accounts" else []),
                )

        while start < end:
            stop = min(start + width, end)
            response = self.query(
                url,
                params={
                    **params,
                    **key,
                    "limit": limit,
                    "startTime": start,
                    "endTime": stop - 1,
                },
            )
            if not isinstance(response, list) or len(response) > limit:
                raise ValueError(f"Unexpected Binance {feed} response")
            rows = [parse(row) for row in response]
            in_range = sorted(
                row
                for row in rows
                if start <= row.time_ms < stop
                and (feed not in PRICE_KLINES or row.time_ms + 5 * MINUTE <= end)
            )
            yield in_range
            # A capped funding response can reflect a variable settlement cadence.
            start = in_range[-1].time_ms + 1 if len(in_range) == limit else stop

    def snapshot(self, instrument, received):
        url = COIN + "/dapi/v1" if instrument.inverse else FUTURES + "/fapi/v1"
        row = self.query(url + "/premiumIndex", params={"symbol": instrument.symbol})
        if instrument.inverse:
            (row,) = row
        if row["symbol"] != instrument.symbol:
            raise ValueError("Unexpected Binance premium-index symbol")
        t = int(row["time"])
        if int(row.get("nextFundingTime") or 0) > t:
            self.indicated_funding[instrument.id] = row.get("lastFundingRate")
        else:
            self.indicated_funding.pop(instrument.id, None)
        return context(t, row["markPrice"], row["indexPrice"], None)

    def derivative_snapshot(self, instrument, t):
        # The exchange calls this lastFundingRate on its mark endpoint. Its current
        # publication is displayed as indicated funding, separate from settlement history.
        return derivative(t, None, self.indicated_funding.get(instrument.id), None)
