"""Public listings, periodic market summaries and the user's collection selection."""

from dataclasses import asdict
from time import time_ns

from backend.common.common import atomic_write_json, load_json
from .symbol_rules import binance_rules
from .binance import Binance, COIN, FUTURES as BN_PERP, SPOT as BN_SPOT
from .hyperliquid import Hyperliquid, INFO
from .kraken import Kraken, FUTURES as KR_PERP, SPOT as KR_SPOT
from .model import EXCHANGES, INSTRUMENTS, USD_REFERENCES, Instrument, iso_ms
from .spot_venues import SpotCatalog, SOCKETS, catalog_rows

GROUPS = (
    ("binance", "spot"),
    ("binance", "usd-m"),
    ("binance", "coin-m"),
    ("kraken", "spot"),
    ("kraken", "perp"),
    ("hyperliquid", "spot"),
    ("hyperliquid", "perp"),
)
CLIENTS = {
    "binance": Binance,
    "kraken": Kraken,
    "hyperliquid": Hyperliquid,
    **dict.fromkeys(SOCKETS, SpotCatalog),
}
SELECTION = "crypto_selection.json"


def now_ms():
    return time_ns() // 1_000_000


def load(path):
    try:
        return load_json(path)
    except FileNotFoundError:
        return {}


def catalog_path(root, exchange, group):
    return root / "state" / f"crypto_catalog_{exchange}_{group}.json"


def instruments(root, *, snapshots=None):
    listings = {item.id: item for item in (*INSTRUMENTS, *USD_REFERENCES)}
    if snapshots is None:
        snapshots = [
            load(catalog_path(root, exchange, group)) for exchange, group in GROUPS
        ]
    for data in snapshots:
        for key, row in data.get("listings", {}).items():
            item = row["instrument"].copy()
            specs = item.get("specs", {}).copy()
            for old, new in (
                ("arbitrageStep", "marketOrderStep"),
                ("arbitrageRules", "marketOrderRules"),
            ):
                if old in specs:
                    specs.setdefault(new, specs.pop(old))
            item["specs"] = specs
            listings[key] = Instrument(**item)
    return listings


def selection(root):
    return load(root / "state" / SELECTION)


def selected(root, *, backfill=False, catalog=None, settings=None):
    if settings is None:
        settings = selection(root)
    if catalog is None:
        catalog = instruments(root)
    key = "backfill" if backfill else "collect"
    return tuple(
        item
        for item in catalog.values()
        if item.active
        and item.exchange in EXCHANGES
        and item.market != "future"
        and settings.get(item.id, {}).get(key, item.id in DEFAULT_IDS)
    )


def public_instrument(item):
    return {
        **asdict(item),
        "id": item.id,
        "volumeUnit": item.volume_unit,
        "oiUnit": item.oi_unit,
        "active": item.active,
        "defaultCollect": item.id in DEFAULT_IDS,
        "defaultFlow": item.id in FLOW_IDS,
        "usdFaceValue": item.usd_face_value,
    }


DEFAULT_IDS = {item.id for item in (*INSTRUMENTS, *USD_REFERENCES)}
FLOW_IDS = {item.id for item in INSTRUMENTS} | {
    "binance:spot:HYPEUSDT",
    "binance:perp:HYPEUSDT",
    "kraken:spot:XBTUSDT",
    "kraken:spot:HYPEUSD",
    "kraken:perp:PF_HYPEUSD",
}


def number(value):
    return float(value) if value is not None and value != "" else None


def summary(price, volume=None, *, reference=None, change=None, funding=None, oi=None):
    price, reference = number(price), number(reference)
    if change is None and price is not None and reference:
        change = 100 * (price / reference - 1)
    return dict(
        price=price or None,
        return24h=number(change),
        volume24h=number(volume),
        funding=number(funding),
        openInterest=number(oi),
    )


