"""Normalize daily public research feeds without filling missing observations."""

from datetime import timedelta
from math import isfinite
from urllib.parse import parse_qs

from .research_metrics import ASSETS, COIN_METRICS, NETWORKS, STABLES
from .research_store import day_of

CM = "https://community-api.coinmetrics.io/v4"
LLAMA = "https://api.llama.fi"
STABLE = "https://stablecoins.llama.fi"
YIELDS = "https://yields.llama.fi"
DETAIL = {"excludeTotalDataChartBreakdown": "true"}
ALL = "all"


def coin_metrics(client, batch, asset, since, today):
    catalog = client.coin_catalog()
    metrics = [key for key in COIN_METRICS if asset in catalog.get(key, ())]
    if not metrics:
        raise ValueError(f"Coin Metrics Community lists no daily metrics for {asset}")
    batch.entity("network", asset, NETWORKS[asset], "Network")
    params = {
        "assets": asset,
        "metrics": ",".join(metrics),
        "frequency": "1d",
        "page_size": 1000,
        "start_time": since.isoformat() if since else "2009-01-01",
        "end_time": today.isoformat(),
    }
    data = {}
    for _ in range(24):
        result = client.get(CM, "/timeseries/asset-metrics", params)
        data.update((day_of(row["time"]), row) for row in result["data"])
        token = result.get("next_page_token")
        if not token and result.get("next_page_url"):
            token = parse_qs(result["next_page_url"].partition("?")[2]).get(
                "next_page_token", [None]
            )[0]
        if not token:
            break
        params["next_page_token"] = token
    else:
        raise ValueError("Coin Metrics pagination did not end")
    for day, row in sorted(data.items()):
        if day >= today:
            continue
        for key in metrics:
            batch.point("network", asset, COIN_METRICS[key], day, row.get(key))
        ratio, cap = row.get("CapMVRVCur"), row.get("CapMrktCurUSD")
        if ratio and cap and float(ratio) > 0:
            batch.point(
                "network", asset, "realized_cap", day, float(cap) / float(ratio)
            )


def bitcoin_chart(client, batch, today, path, metric, caps):
    result = client.get(
        "https://api.blockchain.info",
        f"/charts/{path}",
        {"timespan": "all", "sampled": "false", "format": "json"},
    )
    batch.entity("network", "btc", NETWORKS["btc"], "Network")
    for row in result["values"]:
        day, value = day_of(row["x"]), float(row["y"])
        if day >= today:
            continue
        if metric == "nvt":
            if day not in caps or value <= 0:
                continue
            value = caps[day] / value
        batch.point("network", "btc", metric, day, value)


def stable_history(
    client,
    batch,
    slug,
    label,
    today,
    *,
    coin=None,
    kind="Chain",
    totals=None,
    known_entities=(),
):
    rows = client.get(
        STABLE, f"/stablecoincharts/{slug}", {"stablecoin": coin} if coin else None
    )
    entity = f"coin:{coin}" if coin else (ALL if slug == ALL else f"chain:{slug}")
    entity_key = ("stablecoins", entity)
    if entity_key not in known_entities and entity_key not in batch.entities:
        batch.entity("stablecoins", entity, label, kind)
    supply = {}
    for row in rows:
        day = day_of(row["date"])
        amount = row.get("totalCirculating", {}).get("peggedUSD")
        if day >= today or amount is None:
            continue
        supply[day] = float(amount)
        batch.point("stablecoins", entity, "supply", day, amount)
        batch.point(
            "stablecoins",
            entity,
            "cap",
            day,
            row.get("totalCirculatingUSD", {}).get("peggedUSD"),
        )
    for day, amount in supply.items():
        if totals and totals.get(day, 0) > 0:
            batch.point(
                "stablecoins", entity, "dominance", day, amount / totals[day] * 100
            )
    return supply


