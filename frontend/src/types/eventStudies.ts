// /api/events/study* payloads (events/reactions/study.py).
export type SampleLevel = 'none' | 'insufficient' | 'small' | 'ok'

export interface StudySummary {
  n: number
  sample: SampleLevel
  median?: number | null
  mean?: number | null
  std?: number | null
  se?: number | null
  t_stat?: number | null
  win_rate?: number | null
  wins?: number
  zero?: number
  min?: number | null
  max?: number | null
  percentiles?: Record<string, number | null>
}

export interface StudyPathPoint {
  point: string
  offset_minutes: number | null
  n: number
  median: number | null
  mean: number | null
  p25: number | null
  p75: number | null
}

export interface StudyGridCell {
  instrument: string
  horizon: string
  measure: 'change' | 'pct'
  unit: string
  n: number
  sample: SampleLevel
  median: number | null
  mean: number | null
  win_rate: number | null
  t_stat: number | null
  std: number | null
  paired: { market: StudySummary; reference: StudySummary } | null
}

export interface StudyEventRow {
  event_id: string
  release_date?: string
  actual_unit?: string
  source_url?: string
  overlaps?: string[]
  chart?: Array<{ point: string; value: number | null }>
  reference_period: string
  anchor_at: string
  anchor_basis: string
  legs: string[]
  ref_price: number | null
  value: number | null
  point_status: string | null
  stale_minutes: number | null
  source: string | null
  volatility?: number | null
  horizons: Record<string, number | null>
  metrics: Record<string, {
    actual: number | null;
    expected: number | null;
    surprise_abs: number | null;
    surprise_z: number | null;
    move_z: number | null;
    actual_quality: string | null
  }>
  timing_ratio: number | null
  front_days_to_expiry: number | null
  curve: 'backwardation' | 'contango' | null
  inventory_vs_5y: number | null
}

export interface StudyResult {
  query: Record<string, unknown> & { conditions: string[]; instrument: string; horizon: string; measure: string; metric: string | null }
  distribution?: number[]
  volatility?: StudySummary | null
  unit: string
  instrument_label: string
  horizon_label: string
  thresholds: { min_sample: number; warn_sample: number }
  coverage: { events: number; statuses: Record<string, number>; first: string | null; last: string | null }
  matched: number
  missing_horizon: number
  excluded: Record<string, number>
  summary: StudySummary
  baseline: StudySummary
  driver: { metric: string; field: string; r: number | null; slope: number | null; n: number } | null
  path: StudyPathPoint[]
  grid: StudyGridCell[]
  warnings: string[]
  methodology?: string
  events: StudyEventRow[]
}

export interface StudyOptions {
  types: Array<{ event_type: string; title: string; enabled: boolean }>
  event_type: string
  instruments: Array<{ instrument: string; label: string; unit: string; outright: boolean }>
  horizons: Array<{ horizon: string; label: string }>
  metrics: Array<{ metric: string; label: string; units: string; basis: 'change' | 'level'; with_consensus: number; with_surprise_z: number }>
  z_buckets: Array<{ key: string; label: string }>
  condition_fields: string[]
  thresholds: { min_sample: number; warn_sample: number; timing_min_volume_ratio: number }
  coverage: Record<string, { events: number; statuses: Record<string, number>; first: string | null; last: string | null }>
}
