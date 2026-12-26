# Running and measuring the terminal

Follow the [installation guide](installation.md) for a clean environment and
the starting hardware budget. Measure with the collections and archives you
plan to use.

## Hardware and limits

Multi-year intraday,
options, and order-book archives can need substantially more disk space than daily market data.
Budget separately for database files and WALs, raw captures, independent backups, and temporary
query spill. Check actual disk growth before enabling a long-running archive import.

DuckDB files can live on an HDD with working file locks. Keep storage lock files and query spill on
a local SSD if one is available. Random reads, file opens, and WAL replay can be much slower on an
HDD, especially during concurrent imports. Keep backups on separate media. Set the same storage
and admission settings in the web and collector environments. For an independent installation,
set `SR_STORAGE_ROOT` to the absolute path of that checkout in both environments so storage
honors the overrides. If you set `SR_STORAGE_DIR`, initialize that directory with
`python -m backend.storage init --dir <path>` before running `python -m backend.storage migrate`.

| Setting | Default | What it controls |
| --- | --- | --- |
| `SR_STORAGE_MEMORY_BUDGET` | 2 GB | Budget used to calculate per-operation DuckDB memory limits. Python, Node, retained idle connections, and some DuckDB allocations also use RAM. |
| `SR_STORAGE_LIGHT_SLOTS`, `SR_STORAGE_HEAVY_SLOTS` | 2, 1 | Admission limits for ordinary and bulk DuckDB operations. Time-sensitive writes can use a separate reserved slot. Reducing slots with the same budget increases the memory assigned per slot. |
| `SR_STORAGE_THREADS` | 2 | DuckDB worker threads per connection. |
| `SR_STORAGE_LOCK_TIMEOUT` | 120 s for the application storage profile | Wait limit for a storage slot or database lock. Web routes can use shorter limits. |
| `SR_MEMORY_HEAVY_STEPS` | 1 | Concurrent high-RSS collector steps. Keep at one unless there is measured headroom. |
| `SR_MEMORY_HEAVY_WAIT_SECONDS` | 10,800 | How long a high-RSS collector step waits for its slot before it reports a failure. The scheduler uses its existing retry policy. |
| `SR_STORAGE_TEMP_DIR` | `state/storage/tmp` | Query spill directory. |
| `SR_ENERGY_SERVE_CACHE_MB` | 256 | Serialized result cache in the shared Energy and Macro worker. |
| `SR_ENERGY_SERVE_READ_IDLE` | 60 s | Idle read connection lifetime for Energy and Macro. A waiting writer can reclaim it sooner. |

Use the bounded backfill jobs and keep their per-source budgets conservative while ongoing collection
and browser sessions share the host. A process with lower CPU priority can still hold a database lock.
Smaller transaction batches and fewer overlapping imports matter when the archive shares a database
with reads. See [storage configuration](storage.md) and [collector tiers](collectors.md).

## Common bottlenecks

The first Macro catalog request after a server restart or a new publication can wait behind a
fundamentals write, WAL replay, or a full admission queue. The selector loads its provider codes in
one narrow query and reuses the result for that publication. Later requests still check the latest
published generation. Hardware, overlapping collection, and the size of the WAL affect cold timings.

Two ordinary slots leave more memory for WAL replay at the same budget. Under concurrent usage,
that can increase `slot_wait` even as database opens get faster. `SR_STORAGE_LOCK_TIMEOUT` controls
how long storage waits for a slot or database lock. Adjust slot count, memory budget, and threads
together based on replay needs and actual host memory pressure.

Large Market Depth replays and archive research can take longer than current-data requests. During a
storage incident, the operator can keep historical jobs and maintenance paused while current
collection continues. Resume paused work only after the storage investigation clears it.

## Measuring performance

Use the application with scheduled collection running and record one cold and several warm loads per
section. Use a fresh browser context for a cold page and leave the database and operating-system caches
in their natural state. Record which collectors or backfills were active. Measure heavy historical replays separately and verify a dashboard request can
finish while one is running.

| Section | Representative route and work |
| --- | --- |
| Equities | Market overview and an instrument chart with local history |
| Commodities | Futures overview and a benchmark history |
| Macro | Indicator catalog and one published series |
| Crypto | Markets overview and a selected asset's short-range chart |
| Market Depth | Archive catalog, session detail, and a bounded replay |
| Administration | Data Sources and the scheduler's latest run status |

In DevTools, capture request count, transferred bytes, initial render, and chart-ready time. API
responses expose `Server-Timing` phases for work before JSON serialization, JSON serialization,
and compression when applied. The handler phase includes worker startup, queueing, DuckDB access,
and data transformation. Use the existing structured storage logs to distinguish `slot_wait`,
`lock_wait_read`, `open_read`, and write transaction times. The recorded `read` phase includes lock
and connection setup, so its duration alone cannot identify slow SQL. Use a query profile on a
fixture or a protected copy when SQL still appears to dominate.

Compare CPU, RSS, and swap rates from the host monitor during the same window and check that
the scheduled jobs continued completing. Compare actual collector outcomes and backlog before and
after a change. Report the archive ranges and provider availability alongside timings.
