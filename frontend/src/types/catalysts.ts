// /api/events/calendar | catalyst | releases (events/catalysts/). Every number is computed in Python.
import type { EventMetric, ExpectationEntry, MetricRevision } from '../../shared/types/events'

export type ImportanceLevel = 'routine' | 'notable' | 'high_impact'
export type Confirmation = 'confirmed' | 'rule' | 'tentative' | 'estimated' | 'unknown'
export type CatalystStatus = 'upcoming' | 'awaiting' | 'overdue' | 'released' | 'past' | 'unknown' | 'cancelled'
export type DeviationLevel = 'notable' | 'high'

export type Importance = { level: ImportanceLevel; basis: 'measured' | 'declared'; reason: string }

export type CatalystItem = {
  id: string
  type: string
  title: string
  short: string
  source: string
  category: string | null
  reference_period: string
  /** UTC instant when the time is known. */
  at: string | null
  /** Date only (publisher-local) when no time can be stated. */
  date: string | null
  window: [string, string] | null
  time_known: boolean
  confirmation: Confirmation
  schedule_note: string | null
  status: CatalystStatus
  publisher_timezone: string
  expected_data: string | null
  markets: string[]
  source_url: string | null
  schedule_url: string | null
  notes: string[]
  importance: Importance
  detail_available?: boolean
  consensus_entered?: number
}

export type CatalystType = {
  type: string; title: string; short: string | null; source: string; category: string | null
  publisher_timezone: string | null; source_url: string | null; schedule_url: string | null; importance: Importance
}

export type CatalystCalendar = {
  now: string; horizon_days: number; items: CatalystItem[]; undated: CatalystItem[]; types: CatalystType[]
  errors: Array<{ source: string; error: string }>; caveat: string
}

export type Summary = { n: number; mean: number | null; median: number | null; p10: number | null; p90: number | null }

export type ReactionStatus = 'ok' | 'pending' | 'no_prices' | 'gap' | 'before_history' | 'missing_settlement' | 'mixed_sources'
export type Reaction = {
  at: string
  cl: number | null; cl_pct: number | null; spread: number | null; contract?: string | null; next_contract?: string | null
  basis?: string; cl_window: [string, string] | null; cl_status: ReactionStatus
  ovx: number | null; ovx_window: [string, string] | null; ovx_status: ReactionStatus
}
export type PastReaction = Reaction & { id: string; reference_period: string; timing: string }

export type Seasonal = { mean: number; min: number; max: number; n: number; years: number[]; label: string }
export type WpsrMetric = EventMetric & {
  distribution: Summary & { window_weeks: number }
  seasonal: Seasonal | null
  vs_baseline: number | null
  deviation: DeviationLevel | null
  chart: string | null
}
export type WeeklyMetric = {
  metric: string; label: string; units: string; headline: boolean
  value: number | null; previous: number | null; change: number | null; change_z: number | null
  positioning_z3y?: number | null
  distribution: Summary & { window_weeks: number; of: string }
  baseline: { value: number | null; label: string }
  deviation: DeviationLevel | null
}

export type Deviation = {
  metric: string;
  label: string;
  level: DeviationLevel;
  text: string;
  chart?: string | null;
  move_z?: number | null;
  surprise_z?: number | null
}
export type PictureRow = {
  metric: string;
  label: string;
  level: number;
  units: string;
  vs_5y_before_pct: number;
  vs_5y_after_pct: number;
  change_pp: number;
  text: string;
  chart: string
}

export type InstrumentEvidence = {
  label: string; n_event: number; n_base: number; period?: [string, string]
  event_median_abs: number | null; base_median_abs: number | null; ratio: number | null; z: number | null
}
export type TypeEvidence = Importance & { decided_by: string | null; history_n: number; instruments: Record<'cl_pct' | 'spread' | 'ovx', InstrumentEvidence> }

export type AssociationGroup = { key: string; label: string; n: number; cl_pct: Summary; spread: Summary; ovx: Summary }

export type CatalystDetail = {
  now: string
  type: string
  item: CatalystItem
  event_status: CatalystStatus
  importance: TypeEvidence
  implications: { channels: Record<string, string>; markets: string[]; caveat: string }
  links: Array<{ label: string; to: string }>
  metrics: Array<WpsrMetric | WeeklyMetric> | null
  previous_observation: { id?: string; reference_period: string; released_date?: string
    values?: Array<Partial<EventMetric> & { metric: string; label: string; units: string; quality?: string | null } | WeeklyMetric> } | null
  consensus: { entered: number; total: number; note: string | null; log?: ExpectationEntry[]; locked?: boolean; entry_link?: string }
  tracking: {
    expected_at?: string | null; expected_date?: string | null; expected_window?: [string, string] | null; schedule_basis?: string
    released_at?: string | null; released_date?: string | null; released_basis?: string | null; first_seen_at?: string | null
    attached_at?: string | null; estimated_release_date?: string | null; days_vs_expected?: number
    revisions: MetricRevision[]; revisions_note?: string; quality?: string[]
  }
  post_release?: { deviations: Deviation[]; picture: PictureRow[]; significance: DeviationLevel | null; values_link?: string; values_note?: string }
  reaction: Reaction | null
  previous_reactions: PastReaction[]
  association?: { split: string; groups: AssociationGroup[]; tests: Record<'cl_pct' | 'spread' | 'ovx', number | null>; caveat: string }
  intraday?: { available: boolean; reason?: string }
  errors?: Array<{ metric: string; error: string }>
}

export type CatalystRelease = {
  id: string; type: string; title: string; short: string | null; reference_period: string
  expected_at: string | null; released_at: string | null; released_basis: string | null; released_date: string | null
  attached_at: string | null; first_hand: boolean; headline: string[]; deviations: Deviation[]
  significance: DeviationLevel | null; picture: PictureRow[]; importance: Importance; link: string
}
export type CatalystReleases = { now: string; days: number; releases: CatalystRelease[]; errors: Array<{ source: string; error: string }> }