def binance_rows(client, group, discover):
    url, prefix = {
        "spot": (BN_SPOT, "/api/v3"),
        "usd-m": (BN_PERP, "/fapi/v1"),
        "coin-m": (COIN, "/dapi/v1"),
    }[group]
    market = "spot" if group == "spot" else "perp"
    items = None
    if discover:
        params = {"showPermissionSets": "false"} if market == "spot" else None
        rows = client.query(url + prefix + "/exchangeInfo", params=params)["symbols"]
        items = []
        for row in rows:
            kind = row.get("contractType")
            base, quote = row["baseAsset"], row["quoteAsset"]
            dated = (
                group == "usd-m"
                and quote == row.get("marginAsset") == "USDT"
                and kind in {"CURRENT_QUARTER", "NEXT_QUARTER"}
            )
            if (
                market == "perp"
                and not dated
                and kind not in {"PERPETUAL", "TRADIFI_PERPETUAL"}
            ):
                continue
            listing_market = "future" if dated else market
            unit = "contracts" if group == "coin-m" else base
            filters = {rule["filterType"]: rule for rule in row["filters"]}
            specs = dict(
                tickSize=filters.get("PRICE_FILTER", {}).get("tickSize"),
                quantityStep=filters.get("LOT_SIZE", {}).get("stepSize"),
                contractSize=row.get("contractSize"),
                collateral=row.get("marginAsset"),
                contractType=kind,
                expiry=row.get("deliveryDate") if dated else None,
            )
            specs.update(binance_rules(filters, market == "spot"))
            specs["marketOrders"] = "MARKET" in row.get("orderTypes", ()) and (
                market != "spot" or row.get("isSpotTradingAllowed") is True
            )
            status = row.get("status", row.get("contractStatus", "unknown")).lower()
            items.append(
                Instrument(
                    "binance",
                    listing_market,
                    row["symbol"],
                    base,
                    quote,
                    unit,
                    unit if market == "perp" else "",
                    status,
                    family=group,
                    specs=specs,
                    listed_at=row.get("onboardDate"),
                )
            )
    tickers = client.query(url + prefix + "/ticker/24hr")
    funding = {}
    if market == "perp":
        funding = {
            row["symbol"]: row.get("lastFundingRate")
            for row in client.query(url + prefix + "/premiumIndex")
        }
    return items, {
        row["symbol"]: summary(
            row.get("lastPrice"),
            row.get("volume"),
            change=row.get("priceChangePercent"),
            funding=funding.get(row["symbol"]),
        )
        for row in tickers
    }


def kraken_rows(client, group, discover):
    items = None
    if group == "spot":
        if discover:
            items = []
            for symbol, row in client.get(KR_SPOT + "/AssetPairs")["result"].items():
                ws = row.get("wsname")
                if not ws or "/" not in ws:
                    continue
                base, quote = ws.split("/", 1)
                base, quote = (
                    dict(XBT="BTC", XDG="DOGE").get(code, code)
                    for code in (base, quote)
                )
                specs = dict(
                    tickSize=row.get("tick_size"),
                    quantityDecimals=row.get("lot_decimals"),
                    minimumQuantity=row.get("ordermin"),
                    minimumNotional=row.get("costmin"),
                    marketOrderRules=all(
                        row.get(key) is not None
                        for key in (
                            "lot_decimals",
                            "ordermin",
                            "costmin",
                        )
                    ),
                    marketOrders=row["status"] == "online",
                    nativeBase=row["base"],
                    nativeQuote=row["quote"],
                )
                items.append(
                    Instrument(
                        "kraken",
                        "spot",
                        symbol,
                        base,
                        quote,
                        base,
                        status=row["status"],
                        ws_symbol=f"{base}/{quote}",
                        alt_symbol=row["altname"],
                        specs=specs,
                    )
                )
        tickers = client.get(KR_SPOT + "/Ticker")["result"]
        # The REST spot ticker reports the UTC-day open. The 24h VWAP is not a 24h return.
        return items, {
            symbol: summary(row["c"][0], row["v"][1]) for symbol, row in tickers.items()
        }

    if discover:
        items = []
        for row in client.get(KR_PERP + "/instruments")["instruments"]:
            symbol = row["symbol"]
            if (
                not symbol.startswith(("PF_", "PI_"))
                or not row.get("base")
                or not row.get("quote")
            ):
                continue
            status = (
                "expired"
                if row.get("isExpired")
                else "suspended"
                if row.get("suspended")
                else "post_only"
                if row.get("postOnly")
                else "trading"
                if row.get("tradeable")
                else "inactive"
            )
            base, quote = row["base"], row["quote"]
            base = "BTC" if base == "XBT" else base
            unit = "contracts" if symbol.startswith("PI_") else base
            specs = dict(
                tickSize=number(row.get("tickSize")),
                contractSize=number(row.get("contractSize")),
                quantityDecimals=row.get("contractValueTradePrecision"),
                contractType=row["type"],
            )
            items.append(
                Instrument(
                    "kraken",
                    "perp",
                    symbol,
                    base,
                    quote,
                    unit,
                    unit,
                    status,
                    specs=specs,
                    listed_at=iso_ms(row["openingDate"])
                    if row.get("openingDate")
                    else None,
                )
            )
    return items, {
        row["symbol"]: summary(
            row.get("last"),
            row.get("vol24h"),
            change=row.get("change24h"),
            funding=row.get("relativeFundingRate"),
            oi=row.get("openInterest"),
        )
        for row in client.get(KR_PERP + "/tickers")["tickers"]
    }