def stable_snapshot(client, batch, today):
    coins = client.get(STABLE, "/stablecoins", {"includePrices": "true"})[
        "peggedAssets"
    ]
    for coin in coins:
        supply = coin.get("circulating", {}).get("peggedUSD")
        if coin["pegType"] != "peggedUSD" or supply is None:
            continue
        key = f"coin:{coin['id']}"
        batch.entity(
            "stablecoins",
            key,
            f"{coin['name']} ({coin['symbol']})",
            "Stablecoin",
            coin.get("pegMechanism") or "",
        )
        batch.point("stablecoins", key, "snapshot_supply", today, supply)
        price = coin.get("price")
        if price is not None and float(price) > 0:
            batch.point(
                "stablecoins", key, "snapshot_peg", today, (float(price) - 1) * 10_000
            )
        for label, field in [
            ("snapshot_day", "circulatingPrevDay"),
            ("snapshot_week", "circulatingPrevWeek"),
        ]:
            previous = coin.get(field, {}).get("peggedUSD")
            if previous is not None:
                batch.point(
                    "stablecoins", key, label, today, float(supply) - float(previous)
                )
        for chain, stats in coin.get("chainCirculating", {}).items():
            amount = stats.get("current", {}).get("peggedUSD")
            if amount is not None and float(amount) > 0:
                batch.point("stablecoins", key, f"chain:{chain}", today, amount)


def stable_prices(client, batch, today, *, known_entities=()):
    coins = client.get(STABLE, "/stablecoins", {"includePrices": "true"})[
        "peggedAssets"
    ]
    ids = {
        row["gecko_id"]: row["id"]
        for row in coins
        if row.get("gecko_id") and row["id"] in STABLES
    }
    for row in client.get(STABLE, "/stablecoinprices"):
        day = day_of(row["date"])
        if day.year < 2017 or day >= today:
            continue
        for slug, price in row["prices"].items():
            if slug in ids and price is not None and float(price) > 0:
                coin = ids[slug]
                key = f"coin:{coin}"
                entity_key = ("stablecoins", key)
                if (
                    entity_key not in known_entities
                    and entity_key not in batch.entities
                ):
                    batch.entity("stablecoins", key, STABLES[coin], "Stablecoin")
                batch.point("stablecoins", key, "price", day, price)
                batch.point("stablecoins", key, "peg", day, (float(price) - 1) * 10_000)


def global_tvl(client, batch, today):
    batch.entity("defi", ALL, "All chains", "Global")
    history = client.get(LLAMA, "/v2/historicalChainTvl")
    totals = {day_of(row["date"]): float(row["tvl"]) for row in history}
    batch.series(
        "defi",
        ALL,
        "tvl",
        ((day, value) for day, value in totals.items() if day < today),
    )
    return totals


def chain_rankings(client, batch, today):
    chains = client.get(LLAMA, "/v2/chains")
    total = sum(float(chain["tvl"] or 0) for chain in chains)
    for chain in chains:
        name, value = chain["name"], chain["tvl"]
        key = f"chain:{name}"
        batch.entity("defi", key, name, "Chain")
        batch.point("defi", key, "rank_tvl", today, value)
        if total > 0 and value is not None:
            batch.point(
                "defi", key, "rank_tvl_share", today, float(value) / total * 100
            )
    return total


def protocol_rankings(client, batch, today, total):
    for protocol in client.get(LLAMA, "/protocols", max_response=32 * 1024 * 1024):
        slug, category = protocol.get("slug"), protocol.get("category")
        if not slug or category == "CEX":
            continue
        key = f"protocol:{slug}"
        batch.entity("defi", key, protocol["name"], "Protocol", category or "")
        value = protocol.get("tvl")
        batch.point("defi", key, "rank_tvl", today, value)
        borrowed = (protocol.get("chainTvls") or {}).get("borrowed")
        batch.point("defi", key, "rank_borrowed", today, borrowed)
        if total > 0 and value is not None:
            batch.point(
                "defi", key, "rank_protocol_share", today, float(value) / total * 100
            )


