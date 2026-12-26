"""Public Deribit option contracts, bulk chain quotes and time-windowed trades."""

from math import isfinite

from .http import PublicApi, Throttled

ASSETS = ("BTC", "ETH")
CURRENCIES = (*ASSETS, "USDC")
TRADE_PAGE = 1000


class Deribit(PublicApi):
    def __init__(self, session):
        super().__init__(session, {"www": 0.3, "history": 0.5})
        self.delayed = {}

    def get(self, method, *, host="www", **params):
        if host in self.delayed:
            raise self.delayed[host]
        try:
            payload = self.query(
                f"https://{host}.deribit.com/api/v2/public/{method}",
                params=params,
                lane=host,
            )
            if "error" in payload:
                error = payload["error"]
                if error.get("code") in (10028, 10066):
                    raise Throttled(f"Deribit {method}: {error}")
                raise ValueError(f"Deribit {method}: {error}")
        except Throttled as error:
            self.delayed[host] = error
            raise
        return payload["result"]

    def index(self, name):
        return number(
            self.get("get_index_price", index_name=name)["index_price"], positive=True
        )

    def history_page(self, currency, start, end, *, host="www"):
        """One proven half-open interval. Defer a potentially split millisecond to the next page."""
        result = self.get(
            "get_last_trades_by_currency_and_time",
            host=host,
            currency=currency,
            kind="option",
            start_timestamp=start,
            end_timestamp=end - 1,
            count=TRADE_PAGE,
            sorting="asc",
        )
        rows = [r for r in result["trades"] if start <= r["timestamp"] < end]
        if result["has_more"]:
            boundary = max((r["timestamp"] for r in rows), default=start)
            if boundary <= start:
                raise ValueError(f"Deribit trade page saturated at {currency} {start}")
            return [r for r in rows if r["timestamp"] < boundary], boundary
        return rows, end


def number(value, *, positive=False):
    if value is None:
        return None
    value = float(value)
    return value if isfinite(value) and (not positive or value > 0) else None


def instrument(row):
    return dict(
        symbol=row["instrument_name"],
        asset=row["base_currency"],
        settlement=row["settlement_currency"],
        quote=row["quote_currency"],
        counter=row["counter_currency"],
        style=row["instrument_type"],
        expiry=row["expiration_timestamp"],
        strike=number(row["strike"], positive=True),
        side={"call": "C", "put": "P"}[row["option_type"]],
        contract_size=number(row["contract_size"], positive=True),
        tick_size=number(row["tick_size"], positive=True),
        min_amount=number(row["min_trade_amount"], positive=True),
        listed_at=row["creation_timestamp"],
    )


def quote_row(row, captured, ticker=None):
    ticker = ticker or {}
    greeks = ticker.get("greeks") or {}
    iv = number(row.get("mark_iv"), positive=True)
    return dict(
        captured=captured,
        symbol=row["instrument_name"],
        source_time=row.get("creation_timestamp"),
        bid=number(row.get("bid_price"), positive=True),
        ask=number(row.get("ask_price"), positive=True),
        mark=number(row.get("mark_price")),
        forward=number(row.get("underlying_price"), positive=True),
        iv=iv / 100 if iv is not None else None,
        rate=number(row.get("interest_rate")),
        oi=number(row.get("open_interest")),
        volume=number(row.get("volume")),
        premium_volume_usd=number(row.get("volume_usd")),
        greek_time=ticker.get("timestamp"),
        **{
            name: number(greeks.get(name))
            for name in ("delta", "gamma", "vega", "theta", "rho")
        },
    )


def trade_row(row, currency, received, assets):
    symbol = row["instrument_name"]
    asset = symbol.split("-", 1)[0].split("_", 1)[0]
    if asset not in assets or symbol.rsplit("-", 1)[-1] not in ("C", "P"):
        return None
    return dict(
        currency=currency,
        id=str(row["trade_id"]),
        symbol=symbol,
        asset=asset,
        event=row["timestamp"],
        received=received,
        side=row["direction"],
        amount=number(row["amount"]),
        contracts=number(row.get("contracts")),
        price=number(row["price"]),
        mark=number(row.get("mark_price")),
        iv=number(row.get("iv")),
        index_price=number(row.get("index_price"), positive=True),
        block_id=row.get("block_trade_id"),
        combo_id=row.get("combo_trade_id"),
    )
