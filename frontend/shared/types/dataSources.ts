import type { GfsCycleCheck } from "./weather"

// reports/source_status.json (orchestration/source_status.py), served by /api/data-sources.

export type SourceHealth =
  | 'current' | 'running' | 'due' | 'awaiting' | 'overdue' | 'missed' | 'failed'
  | 'awaiting_entry' | 'manual_import' | 'no_data' | 'partial' | 'credentials' | 'frozen' | 'disabled' | 'planned_offline'
  | 'access_restricted' | 'provider_unavailable' | 'capacity_deferred'

export type ScheduleState =
  | 'current' | 'due' | 'awaiting' | 'overdue' | 'missed' | 'failed' | 'awaiting_entry' | 'manual_import' | 'scheduled' | 'not_scheduled' | 'frozen' | 'disabled' | 'planned_offline'

export type SourceSchedule = {
  rule: string
  /** Latest scheduled release at or before now (interval sources: last successful run). */
  cycle: string | null
  next_release: string | null
  /** The newest observation must be on or after this date for the release to count as received. */
  expected_from: string | null
  received: boolean | null
  state: ScheduleState
  next_attempt_at: string | null
  available_from?: string
  overdue_at: string | null
  observation_release?: {
    state: 'current' | 'awaiting' | 'overdue'
    next_observation: string
    expected_at: string
    overdue_at: string
  }
  /** A collector-reported hold (lib/source_hold.py): automatic runs wait until `until`; a manual sync ignores it. */
  hold?: { until: string; kind: string; reason: string; set_at: string } | null
}

export type ProviderDataset = {
  dataset: string
  series_code: string
  first: string | null
  last: string | null
  numeric_observations: number
  vintage_records?: number
  published_series: number
  series: number
  freshness: string
  status: string
  checked_at: string | null
  collection_status?: string | null
  normalization_status?: string | null
  provider_status?: string | null
  provider_latest_observation?: string | null
  error: string | null
}

export type ProviderRow = {
  provider: string
  datasets?: ProviderDataset[]
  current_status: string | null
  freshness_status: string | null
  last_successful_upstream_fetch: string | null
  latest_observation: string | null
  record_count: number | null
  normalized_series: number | null
  stale_series: number | null
  incomplete_series: number | null
  collected_series: number | null
  backfill_pending: boolean | null
  numeric_periods: number | null
  expected_periods: number | null
  error_reason: string | null
  missing_credentials: string[] | null
  first: string | null
  last: string | null
  completeness: string | null
}

export type SourceData = {
  records: number | null
  first: string | null
  last: string | null
  series: number
  stale_series: number
  incomplete_series: number
  complete_share: number | null
  collected_series: number
  /** Series whose latest ingestion succeeded and verified; gaps the source itself has are not counted. */
  collected_share: number | null
  backfill_pending: boolean
  numeric_periods: number
  expected_periods: number
  /** Numeric periods over calendar periods between each series' first and last value. */
  coverage_share: number | null
  missing_credentials: string[]
  providers: ProviderRow[]
}

export type SourceJob = { job: string; status: string | null; last_success: string | null; finished_at: string | null; reason: string }

export type SchedulerMemory = {
  cycle?: string | null
  attempts?: number
  last_attempt_at?: string | null
  last_result?: 'ok' | 'failed' | 'skipped' | 'busy' | 'running' | 'dry_run' | null
  hold_until?: string | null
  detail?: string
  log?: string
}

export type DataSource = {
  id: string
  name: string
  publisher: string | null
  category: string | null
  tier: 'fast' | 'daily' | 'slow'
  url: string | null
  description: string | null
  release: string | null
  schedule: SourceSchedule
  frozen: boolean
  collection_paused?: boolean
  manual_only?: boolean
  manual_entry?: boolean
  latest_observation: string | null
  latest_basis: string
  max_age_days: number | null
  data: SourceData
  jobs: SourceJob[]
  last_success: string | null
  last_failure: { step: string; reason: string; at: string | null } | null
  scheduler: SchedulerMemory
  running: boolean
  health: SourceHealth
  /** Collector-written summary for sources outside the provider health report (source `summary` in data_sources.json). */
  details?: SourceDetails | null
}