def tvl_chain(client, batch, chain, today, totals, *, known_entities=()):
    key = f"chain:{chain}"
    if ("defi", key) not in known_entities:
        batch.entity("defi", key, chain, "Chain")
    for row in client.get(LLAMA, f"/v2/historicalChainTvl/{chain}"):
        day, value = day_of(row["date"]), float(row["tvl"])
        if day < today:
            batch.point("defi", key, "tvl", day, value)
            if totals.get(day, 0) > 0:
                batch.point(
                    "defi",
                    key,
                    "tvl_share",
                    day,
                    100 * value / totals[day],
                )


def tvl_protocol(client, batch, slug, today, totals):
    result = client.get(LLAMA, f"/protocol/{slug}", max_response=64 * 1024 * 1024)
    key = f"protocol:{slug}"
    batch.entity("defi", key, result["name"], "Protocol", result.get("category") or "")
    for row in result.get("tvl", []):
        day, value = day_of(row["date"]), float(row["totalLiquidityUSD"])
        if day < today:
            batch.point("defi", key, "tvl", day, value)
            if totals.get(day, 0) > 0:
                batch.point(
                    "defi", key, "protocol_share", day, 100 * value / totals[day]
                )
    for row in result.get("chainTvls", {}).get("borrowed", {}).get("tvl", []):
        day = day_of(row["date"])
        if day < today:
            batch.point("defi", key, "borrowed", day, row["totalLiquidityUSD"])


def dimensions(
    client,
    batch,
    metric,
    today,
    *,
    protocol=None,
    chain=None,
    total_chart=None,
    known_entities=(),
):
    path = "dexs" if metric == "dex" else "fees"
    data_type = {"dex": "dailyVolume", "fees": "dailyFees", "revenue": "dailyRevenue"}[
        metric
    ]
    params = {**DETAIL, "dataType": data_type}
    endpoint = f"/summary/{path}/{protocol}" if protocol else f"/overview/{path}"
    if chain:
        endpoint += f"/{chain}"
    result = client.get(LLAMA, endpoint, params)
    key = f"protocol:{protocol}" if protocol else f"chain:{chain}" if chain else ALL
    entity_key = ("defi", key)
    if entity_key not in known_entities and entity_key not in batch.entities:
        if protocol:
            label = result.get("displayName") or result.get("name")
            if not label:
                raise ValueError(
                    f"DefiLlama dimensions metadata missing for {protocol}"
                )
            batch.entity("defi", key, label, "Protocol", result.get("category") or "")
        elif chain:
            batch.entity("defi", key, chain, "Chain")
        else:
            batch.entity("defi", key, "All chains", "Global")
    history = {}
    for timestamp, value in result["totalDataChart"]:
        day = day_of(timestamp)
        if day < today and value is not None:
            history[day] = float(value)
            batch.point("defi", key, metric, day, value)
            if metric == "dex" and total_chart and total_chart.get(day, 0) > 0:
                batch.point(
                    "defi", key, "dex_share", day, 100 * float(value) / total_chart[day]
                )
    if not key.startswith("protocol:") and chain is None:
        for entry in result.get("protocols", []):
            slug = entry.get("slug") or entry.get("module")
            if not slug:
                continue
            key = f"protocol:{slug}"
            entity_key = ("defi", key)
            if entity_key not in known_entities and entity_key not in batch.entities:
                batch.entity(
                    "defi",
                    key,
                    entry.get("displayName") or entry["name"],
                    "Protocol",
                    entry.get("category") or "",
                )
            value = entry.get("total30d")
            batch.point("defi", key, f"rank_{metric}", today, value)
            total = result.get("total30d")
            if metric == "dex" and total and value is not None:
                batch.point(
                    "defi",
                    key,
                    "rank_dex_share",
                    today,
                    100 * float(value) / float(total),
                )
    if protocol:
        for asset, (_, _, mapped) in ASSETS.items():
            if mapped == protocol:
                batch.series("assets", asset, metric, history.items())
    return history


