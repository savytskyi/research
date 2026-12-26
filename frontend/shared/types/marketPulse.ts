/** Market Pulse homepage (server/marketPulse.ts). */
import type { JodiBasket } from './inventoryIntel.ts'
import type { Significance } from './whatChanged.ts'
import type { PulseSignal } from './tradingSignals.ts'
import type { Conclusion, Disagreement, FuturesAvailability } from './intelligence.ts'

/** 1–3 trading days, 1–6 weeks (default), 3–12 months. */
export type PulseHorizon = 'short' | 'swing' | 'long'

/** Direction of one piece of evidence, as classified by its engine. `unclassified` = the engine gives none. */
export type Implication = 'bullish' | 'bearish' | 'neutral' | 'mixed' | 'unclassified'

/** Aggregated reading. `unknown` = not enough usable evidence; `mixed` = conflicting or no majority. */
export type Reading = 'bullish' | 'bearish' | 'mixed' | 'unknown'

/** Physical fundamentals, market-implied prices/spreads, or financial positioning/volatility. */
export type EvidenceLayer = 'physical' | 'market' | 'financial'

export type PulseGroup = 'supply' | 'demand' | 'inventories' | 'products' | 'trade' | 'structure' | 'price' | 'positioning'
  | 'volatility' | 'options' | 'disruption' | 'macro' | 'assessment' | 'other'

export type EvidenceRef = { id: string; label: string; link: string }

export type PulseChange = {
  id: string
  origin: 'market_signals' | 'what_changed' | 'supply_demand'
  group: PulseGroup
  layer: EvidenceLayer
  title: string
  source: string
  frequency: string | null
  currentLabel: string
  previousLabel: string
  /** Absolute change with units, e.g. "−3,060 kb". */
  changeLabel: string
  /** Null where a percentage is meaningless (net positions, spreads, notices). */
  pctChange: number | null
  observationDate: string | null
  previousDate: string | null
  /** When the new value was detected or published. */
  detectedAt: string | null
  tier: Significance
  /** 0–100 rarity against the item's own history (same mapping in both engines). */
  score: number | null
  implication: Implication
  /** Market the implication refers to (crude_oil, refined_products, natural_gas). */
  implicationMarket: string | null
  /** Why the engine classified it this way. */
  rationale: string | null
  whyItMatters: string
  /** Statistical context, e.g. "5th 5Y percentile · −5,608 kb vs modeled". */
  context: string[]
  confidence: string | null
  stale: boolean
  staleReason: string | null
  /** Existing chart page. */
  link: string
  /** Market-signals series key for the inline history chart. */
  seriesKey: string | null
  signalId: string | null
}

export type PulseFactor = {
  key: 'physical' | 'supply' | 'demand' | 'inventories' | 'structure' | 'risk'
  label: string
  reading: Reading | 'confirms' | 'contradicts' | 'unconfirmed' | 'unavailable' | 'elevated' | 'normal'
  /** Short state word shown under the label, e.g. "tightening". */
  state: string
  summary: string
  confidence: string | null
  counts: { bullish: number; bearish: number; neutral: number }
  evidence: EvidenceRef[]
  warnings: string[]
}

export type EvidencePoint = {
  id: string
  layer: EvidenceLayer
  implication: Implication
  title: string
  detail: string
  tier: Significance | null
  date: string | null
  source: string
  link: string
  stale: boolean
}

export type Statement = { kind: 'observation' | 'interpretation' | 'scenario'; text: string; evidence: EvidenceRef[] }

export type HorizonImplication = {
  horizon: PulseHorizon
  label: string
  window: string
  lean: Reading
  /** Weighted votes behind the lean: high 3, medium 2. Low-tier and stale items do not vote. */
  weights: { bullish: number; bearish: number }
  statements: Statement[]
  confirms: Statement[]
  invalidates: Statement[]
  gaps: string[]
}

export type Catalyst = {
  id: string
  title: string
  source: string
  /** ISO instant, or null when no date can be stated. */
  at: string | null
  /** scheduled = source calendar; rule = publisher's fixed weekly/monthly rule; estimated = from stored release history. */
  basis: 'scheduled' | 'rule' | 'estimated' | 'unknown'
  basisNote: string
  status: 'upcoming' | 'awaiting' | 'overdue' | 'unknown'
  updates: string
  link: string
}

/** A published release with its headline values and significant deviations (events/catalysts/detail.py). */
export type PulseRelease = {
  id: string; title: string; referencePeriod: string; at: string | null; headline: string[]
  deviations: Array<{ label: string; level: 'notable' | 'high'; text: string; chart: string | null }>
  significance: 'notable' | 'high' | null; picture: string[]; importance: 'routine' | 'notable' | 'high_impact'; link: string
}

export type PulseSource = {
  id: string
  label: string
  status: 'ok' | 'stale' | 'partial' | 'unavailable'
  latest: string | null
  detail: string | null
  link: string
}

export type WtiQuote = {
  value: number
  unit: string
  date: string
  change: number | null
  pctChange: number | null
  source: string
  /** settlement / delayed / EIA spot (lagged). Never presented as live. */
  basis: string
  link: string
}

