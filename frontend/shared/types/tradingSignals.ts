// Shapes returned by /api/trading-signals (trading_signals/api.py).

export type SignalState = 'active' | 'pending_confirmation' | 'inactive' | 'unknown' | 'invalidated' | 'expired'
export type SignalClass = 'bullish' | 'bearish' | 'neutral' | 'risk'
export type SignalUsage = 'fundamental_context' | 'market_confirmation' | 'risk_flag'
export type SignalHorizon = 'short' | 'swing' | 'long'
export type Cadence = 'daily' | 'weekly' | 'monthly'
export type Tri = boolean | null

export type Observation = {
  metric: string; label: string; unit: string; cadence: Cadence; value: number | string | boolean | null
  period: string | null; available_at: string | null; source: string | null; source_status: string
  flags: string[]; vintage: Record<string, unknown> | null; detail: Record<string, unknown>
  status: 'ok' | 'missing' | 'stale'; reason: string | null
}

export type ConditionNode = {
  kind: 'all' | 'any' | 'none' | 'not' | 'at_least' | 'metric' | 'signal'
  result: Tri
  children?: ConditionNode[]
  k?: number; n?: number; satisfied?: number
  // metric leaves
  metric?: string; label?: string; op?: string; threshold?: number | string | string[] | boolean | null
  threshold_name?: string | null; observation?: Observation; compared_with?: Observation | null; reason?: string | null
  // signal leaves
  signal?: string; state?: SignalState; wanted?: SignalState[]; period?: string | null; strength?: number | null
}

export type Trigger = { label: string; metric: string | null; signal: string | null; op: string | null; threshold: unknown
  threshold_name: string | null; value: unknown; period: string | null }
export type Unmet = { label: string; result: Tri; reason: string | null; requirement: string | null; metric: string | null
  signal: string | null; value: unknown; threshold: unknown; op: string | null }
export type Confidence = { score: number; label: 'high' | 'medium' | 'low'; notes: string[] }
export type EvidenceItem = { label: string; result: Tri; cadences: Cadence[]; context: boolean; observations: Observation[] }

export type SignalRecord = {
  id: string; title: string; family: string; classification: SignalClass; usage: SignalUsage; horizons: SignalHorizon[]
  research_status: string; entry_trigger: false; state: SignalState; previous_state: SignalState | null; transition: string | null
  activated_at: string | null; active_since: string | null; strength: number | null; confidence: Confidence | null
  observed_through: string | null; cadences: Cadence[]; evidence_groups: string[]
  triggered_by: Trigger[]; missing_confirmations: Unmet[]; missing_data: Observation[]; stale_data: Observation[]
  alignment: { checked: boolean; gap_days: number | null; max_gap_days?: number | null; ok: boolean
    earliest?: { date: string; input: string }; latest?: { date: string; input: string } }
  reasons: string[]; observations: Observation[]
  activation: ConditionNode; confirmation: ConditionNode | null; invalidation: ConditionNode | null; invalidation_checked: boolean
  supporting: EvidenceItem[]; contradicting: EvidenceItem[]
}

export type CompactSignal = Pick<SignalRecord, 'id' | 'title' | 'family' | 'classification' | 'usage' | 'horizons' | 'research_status'
  | 'state' | 'previous_state' | 'transition' | 'strength' | 'confidence' | 'observed_through' | 'cadences' | 'activated_at'
  | 'active_since' | 'triggered_by' | 'missing_confirmations' | 'reasons' | 'evidence_groups'> & {
  missing_data: Array<{ metric: string; label: string; reason: string | null }>
  stale_data: Array<{ metric: string; label: string; reason: string | null; period: string | null }>
  supporting: number; contradicting: number
  inputs: Array<{ metric: string; value: unknown; unit: string; period: string | null; status: string }>
}

export type Independent = { active: number; independent: number; overlapping: Record<string, string[]>
  counted?: Array<{ id: string; clusters: string[]; shares_with: string[] }>; clusters?: string[] }

export type EvaluationMeta = {
  id: number; evaluated_at: string; last_confirmed_at: string; captured_at: string; engine_version: string
  registry_digest: string; snapshot_digest: string; result_digest: string; age_hours: number; stale: boolean; stale_after_hours: number
  providers: Record<string, { status: string; error?: string; point_in_time: boolean; vintage?: Record<string, unknown> }>
}

export type Transition = { signal_id: string; title: string | null; state: SignalState; previous_state: SignalState | null
  transition: string; classification: SignalClass; strength: number | null; observed_through: string | null
  evaluation_id: number; evaluated_at: string; current_state?: SignalState | null }

export type SignalMonitor = {
  evaluation: EvaluationMeta; recent_days: number; disclaimer: string
  summary: { counts: Record<SignalState, number>; research_status: Record<string, number>; independent: Record<SignalClass, Independent>; note: string }
  sections: Record<SignalState, CompactSignal[]>
  recently_triggered: Transition[]; recently_invalidated: Transition[]; recent_transitions: Transition[]
  families: Record<string, string>; usages: Record<SignalUsage, string>
}

export type SignalDefinition = {
  id: string; family: string; title: string; description: string; rationale: string; classification: SignalClass
  usage: SignalUsage; horizons: SignalHorizon[]; horizon_note?: string; research_status: string; entry_trigger: false
  thresholds: Record<string, unknown>; activation: unknown; confirmation?: unknown; invalidation?: unknown
  strength?: { metric: string; threshold: unknown; full: number }; expiration?: { max_active_days?: number; note?: string }
  alignment?: { max_gap_days: number; note?: string }; freshness?: { max_age_days?: number }
  quality?: Array<{ when: unknown; penalty: number; note: string }>; data_requirements: string[]
}

export type SignalHistoryRow = { state: SignalState; previous_state: SignalState | null; transition: string | null
  strength: number | null; confidence: number | null; observed_through: string | null; activated_at: string | null
  active_since: string | null; evaluation_id: number; evaluated_at: string; last_confirmed_at: string; registry_digest: string
  providers: Record<string, Record<string, unknown> | undefined> }

export type SignalDetail = { definition: SignalDefinition; record: SignalRecord | null; evaluation: EvaluationMeta
  history: SignalHistoryRow[]; disclaimer: string; usage_note: string }

export type SignalPulse = {
  evaluation: EvaluationMeta; horizon: SignalHorizon; link: string; disclaimer: string
  active: PulseSignal[]; pending: PulseSignal[]; counts: Record<SignalState, number>
  independent: Record<SignalClass, Independent>; recent: Transition[]
}
export type PulseSignal = { id: string; title: string; classification: SignalClass; usage: SignalUsage; state: SignalState
  strength: number | null; confidence: string | null; observed_through: string | null; cadences: Cadence[]; missing: string[] }