def yields(client, batch, today):
    pools = client.get(YIELDS, "/pools")["data"]
    leading = sorted(pools, key=lambda row: row["tvlUsd"] or 0, reverse=True)[:30]
    for row in leading:
        pool = row["pool"]
        key = f"pool:{pool}"
        batch.entity(
            "defi",
            key,
            f"{row['project']} · {row['symbol']} · {row['chain']}",
            "Yield pool",
        )
        batch.point("defi", key, "rank_tvl", today, row["tvlUsd"])
        for metric, field in [("apy", "apy"), ("apy_base", "apyBase")]:
            batch.point("defi", key, f"rank_{metric}", today, row.get(field))
    return leading[:5]


def yield_history(client, batch, today, row):
    key = f"pool:{row['pool']}"
    data = client.get(YIELDS, f"/chart/{row['pool']}")["data"]
    for record in data:
        day = day_of(record["timestamp"])
        if day < today:
            for metric, field in [
                ("tvl", "tvlUsd"),
                ("apy", "apy"),
                ("apy_base", "apyBase"),
            ]:
                batch.point("defi", key, metric, day, record.get(field))


DYDX_PAGE_SIZE = 100
DYDX_PAGE_LIMIT = 16
DAY = timedelta(days=1)


class IncompleteDydxCoverage(ValueError):
    """The candle response did not establish the requested historical coverage."""


def dydx_missing_ranges(days, last):
    """Yield inclusive ranges of closed UTC days absent from the local history."""
    start = None
    for day in days:
        if day > last:
            break
        if start is None or start < day:
            yield start, day - DAY
        start = day + DAY
    if start is None or start <= last:
        yield start, last


def _dydx_candles(client, market, start, end, boundary):
    params = {"resolution": "1DAY", "limit": DYDX_PAGE_SIZE}
    if start is not None:
        params["fromISO"] = start.isoformat() + "T00:00:00Z"
    result = {}
    for _ in range(DYDX_PAGE_LIMIT):
        params["toISO"] = (end + DAY).isoformat() + "T00:00:00Z"
        candles = client.get(
            "https://indexer.dydx.trade",
            f"/v4/candles/perpetualMarkets/{market}",
            params,
        )["candles"]
        if not isinstance(candles, list) or len(candles) > DYDX_PAGE_SIZE:
            raise ValueError("Invalid dYdX candle page")
        page = {}
        for row in candles:
            timestamp = row["startedAt"]
            if not isinstance(timestamp, str):
                raise ValueError("Invalid dYdX candle date")
            day = day_of(timestamp)
            value = float(row["usdVolume"])
            if day in page or day > end or (start is not None and day < start):
                raise ValueError(
                    "dYdX pagination returned a duplicate or out-of-range day"
                )
            if not isfinite(value):
                raise ValueError("Invalid dYdX candle volume")
            page[day] = value
        result.update(page)
        oldest = min(page, default=None)
        if boundary is not None and oldest is not None and oldest <= boundary:
            return result
        if len(page) < DYDX_PAGE_SIZE or oldest == start:
            if boundary is not None:
                raise IncompleteDydxCoverage(
                    f"dYdX pagination did not reach verified day {boundary}"
                )
            return result
        end = oldest - DAY
    raise IncompleteDydxCoverage("dYdX candle pagination reached its page limit")


def dydx(client, batch, market, today, days, boundary):
    # Publish only after every requested range for this market is verified.
    if boundary is not None:
        candles = _dydx_candles(client, market, None, today - DAY, boundary)
    else:
        candles = {}
        for start, end in dydx_missing_ranges(days, today - DAY):
            candles.update(_dydx_candles(client, market, start, end, None))
    latest = max(candles, default=None)
    retained = max((day for day in days if day < today), default=None)
    if latest is None and retained is None:
        raise IncompleteDydxCoverage("dYdX returned no usable closed candles")
    key = f"dydx:{market}"
    batch.entity("defi", key, f"dYdX · {market}", "Perpetual market")
    for day, value in candles.items():
        batch.point("defi", key, "perps", day, value)
    batch.dydx_verified[market] = max(
        day for day in (latest, retained) if day is not None
    )


