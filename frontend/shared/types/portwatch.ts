export type PortWatchDataset = 'ports' | 'chokepoints'
export type PortWatchSeriesKind = PortWatchDataset | 'groups'
export type PortWatchLatest = Record<string, number | null>

export type PortWatchDatasetStatus = {
  status?: string
  last_attempt_at?: string
  last_success_at?: string
  last_failure_at?: string
  source_updated_at?: string
  new_revisions?: number
  detail?: string
  registry_mismatches?: Record<string, string>
}

export type PortWatchEntity = {
  dataset: PortWatchDataset
  entity_id: string
  entity_name: string
  iso3: string
  role: string
  region_id: string
  registry_note: string
  status: 'ok' | 'gaps' | 'lagging' | 'no_data' | 'registry_mismatch'
  first_date: string
  last_date: string
  observed_days: number
  missing_days: number
  missing_value_days: number
  flagged_days: number
  revised_values: number
  lag_days: number | ''
  latest: PortWatchLatest
}

export type PortWatchGroup = {
  group_id: string
  name: string
  kind: 'country' | 'country_export' | 'region' | 'role' | 'custom'
  iso3: string
  members: string[]
  members_with_data: string[]
  first_date: string
  last_complete_date: string
  latest: PortWatchLatest
}

export type PortWatchEvent = {
  event_id: string
  event_type: string
  event_type_label: string
  event_name: string
  title: string
  description: string
  alert_level: string
  countries: string
  from_at: string
  to_at: string
  edit_at: string
  severity: string
  affected_ids: string
  n_affected: string
  affected_population: string
  monitored_ports: string
  monitored_chokepoints: string
  revision_status: string
  retrieved_at: string
  quality_flag: string
}

export type PortWatchOverview = {
  available: boolean
  error: string | null
  loaded_at: string
  committed_at: string | null
  computed_at: string | null
  attribution: string
  usage: { basis?: string; decided_on?: string; written_permission?: boolean }
  freshness_days: number
  provisional_days: number
  datasets: Record<string, PortWatchDatasetStatus>
  dataset_dates: Record<PortWatchDataset, { first_date: string; last_date: string }>
  regions: Record<string, string>
  entities: PortWatchEntity[]
  groups: PortWatchGroup[]
  events: PortWatchEvent[]
  health: Record<string, unknown>
}

export type PortWatchSeriesRow = { date: string; [key: string]: string | number | boolean | null }

export type PortWatchSeries = {
  dataset: PortWatchSeriesKind
  id: string
  rows: PortWatchSeriesRow[]
}
