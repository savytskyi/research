"""HyperCore spot and native perpetuals through the public info endpoint."""

from .http import PublicApi
from .model import MINUTE, bar, context, derivative, funding

INFO = "https://api.hyperliquid.xyz/info"
CANDLE_LIMIT = 5000
FUNDING_LIMIT = 500


class Hyperliquid(PublicApi):
    def __init__(self, session):
        super().__init__(session, {"public": 1.1})
        self.contexts = {}

    def pages(self, instrument, feed, start, end):
        coin = instrument.symbol
        while start < end:
            stop = min(start + CANDLE_LIMIT * MINUTE, end) if feed == "bars" else end
            if feed == "bars":
                data = self.query(
                    INFO,
                    body={
                        "type": "candleSnapshot",
                        "req": {
                            "coin": coin,
                            "interval": "1m",
                            "startTime": start,
                            "endTime": stop - 1,
                        },
                    },
                )
                if len(data) > CANDLE_LIMIT or any(
                    row["s"] != coin or row["i"] != "1m" for row in data
                ):
                    raise ValueError("Unexpected Hyperliquid candle response")
                rows = [
                    bar(int(row["t"]), *(row[key] for key in ("o", "h", "l", "c", "v")))
                    for row in data
                ]
            else:
                data = self.query(
                    INFO,
                    body={
                        "type": "fundingHistory",
                        "coin": coin,
                        "startTime": start,
                        "endTime": stop - 1,
                    },
                )
                if len(data) > FUNDING_LIMIT or any(
                    row["coin"] != coin for row in data
                ):
                    raise ValueError("Unexpected Hyperliquid funding response")
                rows = [
                    funding(
                        int(row["time"]),
                        row["fundingRate"],
                        premium=row.get("premium"),
                        interval=1,
                    )
                    for row in data
                ]
            in_range = sorted(row for row in rows if start <= row.time_ms < stop)
            yield in_range
            if feed == "funding" and len(data) == FUNDING_LIMIT:
                if not in_range:
                    raise ValueError("Hyperliquid funding pagination did not advance")
                start = in_range[-1].time_ms + 1
            else:
                start = stop

    def snapshot(self, instrument, received):
        dex = instrument.family
        if dex not in self.contexts:
            metadata, rows = self.query(
                INFO, body={"type": "metaAndAssetCtxs", "dex": dex}
            )
            self.contexts[dex] = (
                received(),
                {
                    entry["name"]: row
                    for entry, row in zip(metadata["universe"], rows, strict=True)
                },
            )
        t, contexts = self.contexts[dex]
        row = contexts[instrument.symbol]
        return context(
            t,
            row.get("markPx"),
            row.get("oraclePx"),
            row.get("funding"),
            row.get("openInterest"),
        )

    def derivative_snapshot(self, instrument, t):
        _, markets = self.contexts[instrument.family]
        row = markets[instrument.symbol]
        return derivative(t, row.get("premium"), row.get("funding"), 1)
