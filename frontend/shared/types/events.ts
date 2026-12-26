// /api/events/* (events/api.py). Values are in each metric's units and basis.
export type EventBasis = 'change' | 'level'
export type EventDisplayStatus = 'upcoming' | 'awaiting' | 'overdue' | 'released' | 'cancelled'

export type EventMetric = {
  metric: string
  label: string
  units: string
  basis: EventBasis
  expected: number | null
  expected_entered_at: string | null
  expected_source: string | null
  expected_quality: 'pre_release' | 'backfilled' | null
  actual: number | null
  actual_level: number | null
  actual_quality: 'first_release' | 'current_vintage' | null
  actual_attached_at: string | null
  actual_latest: number | null
  previous: number | null
  revised_previous: number | null
  previous_revision: number | null
  surprise_abs: number | null
  surprise_pct: number | null
  surprise_z: number | null
  surprise_percentile: number | null
  surprise_history_n: number | null
  move_z: number | null
  move_percentile: number | null
  move_history_n: number | null
}

export type MarketEvent = {
  id: string
  event_type: string
  title: string
  reference_period: string
  scheduled_at: string | null
  schedule_basis: 'rule' | 'holiday_rule' | 'override'
  released_at: string | null
  released_basis: string | null
  first_seen_at: string | null
  source: string
  status: 'scheduled' | 'released' | 'cancelled'
  display_status: EventDisplayStatus
  seconds_to_release: number | null
  expectations_locked: boolean
  consensus_entered: number
  metrics: EventMetric[]
}

export type ExpectationEntry = {
  metric: string; value: number | null; raw_input: string | null; source: string | null; note: string | null
  entered_at: string; quality: 'pre_release' | 'backfilled'
}
export type MetricRevision = { metric: string; field: string; old_value: number | null; new_value: number | null; observed_at: string }

export type MarketEventDetail = MarketEvent & {
  expectation_log: ExpectationEntry[]
  revisions: MetricRevision[]
  previous_event_id: string | null
}

export type EventList = { now: string; events: MarketEvent[] }
