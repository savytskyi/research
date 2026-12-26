/** Normalized "what changed" feed (server/whatChanged.ts). */
export type ChangeCategory = 'price' | 'curve' | 'products' | 'inventories' | 'supply' | 'demand' | 'positioning'
  | 'options' | 'volatility' | 'physical' | 'notices' | 'assessment'

/** Assessment dimensions shown under the feed (assessment/market_state.py + the fundamental dimensions). */
export type AssessmentDimension = 'supply' | 'demand' | 'inventories' | 'products' | 'curve' | 'physical' | 'positioning'
  | 'options' | 'volatility' | 'macro'

export type Significance = 'high' | 'medium' | 'low'

/**
 * How an item was ranked. Every kind maps to a 0–100 score = share of the reference history that was LESS
 * extreme than this observation, so scores are comparable across units:
 *  - change_zscore: change standardized against historical changes; score = (2Φ(|z|) − 1) × 100
 *  - change_percentile: rank of |change| among historical |changes| (ties half)
 *  - level_zscore: published z-score of a level (e.g. PortWatch 7-day vs 1-year); same mapping as change_zscore
 *  - severity: explicit severity from the source or a regime change (high 96, medium 85, low 65)
 *  - rule: a saved threshold rule when no history exists yet (same scores as severity)
 * level_percentile is context only and never ranks an item.
 */
export type SignificanceBasisKind = 'change_zscore' | 'change_percentile' | 'level_zscore' | 'severity' | 'rule' | 'level_percentile'
export type SignificanceBasis = { kind: SignificanceBasisKind; value: number | null; label: string }

export type ChangeItem = {
  id: string
  category: ChangeCategory
  dimension: AssessmentDimension | null
  title: string
  source: string
  /** Detail view in this app. */
  link: string
  previous: number | string | null
  current: number | string | null
  change: number | null
  unit: string
  previousLabel: string
  currentLabel: string
  changeLabel: string
  /** Observation dates (period end / trading date) of the compared values. */
  previousDate: string | null
  currentDate: string | null
  /** When the new value became known (first seen, published, captured); falls back to the observation date. */
  timestamp: string | null
  /** 0–100, comparable across sources; null when no statistic or rule applies. */
  score: number | null
  significance: Significance | null
  /** Primary ranking basis first, context after. */
  basis: SignificanceBasis[]
  explanation: string
  stale: boolean
  staleReason: string | null
}

export type ChangeSourceStatus = {
  id: string
  label: string
  status: 'ok' | 'stale' | 'partial' | 'unavailable'
  latest: string | null
  detail: string | null
  link: string
}

export type DimensionSummary = {
  name: AssessmentDimension
  title: string
  available: boolean
  direction: string | null
  state: string | null
  confidence: string | null
  regime: string | null
  basis: string | null
  freshness: string | null
  /** Latest observation behind the classification (market-state dimensions only; fundamental dimensions mix periods). */
  latestObservation: string | null
  /** The dimension's family votes (e.g. "US crude": "bullish"); empty when the saved assessment has none. */
  familyVotes: Record<string, string>
  changes: number
  link: string
}

/** The saved assessment's own overall reading over supply, demand and inventories. */
export type AssessmentOverall = {
  direction: string | null
  state: string | null
  confidence: string | null
  familyVotes: Record<string, string>
}

export type ChangeWindow = 'latest' | 'today'

export type WhatChangedResponse = {
  generatedAt: string
  window: ChangeWindow
  /** Calendar date the "today" window filters on (UTC). */
  today: string
  thresholds: { high: number; medium: number; low: number }
  items: ChangeItem[]
  /** Items below the low threshold or without any statistic in this window (noise). */
  suppressed: number
  sources: ChangeSourceStatus[]
  dimensions: DimensionSummary[]
  assessment: { id: string; asOf: string | null; previousId: string | null; methodology: string | null; overall: AssessmentOverall | null } | null
}