def hyperliquid_rows(client, group, discover):
    if group == "spot":
        meta, rows = client.query(INFO, body={"type": "spotMetaAndAssetCtxs"})
        tokens = {token["index"]: token for token in meta["tokens"]}
        items = []
        for entry in meta["universe"]:
            base, quote = (tokens[index] for index in entry["tokens"])
            specs = dict(
                index=entry["index"],
                quantityDecimals=base["szDecimals"],
                baseTokenId=base.get("tokenId"),
                quoteTokenId=quote.get("tokenId"),
            )
            items.append(
                Instrument(
                    "hyperliquid",
                    "spot",
                    entry["name"],
                    base["name"],
                    quote["name"],
                    base["name"],
                    specs=specs,
                )
            )
        return items, {
            row["coin"]: summary(
                row["markPx"], row.get("dayBaseVlm"), reference=row.get("prevDayPx")
            )
            for row in rows
        }

    dexes = client.query(INFO, body={"type": "perpDexs"})
    spot = client.query(INFO, body={"type": "spotMeta"})
    collateral = {entry["index"]: entry["name"] for entry in spot["tokens"]}
    items, tickers = [], {}
    for entry in dexes:
        dex = entry["name"] if entry else ""
        try:
            meta, rows = client.query(
                INFO, body={"type": "metaAndAssetCtxs", "dex": dex}
            )
        except (ValueError, KeyError) as error:
            raise ValueError(
                f"Hyperliquid {dex or 'native'} perpetual discovery: {error}"
            ) from error
        for product, row in zip(meta["universe"], rows, strict=True):
            symbol = product["name"]
            base = symbol.split(":", 1)[-1]
            specs = dict(
                collateral=collateral.get(meta.get("collateralToken", 0)),
                quantityDecimals=product["szDecimals"],
                maxLeverage=product["maxLeverage"],
                dex=dex,
            )
            # HyperCore prices in USD. Collateral is a separate instrument property.
            items.append(
                Instrument(
                    "hyperliquid",
                    "perp",
                    symbol,
                    base,
                    "USD",
                    base,
                    base,
                    "delisted" if product.get("isDelisted") else "trading",
                    family=dex,
                    specs=specs,
                )
            )
            tickers[symbol] = summary(
                row.get("markPx"),
                row.get("dayBaseVlm"),
                reference=row.get("prevDayPx"),
                funding=row.get("funding"),
                oi=row.get("openInterest"),
            )
    return items, tickers


FETCH = {
    "binance": binance_rows,
    "kraken": kraken_rows,
    "hyperliquid": hyperliquid_rows,
    **{
        venue: lambda client, group, discover, venue=venue: catalog_rows(
            venue, client, discover
        )
        for venue in SOCKETS
    },
}


def refresh(root, exchange, group, client):
    path = catalog_path(root, exchange, group)
    prior = load(path)
    now = now_ms()
    discover = now - prior.get("discoveredAt", 0) >= 3_600_000
    items, tickers = FETCH[exchange](client, group, discover)
    listings = prior.get("listings", {})
    if items is not None:
        # Keep identifiers for saved links and previously collected observations.
        current = {item.id: dict(instrument=asdict(item)) for item in items}
        for key, row in listings.items():
            if key not in current:
                row["instrument"]["status"] = "unlisted"
                current[key] = row
        listings = current
        prior["discoveredAt"] = now if discover else prior["discoveredAt"]
    for row in listings.values():
        ticker = tickers.get(row["instrument"]["symbol"])
        if ticker:
            row["ticker"] = {**ticker, "asOf": now}
    prior["listings"] = listings
    # Public snapshots are sampled at the REST polling cadence. WS updates stay in memory.
    atomic_write_json(prior, path)