def gecko(client, batch, today):
    host = "https://api.coingecko.com"
    ids = ",".join(coin[0] for coin in ASSETS.values())
    rows = client.get(host, "/api/v3/coins/markets", {"vs_currency": "usd", "ids": ids})
    for row in rows:
        asset = next(
            (key for key, info in ASSETS.items() if info[0] == row["id"]), None
        )
        if asset is None:
            continue
        day = day_of(row["last_updated"]) if row.get("last_updated") else today
        for metric, field in [
            ("market_cap", "market_cap"),
            ("fdv", "fully_diluted_valuation"),
            ("circulating", "circulating_supply"),
            ("total", "total_supply"),
            ("maximum", "max_supply"),
        ]:
            batch.point("assets", asset, metric, day, row.get(field))


def gecko_profile(client, batch, asset):
    coin, label, _ = ASSETS[asset]
    row = client.get(
        "https://api.coingecko.com",
        f"/api/v3/coins/{coin}",
        dict(
            localization="false",
            tickers="false",
            market_data="false",
            community_data="false",
            developer_data="false",
            sparkline="false",
        ),
    )
    tags = list(
        dict.fromkeys(
            [
                *(row.get("categories") or []),
                *(p for p in (row.get("platforms") or {}) if p),
            ]
        )
    )
    batch.entity(
        "assets", asset, label, "Asset", " · ".join(tag for tag in tags if tag)
    )


def ethereum_burn(client, batch, today):
    result = client.get(
        "https://api.blockchair.com",
        "/ethereum/blocks",
        {"a": "date,sum(burned_total)", "q": "id(12965000..)", "limit": 5000},
    )
    batch.entity("network", "eth", NETWORKS["eth"], "Network")
    for row in result["data"]:
        day, burn = day_of(row["date"]), row.get("sum(burned_total)")
        if day < today and burn is not None:
            batch.point("network", "eth", "burn", day, int(burn) / 10**18)


def ethereum_volume(client, batch, today):
    stats = client.get("https://api.blockchair.com", "/ethereum/stats")["data"]
    amount = stats.get("volume_24h_approximate")
    if amount is not None:
        batch.entity("network", "eth", NETWORKS["eth"], "Network")
        batch.point("network", "eth", "eth_volume", today, int(amount) / 10**18)


def gecko_history(client, batch, asset, today):
    coin = ASSETS[asset][0]
    result = client.get(
        "https://api.coingecko.com",
        f"/api/v3/coins/{coin}/market_chart",
        {"vs_currency": "usd", "days": 365, "interval": "daily"},
    )
    batch.series(
        "assets",
        asset,
        "market_cap",
        (
            (day_of(timestamp // 1000), value)
            for timestamp, value in result["market_caps"]
            if day_of(timestamp // 1000) < today
        ),
    )


def ethereum_staking(client, batch, today):
    host = "https://ethereum-beacon-api.publicnode.com"
    header = client.get(host, "/eth/v1/beacon/headers/finalized")["data"]["header"][
        "message"
    ]
    # Lighthouse computes inclusion at the parent slot of this epoch. Recent
    # parent state is available on public nodes that prune older beacon state.
    epoch = int(header["slot"]) // 32 + 1
    result = client.get(host, f"/lighthouse/validator_inclusion/{epoch}/global")["data"]
    observed = day_of(1606824023 + epoch * 32 * 12)
    if today - timedelta(days=1) <= observed <= today:
        batch.entity("network", "eth", NETWORKS["eth"], "Network")
        batch.point(
            "network",
            "eth",
            "staked",
            observed,
            int(result["current_epoch_active_gwei"]) / 10**9,
        )
