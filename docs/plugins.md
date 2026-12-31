# Research plugins, API v1

The web process discovers installed plugins from a registry outside the core checkout. An independent Git repository supplies a manifest, a browser ES module and a Python or Node service. The browser module is loaded from the trusted-local instance at runtime. The web process supervises the service and sends it versioned JSON over stdin and stdout. The core build works with zero plugins and needs no plugin repository access.

## Install on a private host

Set `SR_PLUGIN_TRUSTED_LOCAL=1` in the host environment or the core `.env` and restart the web service only after confirming that the dashboard, backend listener and every forwarding proxy are restricted to trusted operators. Installing, enabling, configuring and removing plugins needs the [administrator password](disaster-recovery.md#administrator-password), because plugin code runs as the web service account. Upgrading an installed plugin and rolling it back need no password. An upgrade accepts only commits on the default branch of the approved repository or under one of its tags, because GitHub also serves commits from forks and pull requests at the same address. Public or shared deployments should leave the setting unset. Use HTTPS at the private access proxy and preserve the original Host and app base for the same-origin write checks.

| Setting | Purpose |
| --- | --- |
| `SR_PLUGIN_TRUSTED_LOCAL` | Set to `1` to enable plugins and plugin administration for the trusted deployment. Defaults to disabled. |
| `SR_PLUGIN_ROOT` | Absolute private state directory outside the checkout. Defaults to `~/.local/share/savytskyi-research/plugins`. Use a separate root per web instance and include it in private backups. |
| `SR_PLUGIN_DEV_ROOT` | Optional parent directory for local development repositories. Leave unset on regular installations to disable local sources. |
| `SR_PLUGIN_RECOVERY_COPIES` | Verified recovery copies to keep per plugin. Defaults to 3. The minimum is 1; other values use the default. |
| `SR_PLUGIN_PYTHON` | Optional absolute path to the host-managed Python interpreter for plugin services. Provision approved dependencies in a dedicated environment before enabling a Python plugin. Defaults to `python3` on PATH. A restore creates this environment from the package list in the backup and saves its path. |

Open Administration → Plugins, paste a reviewed GitHub repository URL, then install and enable it. You can enter a release tag or full commit SHA. A blank revision pins the default branch HEAD at install time. Public HTTPS fetches work anonymously. Private repositories use the service account's existing HTTPS helper or SSH configuration. The installer tries SSH if it cannot fetch an HTTPS GitHub URL. Give the service account read-only deployment access, configure SSH host verification and keep credentials out of repository URLs. Version one accepts regular, tracked files in the release tree, up to 512 files and 16 MiB. Build dependencies and bundling belong in the plugin repository's release process. The installer deliberately has no dependency-install or package-script step. It stores the resolved SHA. Updates require an explicit pinned upgrade.

The frontend bundle is a single `.mjs` without source maps. Ship a pinned release tree containing this artifact. Preserve the exact pinned revision when reviewing code. An administrator can explicitly compare stable release tags or query a pinned revision, upgrade to a reviewed revision, or roll back to the previous compatible revision. Disable stops the worker and removes routes and assets from the available plugin registry. Uninstall removes installed code and settings while retaining data and job history. The only automatic deletion is that of surplus [recovery copies](#recovery-copies). To deliberately retire data, stop the web service, back up the plugin root and remove the named plugin data and associated retained registry entry during maintenance.

Compose uses a persistent named volume outside the image. Keep the same service UID for that volume and mount any Git deploy credentials privately at runtime.

Keep one web process per plugin root. Its SQLite ownership lock prevents duplicate supervisors. The existing Python scheduler remains responsible for core collectors. The web supervisor owns plugin interval jobs. It durably claims one UTC interval slot before calling a job and skips elapsed slots after downtime. A crash can lose an in-flight slot. The next interval runs normally. A job can declare `enabledSetting` referencing a non-secret setting. Only the exact value `true` enables its automatic slots. Jobs should use the provided slot as an idempotency key and make their own catch-up decisions from stored history. Plugin failures are isolated from core startup. Repeated starts are attempted by the supervisor. Operational diagnostics include backend health, artifact presence, claimed jobs and recent sanitized failures from the current web process.

## Develop and release independently

- Keep the core and plugin Git checkouts as siblings. Use fixture data, a disposable plugin root and a loopback web instance. Set `SR_PLUGIN_TRUSTED_LOCAL=1` on the fixture server and set `SR_PLUGIN_DEV_ROOT` to the parent of the development plugin checkout. Build the plugin browser bundle with its own locked tools and test it against API v1 on the intended core revision. Test opening retained data and upgrading or rolling back on a disposable generation.
- Commit the built `.mjs` with its manifest and service. Review the exact release tree for private datasets, credentials and source maps before tagging it. Use a full commit SHA when installing a release. To update, stage the new revision and test health, routes and the next interval job before rolling it out. Keep the prior revision, interpreter, data backup and settings available for rollback.
- Provision Python dependencies outside the core checkout and plugin release tree. On a host running multiple Python plugins, resolve their reviewed requirements together for the host's Python version and platform. Keep a fully pinned, hash-checked lock and its wheel set with the private deployment records. Build a fresh environment before switching interpreters, run `python -m pip check` and smoke-test each service's imports and native operations. A wheel-only, offline restore with `python -m pip install --no-index --find-links "$WHEELS" --require-hashes -r "$LOCK"` verifies that the same environment can be provisioned again. Never provision from mutable branches or have core deployment run plugin package installers.
- Set `SR_PLUGIN_PYTHON` to that environment's absolute interpreter path in persistent host configuration. Preserve it and `SR_PLUGIN_ROOT` from one core deployment to the next. Core build, core Python updates and web restarts reuse the separate plugin environment. Rebuild it when the base interpreter or approved plugin dependencies change. After a private core deployment, check the installed SHAs, backend health, enabled settings, data continuity and job slots in Administration.
- Build distribution artifacts from a reviewed clean core tree with no plugin root, private checkouts, deployment credentials or cached plugin bundles in its inputs. Run the core distribution checks on the source archive and client and demo output before any distribution.

## Manifest

Place `research-plugin.json` in the repository root.

```json
{
  "id": "org.example.research",
  "name": "Example Research",
  "description": "A research view with scheduled observations.",
  "version": "1.0.0",
  "apiVersion": 1,
  "backend": { "runtime": "python3", "entry": "service.py" },
  "frontend": "frontend.mjs",
  "pages": [
    { "id": "overview", "label": "Overview", "area": "physical", "section": "physical" },
    { "id": "shipping", "label": "Shipping data", "area": "physical", "section": "physical", "subject": "shipping" }
  ],
  "panels": [{ "id": "summary", "slot": "dashboard.market-pulse" }],
  "capabilities": [],
  "settings": [{ "id": "scale", "label": "Scale", "default": "10" }],
  "jobs": [{ "id": "collect", "intervalSeconds": 60 }],
  "dataVersion": 1,
  "readsDataVersions": [1]
}
```

The global ID is reverse-domain style. Contribution IDs are lowercase slugs, unique within their respective lists. `apiVersion` binds both front and backend to the core plugin API. A page is always available at `/plugins/<id>/<page>`. The shell places it under an existing area and section by ID, or embeds it as a block in an existing subject. Missing sections fall back to the area's first section when the area exists. Missing areas fall back to Administration. An unknown subject falls back to a standalone page. Plugin URLs and contribution IDs are namespaced. An unknown slot mounts nothing. Supported slots are `dashboard.market-pulse`, `subject.<area-id>.<subject-id>` for rendered subjects, and `subject.quantlab.actions`. Use the area `quantlab` to place a page in the QuantLab navigation. Use IDs from the core desk registry and navigation definitions.

A panel in `subject.quantlab.actions` appears beside the research links of price, Market Depth, volatility, EIA and positioning charts. Its view receives a `context` property with what the chart shows: always `chart`, and `instrument`, `timeframe` or `series` where they apply. Market Depth (`chart: 'depth'`) adds `side`, `price`, `quantity` and `time` of the level that was last clicked. Render nothing for a context the plugin does not support.

A page may declare `desk` instead of `area` to create a market within an asset-class selector. The desk contributes `/<desk>/<page-id>` as an alternate URL alongside the canonical plugin URL. Choose a page ID with no existing route at that URL. A Python backend may ask for up to ten seconds of graceful shutdown with `backend.shutdownSeconds`.

Settings are string values. `required` blocks startup for an empty or missing value. `secret` hides the input and disallows manifest defaults. Values are write-only through the admin API and stored under the plugin root in a mode-0600 registry. Backups must protect this file. The child receives only declared configuration values for its own plugin.

## Research tools

An optional `aiResearch` block makes a plugin's data available to [AI Research](ai-research.md), in the chat and over
MCP. It describes datasets and read-only tools. The core validates it when the plugin is installed and adds the tools
while the plugin is enabled.

```json
"aiResearch": {
  "datasets": [{
    "id": "incidents", "name": "Incidents", "description": "Reported incidents since 2016.", "domain": "physical",
    "providers": ["ukmto"], "tools": ["incidents"], "frequency": "daily",
    "columns": { "damage": "null means not stated" }, "units": {}, "notes": [], "page": "/plugins/org.example.research/overview"
  }],
  "tools": [{
    "id": "incidents", "description": "List incidents, newest first.", "endpoint": "history",
    "path": "items", "include": ["total"], "providers": ["ukmto"],
    "params": { "from": { "type": "string", "description": "First date, YYYY-MM-DD" } }
  }]
}
```

| Field | Meaning |
| --- | --- |
| `endpoint` | A `GET` path of the plugin backend, without a query. Other methods are never called. |
| `path` | The default part of the answer, such as a list of rows. `include` adds single values beside it. |
| `params` | Query parameters the model can set: `string`, `integer`, `number` or `boolean`, with optional `description`, `required` and `enum`. `fixed` sets others. |
| `providers` | Provider IDs of `config/data_providers.json`. They decide whether an external AI service may receive the values. Without them, values stay on the installation. |
| `metadata` | `true` for status and coverage answers without provider values. |
| `notes` | Units and limits that the model must know. |

Every tool also accepts `path`, `filters`, `fields`, `order_by`, `descending`, `limit` and `offset`, so an endpoint
needs no extra parameters for them. Numbers sent as text sort as numbers. Do calculations in the plugin backend.
Older cores ignore the block.

## Browser SDK

The module exports `activate(sdk)` and returns `{ pages, panels }`, maps of declared contribution IDs to React components. Each receives `{ id, role, theme }`. Use `sdk.React` to create components and hooks, and `sdk.Link` for host routing. Bundle using the same single module contract and keep React external to your build. Use host style tokens such as `bg-panel`, `border-edge`, `text-foreground`, `text-muted`, `text-accent-text` and the installed typographic defaults. The default yellow and Graphite Blue palettes use the same tokens.

- `sdk.get(path, signal?)` and `sdk.post(path, body)` call the plugin's own JSON API. Paths begin with `/`. In trusted-local mode, both methods are available.
- `sdk.Chart({config, datasets, height?})` accepts core chart configuration v1 and inline engine-neutral datasets. It runs the existing chart renderer, including theme updates, zoom, hover/crosshair, range controls and the optional brush where the chart kind supports them. The types come from `@savytskyi/charts` (`dist/core/config.d.ts` and `dist/core/types.d.ts`). Time is UTC epoch milliseconds, series are ascending and gaps are `null`.
- `sdk.TimeSeriesChart` renders the host row-based time-series chart. Pass date-keyed rows, named series, units and optional time-axis and brush settings. `sdk.NgaMap` renders the shared maritime map from geographic features and accepts caller-supplied accessible labels and captions.
- `sdk.useApi` manages request state and cancellation. `sdk.PageHeader`, `sdk.PhysicalPanel` and `sdk.SourceLink` render the host page heading, evidence panel and external provenance links.
- `sdk.LoadingState`, `sdk.ErrorState`, `sdk.NoData`, `sdk.RefreshStatus` and `sdk.PageHeader` provide shared presentation. `sdk.ComparisonChart` uses the existing interactive time-series comparison renderer. An error boundary protects the surrounding shell from component errors.
- Pages report stable revision strings from backend health to show the native navigation dot. The browser marks a displayed revision read after the page is visible. Plugin read state is local to the browser. Refreshing while a newer revision arrives does not acknowledge the newer revision automatically.

A page can offer a place to other plugins with `sdk.PluginSlot({slot, context?})`. It renders the panels that
installed plugins declare for that slot, and nothing without one. Name the slot `subject.<area>.<page>`, as in
`subject.market-depth.walls`. Render it only when `sdk.PluginSlot` exists, because older cores lack it.

Plugins can reuse host chart components through `sdk.charts` and the archive
instrument selector, coverage calendar and Heatmap through `sdk.depth`. The
Heatmap accepts optional annotation drawing, tooltip and selection callbacks.
These contributions use the host React instance and the same Charts build as
the built-in views.

## Service protocol

Send one UTF-8 JSON object per line. Frames are capped at 2 MiB from the host and 8 MiB from the service. Reserve stdout for protocol frames. Each core request has `{id, method, params}`. Reply with `{id, ok: true, result}` or `{id, ok: false}`. Use one response per request; the core can have multiple in flight. Handle EOF by exiting and close plugin-owned resources on termination. A crashed or nonresponsive process is replaced.

| Method | Parameters and result |
| --- | --- |
| `hello` | Receives `{apiVersion, dataVersion, dataDirectory, settings}`. Open or migrate storage, then respond with `{apiVersion: 1}`. |
| `health` | Return `{healthy: true, updates: {pageId: "stable-revision"}}`. Only send a new revision after new output was committed. |
| `request` | Receives `{method, path, query, body?}`; query is an array of key/value pairs. Return `{status, data}` with a JSON body. |
| `job` | Receives `{id, scheduled}` with scheduled UTC epoch seconds. Respond after completion. The default deadline is 60 seconds. A job may declare `timeoutSeconds` from 1 to 3600. Keep the service responsive to API requests during long jobs. |

Backends needing long-running queries can declare `backend.requestTimeoutSeconds`
between 1 and 900. With this setting, the host may also send a `cancel` frame
with `params: {id}` when the request disconnects or times out. Stop work for
that ID and send its ordinary reply so the worker can release the request slot.

Plugin-owned providers and research models are services or scheduled jobs behind the same namespace. The core's route, provider and job registries are not writable through this protocol. For selected read-only capabilities, declare them and send `{id, call, params}` from the plugin. The host replies with `{reply: id, ok, result?}`. Avoid waiting synchronously for a reply in a protocol loop that has stopped reading stdin.

| Capability | Parameters and data |
| --- | --- |
| `market.instruments` | Optional `instrument` (current live crypto listing ID). Returns listings visible in the core crypto catalog. |
| `market.futures-bars` | `product`, `interval` (`1d` or `1w`), optional `contract`. Returns the chart service's stored bars with its quality metadata. These are as stored. Apply the repository's point-in-time evidence rules before historical simulation. |
| `market.crypto-snapshot` | `instrument` (live listing ID). Returns the current published market and depth observations for an already collected instrument. |
| `market.crypto-subscribe` | `{instrument, enabled}` attaches or detaches a snapshot subscriber, up to eight instruments per process. While attached, the core sends `{event: "market.crypto-snapshot", instrument, snapshot}` on feed publications. Slow readers can miss snapshots. Call the snapshot method for the current state. A feed exit sends an empty snapshot. This does not start provider collection. |
| `market.crypto-books` | Returns `{version: 1, socket}` for the local live collector. A plugin that needs executable depth can maintain a subscription on this channel. Pass `archive: true` to also receive the root, Python executable and host home for the existing read-only archive command. |
| `market.depth-archive` | Returns `{version: 1, root, executable, home}` for the existing read-only command. Works independently of live feed availability. An optional `paths` object supplies configured archive and storage path overrides. |
| `research.quantlab` | Returns the same host details as `market.depth-archive`, for [signal studies](#quantlab-extensions) in the plugin's own jobs. |

Use the returned interpreter to run
`python -m backend.markets.crypto.market_history --root ROOT --low-priority`
from the core root with `SR_STORAGE_PRODUCTION_READONLY=1`. Send an operation
per JSON line and exit or reuse the process. Use bounded windows for multi-day
research. `market-depth-catalog`, `market-depth-events` and `market-depth-book`
resolve a verified publication at the supplied cutoff. `replay-coverage` reports
sampled and trade bounds. `replay-books` accepts `native: true` for all
retained levels within each bounded window. `sampled-books` with
`source: "recorded"` returns validated reconstructed states.
`incremental-events` and `trade-events` accept `instrument`, UTC millisecond
`start` and `stop` up to ten minutes apart, and a `limit` up to 5,000.
Shorten an incremental window if it exceeds the limit. Trade rows carry
UTC microseconds, native decimal price and quantity, aggressor and fill
count. Pass the returned `next` cursor as `after` with the same window.
Listing metadata supplies quote, base and native quantity units. Crypto
trade times alone cannot attest to point-in-time availability.


Each line is `{"op": "...", ...parameters}` when using the local
command. For a multi-day scan, iterate adjacent half-open windows and page
each window before moving on. For example, the following parameters select
one minute of BTCUSDT trades and one minute of reconstructed book states.

| Operation | Example parameters |
| --- | --- |
| `catalog` | `{}` |
| `trade-events` | `{"instrument":"binance:spot:BTCUSDT","start":1797775200000,"stop":1797775260000,"limit":500}` |
| `sampled-books` | `{"instruments":["binance:spot:BTCUSDT"],"start":1797775200000,"stop":1797775260000,"step":5000,"source":"recorded"}` |

For depth gaps, check the recorded quality and reset events alongside sample
timestamps. An interval missing from the archive has unknown liquidity.
Normalize only using the listing's quantity model. Inverse USD-face
contracts convert to base units as `native_quantity × face_value / price`.


### Debugging a plugin process

The host discards a plugin's standard error, because it can contain credentials, and reports only the exit code. To see a traceback, run the entry point yourself with the interpreter the plugin uses, for example `python3 service.py`, and send it request lines on standard input. For problems in a running service, write your own log to the plugin's data directory, which is its `HOME`.

### QuantLab extensions

`"research": {"entry": "signals.py"}` in the manifest names a Python module that adds signals, outcomes and [execution models](quantlab-strategies.md#extension-interface) to QuantLab. While the plugin is enabled, each QuantLab signal process imports the module and calls `register(registry)`. It runs in the core Python environment, not in the plugin service, and can import sibling modules with relative imports. A module that fails to load is reported in the catalog and leaves the public signals working. The [interface](quantlab-signals.md#extension-interface) and an [example plugin](examples/quantlab-extension) are in this repository. The repository tracks no plugin manifest, so add this `research-plugin.json` to your copy of the example:

```json
{
  "id": "org.example.levels", "name": "Example levels", "description": "A research extension.", "version": "1.0.0", "apiVersion": 1,
  "backend": { "runtime": "python3", "entry": "service.py" }, "frontend": "frontend.mjs", "research": { "entry": "signals.py" },
  "pages": [], "panels": [], "jobs": [], "dataVersion": 1, "readsDataVersions": [1]
}
```

To run longer studies from its own jobs, a plugin declares `research.quantlab` and starts `python -m backend.analytics.quantlab.signals --root ROOT --extension ID=PATH` with the returned interpreter, from the core root. Results belong in the plugin's data directory.

### Validated crypto books

The capability supplies a per-instance Unix socket inside a private directory. Use a persistent connection for the subscription and bind every request to `version: 1`. Responses use UTF-8 JSON lines. Recorded views can send event frames before the final view. Requests are limited to 128 KiB and responses to 32 MiB. The collector admits up to eight connections.

- `catalog` optionally requests extra spot providers with `venues`. It returns normalized listings, current flow selection, standard book IDs and a catalog revision.
- After calling `catalog` on a new connection, `subscribe` replaces that connection's requested instrument IDs in `books`, `marks`, `bars` and `delivery`. Each list is limited to 512 IDs. Only active listings are collected. Explicit flow book opt-outs are honored. Existing flow books share their provider subscriptions. Closing the connection releases its collection requests. Use `record: true` to opt into bounded book-event and disconnect capture. An overflow is signaled and recorded event continuity is lost.
- `view` takes a coherent book barrier at the collector. The response includes its UTC timestamp, catalog revision, subscribed IDs, marks, transport state and removed books. `coverage` maps each valid book to its `feed` (`full` or `fast`) and `levels`, the depth to which it is validated. Size orders within those levels. Exchanges are collected by separate processes. If one cannot answer in time, its books are listed in `removed` and the others are returned. A full book includes decimal string price and quantity pairs, timestamp and sequence metadata, continuity generation, level IDs and the collector session. Updates within the same generation can be index patches referencing the previous revision. Pass `pricePatches: true` in the view request for patches keyed by level identity when unchanged levels move within the book. A new connection or reset starts with full books. Feed confirmations are returned separately and may clear between views.
- A separate short-lived connection can query `observations` with `exchange`, `feed` (`bars`, `funding` or `delivery`), up to 32 `instruments`, and integer UTC millisecond `start`, `stop`, `cutoff` and optional bar `interval`. The collector uses existing storage read admission and publication-time filters. Core database handles stay in the collector.

The direct channel keeps book traffic out of the web process and shares the existing validated collector. Plugins must discard book caches after a disconnect and reissue their subscription. Book barriers are taken when requested, so a scanner can capture coherent views at its evaluation and simulated arrival boundaries.

## Storage and upgrade

The core predominantly uses DuckDB with write leases and read snapshots, plus SQLite for operational state. Plugins never receive credentials or connections to those stores through the protocol. Keep each plugin's database under the assigned directory. SQLite provides its own write locking. A plugin that uses DuckDB should maintain one writer and own all file coordination, including startup after a terminated parent. Use transactions and verify every migration against retained data.

A full backup includes the installed package and the whole data directory. An optional `persistence` object describes data that need not be kept:

```json
"persistence": { "exclude": ["cache/*"], "recovery": "Prices are downloaded again after a restore." }
```

`exclude` has up to 32 patterns relative to the data directory. Exclude only files the plugin recreates by itself. After a restore the plugin is disabled until the user enables it. See [recovery](disaster-recovery.md#plugins).

`readsDataVersions` lists the data versions the release can open. Make incompatible revisions explicit. On a revision change, the supervisor stops the previous worker, copies its data into a candidate directory and tests the replacement there. On success it records the new generation. On failure it keeps the original registry pointer and the previous worker is restarted. Rollback starts the previous code with the current data only when declared compatible. A rollback must retain newer schema objects it does not use. Migration generations consume private disk space. Take a backup and budget for a full copy before upgrading a large plugin.

### Recovery copies

Each upgrade, and each rollback, leaves the previous data directory under `data/<plugin id>/` as a recovery copy. Rollback does not read these copies: it runs the previous code on a copy of the current data. They are for manual recovery.

After a successful change the web service records the new recovery copy and removes surplus ones in the background, holding the plugin storage lock. The next administration operation interrupts this work, and it starts again afterwards. It also resumes when the web service starts.

- A copy gets a manifest (`.recovery-copy.json` with the size and SHA-256 of every file) when all files are readable, every SQLite database passes `quick_check` and every DuckDB database opens with its catalog. DuckDB table contents are not scanned. A copy is verified when a full read matches its manifest and the databases pass again.
- Nothing is removed unless the newest copy is verified. Then verified copies beyond the newest `SR_PLUGIN_RECOVERY_COPIES` are removed. The active data, unverified copies, links and directories with other names are always kept.
- Copies are ordered by the upgrade sequence in the registry. Older copies outside that sequence count as older and are ordered by creation time.
- Copies made before manifests existed are unverified and stay until an administrator chooses **Verify and clean up** in Administration → Plugins. This reads them in full.
- A removal first renames the directory to `.trash-<name>`. An interrupted one is finished at the next start.

To see what would be removed without changing anything, also while the dashboard runs:

```sh
node --experimental-strip-types frontend/scripts/pluginCopies.ts            # current state
node --experimental-strip-types frontend/scripts/pluginCopies.ts --verify   # as if all copies had been verified; reads all of them
```

## Security and licensing

Version one runs trusted code reviewed by an administrator. The child has a minimal environment, a private data directory, no exposed service port, and explicit allowlisted protocol calls. Native processes still run under the web service account and share its OS filesystem and network permissions. Set up OS restrictions where needed. Browser extensions run in the same origin as the dashboard and are trusted with the trusted operator's access. Capabilities enforce only the routed core calls. They do not sandbox a process or browser module. Keep the deployment on a private HTTPS boundary and proprietary logic server-side. An authorized browser can inspect any JavaScript delivered to it. The runtime exposes only the configured browser entry point, with no-store caching, and rejects source map directives during staging.

The core remains AGPL-3.0-only. The process and repository boundary is an engineering decision. It does not determine whether an extension raises AGPL obligations. Review the license and the intended distribution and integration before distributing the core and any proprietary plugin. The project grants no additional permission or exception for plugins. QuantLab extensions need particular care, because they run in the core Python environment and import its modules. The [contribution terms](../CONTRIBUTION_TERMS.md) apply to work submitted to this repository, not to plugins kept elsewhere. Release artifacts are built from the core tree. The runtime rejects plugin storage within that tree, and core releases never fetch plugin repositories.

## Supported boundary and local Python dependencies

The supported cross-repository interfaces are the manifest and service protocol
(`apiVersion: 1`), the browser SDK (`sdk.apiVersion: 1`), the declared capabilities
and commands above, and the QuantLab Python extension contract. The latter is
[`backend.analytics.quantlab.plugin_api`](../backend/analytics/quantlab/plugin_api.py):
its `API_VERSION` is 1, and an extension can set `PYTHON_API_VERSION = 1` to
reject an incompatible core before `register` runs. The facade exports `Signal`,
`Outcome`, `ExecutionModel`, `Param`, `Request`, `Observations`, `Unavailable`,
the signal and availability constants, time constants and conversion helpers,
and `exits` and `measured` for custom outcomes. The loader supplies a scoped
registry with `signal`, `outcome` and `execution`; its read-only `history`
methods are listed in [the QuantLab interface](quantlab-signals.md#extension-interface).
Existing extensions without `PYTHON_API_VERSION` remain valid. API v1 changes
only by additive, compatible updates; incompatible behavior requires a new
version and an explicit migration. The manifest/service and QuantLab Python
versions are checked separately.

Core `backend.*` modules outside the documented facade are implementation
details. Prefer the versioned interfaces above. Compatibility for direct imports
requires testing against each core revision.

## Charts

Use the host SDK's `Chart` for preloaded datasets and a serializable chart
configuration, or `ComparisonChart` and `TimeSeriesChart` for the
dashboard's supported convenience props. These host components use the same
engine and React instance as Research. A standalone React plugin UI may
install the versioned `@savytskyi/charts` package and use its public exports.
Keep dataset retrieval and proprietary overlays in plugin code and pass the
resulting data or drawing callback to Charts.
