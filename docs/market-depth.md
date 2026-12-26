# Market Depth Heatmap

The Savytskyi Research Market Depth workspace displays order book depth and executed trades.

Open **Market Depth → Heatmap**. Select **Depth Archive** for published
recordings or **Live and historical crypto** for the shared crypto collector.
Both sources display observed resting depth and executed trades.

## Depth Archive import format

Set `SR_DEPTH_ARCHIVE_ROOT` to a directory containing a prepared Depth Archive.
Historical Market Depth uses user-supplied data. Users are responsible for
obtaining permissions for storage, processing, replay, display and any
redistribution of data or derived outputs.

A version 1 archive contains these files.

- **`depth-catalog.json`** sets `contract` to `depth.archive`, `version` to
  `1` and `raw_schema_version` to `"1"`. Its `recordings` array identifies each
  recording by `source`, with its archive-relative `artifact`, `status`
  (`complete`, `partial` or `failed`), `rows`, `schema_version`,
  `raw_sha256`, `output_sha256`, and `coverage`. Coverage lists timestamp
  bounds and recorded instruments, including alias, symbol, exchange,
  instrument type and trading dates. The catalog may also record previously
  published `generations`. Keep source IDs and relative paths stable.
- **Event Parquet** uses footer metadata `depth.schema_version=1`. Its
  typed columns represent instrument definitions, trades, depth and order
  updates, with `source` supplied by the catalog. Keep native events in recording order.
  `timestamp_ns` is UTC epoch nanoseconds. `sequence` orders updates within a
  recording. `price_ticks` and `quantity` use the instrument's recorded tick
  size (`pips`) and size multiplier. Preserve unknown fields as null.
  Replay uses event tags 0 (instrument definition), 1 (trade), 2 (absolute
  depth), 6 (market mode change), 7 (control message), 11 (order add),
  12 (order replace), 13 (order removal), and 14 (instrument removal).
  Tag 6 preserves the instrument lifecycle. Mode code 2 invalidates book
  continuity. Tag 14 ends the lifecycle and a new tag 0 starts a fresh book.
  Convert ticks to prices by multiplying by `pips` and convert raw quantity
  to display units by dividing by `size_multiplier`. Trade ticks can be fractional.
  Use the
  following Parquet columns for session replay and historical analytics.

  | Columns | Type and meaning |
  | --- | --- |
  | `sequence`, `timestamp_ns` | `int64`. Keep sequence and timestamp ordered. |
  | `offset`, `record_bytes` | Optional `int64`. Preserve the original wire position and byte count when supplied. |
  | `tag`, `mode_code` | `int16`. The tag identifies the event and the mode code applies to mode changes. |
  | `type`, `alias`, `symbol`, `exchange`, `instrument_type`, `order_id`, `message_type`, `time_unit` | Strings. Use `INSTRUMENT_ADDED`, `DEPTH`, `MBO_SEND`, `MBO_REPLACE`, `MBO_CANCEL` and `TRADE` for the corresponding event roles. |
  | `pips`, `size_multiplier`, `price_ticks` | `float64`. Definition rows supply positive tick size and size multiplier. |
  | `quantity`, `interval` | `int32`. Zero quantity removes an absolute depth level. |
  | `is_bid`, `is_bid_aggressor`, `is_otc`, `flag_1`, `flag_2` | Booleans. Null aggressor means unknown. |
  | `raw_record` | Optional binary. Original record payload bytes, kept with the imported event for reconciliation. |
- **Publication metadata** in the catalog's `publication` object records `id`,
  `dataset_version`, verified `published_at`, `canonical_key`, and one
  `sources` entry per recording with sorted half-open sequence `spans` and
  `withheld` intervals. Recordings must be available by the research cutoff.
- **Published coverage** is required for the session viewer. `publication.liquidity`
  points to the archive-relative publication directory containing `build.json`,
  `liquidity.duckdb` and its referenced files. `liquidity_identity` lists the
  publication's file identities and checksums. The build pins the canonical
  spans and raw artifact generations. The viewer reads the published
  `coverage_daily`, `recording_segments`, `coverage_gaps` and `liquidity_daily`
  tables. Publish metadata after its referenced files are available.

