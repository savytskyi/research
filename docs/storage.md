# Storage and backups

DuckDB holds observations and research datasets by workload. SQLite holds operational state, including sync and recovery tracking. The [routing catalog](../config/storage.json) maps data sources to databases. The [schema directory](../backend/storage/schema/) holds versioned migrations.

Runtime files belong under `data/`, `state/`, `logs/` and `reports/`. Keep those directories across updates. Use the same storage settings for the web process, scheduler and standalone collectors. Run `.venv/bin/python -m backend.storage locations` to confirm the resolved paths.

## Concurrent collection and reads

DuckDB allows several processes to open a database read-only, or one process to open it read-write. Storage serializes writes per database and keeps each write transaction atomic. Processes hand off idle write leases when a reader or another writer queues. A light reader waiting for a database lock releases its shared connection slot so an unrelated database can still serve requests.

Long energy coverage, validation and publication reads use the batch slot and prefer copy-on-write snapshots. On APFS, storage clones the database and WAL together under the same shared lock, then releases the lock before running queries on the clone. Where cloning is unavailable, the reader uses the shared lock for the query. The batch slot is also used for large writes, which can still delay a read of the same database.

Portfolio risk loads its Options inputs and closes the reader before repricing. Empty and futures-only portfolios skip the interest-rate lookup. Options that need pricing read the locally collected H.15 rate with a bounded wait and check its availability at the valuation time. When the source is busy, the response exposes the configured fallback rate.

Collected-data writes publish a commit marker after the transaction succeeds. Storage retries a failed marker write once and logs a warning if publication still fails. Derived writes use their own marker. The web server revalidates marker-dependent dataset and API caches on first access in each five-minute window, including after a writer exits before publishing. The navigation catalog keeps answering from the list of the same marker while that check runs. Database identity changes also invalidate those caches when a database file is replaced during restore.

## Directories

| Setting | Purpose |
| --- | --- |
| `SR_STORAGE_ROOT` | Application checkout used for the native installation |
| `SR_STORAGE_DIR` | Database directory. Defaults to `data/db`. |
| `SR_STORAGE_DB_<NAME>` | Individual database file override, for example `SR_STORAGE_DB_OPTIONS` |
| `SR_STORAGE_ARCHIVE_DIR` | Bulk archive root for supported collectors |
| `SR_STORAGE_BACKUP_DIR` | Default destination for database backups |
| `SR_STORAGE_CONFIG` | Optional replacement for the database routing catalog |

Initialize new custom database directories with `python -m backend.storage init --dir <directory>`. The marker created at initialization helps detect unavailable mounts. Pass `--allow-internal-disk` when intentionally choosing a directory on the system disk. For Compose, keep the container-side paths and change the host side of the volume mounts. For an external drive, use a long-form bind mount with `bind.create_host_path: false`, an existing source directory on the drive, and a database directory initialized with the storage marker. This gives startup a path and marker to check when the drive is unavailable.

## Updates and restore

Run these commands from the checkout using its Python environment. Stop collection before upgrading and keep a copy of irreplaceable files such as broker captures, source uploads and market-depth recordings. Back up `.env` and locally maintained configuration separately. If all processes are stopped, copy `data/`, `state/`, `logs/`, `reports/`, and any configured external paths, including database sidecar files. Keep the backup private and record the app revision alongside it. The storage backup command covers the configured databases and publication manifests.

```sh
.venv/bin/python -m backend.storage backup --dir /path/to/backup-disk
.venv/bin/python -m backend.storage verify --dir /path/to/generated-backup
.venv/bin/python -m backend.storage migrate --dir /path/to/backup-disk
.venv/bin/python -m backend.storage restore --dir /path/to/generated-backup --target /path/to/empty-directory
```

Use the backup command for active DuckDB databases so the database and its write-ahead log are captured consistently. Migrations back up affected databases before applying new steps. Test restores in a separate directory and confirm schema compatibility before rolling back code.

Use Administration → Storage to check resolved locations and filesystem space. Historical captures, including live broker quotes and publisher vintages, may be impossible to reconstruct.

With Compose running, `docker compose exec web .venv/bin/python -m backend.storage backup --dir /app/data/backups` creates a verified backup under the host's `data/backups/` bind mount. Copy the completed backup to a different disk. Run `docker compose exec web .venv/bin/python -m backend.storage verify --dir /app/data/backups/<backup-name>` to verify it again. Keep the storage directory writable by the configured container user.

### Rebuild monthly oil features

Older model and feature exports may lack their dataset fingerprints. From the
checkout configured for the intended storage, rebuild the model from existing
clean inputs, then regenerate features and the latest snapshot.

```sh
.venv/bin/python -m backend.analytics.pipeline.build_monthly_model_table &&
  .venv/bin/python -m backend.analytics.pipeline.build_features &&
  .venv/bin/python -m backend.analytics.pipeline.latest_snapshot
```

These commands use locally collected data. Feature generation leaves the previous
features and their metadata in place if the rebuilt model and sidecar fail validation.
Snapshot generation keeps the previous report if the feature fingerprint does
not match. The dashboard checks fingerprints before displaying build metadata.

### Checking and repairing futures identity regressions

Run the read-only comparison on a consistent pair of database snapshots or on
quiesced databases with their WAL files present.

```sh
python -m scripts.maintenance.check_futures_identities /path/to/options.duckdb /path/to/ibkr.duckdb
```

The report shows each affected conId, the current terms and the newest retained
qualified edition, including its ID, source observation and availability.
`multiplier_conflicts_with_reviewed_spec` reports a current future whose size
conflicts with reviewed terms, even when there is no qualified edition to
compare. The audit reports the stored and expected sizes and leaves both
databases untouched. To check reviewed futures option contracts and their
expiry terms on the same options snapshot, run:

```sh
python -m scripts.maintenance.check_option_terms /path/to/options.duckdb
```

A reported expected size does not establish a corrected broker observation.
`matches_older_edition` identifies candidates for a stale replay. Confirm each
candidate against the original broker metadata or collector capture, including
the observation time and corrected last trading date. Investigate ambiguous
editions, missing rows, later current observations and unmatched terms before
selecting any repair. A retained edition can lag a current row if a cross-database
copy was deferred.

1. Pause identity writers, take a verified backup of both databases, and apply
   the identity-observation migrations if pending. Repeat the comparison while
   writers are paused.
2. In each database that still has the confirmed mismatch, start a transaction.
   Read the current row by `con_id` and check its terms and metadata observation
   against the report. Bind the reviewed edition values in the update below.
   Roll back if the current evidence changed or the update returns anything
   other than the one confirmed row.
3. Commit both verified updates while writers are paused. Rerun the comparison
   and check the affected portfolio after the corrected expiry before resuming
   writes. The repair touches only current terms and their source observation.
   The edition ledger, quote sightings, positions and raw provider details stay
   intact.

```sql
UPDATE futures_contracts
SET symbol = $symbol, local_symbol = $local_symbol,
    exchange = $exchange, currency = $currency,
    contract_month = $contract_month, last_trade_date = $last_trade_date,
    real_expiration_date = $real_expiration_date, last_trade_time = $last_trade_time,
    time_zone = $time_zone, multiplier = $multiplier, trading_class = $trading_class,
    metadata_observed_at = $observation::TIMESTAMPTZ
WHERE con_id = $con_id AND sec_type = 'FUT'
  AND metadata_observed_at IS NOT DISTINCT FROM $old_observation::TIMESTAMPTZ
  AND last_trade_date IS NOT DISTINCT FROM $old_last_trade_date
RETURNING con_id, last_trade_date, metadata_observed_at;
```
