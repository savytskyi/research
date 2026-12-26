"""Provider identifiers and chart definitions used by the collector and read API."""

# Use explicit IDs. Exchange listing symbols can refer to unrelated assets.
NETWORKS = {"btc": "Bitcoin", "eth": "Ethereum", "ltc": "Litecoin", "doge": "Dogecoin"}
ASSETS = {
    "btc": ("bitcoin", "Bitcoin", ""),
    "eth": ("ethereum", "Ethereum", ""),
    "hype": ("hyperliquid", "Hyperliquid", "hyperliquid"),
    "sol": ("solana", "Solana", ""),
    "ltc": ("litecoin", "Litecoin", ""),
    "doge": ("dogecoin", "Dogecoin", ""),
    "aave": ("aave", "Aave", "aave-v3"),
    "uni": ("uniswap", "Uniswap", "uniswap"),
}
COIN_METRICS = {
    "AdrActCnt": "addresses",
    "TxCnt": "transactions",
    "TxTfrCnt": "transfers",
    "FeeTotNtv": "fees",
    "SplyCur": "supply",
    "IssTotNtv": "issuance",
    "CapMrktCurUSD": "market_cap",
    "CapMVRVCur": "mvrv",
    "FlowInExNtv": "exchange_in",
    "FlowOutExNtv": "exchange_out",
    "SplyExNtv": "exchange_supply",
    "HashRate": "hashrate",
}
PROTOCOLS = ("aave-v3", "lido", "uniswap-v3", "morpho-blue", "ethena")
CHAINS = ("Ethereum", "Solana", "Base", "BSC", "Arbitrum", "Tron", "Hyperliquid L1")
STABLES = {
    "1": "Tether",
    "2": "USD Coin",
    "146": "Ethena USDe",
    "209": "USDS",
    "5": "Dai",
    "120": "PayPal USD",
    "250": "Ripple USD",
    "286": "Global Dollar",
}

CM = "Coin Metrics Community"
LLAMA = "DefiLlama"
BC = "Blockchain.com"
GECKO = "CoinGecko"
METRICS = {
    "network": {
        "addresses": ("Active addresses", "addresses", CM),
        "transactions": ("Transactions", "transactions", CM),
        "transfers": ("Transfers", "transfers", CM),
        "volume": ("Estimated on-chain transaction volume", "native", BC),
        "fees": ("Network fees", "native", CM),
        "supply": ("Current supply", "native", CM),
        "supply_change": ("Daily net supply change", "native", CM),
        "issuance": ("Total daily issuance", "native", CM),
        "inflation": ("Year-over-year supply growth", "%", CM),
        "market_cap": ("Market capitalization", "USD", CM),
        "realized_cap": ("Implied realized capitalization", "USD", CM),
        "mvrv": ("MVRV", "×", CM),
        "nvt": ("NVT using estimated transaction value", "×", f"{CM} / {BC}"),
        "exchange_in": ("Tracked exchange inflows", "native", CM),
        "exchange_out": ("Tracked exchange outflows", "native", CM),
        "exchange_supply": ("Tracked exchange balances", "native", CM),
        "hashrate": ("Mean hash rate", "TH/s", CM),
        "difficulty": ("Mining difficulty", "×", BC),
        "staked": (
            "Active validator effective balance",
            "ETH",
            "PublicNode Lighthouse",
        ),
        "burn": ("Daily ETH fee burn", "ETH", "Blockchair"),
        "eth_volume": (
            "Estimated rolling 24-hour transaction volume",
            "ETH",
            "Blockchair",
        ),
    },
    "stablecoins": {
        "supply": ("Circulating supply", "tokens", LLAMA),
        "cap": ("Circulating market capitalization", "USD", LLAMA),
        "net": ("Daily net supply change", "tokens", LLAMA),
        "week": ("7-day net supply change", "tokens", LLAMA),
        "dominance": ("Share of tracked USD-pegged supply", "%", LLAMA),
        "price": ("Reference price", "USD", LLAMA),
        "peg": ("Deviation from $1", "bp", LLAMA),
    },
    "defi": {
        "tvl": ("Total value locked", "USD", LLAMA),
        "tvl_share": ("Share of tracked chain TVL", "%", LLAMA),
        "protocol_share": ("Protocol TVL / tracked chain TVL", "%", LLAMA),
        "fees": ("Daily fees", "USD", LLAMA),
        "revenue": ("Daily revenue", "USD", LLAMA),
        "dex": ("Daily spot DEX volume", "USD", LLAMA),
        "dex_share": ("Share of tracked DEX volume", "%", LLAMA),
        "perps": (
            "Daily perpetual DEX volume · selected dYdX markets",
            "USD",
            "dYdX Indexer",
        ),
        "borrowed": ("Outstanding borrow balance", "USD", LLAMA),
        "apy": ("Pool APY", "%", LLAMA),
        "apy_base": ("Pool base APY", "%", LLAMA),
    },
    "assets": {
        "market_cap": ("Market capitalization", "USD", GECKO),
        "fdv": ("Fully diluted valuation", "USD", GECKO),
        "circulating": ("Circulating supply", "tokens", GECKO),
        "total": ("Total supply", "tokens", GECKO),
        "maximum": ("Maximum supply", "tokens", GECKO),
        "supply_change": ("Daily circulating supply change", "tokens", GECKO),
        "inflation": ("Year-over-year circulating supply growth", "%", GECKO),
        "fees": ("Daily protocol fees", "USD", LLAMA),
        "revenue": ("Daily protocol revenue", "USD", LLAMA),
    },
}