export type MarketPulseResponse = {
  generatedAt: string
  horizon: PulseHorizon
  wti: WtiQuote | null
  overview: PulseFactor[]
  quality: { reading: 'good' | 'degraded' | 'poor'; summary: string; sources: PulseSource[]; gaps: string[] }
  /** Listed futures verdict shared with What Changed (src/lib/intelligence.ts). */
  futures: FuturesAvailability
  /** Every reading in this view as a traceable conclusion. */
  conclusions: Conclusion[]
  /** Disagreements between interpretations of the same topic, with their reasons. */
  disagreements: Disagreement[]
  changes: PulseChange[]
  /** Ranked items that fit this horizon, how many are shown, how many fell outside the horizon, stale items shown. */
  changeStats: { candidates: number; shown: number; outsideHorizon: number; staleShown: number }
  /** Mixed = one item the engine classified as pulling both ways (e.g. a draw while stocks stay high). */
  evidence: { bullish: EvidencePoint[]; bearish: EvidencePoint[]; mixed: EvidencePoint[]; balance: string; lean: Reading }
  implications: HorizonImplication[]
  catalysts: Catalyst[]
  /** Confirmed releases from the Events & Catalysts tracker, newest first; empty when not loaded. */
  releases: PulseRelease[]
  assessment: { asOf: string | null; methodology: string | null } | null
  /** Inventory Intelligence tightness reading; null when not loaded. */
  inventory: { outcome: 'tightening' | 'loosening' | 'mixed' | 'neutral' | 'unknown'; explanation: string
    weights: { tightening: number; loosening: number }; counts: Record<'tightening' | 'loosening' | 'neutral' | 'unknown', number>
    latestPeriod: string | null; caveat: string; link: string; notes: Array<{ severity: string; text: string }> } | null
  /** Global Supply & Demand balance reading; null when not loaded. */
  supplyDemand: { direction: 'tightening' | 'loosening' | 'no_clear_direction' | 'unknown'; state: string; text: string
    release: string; period: string | null; avg3: number | null; change: number | null; uncertainty: number | null
    caveat: string; link: string } | null
  /** Market Structure listed-curve reading and confirmation matrix; null when not loaded. */
  marketStructure: { reading: 'bullish' | 'bearish' | 'neutral' | 'unknown'; state: string | null; front: string | null; date: string | null
    reason: string | null; overall: 'confirming' | 'diverging' | 'mixed' | 'insufficient'
    counts: Record<'agree' | 'disagree' | 'neutral' | 'unavailable', number>
    divergences: Array<{ title: string; strength: string }>; caveat: string; link: string } | null
  /** Active candidate trading signals for the horizon; null when not loaded. Never part of the votes. */
  /** Fixed-country JODI closing-stock basket (crude, default window); null when not loaded. */
  internationalInventories?: JodiBasket | null
  /** Implied global supply/demand balance from the current STEO release; null when STEO data is unavailable. */
  globalBalance?: GlobalBalance | null
  tradingSignals: { evaluatedAt: string; stale: boolean; ageHours: number; active: PulseSignal[]; pending: PulseSignal[]; unknown: number
    independent: Record<'bullish' | 'bearish' | 'risk', { active: number; independent: number }>
    recent: Array<{ id: string; title: string | null; transition: string; at: string }>; disclaimer: string; link: string } | null
}

/** One month of a single STEO release's implied global balance (steo/build.py balance(); supply − consumption). */
export type GlobalBalanceMonth = {
  period: string
  /** Calendar days in the month. */
  days: number
  /** World production − world consumption, mb/d. Positive = implied build (surplus), negative = implied draw (deficit). */
  balance: number
  /** balance × calendar days, million barrels (the engine's `volume`). */
  volume: number
  production: number | null
  consumption: number | null
  /** 'historical' only when both production and consumption are EIA reported history for the month. */
  status: 'historical' | 'estimate_forecast'
}

/** Implied global oil balance from one internally consistent STEO release; never stitched across vintages. */
export type GlobalBalance = {
  vintage: string; released: string | null; source: string | null
  /** Newest collected STEO release; differs from `vintage` only when that release has no world balance. */
  latestVintage: string | null
  /** Last month whose balance is reported history in this release. */
  observationMonth: string | null
  /** Report-definition fingerprints of the two world series in this release. */
  definitions: { production: string | null; consumption: string | null }
  months: GlobalBalanceMonth[]
  /** Releases with a world balance, newest first (for the release selector). */
  vintages: string[]
  warnings: string[]
  /** Recent releases as each stood on its own release date, for the point-in-time chart view; absent when not loaded. */
  releases?: SteoReleasePoint[]
}

/**
 * One STEO release's balance for its newest reported-history month (its `observationMonth`), with the EIA release date
 * from the STEO archive index. The value was not public before `released`; null `released` means the date is unknown.
 */
export type SteoReleasePoint = { vintage: string; released: string | null; period: string; balance: number }

/** `/api/market-signals/series` history rows used by the inline drill-down chart. */
export type SignalSeries = {
  history: Array<{ period: string; value: number | null; change: number | null; percentile: number | null; direction: string | null }>
}

/** /api/market-pulse?cached=1: the last-known-good summary of one horizon, unchanged since it was computed. */
export type CachedMarketPulse = {
  pulse: MarketPulseResponse | null
  /** When `pulse` was computed (its generatedAt). */
  computedAt: string | null
  /** A fresh computation is running on the server. */
  refreshing: boolean
  /** The server's latest fresh computation for this horizon failed. */
  lastError: { at: string; message: string } | null
  version: string
}
