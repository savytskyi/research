# Crypto research

Open **Crypto → Research** for on-chain analytics, stablecoins, DeFi and asset fundamentals. The charts read local daily observations and can compare covered series over 90 days, one year, three years or the full published history. Crypto asset IDs are mapped explicitly to publisher IDs. Exchange listing IDs are used only for venue data.

## Publishers and coverage

| Publisher | Collected data | Coverage and access |
| --- | --- | --- |
| [Coin Metrics Community](https://docs.coinmetrics.io/getting-started/coin-metrics-community-data) | Bitcoin, Ethereum, Litecoin and Dogecoin activity, supply, issuance, fees, valuation, mining and tracked exchange flows where published | Asset and metric coverage comes from the daily catalog. Historical start dates vary. Community data is CC BY-NC 4.0. |
| [Blockchain.com](https://www.blockchain.com/explorer/charts) | Bitcoin mining difficulty and change-adjusted transaction estimates | Bitcoin NVT divides Coin Metrics current-supply market cap by Blockchain.com's estimated daily USD transaction value. |
| [Blockchair](https://blockchair.com/api/docs) and [PublicNode/Lighthouse](https://lighthouse-book.sigmaprime.io/api_validator_inclusion.html) | Ethereum daily fee burn since London, rolling 24-hour transfer volume, active validator effective balance | Transfer volume and staking history begin at first collection. Effective balance measures the stake used for consensus weighting. |
| [DefiLlama](https://api-docs.defillama.com/) | USD-pegged stablecoin supply and market cap, prices and chain breakdowns. DeFi chain and protocol TVL, lending TVL and reported borrowing balances, fees, revenue, spot DEX volumes and yield pools. | Historical charts cover selected chains, protocols, stablecoins and pools. Ranking coverage is wider. Current yield endpoints are public and have been marked for deprecation by the publisher. |
| [CoinGecko](https://docs.coingecko.com/reference/coins-markets) | Asset market cap, FDV, circulating, total and maximum supply, sector and ecosystem classifications | The free market cap endpoint provides up to a year of historical observations. Supply snapshots accumulate locally. Current endpoints can throttle keyless requests. Set `COINGECKO_DEMO_API_KEY` for the optional free Demo tier. See [CoinGecko's licensing guidance](https://support.coingecko.com/articles/1043089972-what-are-the-differences-between-commercial-and-custom-licenses). |
| [dYdX Indexer](https://docs.dydx.xyz/indexer-client/http) | Daily USD volume for BTC-USD, ETH-USD and SOL-USD perpetual markets | History covers dYdX v4 from the available publisher candles. DefiLlama's market-wide perps endpoint requires an API plan. |

Implied realized capitalization divides Coin Metrics' current-supply market cap by its published MVRV. Supply changes require observations on both dates. Stablecoin net supply changes cover the combined effects of minting, redemptions and revisions. The feeds used here provide no gross mint or redemption event history. Broad token unlock schedules remain unavailable from the collected sources. Etherscan's supply API requires a key and the Ethereum metrics in this release use the explorer and beacon sources above.

## Storage and collection

The existing daily scheduler runs `backend.markets.crypto.sync_research` and Administration shows its coverage and provider errors. A provider failure leaves the last successful observations available. Time series are written in batches to `crypto_research.duckdb` and retained across retries and publisher coverage changes. The first collection backfills public history. To refresh one group manually:

```sh
.venv/bin/python -m backend.markets.crypto.sync_research --section network
```

Other groups are `stablecoins`, `defi`, `perps` and `assets`. Use `--full` to re-request the full Coin Metrics and dYdX ranges.

Order flow reads exact completed 15-minute rollups from `state/crypto_flow_rollups` after the first request. The rollups retain minute flows, exact price-level volume totals, trade-size histogram counts and candidates for the raw detail lists. Incomplete blocks use the raw archive. Late trades and compaction change the cache key for affected source files. The cache is disposable. The original trade Parquet remains the permanent source of observations.

## Checking and repairing dYdX perpetual volume coverage

Each market has its own verified boundary. A market's observations and boundary
are committed together after pagination succeeds. The next scheduled run retries
failed markets. Incremental collection works back to the last verified day, even
after an outage longer than one page. A failed market leaves the health report
partial or failed and the collection command exits nonzero when it attempts
that market. Successful markets can still publish. Health keeps an unresolved
market error visible across targeted runs.

Run this assessment with the fixed code and the installation's configured
runtime and storage paths. It opens a read connection and works before the
coverage-table migration. Pass one suspect market as shown, or omit the market
argument to list all three. The report lists retained dates, internal gaps and the
verified boundary. A recent observation or a contiguous local range alone
provides no evidence about the publisher's earlier history.

```sh
.venv/bin/python - BTC-USD <<'PY'
import sys
from datetime import datetime, timedelta, timezone

from backend.common.common import ROOT
from backend.markets.crypto.research_providers import dydx_missing_ranges
from backend.markets.crypto.research_store import DB, DYDX_MARKETS, dydx_coverage
from backend.storage import for_root

last_closed = datetime.now(timezone.utc).date() - timedelta(days=1)
markets = sys.argv[1:] or DYDX_MARKETS
with for_root(ROOT).database_for(DB).read() as con:
    days, verified = dydx_coverage(con)
for market in markets:
    retained = days[market]
    print(market, "rows", len(retained), "first", min(retained, default=None),
          "last", max(retained, default=None), "verified through", verified.get(market))
    print("ranges without local candles", list(dydx_missing_ranges(retained, last_closed)))
PY
```

For publisher confirmation on an unverified market, run the following read-only
preview. It uses the same page traversal as collection, with an in-memory batch.
It lists publisher candles available for repair and the boundary the repair
would verify. A gap with no publisher candle remains empty.

```sh
.venv/bin/python - BTC-USD <<'PY'
import sys
from datetime import datetime, timezone

import requests

from backend.common.common import ROOT
from backend.common.data_providers import require
from backend.markets.crypto.research_providers import dydx
from backend.markets.crypto.research_store import Batch, DB, dydx_coverage
from backend.markets.crypto.research_sync import Client
from backend.storage import for_root

market = sys.argv[1]
with for_root(ROOT).database_for(DB).read() as con:
    days, verified = dydx_coverage(con)
if market in verified:
    raise SystemExit(f"{market} already verified through {verified[market]}")
require("dydx", ROOT)
batch = Batch()
with requests.Session() as session:
    dydx(Client(session, ROOT), batch, market, datetime.now(timezone.utc).date(), days[market], None)
print("available missing days", sorted(key[3].isoformat() for key in batch.points))
print("proposed boundary", batch.dydx_verified[market])
PY
```

For an approved repair, verify a current [storage backup](storage.md#updates-and-restore)
and apply the additive Crypto research migration as part of the standard
[storage update procedure](storage.md#updates-and-restore). Use the fixed code
in the maintenance environment and select each affected market.

```sh
.venv/bin/python -m backend.markets.crypto.sync_research --market BTC-USD
```

The ordinary command probes before the oldest retained candle and fetches internal
and trailing gaps for unverified markets. It preserves retained observations and
skips their dates during repair. Repeat the assessment to confirm the added dates
and persisted boundary. Check `state/crypto_research_health.json` for remaining
market errors. A failed or capped page chain leaves the affected market eligible
for ordinary retry. Reserve `--full` for a deliberate publisher re-download.

## Checking and repairing historical crypto supply changes

Use this check when stored stablecoin supply history disagrees with the publisher.

| Provider | Section | Retained supply metric | Derived metrics |
| --- | --- | --- | --- |
| Coin Metrics | `network` | `supply` | `supply_change` (1 day), `inflation` (365 days) |
| CoinGecko | `assets` | `circulating` | `supply_change` (1 day), `inflation` (365 days) |
| DefiLlama | `stablecoins` | `supply` | `net` (1 day), `week` (7 days) |

Each comparison uses exact UTC dates for the same section and entity. Daily and
weekly changes subtract the earlier level. Annual growth is
`100 × (current supply / earlier supply − 1)` and requires a strictly positive
earlier level. Missing endpoints and nonfinite results leave gaps. Stablecoin
ranking snapshots use the comparison evidence supplied in the same provider
response. Issuance and burn are provider observations.

Run this assessment with the fixed code pointed at the existing database through
the installation's configured runtime and storage paths. The read-only connection
reports counts by section, metric and action, followed by each affected key and
its stored and expected values. Retain the output with the maintenance record.

```sh
.venv/bin/python - <<'PY'
from collections import Counter

from backend.common.common import ROOT
from backend.markets.crypto.research_store import DB, supply_change_discrepancies
from backend.storage import for_root

db = for_root(ROOT).database_for(DB)
if not db.path.is_file():
    raise SystemExit("Crypto research database absent; check the runtime and storage paths")
with db.read() as con:
    rows = supply_change_discrepancies(con)
counts = Counter()
for section, entity, metric, day, stored, expected in rows:
    action = "withdraw" if expected is None else "create" if stored is None else "correct"
    counts[section, metric, action] += 1
print(dict(sorted(counts.items())))
for row in rows:
    print(*row)
PY
```

For an approved repair, review the counts and affected dates and verify a current
[storage backup](storage.md#updates-and-restore). Run the following in the
installation's maintenance environment with the fixed code. It recalculates
from the supply levels present inside the write transaction and applies only
discrepant historical derivative rows. Retained supply, provider snapshots and
other observations are preserved.

```sh
.venv/bin/python - <<'PY'
from backend.common.common import ROOT
from backend.markets.crypto.research_store import DB, reconcile_supply_changes
from backend.storage import for_root

storage = for_root(ROOT)
if not storage.database_for(DB).path.is_file():
    raise SystemExit("Crypto research database absent; check the runtime and storage paths")
with storage.write(DB) as con:
    reconcile_supply_changes(con)
PY
```

Repeat the read-only assessment. An empty count (`{}`) means the historical
derivatives agree with the retained supply. Spot-check corrected and withdrawn
dates in `/api/crypto/research` using the relevant section, entity and metric.
This repair reflects currently retained observations. Historical research at a
past cutoff still requires verified evidence available at that cutoff.