/** A summary state file (e.g. state/market_depth_archive.json); every field optional. */
export type SourceDetails = {
  status?: string
  error?: string
  reason?: string
  generated_at?: string
  records?: number | null
  records_label?: string
  published_data?: {
    latest: string | null
    frequency?: 'monthly'
    complete_through?: string | null
    complete_label?: string
    covered_period?: string | null
    covered_intervals?: number | null
    expected_intervals?: number
    edition_date?: string | null
    missing?: string[]
    through?: Record<string, string | null>
  }
  published_editions?: number
  latest_published_edition?: string
  latest_edition_available_at?: string
  forecast_cycles?: GfsCycleCheck[]
  initialized_at?: string | null
  last_success?: string | null
  last_success_at?: string | null
  availability_quality?: 'nodd_cycle_objects' | 'archive_copy_only' | null
  first?: string | null
  last?: string | null
  counts?: Record<string, number | null>
  storage_bytes?: Record<string, number | null>
  deferred?: string[]
  stale?: string[]
  history?: Array<{ instrument: string; feed: string; first: string; last: string;
                    records: number; unobserved: number | null; next_before?: string | null }>
  import?: { pending?: boolean; state?: string; done?: number; total?: number; rows_done?: number; rows_total?: number;
             started_at?: string | null; eta?: string | null; rate?: string | null } | null
  live?: { state?: string; detail?: string; latest?: string | null; lag_seconds?: number | null } | null
  errors?: Array<{ item: string; error: string } | { partition: string; detail: string }>
}

export type SchedulerRun = {
  tier: string
  sources: string[]
  started_at: string
  finished_at?: string
  exit?: number | null
  log?: string
  requested?: string[]
  dry_run?: boolean
}

export type StorageLocations = {
  paths: Record<'database_dir' | 'archive_dir' | 'backup_dir' | 'lock_dir' | 'temp_dir', string>
  directories: Record<string, { exists: boolean; free_bytes: number | null }>
  databases: Record<string, { path: string; exists: boolean; bytes: number | null; wal_bytes: number }>
}

export type StorageStatus = {
  checked_at: string | null
  stale: boolean
  ok: boolean | null
  directories: Record<string, { exists: boolean; filesystem?: string | null; volume?: string | null; free_gb?: number }>
  databases: Record<string, { path: string; exists: boolean }>
  problems: string[]
  database_backup: { path: string; verified_at: string } | null
  backup_assessment: {
    assessed_at: string
    independent_coverage: string
    retained_copies: { path: string; coverage: string }[]
  } | null
}

export type StorageOverview = StorageStatus & { locations: StorageLocations }

export type DataSourcesResponse = {
  storage?: StorageStatus
  /** Set by the server when it serves an old report (scheduler busy or a rebuild pending); absent when fresh. */
  status_freshness?: {
    stale: boolean;
    age_seconds: number | null;
    refreshing: boolean;
    scheduler_alive: boolean;
    reason: string | null;
    last_rebuild_error: string | null
  }
  generated_at: string
  provider_health_at: string | null
  sync: {
    started_at: string | null
    finished_at: string | null
    running: Record<string, string>
    tiers: Record<string, { started_at: string; finished_at: string; failed: number; ok: number; skipped: number }>
  }
  scheduler: {
    running: boolean
    pid: number | null
    started_at: string | null
    heartbeat_at: string | null
    provider_settings_error?: string | null
    dry_run: boolean
    active: Record<string, { pid: number; sources: string[]; started_at: string; log: string; requested?: string[] }>
    runs: SchedulerRun[]
  }
  sources: DataSource[]
  /** Shared preparation steps with their own outcome; absent in reports written before this field existed. */
  analysis?: AnalysisStep[]
}

export type AnalysisStep = {
  step: string
  status: 'ok' | 'failed' | 'timeout' | 'skipped' | 'not_run'
  finished_at: string | null
  last_success: string | null
  reason: string | null
  sources: string[]
}

