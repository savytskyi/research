# Savytskyi Research architecture

Savytskyi Research is a self-hosted research terminal for one trusted operator. A local installation serves the application at `/`. Set `SR_WEB_BASE` before building and starting a deployment under a subpath.

```mermaid
flowchart LR
    Browser["React desks and charts"] <-->|"HTTP JSON, polled for live data"| Web["Node HTTP server"]
    Web --> Readers["Python research APIs and dataset readers"]
    Web --> Queue["Local sync requests"]
    Queue --> Scheduler["Python scheduler and tier runner"]
    Scheduler --> Collectors["Provider-specific collectors"]
    Providers["Data providers and local captures"] --> Collectors
    Collectors --> Store["DuckDB, SQLite and published files"]
    Readers -->|"Queries and local workflow state"| Store
```

## Repository layout

```text
backend/
  collectors/     Provider integrations and physical monitoring
  markets/        Asset-class domains and the energy data catalog
  analytics/      Research, signals, positioning models and derived products
  storage/        DuckDB and SQLite access, schema migrations and backup tooling
  orchestration/  Job registration, scheduling and execution
  common/         Shared paths, I/O, HTTP and instrumentation
  portability/    Full backups, restores and moves between computers
  recovery/       Operator workflows for recovering data from local uploads
  research_ai/    AI chat, MCP server and their read-only data tools
scripts/          Sync, scheduler, status and maintenance commands
frontend/         React application and local HTTP server
config/           Source, release, storage and research settings
deploy/           Native service templates, preflight and operational tooling
docs/             Architecture, development and operating guides
tests/            Python tests and fixtures
```

Import across domains with the qualified package name, for example
`from backend.storage import for_root`. Related modules can use relative imports
within their package. Python API handlers stay with the data and calculations
they expose. The Node HTTP adapters live in `frontend/server`.

Invoke Python commands as modules using the project's interpreter. For example,
`.venv/bin/python -m scripts.sync_fast --list` lists the fast tier and
`.venv/bin/python -m backend.storage locations` shows the configured databases.
Provider collectors with their own entry points are also runnable as modules.

## Web and research

- React routes compose the browser views. Desk registries own navigation and entry points for Commodities, Equities, Macro, Crypto, Options and Market Depth. Page state lives with the view, URL or chart controls that use it. Shared charts wrap the browser canvas renderer and Rust/WASM chart core. [Routes](../frontend/src/routes.tsx), [desk registries](../frontend/src/sections/), [charts](../frontend/src/charts/), [Charts integration](charts-extraction.md)
- Vite builds the React client and bundles the standalone Node HTTP server. The development and preview servers mount the same API middleware. Domain adapters validate requests, call Python or read published outputs, and return JSON. Catalog readers serve the original dataset routes and retain their file compatibility. Python owns the main research calculations and ingestion rules. [Vite configuration](../frontend/vite.config.ts), [local API](../frontend/server/localApi.ts), [catalog readers](../frontend/server/catalog/catalogData.ts)
- Most Python APIs are called as subprocesses with timeouts and output limits. Catalog and energy reads use separate persistent Python workers, and live crypto can run as a separate feed process. The web server also serves cached and published results where a request-time calculation would be expensive. [Energy workers](../frontend/server/energy/energyDb.ts), [crypto feed](../frontend/server/markets/crypto.ts)
- Live widgets poll the application API. Exchange WebSockets terminate in collectors. Options scans and AI Research support streamed responses. [Crypto polling](../frontend/src/hooks/useCryptoPoll.ts), [option scans](../frontend/server/routes/optionsScan.ts)

## Collection and storage

- The source registry and release rules drive the scheduler. Sources run through tier entry points, with manual requests queued in local state. The runner coordinates locks, subprocess timeouts, progress and outcomes. Collectors own provider requests and normalization. Dedicated lanes keep time-sensitive collection apart from some longer runs. [Source registry](../config/data_sources.json), [scheduler](../backend/orchestration/scheduler.py), [runner](../backend/orchestration/runner.py), [collector commands](collectors.md)
- The storage catalog routes datasets to DuckDB files by workload. Observations and derived research live in versioned schemas. SQLite and local files hold operational state and selected workflows. Provider archives, market-depth inputs and some published projections also live on disk. [Storage catalog](../config/storage.json)
- The storage engine coordinates cross-process access. Transactions use a per-database write lease. Readers use read-only connections or copy-on-write snapshots where supported. Production schema upgrades are explicit. [Storage engine](../backend/storage/engine.py), [directories, migrations and restore](storage.md)

## Following a research result

1. A collector fetches a release or imports an operator-supplied file. It normalizes the source's identifiers, timestamps and units and preserves provenance where available.
2. The scheduler evaluates collector outcomes and freshness separately. Storage commits and published generations give readers a consistent version while jobs prepare new data.
3. A research view queries the published inputs. An as-of query uses the revision supported by availability evidence at its cutoff. Latest-history charts can include revisions published after the original observation.
4. TypeScript adapts API responses into chart datasets. The Rust/WASM core handles chart geometry and interaction calculations, and the browser-side Canvas renderer draws the result.

The Cross-Asset page joins eligible price-return periods to macro observations. It exposes the matched sample, rolling Pearson correlation and regime summaries. Vintage-aware modes depend on coverage for the selected indicator. [Cross-asset implementation](../frontend/src/sections/macro/CrossAssetPage.tsx), [historical availability](financial-conventions.md), [Charts integration](charts-extraction.md)

## Backend request flow

`frontend/server/routes/` defines the HTTP routes and their response policies.
Domain adapters validate inputs and call Python or read published outputs.
`frontend/shared/` holds contracts and pure helpers used by Node and React.
The dataset and energy workers have separate queues and reuse read connections.
Publication IDs, dataset commit markers and file stamps govern cache invalidation.
The browser propagates cancellation for interactive reads. Durable collection and
publication jobs have independent lifetimes. Unpublished dataset routes can
return HTTP 503 with `not_published: true`.

Shared I/O and storage modules underpin provider and domain code. Orchestration
composes jobs through shared bindings. Follow the [collection lifecycle](collectors.md#scheduled-collection)
and the [plugin API](plugins.md) when adding features. To inspect Python imports
or check the dependency boundaries, run these from the repository root:

```sh
python -m scripts.maintenance.python_dependencies --json
python -m scripts.maintenance.python_dependencies --tests --check
```

## Deployment and trust boundary

Compose publishes its web port on loopback. Keep the web API on a trusted network or behind an authenticated private proxy. The browser write checks reduce cross-origin requests and rely on a reverse proxy preserving the original `Host`, including a non-default port. API clients and scheduled jobs still rely on deployment-level access controls. The optional IBKR import endpoint also checks a bearer token. Keep provider credentials in local configuration and pass them only to the server or collector environment. See [provider setup and data rights](data-sources.md).

The native Node server and Vite preview bind to loopback by default and the frontend uses a
same-origin API. For a trusted private network deployment, set `SR_WEB_HOST`
and, if needed, a comma-separated `SR_WEB_ALLOWED_HOSTS` in the server
process environment or the repository `.env`. The API can read local research and start jobs.
Keep it behind an authenticated access boundary when proxying it over a network.
