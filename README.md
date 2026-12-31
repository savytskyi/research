# Savytskyi Research

![Animated ANSI financial terminal with a scrolling ticker, candlesticks, market depth, and a wireframe globe](docs/images/research-terminal-ansi.gif)

Savytskyi Research is an open-source, self-hosted application for financial market research.

Collect historical and live data from your chosen providers, explore financial markets, compare datasets, and build a personalized research workspace. The application stores collected data on your own infrastructure.

[![CI](https://github.com/savytskyi/research/actions/workflows/ci.yml/badge.svg)](https://github.com/savytskyi/research/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white)
![React](https://img.shields.io/badge/React-20232A?logo=react&logoColor=61DAFB)
![Vite](https://img.shields.io/badge/Vite-646CFF?logo=vite&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-FFF000?logo=duckdb&logoColor=000000)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)
[![AGPL-3.0 License](https://img.shields.io/badge/License-AGPL--3.0--only-blue.svg)](LICENSE)


[Website](https://research.savytskyi.com) · [Source repository](https://github.com/savytskyi/research) · [Installation](docs/installation.md) · [Documentation](docs/README.md) · [Data Sources](docs/data-sources.md)

## Getting started

Requires Docker Engine 28+ and Docker Compose 2.24+, or Docker Desktop.

From the repository root:

```sh
sh scripts/prepare-compose.sh
docker compose up --build --wait --wait-timeout 180
```

Open [http://localhost:5310](http://localhost:5310).

The application starts with empty databases. Configure your data sources and begin collecting the datasets you need. Scheduled collection and live streaming are disabled by default.

No provider credentials are required to start the application.

See the [installation guide](docs/installation.md) for native installation, first collection, configuration and updates.

## Markets

| Market | Research capabilities |
| --- | --- |
| **Commodities** | Oil, natural gas, metals and agriculture. Supply and demand, production, inventories, physical trade, futures curves, spreads, seasonality and positioning. |
| **Equities** | Historical prices, company fundamentals, earnings, ownership, ETF holdings, sectors, peer comparisons and screening. |
| **Macro** | Economic indicators, monetary policy, interest rates, yield curves, currencies, economic releases and historical revisions. |
| **Crypto** | Spot and derivatives markets, funding, open interest, options, network activity, stablecoins and DeFi. |
| **Options** | Option chains, implied and realized volatility, skew, term structure, strategy screening and margin comparison. |
| **Market Depth** | Historical and live order book heatmaps, capture coverage and executed trades. |

Historical research uses publication or revision evidence where available.
Options strategy screening and market-depth replay depend on the data you collect
or import. See [historical research](docs/historical-research.md) for cutoff rules.

![WTI managed-money positioning](docs/images/wti-managed-money-positioning.webp)

*WTI managed-money positioning. Source: CFTC.*

## Your data

Choose which markets, instruments and data sources you want to collect.

The application supports scheduled collection, historical backfills, manual imports and live feeds where available. It tracks data coverage, publication dates, revisions and collection status.

Selected integrations include:

- **Commodities:** EIA, CFTC, JODI, NOAA, USDA, UN Comtrade
- **Equities:** Interactive Brokers, Financial Modeling Prep, SEC EDGAR, FINRA
- **Macro:** Federal Reserve, U.S. Treasury, BLS, BEA, ECB, BIS, Eurostat
- **Crypto:** Binance, Kraken, Hyperliquid, Deribit
- **Options:** Interactive Brokers, Saxo, Deribit

Some sources are freely accessible, while others require API keys, subscriptions, broker sessions, separate permissions or user-supplied files.

![Crypto open interest](docs/images/synthetic-crypto-open-interest.webp)

*Crypto derivatives research using synthetic demonstration data.*

## AI Research

Ask questions about your data in the dashboard, using your own API key or a local model. Other AI applications can use the same read-only tools over MCP. You choose which providers' data an external AI service may receive.

[AI Research documentation](docs/ai-research.md)

## Personalization and extensions

Configure the application around your research interests.

- Select data providers and collection schedules.
- Maintain instrument watchlists and screening preferences.
- Build and save custom charts using collected datasets.
- Configure options strategy filters.
- Customize appearance and display density.
- Install or develop independent research plugins.

Plugins can extend the application with additional data sources, research tools, pages, panels and scheduled collection jobs.

[Plugin documentation](docs/plugins.md) · [Example plugin](https://github.com/savytskyi/research-plugin-example)

## Documentation

- [Installation and configuration](docs/installation.md)
- [Data sources](docs/data-sources.md)
- [Provider reference](docs/provider-reference.md)
- [Market depth](docs/market-depth.md)
- [Charts development](docs/charts-extraction.md#local-development)
- [AI Research and MCP](docs/ai-research.md)
- [Plugins](docs/plugins.md)
- [Contributing](CONTRIBUTING.md)
- [Security](SECURITY.md)

Additional research, development and operational guides are available in the [documentation index](docs/README.md).

Run the terminal for a single trusted operator on loopback or behind an authenticated private proxy.

## 📜 Project History

Savytskyi Research began as a private financial research platform, originally developed for my own market analysis, quantitative research, and investment workflows.

Over time, it evolved from a collection of specialized research tools into an integrated platform covering equities, commodities, macroeconomics, and cryptocurrencies.

| Period | Milestone |
| :--- | :--- |
| 2020 | Initial development as a private research project |
| 2020–2026 | Continued development and expansion of research capabilities |
| December 2026 | Architecture refinement and public open-source release |

The public repository was created specifically for the open-source release, with a clean Git history, revised architecture, and without private configurations or proprietary market data.

The repository creation date therefore reflects the public release, not the beginning of the project.

## Disclaimer

Savytskyi Research is for research and information only. It does not provide financial, investment or trading advice. Data can be delayed, incomplete, revised or wrong, and calculations can contain errors. Verify results independently before you rely on them.

Savytskyi Research is an independent project. It is not affiliated with, sponsored by or endorsed by any data provider, exchange, broker or publisher unless this repository says so. Provider names identify integrations and sources. Trademarks belong to their owners.

## Third-party data and licensing

The [AGPL-3.0-only license](LICENSE) covers the project software. Copyright (C) 2026 Kyrylo Savytskyi. It grants no rights to third-party data. The source distribution excludes collected databases, credentials and subscriptions. Bundled example images and reference files have separate provenance. You obtain your own access and are responsible for following each provider's terms. Bundled components and reference materials retain their [third-party notices](THIRD_PARTY_NOTICES.md). The [dependency inventory](docs/dependency-inventory.md) lists package licenses. [NOTICE](NOTICE) covers attribution and trademarks.

Self-hosting and commercial use of the software are permitted under the AGPL. [Commercial use](COMMERCIAL.md) also describes alternative arrangements with MOVA.IO d.o.o. Neither includes rights to market data. Contributors keep their ownership and additionally license their own work under Apache-2.0, see the [contribution terms](CONTRIBUTION_TERMS.md).

Before enabling a collector or importing a file, check the terms for your dataset, access method and intended use. Permission to retrieve data can differ from permission to retain history, calculate indicators, use results for trading or redistribute data. See [Data Sources](docs/data-sources.md) and the [provider reference](docs/provider-reference.md).

**Providers and rights holders** can open an issue under **Issues → New issue** in this repository with the title **Data licensing or attribution**. Identify the dataset, affected file or integration, relevant terms and requested correction. Share only public references. If the concern is confidential, request a private follow-up without posting account details, contracts, credentials or data samples.
