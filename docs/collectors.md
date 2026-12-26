# Data collection

Use the repository's Python environment for all commands. List jobs before running a tier. For example, the following commands list the fast tier and then collect one CFTC dataset.

```sh
.venv/bin/python -m scripts.sync_fast --list
.venv/bin/python -m scripts.sync_fast --only cftc/40_sync_disaggregated.py
```

| Command | Typical workload |
| --- | --- |
| `scripts.sync_fast` | Intraday and weekly releases, including CFTC positioning, EIA weekly petroleum, prices, and eligible IBKR jobs |
| `scripts.sync_daily` | Daily and monthly energy, trade and physical-market sources |
| `scripts.sync_slow` | Longer backfills and slower releases, including JODI, international energy, Comtrade and Eurostat |
| `scripts.sync_all` | All three tiers |

[Source definitions](../config/data_sources.json) list collector IDs and schedules. [Tier workflows](../backend/orchestration/tiers.py) order the shared jobs and preparation stages. Check the [provider guide](data-sources.md) for credentials and permissions before enabling a collector.

## Scheduled collection

Run one scheduler per data directory. Start `.venv/bin/python -m scripts.sync_scheduler` as a separate process, or enable `SR_SCHEDULER=1` for the web process. The scheduler evaluates publisher release schedules and queues focused runs. A newly configured source may backfill a long history.

Administration → Data Sources shows publisher schedules, source freshness and job status. A delayed publisher release and a failed collection attempt are tracked separately. Use the source details and the synchronization logs to investigate missing data.

Each step's result is recorded when the step ends, and a source is settled once all its steps have,
even if the run continues with other sources for hours. A source counts as healthy when its stored
data meet the release schedule and coverage checks, not only because a run succeeded.

To collect a source now, use Sync on the page, or run it beside the scheduled lanes:

```sh
.venv/bin/python -m scripts.sync_source eia_gas_weekly
```

The command runs the source's collector and stages, rebuilds the status report and prints the
resulting state. Running a collector module directly does not update the source status.

| State | Meaning |
| --- | --- |
| Healthy | The latest expected release is stored |
| Overdue | The release is past its deadline and has not arrived |
| Application failure | A collector, parser or stage failed |
| Provider unavailable | The provider returned server errors, did not answer, or announced an outage |
| Access restricted | The provider refuses automated access or requires permission that is not recorded |
| Authentication or subscription required | A key, account or subscription is not configured |
| Manual import required | Only a downloaded file can supply the next release |
| Partial coverage | Part of the source is collected, and the rest is missing or blocked |
| Disabled | Collection is switched off |

A failed or overdue source keeps that status while a retry is queued or running. The scheduler
starts nothing while `data` points at a drive that is not mounted, and resumes once it is.

Requests identify themselves as this application. EIA and DOL's claims archive reject unregistered
client names, so `backend/common/http.py` sends the HTTP library's own identifier to those hosts.
Never send a browser identifier, and do not extend that list to publishers that restrict automated
access, such as Census or the BLS website.

## Manual imports from EIA

EIA's [robots.txt](https://www.eia.gov/robots.txt) disallows automated access to archive folders. The
original weekly petroleum editions and the company-level import workbooks are stored there, so no
collector requests them. Download the files in a browser and import them:

```sh
.venv/bin/python -m backend.analytics.asof.wpsr_archive --import-edition YYYY-MM-DD psw02.2.csv
.venv/bin/python -m backend.collectors.eia.petroleum --import-company import.xlsx --source-url URL
```

Use the edition's publication date and the workbook's own address. Both commands validate the file
before storing it. Imported history is kept, and the EIA API collectors are unaffected.

## Shared memory slot

Steps that need several gigabytes of memory run one at a time across all lanes. Collectors go first,
then energy publication and model validation, then assessment and trade preparation. Both background jobs also
give up the slot while another step waits: trade preparation at a saved checkpoint after 15 minutes of work, the
assessment after 10 minutes once it has saved new results. A resumed assessment reuses those results and measures only the
remaining histories (`backend/analytics/assessment/results.py`), so each turn makes progress.

## Futures quote snapshots

Retained IBKR quote and settlement files are content addressed and flushed to the drive before they get their final
name. A nightly check (`python -m backend.markets.pricing.snapshot_integrity`) verifies all of them. Readers skip a
damaged file, keep it in place and record it in `state/futures_snapshot_integrity.json`, which the Data Sources page
shows with the quote source. Order book recordings are a separate, manually imported dataset.

## Russian seaborne customs rows

The analysis keeps the rows it selects from each customs slice revision in
`physical.duckdb` (`russian_seaborne.customs_slices`) and reads only new and revised slices. To read all of them again:

```sh
.venv/bin/python -m backend.analytics.russian_seaborne.sync --offline --rebuild-customs
```

An interrupted run or rebuild continues with the remaining slices.

A weekly EIA or COT release does not wait for a tier run that is still queued to publish: its collector runs in
the `releases` lane, and the queued publication includes the result.

## Adding a source

1. Implement a Python entry point in the provider's domain package. Use the existing HTTP and storage helpers and retain provider-specific validation and permissions checks.
2. In [config/data_sources.json](../config/data_sources.json), give the monitored source a stable ID, display name, tier, schedule, and a probe or collector-written health summary. Add its job under `collectors` in the same file. The job's `source` points to that ID. Tier membership, focused runs, provider switches, and job status follow that link.
3. For a new upstream provider, add its provider ID, hosts, credentials, default switch and access terms to [config/data_providers.json](../config/data_providers.json). Link the source to the provider with `access_providers`. A shared collector remains eligible while any listed provider is enabled. Use `required_providers` for dependencies that must be enabled.

A standalone job uses a key such as `step:backend.markets.example.sync` with `source` and `timeout` in seconds. Use `args` for fixed arguments and set `model_input` to false for data independent of the model. Paired monitoring and energy jobs use `fast:<key>` and `energy:<key>` with `collect` and `validate` entry points. The `fast:` prefix identifies the monitoring runner and applies across tiers. Use `state_file` for a nonstandard energy health filename. Existing jobs can share work by referencing a job or stage explicitly from a source.

Paired collectors use their job keys for health reporting by default. Set `providers` when a source presents a different set of health rows. Set `catalog` for normalized energy dataset groups where the source publishes to the energy catalog. Existing energy keys also identify rows in stored run history. Keep job keys, source IDs, dataset IDs and provider switch IDs stable when editing display names. [Storage configuration](../config/storage.json) owns database destinations. A new storage namespace needs a route if no existing prefix covers it.

Run `tests/test_data_sources.py` and list the tier before trying collection against fixtures.

Retain the provider's source identifiers, release dates, observation dates, fetch timestamps and revision semantics where available. Normalize units explicitly and document coverage gaps. For point-in-time research, use actual vintage or capture evidence. The latest historical series can include revisions that were unavailable on the research date.

Run `--list` to see the IDs accepted by `--only` and `--stage`. The IDs also identify
jobs in scheduler state and run history. The tier runner resolves them to Python
modules when it launches a job.


## Read tracking

Charts can acknowledge the edition they display. The acknowledgement records a local read marker in SQLite. It does not update the provider observation or trigger collection.