For a viewer-only installation, set `data_root` in the private
`state/market_depth_viewer.json`. Optionally set `mirror_root` to switch to a
local mirror when a complete catalog appears there. The scheduled job checks
that publication and writes a Data Sources summary. Use
`python -m backend.markets.market_depth.sync --rehash` to verify its checksums.
Existing archives remain readable in place.

To explicitly import verified recordings into the local event database, set
`SR_DEPTH_ARCHIVE_ROOT` and run `python -m backend.markets.market_depth sync`.
Each verified recording is staged in the local database, so retrying an
interrupted import can reuse its finished work. Native readers stay on the
last committed catalog until all required recordings and publication
artifacts pass validation. The importer then publishes the catalog, event
rows, and checkpoint in one transaction. Allow temporary database space
for the recordings being replaced during publication.

Artifact references use paths relative to the archive root. The importer
resolves symlinks before checking containment and opens only local files
inside the archive.

## Producer dependencies and legacy compatibility

Research takes typed events and publication evidence from local Parquet
archives. It has no recorder, SDK, executable, publisher
repository dependency, or producer-specific service and environment variables.
The importer can retain and reconcile original record bytes as opaque evidence.
Any conversion from an original recording to the archive contract happens
outside Research.

| Area | Active path and reason for retained references |
| --- | --- |
| Archive files | The importer and in-place reader use the same event contract. A producer may also publish the catalog as `<producer>-catalog.json` with a `<producer>.catalog` contract, and use its own prefix for the `schema_version` footer. An archive may contain only one such catalog. Native recording IDs, relative paths, aliases such as `@BMD` and `@BNF`, timestamps, order IDs, trades and producer metadata remain as recorded. Seasonality uses publication session rules and exchange metadata. [Compatibility code](../backend/markets/market_depth/compatibility.py) resolves `@BNF` only for older UTC listings whose exchange is unspecified. |
| DuckDB | Active native tables use `depth_*` names. The [catalog, events and staging migrations](../backend/storage/schema/market_depth/archive_import/) were reissued with neutral identifiers. Their `.replaces` files list the checksums of the released versions, so databases that applied those keep their recorded steps and are not migrated again. The [rename migration](../backend/storage/schema/market_depth/depth_archive/0001_canonical_tables.sql) preserves rows, staged imports, and catalog/publication metadata in place. |
| Retired live recording | The open-recording follower, provisional event reads, promotion deletes and live status display are retired. The [live schema receipt](../backend/storage/schema/market_depth_live/live_recording/0001_live_events.retired) matches the checksum already applied on old installs and skips the old table on fresh installs. Existing `market_depth_live.duckdb` files stay in storage inventory and backups. Any provisional observations still in them remain available for read-only inspection and are excluded from canonical queries. Current native API responses retain the `provisional` column, set to false. |
| Operations and settings | `SR_DEPTH_ARCHIVE_ROOT`, `state/market_depth_viewer.json` and its `data_root` and `mirror_root` fields continue to work. Backup and storage adoption recognize the archive folder as `market-depth-mirror` or another `*-mirror` name. |
| Source notices and distribution | The [provider registry](provider-reference.md#depth_archive--user-supplied-historical-market-depth) describes user-supplied archives without naming a vendor. The source guide retains applicable attribution and contract references. Git, source-export, Docker and distribution filters continue to exclude proprietary `.bmd`, `.bmf` and `.bmo` recordings. Tests exercise these exclusions and the producer-named read paths. |

## Canonical identities and native evidence

| Entity | Identity and data |
| --- | --- |
| Connector and source | Connector kind plus a configured source ID and label. The source represents the configured Depth Archive. |
| Instrument and contract | Exchange and product root, exchange symbol and native delivery code. A one-digit delivery year remains a native code. Resolving it to a century and decade across archives requires independently sourced contract metadata. |
| Source instrument | Native alias and instrument type. Definitions and segment metadata supply tick size and size multiplier. The raw generation retains currency, monetary multiplier, and feed-specific metadata. |
| Trading session | Source, contract and trading date, with explicit UTC bounds and an exchange-specific trading rule. Session, capture and book coverage are separate concepts. |
| Capture and publication | Native source name and alias, raw artifact, raw and output SHA-256, schema revision, publication revision, time ranges, native event counts and coverage. |
| Events | A raw generation and native sequence identify each event. Canonical readers apply half-open publication spans and withheld intervals. Typed roles describe subscription, absolute level set, individual order add/replace/remove, and trade where observed. Native counts and the raw records remain intact. |
| Book state | A definition and opening updates can seed a snapshot. Absolute level sets replace a side/price quantity and zero removes it. Native order changes retain their individual IDs and can support reconciliation. A future adapter can provide explicit snapshots or additive changes as separate event semantics. |
| Trades | Source print time, price, quantity and aggressor where available. Unknown aggressor stays unknown. Raw recording fields retain passive/aggressor order IDs and execution flags. |

The browser reads normalized session records. Immutable archive Parquet and
the published DuckDB coverage database remain the storage of record for this
viewer. The imported `market_depth.duckdb` serves the native event API. The new read path creates no raw event tables. It checks
the publication build's artifact membership and sequence spans against the
catalog, verifies the Parquet footer during use, and enables Parquet page
checksum verification for replay. It trusts the producer's content attestation
and does not hash gigabyte files on page views.

The calendar reads `coverage_daily`. Session details read the coverage and
segment tables and count canonical native events using narrow Parquet columns.
The chart reads the requested capture from its prefix to recover opening state,
uses the published gap evidence and producer reconciliation, then passes a scene
of aggregated depth, price, trades and coverage to the PNG renderer. Colors
represent time-weighted resting size within observed time. Partial depth is
faded and hatched. Market gaps and scheduled closures are marked separately.
Trades use actual prices, including fractional tick prices when recorded, and
are grouped by time bin, price and aggressor for display. The chart report
includes the exact time partition, units and provenance.

## Market Depth in the asset desks

Open **Market Depth** from Crypto, Equities or Commodities. Equities includes
equity-index futures and published recordings identified as stock or ETF data.
Commodities exposes identified energy, metals and agricultural futures. The
general session viewer retains access to the full archive catalog.

Drag to pan, scroll to zoom time, or scroll on the price axis to zoom price.
During navigation the chart can preview the part of the previous raster that
falls within the new axes. Inspection resumes after the exact viewport
loads. Returning to a recently loaded viewport can reuse its decoded data.
Crypto live follow uses the existing live feed and refreshes the archived
view. The chart identifies fresh live books and the latest book inside a
historical viewport. Archive sessions can show prepared bid, ask and midpoint
quotes on a single trading date. Futures contracts retain native delivery
codes and venue.


Crypto's calendar shows indexed observations and marks pending days while
the preparation worker indexes new or replaced batches. An indexing day can
contain observations that have yet to appear in the calendar.

### Bounded viewports and aggregation

- **Crypto average** is the default for a single sampled listing. Each cell is
  the summed quantity in its price row averaged over the retained books of that
  column whose recorded range reached the row. A book that never recorded a
  price is excluded, and a book that recorded it as empty counts as zero.
  Samples are weighted equally, so the average is not time-weighted across an
  outage. Views longer than two hours read hourly profiles in price bins of at
  most a quarter of a basis point. A request builds missing hours for about
  eight seconds, newest first, and reports the rest as preparing. Short views
  widen their columns, up to one minute, to match the recorded cadence.
- **Price rows** hold equal numbers of price increments. The default price range
  covers trades and midprices plus the typical recorded reach on each side,
  limited to the traded range or 2% of price for thin books.
- **Recorded reach** is reported with each view. Shaded prices in an observed
  column lie outside every retained book of that column. Their liquidity is
  unknown. Dark columns have no retained book.
- **Crypto latest** keeps the last captured book in each time bin. **Peak
  observed** takes the maximum of the per-snapshot quantity sums within
  each side and price bin. Peak accepts two days for a single listing and
  one day for synchronized venue combinations. Empty time bins mean
  no observation was selected. A shaded bin identifies at least one observation
  and does not attest to every instant within that bin.
- **Incremental replay** is available for the four existing recorded spot
  listings and uses the existing checkpoint lookback and revision validation.
  It accepts up to 15 minutes. A missing sequence, reset or checksum failure
  stops reconstruction until a new snapshot. The display selects the latest
  eligible reconstructed state in each bin.
- **Published sessions** reuse time-weighted liquidity from the existing
  capture tiles. The denominator is observed time for that quality channel.
  The finest tiles represent five seconds. Coarser cells sum observed
  quantity-time and divide by observed duration. A peak and a time-weighted
  mean answer different questions. Persistent liquidity stays visible in the mean.
  Short-lived peaks can be diluted. A single selected day can request missing
  heatmap preparation via the existing worker. The worker prepares retained tiles in bounded batches.
  Published tiles are reused and quarantined sessions are excluded.
- **Trades** are independent of resting depth. Sizes sum within each time,
  price and aggressor cell. Crypto uses venue IDs to remove duplicates. The
  largest 2,500 cells are sent to the browser and the omitted count is reported.
  Bubble area is proportional to the displayed quantity. Unknown aggressor
  has its own category. Archive bubbles are placed at bin centers. Crypto
  raw trade bubbles use the volume-weighted price and the latest print timestamp
  in their cell.
- **Wide Crypto trade windows** reuse completed UTC 15-minute flow rollups.
  Partial edge blocks read exact raw trades. Rollups aggregate known and
  unknown aggressors separately and preserve native executed quantity. Wide
  trade bins align with UTC rollup blocks, independently of the book grid.
  A bubble's timestamp reflects its block when rollups are used. The response
  reports executed volume by aggressor for all represented prices before
  viewport filtering and the bubble limit. Unprepared intervals are reported
  separately. Use windows up to six hours for exact trade times and for
  unprepared ranges.
- **Combined Crypto venues** are limited to same-base, same-quote spot
  listings whose native sizes are in that base asset. A book is combined
  when both venues have a captured state in the same UTC second. The chart
  uses the later of those two timestamps. Trade prints remain venue-distinct.
  USD and stablecoin quotes stay separate. Crossed composite quotes do not
  produce a midpoint.

The numeric endpoints are GET `/api/market-depth/history/crypto-viewport` and
`/api/market-depth/history/heatmap?numeric=1`. Both accept `start`, `end`,
`lowPrice` and `highPrice`. Crypto also accepts `instrument`, `against`,
`bookSource`, `method` (`average`, `latest` or `maximum`) and `tradeSeconds`. The viewport caps the grid at
720 time columns and 420 price rows. `quantities` holds the named channels
in top-to-bottom, row-major, little-endian float32 order, compressed with gzip
and encoded in base64. UTC epoch nanoseconds use decimal strings on the wire.
Trade timestamps are offsets in seconds from `start_ns`. The previous
session heatmap response remains available without the numeric flag.

### Preparation and coverage

Single-venue Crypto latest views wider than six hours share the Depth Archive
tile directory, resolution schedule and scheduled preparation lock. Crypto
tiles hold sparse native snapshots at 30-second, five-minute and hourly
UTC resolutions. The reader chooses a resolution that divides the display
bin, combines prepared interiors with raw boundary fragments, and selects
the most recent actual snapshot. It falls back to original storage for missing
tiles. Source identities invalidate affected tiles and trade blocks after a
late append or compaction. Short, combined, incremental and peak views use
their original source. Peak marks the highest side and price-bin total in
any snapshot, including short-lived levels. A time-weighted liquidity mean
requires the continuity evidence used by published Depth Archive replay.

A wide request saves the selected listing and UTC dates for the shared
worker. Each scheduled pass limits one-thread work to 64 book tiles or
approximately 75 seconds, checking the deadline between work units. Book
and trade preparation each have a 256 MiB admission budget checked between
units. The current unsealed hour remains readable from raw storage.
Compacted book partitions keep 8,192-row groups so sparse historical reads
decode only nearby samples. Existing compacted partitions keep their layout.
Scheduled runs append admission, pause, stage, checkpoint and publication
records as `market_depth.preparation` events in `logs/structured/events-*.jsonl`.
The Market Depth CLI crypto-prepare command can prewarm an explicit listing
and range using the same locks and caches. Add --trades to prepare trade blocks.

Open **Coverage** on a single Crypto listing. The calendar reads small UTC
day indexes keyed by immutable source filenames. Building or refreshing an
index reads clocks and listing IDs. The calendar exposes observed minutes
for books, trades and incremental revisions, including explicit reset counts.
Complete sampled coverage means at least one snapshot in each UTC minute.
An executed trade minute is evidence of a print. Quiet minutes and feed
outages require independent transport evidence. Prepared hours and blocks
are separate from observations. The published calendar uses trading-date
bounds and coverage evidence from its catalog. Globex dates follow Chicago
session rules and the chart axis uses UTC.

## Shared historical data interfaces

The Crypto flow workers store sampled books and public trades in
`crypto-flow/<exchange>/{books,trades}/<UTC day>/` as Zstandard Parquet.
A book sample contains the native listing ID, collector receipt time and
the retained bid and ask levels. The collector retains the first fresh validated book in each five-second UTC
bucket with an eligible update. Older recordings used a five-second minimum
elapsed since the previous sample, so an active book could drift across fixed
chart buckets. Neither format alone establishes continuity between samples. These partitions can support aligned spread and depth-walk
research. For Binance spot BTCUSDT and ETHUSDT, `crypto-flow/binance/depth`
holds the total quantity per price step taken with the same sample. Average
liquidity uses these steps once a view spans at least ten of them, and exact
levels when closer. Hours recorded before the feed started stay narrow. Steps
only partly inside the tracked range are left out. Receipt-time sampling omits intervening revisions and cannot
reconstruct venue sequence continuity or queue position. The separate Depth
Archive has its own catalog and coverage records.

The installed core environment can read the original archives using
`python -m backend.markets.crypto.market_history`. It accepts one JSON
request per line and returns one JSON result per line. The same
`sampled-books` and `observations` queries are available through the
private local market socket. The host command uses the existing storage
locks and does not rely on the live exchange workers.

- `sampled-books` takes up to four exact native `instruments`, UTC epoch
  millisecond `start` inclusive and `stop` exclusive, and a `step` of
  5,000 to 60,000 milliseconds. Each request covers at most one hour and
  1,600 instrument buckets. The response includes the latest retained
  snapshot in each populated bucket and listing metadata when available.
  Historical rows remain accessible by ID if a listing leaves the catalog.
- `observations` takes `exchange`, `feed`, `instruments`, inclusive
  `start` and `stop`, and an inclusive observation `cutoff`. It returns
  the newest stored revision known at that cutoff. `evidence: true` adds
  receipt nanoseconds, source, and source time. `full: true` returns all
  fields of the stored feed, including bar OHLCV and funding marks and
  intervals when recorded. Feeds include bars, funding, live and historical
  marks, index, premium, derivative context and deliveries. Same-time basis
  is computed from compatible spot and derivative inputs. Set `limit`
  and pass `after: [time_ms, instrument]` from the last row to page
  without losing observations tied on timestamp. Retain the same cutoff
  for every page. For bars, pass `interval: 3600000` for the minute bar
  closing each UTC hour. A missing minute produces a missing hourly close.

The core reader never starts an exchange subscription. Retrospective runs
that use archive revisions ingested after simulated decision times must
report that availability limitation.

### Canonical Depth Archive inputs

Use the host command above with `market-depth-catalog` and an optional native
`alias`. Supply `cutoff_ns` as a UTC epoch nanosecond value for the
publication cutoff. Recorded event time and publication availability are
separate. Match instruments by the recorded provider and alias. The
Binance futures recordings use the `@BNF` alias suffix even when their
catalog exchange field is unset.

- `market-depth-events` accepts the catalog `source` and `alias`, a
  half-open `start_ns`/`stop_ns` window of at most one hour, and
  `cutoff_ns`. It reads published canonical events in the original
  recording sequence. Pass the returned `next_sequence` as
  `after_sequence` until it is null. Keep publication, cutoff, source and
  window fixed. The response includes the raw artifact fingerprint,
  canonical spans and withheld overlap windows.
- `market-depth-book` takes the same `source`, `alias` and `cutoff_ns`,
  with `at_ns` and optional `levels`. It uses Market Depth's book
  reconstruction from the recording prefix and includes the book's
  coverage and trust flags. It refuses to bridge withheld data or canonical
  cuts. A prefix can be expensive for an instant deep into a long recording.
  Use the event pages to run ordered research across compatible windows.
  Each native recording is its own replay segment.

The commands read the configured Market Depth mirror. They do not import the
archive into a second database. Use the actual `book_trusted` and
`all_levels_verified` fields before basing an execution model on reconstructed
depth. Source continuity and exchange packet coverage are separate properties.
