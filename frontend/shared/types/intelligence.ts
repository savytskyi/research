/** Shared contract for analytical conclusions. Every page that shows a bullish/bearish/mixed
 * reading references one of these objects instead of re-deriving its own version. */
import type { ChangeSourceStatus } from './whatChanged.ts'

/** What kind of statement a conclusion is. Each layer has different evidentiary weight and is never merged with another. */
export type ConclusionLayer =
  /** A stored value as published (a level, a change). No judgement. */
  | 'observation'
  /** The observation is unusual against its own history (z-score, percentile). Statistical, not directional on its own. */
  | 'anomaly'
  /** A rule maps observations to tightening/loosening or bullish/bearish for the physical balance. */
  | 'interpretation'
  /** A registered, unvalidated trading-signal candidate. Never an entry trigger. */
  | 'candidate_signal'
  /** Crowding, volatility or portfolio exposure warning. Never a direction. */
  | 'risk_warning'

/** How the thresholds and weights behind a conclusion were chosen. */
export type Calibration =
  /** Standard statistical construction (percentile, z-score) with no tuned cut-off. */
  | 'statistical'
  /** Fixed, documented policy thresholds or weights chosen by hand. Not fitted to prices or validated. */
  | 'editorial'
  /** A candidate rule or score registered for research; explicitly not validated. */
  | 'unvalidated'
  /** Describes a state without claiming direction (regimes, risk flags). */
  | 'descriptive'

export type ConclusionReading = 'bullish' | 'bearish' | 'mixed' | 'neutral' | 'unknown' | 'not_directional'

export type ConclusionTopic = 'physical' | 'supply' | 'demand' | 'inventories' | 'curve' | 'positioning' | 'volatility' | 'options'

export type QualityStatus = 'ok' | 'stale' | 'partial' | 'unavailable' | 'estimate'

export type Conclusion = {
  /** Stable id, `<engine>:<topic>[:<detail>]`. */
  id: string
  engine: 'assessment' | 'inventory_intel' | 'supply_demand' | 'market_structure' | 'market_signals' | 'trading_signals' | 'market_pulse' | 'contracts'
  layer: ConclusionLayer
  title: string
  topic: ConclusionTopic
  reading: ConclusionReading
  /** The engine's own word for the reading, e.g. "tightening", "deficit · loosening", "backwardation". */
  label: string
  /** What is measured: geography and definition. Two conclusions with different scopes answer different questions. */
  scope: string
  /** The time horizon the conclusion speaks to, e.g. "latest WPSR week", "3-month STEO average", "1–6 weeks". */
  horizon: string
  /** Observation window shape used to compare periods, e.g. "week", "4 reports vs prior 4", "3 months vs prior 3". */
  window: string
  source: { name: string; dataset: string; periodStart: string | null; periodEnd: string | null; released: string | null }
  method: { id: string; summary: string; calibration: Calibration; thresholds: string[]; doc: string }
  quality: { status: QualityStatus; confidence: string | null; notes: string[] }
  supporting: string[]
  opposing: string[]
  link: string
}

export type DisagreementReasonKind = 'different_periods' | 'different_datasets' | 'different_methodologies' | 'reporting_delay' | 'conflicting_observations'

export type Disagreement = {
  topic: ConclusionTopic
  a: string
  b: string
  readings: [ConclusionReading, ConclusionReading]
  /** opposite: bullish vs bearish. partial: one directional, the other mixed or neutral. */
  severity: 'opposite' | 'partial'
  reasons: Array<{ kind: DisagreementReasonKind; text: string }>
  summary: string
}

/** One standard availability verdict for the listed futures dashboard, shared by Market Pulse and What Changed. */
export type FuturesAvailability = {
  status: ChangeSourceStatus['status']
  /** Trading date of the newest retained snapshot. */
  tradingDate: string | null
  /** observed_at of that snapshot (a live mark's timestamp, or the settlement instant). */
  observedAt: string | null
  live: boolean
  /** At least two priced CL contracts in the current curve. */
  usableCurve: boolean
  /** Configured products with no priced contract in the current snapshot. */
  missingProducts: string[]
  detail: string
}

/** `methodology` block returned by the Python engines' signals and formulas endpoints. */
export type EngineMethodology = {
  id: string; layer: ConclusionLayer; calibration: Calibration; scope: string; horizon: string; window: string
  thresholds: string[]; weights: Record<string, Record<string, number>> | null; note: string; documentation: string
}

export type IntelligenceResponse = {
  generatedAt: string
  futures: FuturesAvailability
  conclusions: Conclusion[]
  disagreements: Disagreement[]
}