/** /api/ibkr/status -> collection.freshness (options/collection_status.py). */
export type IbkrFreshnessState = 'current' | 'stale' | 'failing' | 'never_run'
export type IbkrFreshness = {
  state: IbkrFreshnessState
  cadence: string
  rule: string
  last_collection_at: string | null
  last_observation: string | null
  expected_observation: string | null
  next_expected_at: string | null
  last_failure: { at: string; error: string | null } | null
}
export type CommodityOptionsCollection = {
  last_attempt: { status: string; started_at: string; error: string | null } | null
  last_success: {
    finished_at: string; futures_count: number; expiries_count: number; contracts_requested: number; observed_contracts: number
    bid_ask_coverage: number | null; oi_coverage: number | null; volume_coverage: number | null
    iv_coverage: number | null; greeks_coverage: number | null
  } | null
  history: { first_date: string | null; last_date: string | null; runs: number }
  provider_errors: { code: number | null; message: string }[]
  windows: { name: string; start: string; end: string }[]
  months: number; strike_range_pct: number | null; max_days_to_expiry: number | null; max_strikes_per_expiry: number | null
}

export type IbkrCollection = {
  checked_at: string
  tws: { host: string; port: number; reachable: boolean | null; expected_offline?: boolean; checked_at: string; unreachable_since: string | null } | null
  freshness: Record<string, IbkrFreshness>
  commodity_options?: Record<string, CommodityOptionsCollection>
  problems: string[]
}

/** Publisher release dates (orchestration/freshness.py); null fields are unknown, never guessed. */
export type PublicationCalendar = {
  /** 'schedule' = the publisher's own release rule, 'jodi' = official IEF dates, 'catalyst' = /catalysts monthly estimate. */
  calendar: 'schedule' | 'jodi' | 'catalyst' | 'reported' | null
  last_expected: string | null
  next_expected: string | null
  available_at?: string | null
  available_basis?: string | null
  availability_quality?: 'nodd_cycle_objects' | 'archive_copy_only' | null
  /** Catalyst calendars: 'released' (actual release day), 'estimated' or 'confirmed'. */
  last_basis?: string | null
  next_basis?: string | null
  /** false: dates only (monthly estimates). */
  time_known: boolean
  approximate: boolean | null
  basis: string | null
  note: string | null
}

/**
 * One kind of change within a revision (orchestration/freshness.py "what changed"): report = a new publisher release,
 * observations = periods after the previous latest, backfill = periods before it, added = not classified,
 * revision = stored values replaced, change = kind unknown. Counts and period ranges only when known.
 */
export type ChangeItem = {
  kind: 'report' | 'observations' | 'backfill' | 'added' | 'revision' | 'change'
  count?: number
  from?: string
  to?: string
  /** Catalyst calendars: the release day of the new report. */
  released?: string
}

/** What one data-change revision changed. */
export type ChangeEntry = {
  revision: number
  at: string | null
  items: ChangeItem[]
  /** Data through before and after, when it advanced. */
  through: { from: string | null; to: string | null } | null
  /** Energy catalog datasets that stored values. */
  datasets?: string[]
  more_datasets?: number
}

/** GET /api/data-sources/freshness -> sources[id]. */
export type SourceFreshness = {
  id: string
  name: string
  publisher: string | null
  url: string | null
  /** Publisher's release calendar in words (config/data_sources.json). */
  release: string | null
  health: SourceHealth | null
  data_through: string | null
  /** What `data_through` is when it is not the probe's period (IBKR: settled curve / stored daily bar), with run caveats. */
  data_through_basis?: string | null
  /** The observation is older than the one the collector expects by now (IBKR daily bars behind the completed session). */
  data_through_stale?: boolean
  /** When values were last added or revised, not when a sync last ran. */
  last_updated: string | null
  last_updated_basis: string | null
  /** Data-change revision: raised once per detected change of the source's stored values. */
  revision: number
  /** The latest revisions' change log, oldest first (missing for revisions before it existed). */
  changes?: ChangeEntry[]
  publication: PublicationCalendar | null
  /** Our collection schedule, distinct from the publisher's. */
  collection: { rule: string | null; state: ScheduleState | null; last_check: string | null; next_check: string | null; last_success: string | null }
}

/** catalog: energy catalog / provider names -> source ids. */
export type SourceFreshnessResponse = { generated_at: string; sources: Record<string, SourceFreshness>; catalog: Record<string, string[]> }
