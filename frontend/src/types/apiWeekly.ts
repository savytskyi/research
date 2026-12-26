// GET /api/events/api-weekly (api_weekly/service.py overview).

export type ApiStatus = 'missing' | 'unverified' | 'verified' | 'conflict'

export interface ApiObservation {
  id: number
  value: number
  precision_mb: number
  raw_input: string
  source: string
  source_kind: 'primary' | 'secondary'
  source_url: string | null
  released_at: string | null
  retrieved_at: string
  entered_at: string
  entry_method: 'cli' | 'csv' | 'dashboard' | 'news_review'
  note: string | null
  rejected_at: string | null
  rejected_reason: string | null
  state?: 'current' | 'superseded' | 'rejected'
}

export interface ApiWeekMetric {
  metric: string
  label: string
  status: ApiStatus
  value: number | null
  precision: number | null
  sources: string[]
  revised: boolean
  observations: ApiObservation[]
  consensus: { status: 'missing' | 'consensus' | 'divergent'; value: number | null; sources: string[]; observations: ApiObservation[] }
  expected: number | null
  expected_source: string | null
  expected_quality: 'pre_release' | 'backfilled' | null
  surprise: number | null
  eia_actual: number | null
  eia_latest: number | null
  difference: number | null
  direction_match: boolean | null
}

export interface ApiWeek {
  reference_period: string
  event_id: string
  scheduled_at: string | null
  schedule_basis: 'rule' | 'holiday_rule' | 'override' | null
  released_at: string | null
  released_basis: string | null
  display_status: string
  eia: { event_id: string; status: string; scheduled_at: string | null; released_at: string | null } | null
  metrics: ApiWeekMetric[]
}

export interface ApiSummary {
  metric: string
  label: string
  n: number
  n_verified: number
  n_reported: number
  n_conflict_excluded: number
  direction_matches: number
  direction_rate: number | null
  mean_abs_difference: number | null
  mean_difference: number | null
  correlation: number | null
}

export interface ApiWeeklyOverview {
  now: string
  collection: { automated: boolean; method: string; reason: string; schedule: string; schedule_source: string | null }
  metrics: { metric: string; label: string; eia_metric: string | null; aliases: string[] }[]
  next_release: { event_id: string; reference_period: string; scheduled_at: string; schedule_basis: string } | null
  weeks: ApiWeek[]
  summary: ApiSummary[]
  weeks_total: number
  news: ApiNews
}

export interface ApiNewsCandidate {
  article_id: string
  source: string
  feed: string
  title: string
  url: string | null
  published_at: string
  received_at: string
  week_ending: string | null
  scheduled_at: string | null
  metric: string
  raw: string
  value: number
  precision: number
  units: string
  issue: string | null
  review: 'pending' | 'approved' | 'dismissed'
  observation_id: number | null
  decided_at: string | null
  reason: string | null
}

export interface ApiNews {
  available: boolean
  problem: string | null
  pending?: number
  extracted_by?: string
  sources: { feed: string; source: string; licence: string }[]
  excluded: { source: string; reason: string }[]
  candidates: ApiNewsCandidate[]
}
