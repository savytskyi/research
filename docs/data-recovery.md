# Data recovery

Use **Data Sources → Manual** for routine Baker Hughes XLSX and OPEC PDF updates, ICE yearly COT CSV files and occasional ISM calendar review. Uploading starts validation and publication through the provider's existing adapter. The file identifies its reporting period whenever the adapter can verify it.

**Data Recovery** retains upload results and tracks failures for scheduled sources.

| Piece | Path |
| --- | --- |
| Configuration (limits, adapters, tracked sources) | `config/recovery.json` |
| Store: tasks, event log, uploads | `backend.recovery.store` → `system.sqlite` (tables `tasks`, `events`, `uploads`; [storage](storage.md)) |
| Collector API (`record_failure`, `record_success`, source-level tracking) | `backend.recovery.track` |
| File-type checks from content | `backend.recovery.filetypes` |
| Upload processing (detached) | `backend.recovery.process` → `logs/recovery/upload_<id>.log` |
| JSON API | `backend.recovery.api`; server `frontend/server/operations/recovery.ts` (`/api/recovery/*`) |
| OPEC MOMR adapter | `backend.collectors.opec.recovery`, `backend.collectors.opec.sync` (`commit_report`, `sync(local_reports=…)`) |
| Rollback helper | `backend.recovery.publish` (`FileTransaction`) |
| UI | `frontend/src/pages/ManualSources.tsx` and `DataRecoveryPage.tsx`, badges in `components/Layout.tsx` |
| Tests | `tests/test_recovery.py`, `frontend/tests/recovery.test.ts` |

## Coverage

| Source | Manual upload | Failure tracking |
| --- | --- | --- |
| OPEC Monthly Oil Market Report (PDF) | Yes | Local missing-vintage reminders |
| Baker Hughes North America Rig Count (XLSX) | Yes | Local missing-week reminders |
| ICE Futures Europe Commitments of Traders (yearly CSV) | Yes, also while automatic collection is off | From the scheduler when collection is on |
| EIA STEO, JODI, GACC, Energy Institute, Australian Petroleum Statistics, DESNZ, Statistics Canada, official national production, Asian oil statistics, Eurostat, customs petroleum trade | No (adapter work needed, see `adapter_note` in the config) | Per source, from the scheduler |
| IEA OMR | No | No collector exists |

Closest future adapters: STEO (`backend.collectors.steo.collector.parse_release` already parses a release workbook), Energy Institute
(`backend.collectors.energy_institute.sync.sync(workbook=…)` already imports a local workbook; the energy-registry publication still needs
wiring) and Australia (`backend.collectors.official_inventories.sync --import-workbook`).

## When a task is created

* **Manual sources** use stored observations and configured publisher calendars to flag missing periods. OPEC falls
  back to its historical release window with a three-day grace period. A direct upload starts a task behind the scenes.
* **Tracked sources**: every scheduler tick runs `backend.recovery.track.reconcile_sources` over the source status report. A
  task opens only when a job failure persists: the source is overdue or missed, or the scheduler has already retried it
  twice in the cycle. Late publication with no job failure is not a failure. A source gets at most one open task, which
  resolves when the source is current again.

Each `(source, report, period)` has at most one open task (a unique partial index). Repeated failures update the open
task: `attempts`, `last_attempted_at`, the latest error and an event row. They never add another task.

| Status | Meaning |
| --- | --- |
| Download failed | The collector failed and is still retrying (or the source has failure tracking only) |
| Needs manual download | The failure persisted, the report is overdue or the site is blocking access; upload is possible |
| Pending upload | The official link was opened from the page |
| Processing | An uploaded file is being validated and published |
| Validation failed | The last file was the wrong report or period, corrupt, or rejected by the parser. The task stays open |
| Processing failed | Publication failed and was rolled back. Stored data is unchanged |
| Completed | Stored and published, automatically or from an upload. Can be reopened |

Stages are recorded separately: `discovery`, `download`, `validation`, `parsing`, `publication`.

## Upload pipeline

1. `POST /api/recovery/manual-upload?source=&report=&filename=` or `POST /api/recovery/upload?id=&filename=&revision=` with `Content-Type: application/octet-stream`. A plain
   cross-site form cannot send that content type, which is the same CSRF protection as the JSON-only endpoints. The
   server streams the body to `data/recovery/incoming/` and stops at `max_upload_bytes` (100 MB).
2. `backend.recovery.api register-upload`:
   * SHA-256 duplicate checks: a file already published, or the identical file already rejected for this task.
   * The type is detected from the content, never the extension (PDF magic and pypdf open, encryption and EOF checks;
     XLSX/ZIP central directory, CRC test, member-count, expanded-size and path limits; XLS OLE; CSV). HTML pages are
     named as such.
   * Rejected files are recorded but not kept. Accepted files are stored immutably at `data/raw/recovery/<source>/<sha256>.<ext>`.
3. `backend.recovery.process` (detached) runs the adapter. For OPEC:
   * Identity: the cover must be an OPEC MOMR with a verifiable publication date. A cover with multiple possible
     publication months prompts the operator to select the correct month.
   * Under `state/opec.lock`: verify the stored archive (`load_releases`). An identical stored file is a no-op. A
     different file for an already-stored month is refused unless *Replace as a newer revision* is ticked. Both
     versions are then kept, and the existing revision policy (last committed version per month) applies.
   * Parse with `parse_pdf`: the collector's own table and reconciliation checks.
   * Non-blocking consistency notes against the previous report: country revisions ≥ 150 tb/d or ≥ 15%, and world
     forecast moves ≥ 1 mb/d.
   * Publish with `backend.collectors.opec.sync.sync(local_reports=[…])`, offline like `--rebuild`. The run uses the currently published
     target list. All of this happens inside `FileTransaction` over
     `manifest.json`, `index.json` and `state/opec_health.json`. The published index must then select exactly the
     uploaded file with an intact page; if it doesn't, or anything fails, the three files are restored byte for byte.
4. The task is completed only after a successful publication. The result (vintages before and after, cells, forecast
   revisions, warnings) is stored on the upload row and in the event log. That log is the audit record.

The release record keeps `acquisition: manual_upload`, `recovery_upload_id`, `uploaded_filename` and the official URL
(the task's direct link, or the MOMR index page). Downstream readers (`/api/opec`, Market Pulse, Supply & Demand, EIA
International, catalysts) read the same index, and their caches key on file mtimes. No database rebuild is needed.
The Manual view refreshes from the published index. A differing file for a stored month requires operator confirmation
before it is published as a new revision.

Telegram (`backend.analytics.events.catalysts.notify`) reads the same OPEC index, so a recovered report is treated exactly like a
collected one. Note that MOMR releases are currently not sent at all: they have no attach/expected instant and no
deviation test, so `fresh()` and `wanted()` drop them whether they were downloaded or uploaded.

## Retention

Raw uploads and the recovery database follow the raw-evidence policy: kept indefinitely. `scripts.maintenance.storage_gc`
only collects assessment and energy objects, so it never touches `data/recovery/` or `data/raw/recovery/`. Full
backups include both (see [Disaster recovery](disaster-recovery.md)).

## Limits

* Interrupted processing (the process died, or ran past `processing_timeout_minutes`) is marked failed when the page
  is next read, and the task accepts a new upload.
* *Retry download* queues eligible scheduled sources through `state/scheduler_requests/`.
* No OCR: scanned or re-typeset PDFs fail parsing with the parser's message.
