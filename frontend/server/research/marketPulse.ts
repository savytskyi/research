import { releaseStatus, type ReleaseCalendars, type ReleaseScheduleId } from '../../shared/lib/releaseSchedule.ts'
import { seriesMetadata } from '../../shared/config/seriesMetadata.ts'
import { EIA } from './whatChanged.ts'
import { futuresAvailability } from '../../shared/lib/intelligence.ts'
import { assessmentReading, buildConclusions, conclusionDisagreements, type ConclusionInputs } from './intelligence.ts'
import type { AssessmentOverall } from '../../shared/types/whatChanged.ts'
import type { IntelligenceResponse } from '../../shared/types/intelligence.ts'
import type { ChangeCategory, ChangeItem, DimensionSummary, Significance, WhatChangedResponse } from '../../shared/types/whatChanged.ts'
import type {
  Catalyst, EvidenceLayer, EvidencePoint, EvidenceRef, HorizonImplication, Implication, MarketPulseResponse, PulseChange,
  PulseFactor, PulseGroup, PulseHorizon, PulseRelease, PulseSource, Reading, SteoReleasePoint, Statement, WtiQuote
} from '../../shared/types/marketPulse.ts'
import type { InventorySignals, JodiBasket } from '../../shared/types/inventoryIntel.ts'
import type { SdSignal, SupplyDemandSignals } from '../../shared/types/supplyDemand.ts'
import type { MarketStructureSignals } from '../../shared/types/marketStructure.ts'
import type { SignalPulse } from '../../shared/types/tradingSignals.ts'
import { globalBalanceFromSteo, type SteoBalancePage } from '../../shared/lib/globalBalance.ts'
import { ordinal } from '../../shared/lib/format.ts'
import { positioningStateText } from '../../shared/lib/positioningTerms.ts'

// Market Pulse homepage. An adapter over the existing engines, not a new analytics system:
//  - market signals: ranked, direction-classified observations with baselines and freshness
//  - what changed: prices, curve, options, volatility, shipping, notices, source freshness and the
//    saved assessment's dimensions
//  - the event database and publisher release rules for catalysts; confirmed releases with their deviations come from the
//    Events & Catalysts tracker and each WPSR catalyst links to its detail screen
//  - Inventory Intelligence: the seasonal tightness reading, shown beside the assessment
//  - Supply & Demand Intelligence: ranked monthly supply/demand changes join the change
//    pool, and the implied balance annotates the supply, demand and physical factors
//  - EIA STEO: the implied global balance chart reads one prepared release's balance curve as is
//  - JODI fixed-country basket: international closing stocks with seasonal comparisons, as is
//  - Market Structure: the listed WTI curve reading and the spread/fundamental confirmation
//    matrix annotate the market-structure factor, and stand in for the assessment's curve dimension when it is unknown
// The only rules added here are the horizon filter, the top-10 cut, and transparent vote counts. Every directional
// statement carries the evidence it came from; nothing is forecast and nothing is filled in when a source is missing.

export const HORIZONS: Record<PulseHorizon, { label: string; window: string; catalystDays: number | null }> = {
  short: { label: 'Short term', window: '1–3 trading days', catalystDays: 5 },
  swing: { label: 'Swing', window: '1–6 weeks', catalystDays: 45 },
  long: { label: 'Long term', window: '3–12 months', catalystDays: null }
}
export const TOP_CHANGES = 10
/** At most this many items of one group in the top list, so one busy source cannot crowd out the rest. */
export const PER_GROUP = 3
const TIER_ORDER: Record<Significance, number> = { high: 0, medium: 1, low: 2 }
export const TIER_WEIGHT: Record<Significance, number> = { high: 3, medium: 2, low: 1 }
const DAY = 86_400_000

/** Compact market-signals record (market_signals/api.py summarize). */
export type Signal = {
  id: string; headline: string; tier: Significance | 'noise'; period: string; value: number | null; unit: string; frequency: string
  series: { key: string; source: string; dataset: string; metric: string; product: string; country: string | null; geography?: string | null; title: string }
  change: number | null; pct_change: number | null; previous_period: string | null
  seasonal_deviation_pct: number | null; percentile: number | null
  primary_baseline: { kind: string; label: string; value: number | null; deviation: number | null; units: string } | null
  statistical_score: number | null; direction: string; direction_market: string | null; direction_rationale: string | null
  confidence: { label: string } | null; positioning_state?: string | null; profile?: string | null
  freshness: { status: string; age_days: number | null; limit_days: number | null; period_end: string | null }
  development: { detected_at: string | null; status: string } | null
}
type SignalsRanked = { as_of: string; total: number; items: Signal[]; status: { status: string; finished_at: string | null } | null }
type UpcomingEvent = { id: string; title: string; source: string; scheduled_at: string | null; schedule_basis: string | null
  display_status: string; consensus_entered: number; metrics?: unknown[] }
/** The contract-dashboard fields used here (src/types/pricing.ts ContractDashboard). */
type ContractDashboard = {
  status: string; limitation: string | null
  latest: { source: string; trading_date: string; price_type: string; delay_seconds: number } | null
  curves: Array<{ product: string; reason: string | null; contracts: Array<{ contract_id: string; exchange: string; expiration_date: string
    expires_at?: string; identity_source: string; unit: string; price: number | null }> }>
  frontHistory?: Record<string, Array<{ date: string; contractId: string; value: number | null }>>
}
type ReleaseIndex = { latest: string | null; vintages: Array<{ vintage: string; released: string | null }> }

/** Python-backed and JSON loaders return their documented shapes (pricing/OPEC/STEO indexes). */
export type MarketPulseLoaders = {
  whatChanged: () => Promise<WhatChangedResponse>
  signals: (params: Record<string, string>) => Promise<unknown>
  events: () => Promise<unknown>
  contracts: () => Promise<unknown>
  opec: () => Promise<unknown>
  steo: () => Promise<unknown>
  rigs: () => Promise<string | null>
  /** Inventory Intelligence `signals` endpoint (optional: the page works without it). */
  inventory?: () => Promise<unknown>
  /** Supply & Demand Intelligence `signals` endpoint (optional). */
  supplyDemand?: () => Promise<unknown>
  /** Market Structure `signals` endpoint (optional). */
  marketStructure?: () => Promise<unknown>
  /** Events & Catalysts `releases` endpoint (optional). */
  releases?: () => Promise<unknown>
  /** Trading-signal registry `pulse` endpoint for the selected horizon (optional). */
  tradingSignals?: () => Promise<unknown>
  /** Inventory Intelligence `jodi_basket` (crude, default window) for the international inventories chart (optional). */
  internationalInventories?: () => Promise<unknown>
  /** One prepared STEO vintage (`/api/steo?vintage=`) for the implied global balance chart (optional). */
  steoRelease?: (vintage: string) => Promise<unknown>
  /** The backend's holiday-aware release instants per schedule (server/dataSources.ts loadReleaseCalendars; optional). */
  releaseCalendars?: () => Promise<ReleaseCalendars>
}

// Formatting ------------------------------------------------------------------------------------------------
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const ageDays = (date: string | null, now: Date) => date ? (now.getTime() - Date.parse(date.slice(0, 10))) / DAY : null

export function formatNumber(value: number, signed = false) {
  const abs = Math.abs(value)
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2
  const text = abs.toLocaleString('en-US', { maximumFractionDigits: digits })
  return `${value < 0 ? '−' : signed && value > 0 ? '+' : ''}${text}`
}
const withUnit = (value: number, unit: string, signed = false) => `${formatNumber(value, signed)}${unit ? ` ${unit}` : ''}`

// Classification of evidence by group and layer ---------------------------------------------------------------
type ProfileInfo = { group: PulseGroup; layer: EvidenceLayer; why: string }
const PROFILES: Record<string, ProfileInfo> = {
  inventory: {
    group: 'inventories',
    layer: 'physical',
    why: 'Stocks are the residual of supply and demand: draws against the seasonal norm point to a tightening balance, builds to a loosening one.'
  },
  inventory_policy: {
    group: 'inventories',
    layer: 'physical',
    why: 'SPR changes are policy decisions; they move barrels but say little about the market balance.'
  },
  inventory_cover: {
    group: 'inventories',
    layer: 'physical',
    why: 'Days of supply relate stocks to demand; lower cover leaves less buffer against disruptions.'
  },
  gas_storage: { group: 'other', layer: 'physical', why: 'Natural-gas storage is energy-complex context, not a crude balance input.' },
  production: {
    group: 'supply',
    layer: 'physical',
    why: 'Production is the direct supply input; sustained declines tighten the balance and increases loosen it.'
  },
  consumption: { group: 'demand', layer: 'physical', why: 'Consumption above its seasonal norm absorbs supply; weakness loosens the balance.' },
  refining: { group: 'demand', layer: 'physical', why: 'Refinery runs are crude demand but also product supply, so their effect on crude is mixed.' },
  trade_flow: {
    group: 'trade',
    layer: 'physical',
    why: 'Trade relocates barrels between regions; it shifts local balances (such as US stocks) more than the global one.'
  },
  positioning: {
    group: 'positioning',
    layer: 'financial',
    why: 'Speculative positioning measures crowding, not physical supply or demand; extremes can amplify or reverse price moves.'
  },
  futures_spread: {
    group: 'structure',
    layer: 'market',
    why: 'Prompt calendar spreads price the near-term balance: widening backwardation means prompt barrels are scarce.'
  },
  crack_spread: { group: 'products', layer: 'market', why: 'Refining margins show product tightness and pull crude demand through refinery runs.' },
  location_spread: { group: 'price', layer: 'market', why: 'Relative value between grades and locations drives arbitrage flows, not the outright balance.' },
  price: { group: 'price', layer: 'market', why: 'Prices are the market outcome; they confirm or contradict fundamentals rather than drive them.' },
  rig_count: { group: 'supply', layer: 'physical', why: 'Rig activity leads US production by several months; a low-confidence supply indicator.' }
}
const CATEGORIES: Record<ChangeCategory, ProfileInfo & { frequency: string }> = {
  price: { group: 'price', layer: 'market', frequency: 'daily', why: PROFILES.price.why },
  curve: { group: 'structure', layer: 'market', frequency: 'daily', why: PROFILES.futures_spread.why },
  products: { group: 'products', layer: 'market', frequency: 'daily', why: PROFILES.crack_spread.why },
  inventories: { group: 'inventories', layer: 'physical', frequency: 'weekly', why: PROFILES.inventory.why },
  supply: { group: 'supply', layer: 'physical', frequency: 'weekly', why: PROFILES.production.why },
  demand: { group: 'demand', layer: 'physical', frequency: 'weekly', why: PROFILES.consumption.why },
  positioning: { group: 'positioning', layer: 'financial', frequency: 'weekly', why: PROFILES.positioning.why },
  options: {
    group: 'options',
    layer: 'financial',
    frequency: 'daily',
    why: 'Options open interest, volume and dealer gamma show where hedging flows can accelerate or pin short-term moves.'
  },
  volatility: {
    group: 'volatility',
    layer: 'financial',
    frequency: 'daily',
    why: 'Implied volatility prices the size of expected moves; spikes raise the cost of being wrong on any thesis.'
  },
  physical: {
    group: 'disruption',
    layer: 'physical',
    frequency: 'event',
    why: 'AIS-visible tanker transits through chokepoints and exporter loadings are early observable signs of disruption or rerouting. AIS-dark tankers are not counted, so low visible activity is not by itself lost supply.'
  },
  notices: {
    group: 'disruption',
    layer: 'physical',
    frequency: 'event',
    why: 'Official maritime warnings flag security incidents that can disrupt flows; severity comes from the issuer.'
  },
  assessment: {
    group: 'assessment',
    layer: 'physical',
    frequency: 'daily',
    why: 'A change in a saved assessment dimension means its evidence crossed a methodology threshold.'
  }
}

function signalInfo(s: Signal): ProfileInfo {
  const base = PROFILES[s.profile ?? ''] ?? { group: 'other', layer: 'physical', why: 'Context series evaluated by the market signals engine.' }
  const dataset = s.series.dataset
  if (/ovx|vix/.test(dataset)) return { group: 'volatility', layer: 'financial', why: CATEGORIES.volatility.why }
  if (s.series.metric === 'rate' || s.series.product === 'economy') return {
    group: 'macro',
    layer: 'financial',
    why: 'Rates and risk appetite shape financial flows into commodities and the dollar.'
  }
  const eiaWhy = seriesMetadata[dataset]?.whyItMatters
  return eiaWhy ? { ...base, why: eiaWhy } : base
}

const JODI_VIEWS: Array<[RegExp, string]> = [[/production/, 'production'], [/demand/, 'demand'], [/exports/, 'exports'],
  [/imports/, 'imports'], [/stocks|inventory/, 'inventories'], [/refinery/, 'refinery-intake']]
const ENERGY_SECTIONS: Record<string, string> = { production: 'production', consumption: 'consumption', stocks: 'inventories',
  storage: 'inventories', exports: 'trade', imports: 'trade', throughput: 'refining' }
const EIA_SLUGS = new Map(EIA.map(([id, , , , slug]) => [id, slug]))

/** Existing chart page for a market-signals series. */
export function signalLink(s: Pick<Signal, 'series' | 'frequency'>) {
  const { source, dataset, country, metric } = s.series
  if (source === 'EIA') {
    if (EIA_SLUGS.has(dataset)) return `/eia/${EIA_SLUGS.get(dataset)}`
    if (dataset === 'pricing_wti_spot') return '/markets/wti'
    if (dataset === 'pricing_brent_spot') return '/markets/brent'
    if (s.frequency === 'weekly') return '/eia/overview'
  }
  if (source === 'CFTC') return '/cot/wti/managed-money'
  if (source === 'ICE') return '/cot/brent/managed-money'
  if (source === 'pricing') return '/pricing'
  if (source === 'FRED') return /ovx/.test(dataset) ? '/options-flow/volatility' : /henry_hub/.test(dataset) ? '/energy/gas-lng' : '/energy/macro'
  if (source === 'JODI') {
    if (country) return `/jodi/country/${country}`
    return `/jodi/${JODI_VIEWS.find(([pattern]) => pattern.test(dataset))?.[1] ?? 'overview'}`
  }
  const section = ENERGY_SECTIONS[metric] ?? 'oil'
  return country ? `/energy/countries/${country}/${section}` : `/energy/${section}`
}

const cleanTitle = (title: string) => title.replace(/^cl_nymex\b/, 'WTI (NYMEX)').replace(/^brent_ice\b/, 'Brent (ICE)')
  .replace(/\s*\((Dollars|Thousand|Million|Percent)[^)]*\)/i, '')

/** Country-level titles ("Crude production") need their geography, as in the engine's own headline. */
export function signalTitle(series: Signal['series']) {
  const title = cleanTitle(series.title)
  const place = series.geography
  if (!place || place === 'Global' || title.includes(place) || (place === 'United States' && /^U\.?S\.?\s/.test(title))) return title
  return `${place}: ${title}`
}

const implicationOf = (direction: string | null | undefined): Implication =>
  direction === 'bullish' || direction === 'bearish' || direction === 'neutral' || direction === 'mixed' ? direction : 'unclassified'

// Normalizing both engines into one change list --------------------------------------------------------------
export function fromSignal(s: Signal): PulseChange | null {
  if (s.tier === 'noise') return null
  const info = signalInfo(s)
  const unit = s.unit
  const context: string[] = []
  if (finite(s.percentile)) context.push(`${ordinal(s.percentile)} percentile of history`)
  if (finite(s.seasonal_deviation_pct)) context.push(`${formatNumber(s.seasonal_deviation_pct, true)}% vs 5Y seasonal average`)
  const base = s.primary_baseline
  if (base && base.kind !== 'previous_period' && finite(base.deviation)) context.push(`${withUnit(
    base.deviation,
    base.units || unit,
    true
  )} vs ${base.kind === 'consensus' ? 'recorded consensus' : 'modeled seasonal change'}`)
  const positioning = positioningStateText(s.positioning_state, s.series.title, s.value)
  if (positioning) context.push(positioning)
  const stale = s.freshness.status !== 'fresh'
  return {
    id: `signal:${s.id}`,
    origin: 'market_signals',
    group: info.group,
    layer: info.layer,
    title: signalTitle(s.series),
    source: s.series.source === 'pricing' ? 'Prepared pricing' : s.series.source,
    frequency: s.frequency,
    currentLabel: finite(s.value) ? withUnit(s.value, unit) : '—',
    previousLabel: finite(s.value) && finite(s.change) ? withUnit(s.value - s.change, unit) : '—',
    changeLabel: finite(s.change) ? withUnit(s.change, unit, true) : 'No comparable previous period',
    pctChange: finite(s.pct_change) ? s.pct_change : null,
    observationDate: s.period,
    previousDate: s.previous_period,
    detectedAt: s.development?.detected_at ?? null,
    tier: s.tier,
    score: finite(s.statistical_score) ? s.statistical_score : null,
    implication: implicationOf(s.direction),
    implicationMarket: s.direction_market,
    rationale: s.direction_rationale,
    whyItMatters: info.why,
    context,
    confidence: s.confidence?.label ?? null,
    stale,
    staleReason: stale ? `Observation ${s.freshness.period_end ?? s.period} is ${Math.round(s.freshness.age_days ?? 0)} days old (limit ${s.freshness.limit_days ?? '—'})` : null,
    link: signalLink(s),
    seriesKey: s.series.key,
    signalId: s.id
  }
}

const PERCENT_CATEGORIES = new Set<ChangeCategory>(['price', 'inventories', 'supply', 'demand'])
export function fromChangeItem(item: ChangeItem): PulseChange | null {
  if (!item.significance) return null
  const info = CATEGORIES[item.category]
  const layer: EvidenceLayer = item.category === 'assessment'
    ? item.dimension === 'curve' ? 'market' : ['positioning', 'options', 'volatility', 'macro'].includes(item.dimension ?? '') ? 'financial' : 'physical'
    : info.layer
  const pct = PERCENT_CATEGORIES.has(item.category) && finite(item.previous) && finite(item.current) && item.previous !== 0
    ? (item.current - item.previous) / Math.abs(item.previous) * 100 : null
  return {
    id: `change:${item.id}`, origin: 'what_changed', group: info.group, layer, title: item.title, source: item.source,
    frequency: info.frequency, currentLabel: item.currentLabel, previousLabel: item.previousLabel, changeLabel: item.changeLabel,
    pctChange: pct, observationDate: item.currentDate, previousDate: item.previousDate, detectedAt: item.timestamp,
    tier: item.significance, score: item.score, implication: 'unclassified', implicationMarket: null, rationale: null,
    whyItMatters: info.why, context: item.basis.map(basis => basis.label), confidence: null, stale: item.stale,
    staleReason: item.staleReason, link: item.link, seriesKey: null, signalId: null
  }
}

/** Whether a change belongs to the analysis horizon (observation age by frequency; groups that do not apply). */
export function fitsHorizon(change: PulseChange, horizon: PulseHorizon, now: Date) {
  const age = ageDays(change.observationDate, now)
  const frequency = change.frequency ?? 'daily'
  const fast = frequency === 'daily' || frequency === 'weekly' || frequency === 'event'
  if (horizon === 'short') return fast && change.group !== 'trade' && (age == null || age <= 10)
  if (horizon === 'swing') {
    if (change.group === 'options') return false
    return fast ? age == null || age <= 21 : frequency === 'monthly' && age != null && age <= 100
  }
  if (['price', 'options', 'volatility', 'positioning', 'macro'].includes(change.group)) return false
  if (fast) return ['inventories', 'supply', 'demand', 'disruption', 'structure', 'assessment', 'products'].includes(change.group) && (age == null || age <= 21)
  return age != null && age <= 400
}

const byRank = (a: PulseChange, b: PulseChange) => TIER_ORDER[a.tier] - TIER_ORDER[b.tier] || Number(a.stale) - Number(b.stale)
  || (b.score ?? 0) - (a.score ?? 0)

/** What-changed categories the market signals engine already covers with direction and baselines. */
const COVERED_BY_SIGNALS = new Set<ChangeCategory>(['inventories', 'supply', 'demand', 'positioning'])

export function rankChanges(signals: Signal[] | null, items: ChangeItem[] | null, horizon: PulseHorizon, now: Date, extra: PulseChange[] = []) {
  const pool = [
    ...(signals ?? []).map(fromSignal), ...extra,
    ...(items ?? []).filter(item => !signals || !COVERED_BY_SIGNALS.has(item.category)).map(fromChangeItem)
  ].filter((change): change is PulseChange => change != null)
  const fitting = pool.filter(change => fitsHorizon(change, horizon, now)).sort(byRank)
  const perGroup = new Map<PulseGroup, number>()
  const shown: PulseChange[] = []
  for (const change of fitting) {
    if (shown.length >= TOP_CHANGES) break
    const count = perGroup.get(change.group) ?? 0
    if (count >= PER_GROUP) continue
    perGroup.set(change.group, count + 1)
    shown.push(change)
  }
  return { pool: fitting, changes: shown, stats: { candidates: fitting.length, shown: shown.length,
    outsideHorizon: pool.length - fitting.length, staleShown: shown.filter(change => change.stale).length } }
}

// Readings ---------------------------------------------------------------------------------------------------
/** Votes and counts use fresh medium- and high-tier evidence; low-tier items stay listed but do not move a reading. */
export const votes = (changes: PulseChange[]) => changes.filter(change => !change.stale && change.tier !== 'low')

/** Weighted vote: needs ≥ 4 weight in total; a direction needs twice the opposing weight and a 3-point margin. */
export function leanOf(points: Array<{ implication: Implication; tier: Significance | null }>) {
  let bullish = 0, bearish = 0
  for (const point of points) {
    const weight = TIER_WEIGHT[point.tier ?? 'low']
    if (point.implication === 'bullish') bullish += weight
    if (point.implication === 'bearish') bearish += weight
  }
  const lean: Reading = bullish + bearish < 4 ? 'unknown'
    : bullish >= 2 * bearish && bullish - bearish >= 3 ? 'bullish'
      : bearish >= 2 * bullish && bearish - bullish >= 3 ? 'bearish' : 'mixed'
  return { lean, weights: { bullish, bearish } }
}

/** Saved assessment dimension → reading. Insufficient or missing evidence is `unknown`, never neutral. */
export function dimensionReading(d: DimensionSummary | undefined): Reading {
  if (!d || !d.available || !d.direction || d.confidence === 'insufficient' || /insufficient/.test(d.state ?? '')) return 'unknown'
  return d.direction === 'bullish' || d.direction === 'bearish' ? d.direction : 'mixed'
}

/** Physical fundamentals: the saved assessment's own overall reading. Re-derived from the dimensions only for older
 * methodologies that saved no overall, and labelled as such. */
export function assessmentPhysical(overall: AssessmentOverall | null, readings: Record<'supply' | 'demand' | 'inventories', Reading>) {
  if (!overall) {
    const derived = physicalReading(readings)
    return { ...derived, explanation: `${derived.explanation} (Derived from the dimensions: the saved assessment has no overall reading.)` }
  }
  const r = assessmentReading(overall.direction, overall.confidence, overall.state)
  const reading: Reading = r === 'bullish' || r === 'bearish' || r === 'unknown' ? r : 'mixed'
  const votes = Object.entries(overall.familyVotes ?? {}).map(([name, vote]) => `${name} ${vote}`).join(', ')
  return {
    reading,
    explanation: `Overall ${overall.direction ?? '—'}, ${overall.confidence ?? '—'} confidence (${overall.state ?? 'no state'})${votes ? `; ${votes}` : ''}.`
  }
}

/** Physical fundamentals from supply, demand and inventories: two agreeing directions and none opposing. */
export function physicalReading(readings: Record<'supply' | 'demand' | 'inventories', Reading>) {
  const values = Object.values(readings)
  const known = values.filter(value => value !== 'unknown').length
  const bullish = values.filter(value => value === 'bullish').length
  const bearish = values.filter(value => value === 'bearish').length
  const list = Object.entries(readings).map(([name, value]) => `${name} ${value === 'unknown' ? 'insufficient' : value === 'mixed' ? 'neutral/conflicting' : value}`).join(', ')
  if (known < 2) return { reading: 'unknown' as Reading, explanation: `Fewer than two of supply, demand and inventories have usable evidence (${list}).` }
  if (bullish && bearish) return { reading: 'mixed' as Reading, explanation: `Dimensions point in opposite directions (${list}).` }
  if (bullish >= 2) return { reading: 'bullish' as Reading, explanation: `At least two dimensions bullish, none bearish (${list}).` }
  if (bearish >= 2) return { reading: 'bearish' as Reading, explanation: `At least two dimensions bearish, none bullish (${list}).` }
  return { reading: 'mixed' as Reading, explanation: `No two dimensions agree on a direction (${list}).` }
}

const STATE_WORDS: Record<string, Partial<Record<Reading, string>>> = {
  physical: { bullish: 'tightening', bearish: 'loosening', mixed: 'no clear direction' },
  supply: { bullish: 'contracting', bearish: 'expanding', mixed: 'neutral / conflicting' },
  demand: { bullish: 'strengthening', bearish: 'weakening', mixed: 'neutral / conflicting' },
  inventories: { bullish: 'drawing', bearish: 'building', mixed: 'neutral / conflicting' }
}
const stateWord = (key: string, reading: Reading) => reading === 'unknown' ? 'insufficient evidence' : STATE_WORDS[key]?.[reading] ?? reading

const ref = (change: PulseChange): EvidenceRef => ({ id: change.id, label: change.title, link: change.link })
const counts = (changes: PulseChange[]) => ({
  bullish: changes.filter(change => change.implication === 'bullish').length,
  bearish: changes.filter(change => change.implication === 'bearish').length,
  neutral: changes.filter(change => change.implication === 'neutral' || change.implication === 'mixed').length
})
const CONFIDENCE_ORDER = ['insufficient', 'low', 'medium', 'high']
const weakest = (values: Array<string | null | undefined>) => values.filter((v): v is string => !!v)
  .sort((a, b) => CONFIDENCE_ORDER.indexOf(a) - CONFIDENCE_ORDER.indexOf(b))[0] ?? null

function dimensionFactor(key: 'supply' | 'demand' | 'inventories', label: string, d: DimensionSummary | undefined, pool: PulseChange[]): PulseFactor {
  const reading = dimensionReading(d)
  const related = votes(pool).filter(change => change.group === key && change.layer === 'physical')
  const tally = counts(related)
  const signalLean = leanOf(related).lean
  const warnings: string[] = []
  if ((reading === 'bullish' && signalLean === 'bearish') || (reading === 'bearish' && signalLean === 'bullish')) {
    warnings.push(`Recent ${key} signals for this horizon lean ${signalLean}, against the assessment.`)
  }
  if (!d?.available) warnings.push('Dimension missing from the saved assessment.')
  const assessment = d?.available ? `Assessment: ${d.direction ?? '—'}${d.confidence ? `, ${d.confidence} confidence` : ''}${d.state ? ` (${d.state})` : ''}.` : 'No saved assessment for this dimension.'
  return {
    key, label, reading, state: stateWord(key, reading), confidence: d?.confidence ?? null, counts: tally, warnings,
    summary: `${assessment} Signals in this horizon: ${tally.bullish} bullish · ${tally.bearish} bearish · ${tally.neutral} neutral.`,
    evidence: [{ id: `dimension:${key}`, label: `Assessment · ${label}`, link: d?.link ?? '/oil-market' }, ...related.slice(0, 3).map(ref)]
  }
}

const TIGHTNESS_READING: Record<string, Reading> = { tightening: 'bullish', loosening: 'bearish', mixed: 'mixed', neutral: 'mixed', unknown: 'unknown' }

/** Inventory Intelligence beside the assessment's inventories dimension. It annotates, it never replaces the reading. */
export function withInventoryIntel(factor: PulseFactor, intel: InventorySignals | null, error: string | null): PulseFactor {
  if (!intel) return error ? { ...factor, warnings: [...factor.warnings, `Inventory Intelligence unavailable: ${error}`] } : factor
  const reading = TIGHTNESS_READING[intel.outcome] ?? 'unknown'
  const warnings = [...factor.warnings]
  if ((factor.reading === 'bullish' && reading === 'bearish') || (factor.reading === 'bearish' && reading === 'bullish')) {
    warnings.push(`Inventory Intelligence reads ${intel.outcome}, against the assessment.`)
  }
  const period = intel.latest_weekly_period ? ` (week ending ${intel.latest_weekly_period})` : ''
  return {
    ...factor,
    warnings,
    summary: `${factor.summary} Inventory Intelligence${period}: ${intel.outcome} (${intel.weights.tightening}:${intel.weights.loosening} weighted, ${intel.counts.tightening} tightening · ${intel.counts.loosening} loosening · ${intel.counts.neutral} neutral).`,
    evidence: [...factor.evidence, { id: 'inventory-intel', label: `Inventory Intelligence · ${intel.outcome}`, link: intel.link }]
  }
}

const EFFECT_IMPLICATION: Record<SdSignal['effect'], Implication> = { tightening: 'bullish', loosening: 'bearish', neutral: 'neutral' }
const SD_GROUP: Record<SdSignal['kind'], PulseGroup> = {
  supply: 'supply',
  country: 'supply',
  opec: 'supply',
  demand: 'demand',
  balance: 'inventories',
  revision: 'inventories'
}
const SD_WHY: Record<PulseGroup, string> = {
  supply: 'A change in world oil supply moves the global balance directly: more barrels loosen it, fewer tighten it.',
  demand: 'Consumption is the other side of the balance: stronger demand tightens it, weaker demand loosens it.',
  inventories: 'Supply minus demand is the implied global stock change; a falling balance points to tighter fundamentals.'
} as Record<PulseGroup, string>
const monthEnd = (period: string) => {
  const [y, m] = period.split('-').map(Number)
  return new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10)
}

/** Supply & Demand signals as Pulse changes. Monthly items: they never enter the short horizon (fitsHorizon). */
export function supplyDemandChanges(sd: SupplyDemandSignals | null): PulseChange[] {
  if (!sd) return []
  const stale = sd.sources.find(s => s.id === 'steo')?.status === 'stale'
  return sd.signals.map(s => {
    const group = SD_GROUP[s.kind]
    const seasonal = s.id === 'demand:seasonal'
    return {
      id: `supply-demand:${s.id}`, origin: 'supply_demand', group, layer: 'physical', title: s.title, source: s.source, frequency: 'monthly',
      currentLabel: finite(s.current) ? withUnit(s.current, seasonal ? 'kb/d m/m' : s.unit, seasonal) : '—',
      previousLabel: finite(s.previous) ? withUnit(s.previous, seasonal ? 'kb/d norm' : s.unit, seasonal) : '—',
      changeLabel: finite(s.change) ? withUnit(s.change, s.unit, true) : '—', pctChange: null,
      observationDate: monthEnd(s.period), previousDate: null, detectedAt: sd.release.released, tier: s.tier, score: s.score,
      implication: EFFECT_IMPLICATION[s.effect], implicationMarket: 'crude_oil', rationale: `${s.effect} the global balance`,
      whyItMatters: SD_WHY[group], context: [s.detail], confidence: 'estimate',
      stale, staleReason: stale ? `STEO ${sd.release.vintage} is past its expected refresh` : null,
      link: s.link, seriesKey: null, signalId: null
    }
  })
}

const SD_STATE: Record<string, string> = {
  deficit: 'deficit (implied draw)',
  surplus: 'surplus (implied build)',
  within_uncertainty: 'within revision uncertainty',
  unknown: 'state unknown'
}
const SD_WORD: Record<string, string> = { tightening: 'tightening', loosening: 'loosening', no_clear_direction: 'no clear direction', unknown: 'unknown' }

/** Supply & Demand Intelligence beside the assessment's supply or demand dimension. It annotates, never replaces. */
export function withSupplyDemand(factor: PulseFactor, sd: SupplyDemandSignals | null, error: string | null): PulseFactor {
  if (!sd) return error ? { ...factor, warnings: [...factor.warnings, `Supply & Demand Intelligence unavailable: ${error}`] } : factor
  const side = factor.key === 'supply' ? sd.supply : factor.key === 'demand' ? sd.demand : null
  const parts: string[] = []
  if (side) parts.push(`World ${factor.key} ${side.period}: ${side.mom != null ? withUnit(
    side.mom,
    'kb/d',
    true
  ) : '—'} m/m, ${side.yoy != null ? withUnit(
    side.yoy,
    'kb/d',
    true
  ) : '—'} y/y (EIA STEO ${sd.release.vintage})`)
  if (sd.balance) parts.push(`implied balance ${withUnit(
    sd.balance.avg3,
    'kb/d',
    true
  )} (3-month avg to ${sd.balance.period}, ±${formatNumber(sd.balance.uncertainty ?? 0)}): ${SD_STATE[sd.state] ?? sd.state}, ${SD_WORD[sd.direction]} vs the prior 3 months`)
  const warnings = [...factor.warnings]
  const lean = sd.direction === 'tightening' ? 'bullish' : sd.direction === 'loosening' ? 'bearish' : null
  if (lean && ((factor.reading === 'bullish' && lean === 'bearish') || (factor.reading === 'bearish' && lean === 'bullish'))) {
    warnings.push(`The STEO implied balance is ${sd.direction}, against the assessment.`)
  }
  return {
    ...factor, warnings,
    summary: `${factor.summary} Supply & Demand: ${parts.join('; ')}.`,
    evidence: [...factor.evidence, { id: `supply-demand:${factor.key}`, label: `Supply & Demand · ${SD_WORD[sd.direction]}`, link: sd.link }]
  }
}

function structureFactor(physical: Reading, curve: DimensionSummary | undefined, contracts: ContractDashboard | null,
  contractsError: string | null, pool: PulseChange[]): PulseFactor {
  const curveReading = dimensionReading(curve)
  const spreads = pool.filter(change => change.group === 'structure')
  const fresh = votes(spreads)
  const warnings: string[] = []
  const cl = contracts?.curves.find(c => c.product === 'CL')
  if (contractsError) warnings.push(`Listed futures unavailable: ${contractsError}`)
  else if (!contracts || contracts.status === 'unavailable' || !cl?.contracts.length) warnings.push(`Listed CL curve missing${cl?.reason ? ` (${cl.reason})` : contracts?.limitation ? ` (${contracts.limitation})` : ''}.`)
  const staleSpreads = spreads.filter(change => change.stale)
  if (staleSpreads.length && !fresh.length) warnings.push(`Only stale spreads available (last ${staleSpreads[0].observationDate}).`)
  const evidence: EvidenceRef[] = [{ id: 'dimension:curve', label: 'Assessment · Curve', link: curve?.link ?? '/oil-market' },
    { id: 'pricing', label: 'Futures curve & spreads', link: '/pricing' }, ...fresh.slice(0, 2).map(ref)]
  const base = { key: 'structure' as const, label: 'Market structure', confidence: curve?.confidence ?? null, counts: counts(fresh), evidence, warnings }
  if (curveReading === 'unknown') return { ...base, reading: 'unavailable', state: 'cannot confirm',
    summary: `Futures curve evidence is insufficient${curve?.basis ? ` (${curve.basis})` : ''}; the physical reading is neither confirmed nor contradicted.` }
  const regime = curve?.regime ? `${curve.regime}, ` : ''
  if (physical !== 'bullish' && physical !== 'bearish') return { ...base, reading: 'unconfirmed', state: `curve ${curveReading}`,
    summary: `Curve: ${regime}${curveReading}. Physical fundamentals have no direction to confirm.` }
  if (curveReading === physical) return {
    ...base,
    reading: 'confirms',
    state: `curve ${curveReading}`,
    summary: `Curve (${regime}${curveReading}) agrees with ${physical} physical fundamentals.`
  }
  if (curveReading === 'bullish' || curveReading === 'bearish') return { ...base, reading: 'contradicts', state: `curve ${curveReading}`,
    summary: `Curve (${regime}${curveReading}) runs against ${physical} physical fundamentals.` }
  return {
    ...base,
    reading: 'unconfirmed',
    state: 'curve neutral',
    summary: `Curve is neutral (${curve?.basis ?? '—'}); it does not confirm the ${physical} physical reading.`
  }
}

/** Market Structure beside the assessment's curve dimension. It annotates the factor; only when the assessment has no
 * curve evidence does the listed-curve reading from Market Structure decide confirms / contradicts. */
export function withMarketStructure(factor: PulseFactor, physical: Reading, ms: MarketStructureSignals | null, error: string | null): PulseFactor {
  if (!ms) return error ? { ...factor, warnings: [...factor.warnings, `Market Structure unavailable: ${error}`] } : factor
  const r = ms.reading
  const { agree, disagree } = ms.summary.counts
  const matrix = `confirmation matrix ${ms.summary.overall} (${agree} agree · ${disagree} disagree${ms.listed.status === 'stale' ? '; spread rows use stale listed settlements' : ''})`
  const evidence = [
    ...factor.evidence,
    {
      id: 'market-structure',
      label: `Market Structure · ${r.reading === 'unknown' ? 'no listed reading' : r.state ?? r.reading}`,
      link: ms.link
    }
  ]
  const warnings = [...factor.warnings]
  for (const d of ms.divergences.filter(d => d.strength !== 'weak').slice(
    0,
    2
  )) warnings.push(`Divergence (${d.strength}): ${d.title} — ${d.fundamental}; ${d.market}.`)
  if (r.reading === 'unknown') {
    return { ...factor, evidence, warnings, summary: `${factor.summary} Market Structure: no current listed reading (${r.reason}); ${matrix}.` }
  }
  const detail = `${r.state}, front ${r.front}${r.percentile ? `, CL1−CL2 at the ${ordinal(r.percentile.value)} percentile (${r.percentile.basis})` : ''} on ${r.date}`
  if (factor.reading !== 'unavailable') {
    const curve = factor.state.replace(/^curve /, '')
    if ((curve === 'bullish' || curve === 'bearish') && (r.reading === 'bullish' || r.reading === 'bearish') && curve !== r.reading) {
      warnings.push(`Market Structure reads the listed curve ${r.reading}, against the assessment's curve dimension (${curve}).`)
    }
    return { ...factor, evidence, warnings, summary: `${factor.summary} Market Structure: ${detail}; ${matrix}.` }
  }
  // No assessment curve evidence: the listed-curve reading is the curve evidence, labelled as such.
  const warningsLeft = warnings.filter(w => !/^Listed CL curve missing|^Only stale spreads/.test(w))
  const base = { ...factor, evidence, warnings: warningsLeft, state: `curve ${r.reading} (Market Structure)` }
  const summary = `Listed curve (Market Structure): ${detail}; ${matrix}.`
  if (physical !== 'bullish' && physical !== 'bearish') return {
    ...base,
    reading: 'unconfirmed',
    summary: `${summary} Physical fundamentals have no direction to confirm.`
  }
  if (r.reading === physical) return { ...base, reading: 'confirms', summary: `${summary} Agrees with ${physical} physical fundamentals.` }
  if (r.reading === 'bullish' || r.reading === 'bearish') return {
    ...base,
    reading: 'contradicts',
    summary: `${summary} Runs against ${physical} physical fundamentals.`
  }
  return {
    ...base,
    reading: 'unconfirmed',
    state: 'curve neutral (Market Structure)',
    summary: `${summary} Neutral: it does not confirm the ${physical} physical reading.`
  }
}

function riskFactor(dimensions: Map<string, DimensionSummary>, pool: PulseChange[], signals: Signal[] | null): PulseFactor {
  const positioning = dimensions.get('positioning'), volatility = dimensions.get('volatility'), options = dimensions.get('options')
  const warnings: string[] = []
  const managed = (signals ?? []).filter(s => s.profile === 'positioning' && /managed money net/.test(s.series.title))
  for (const s of managed) {
    const label = signalTitle(s.series)
    if (finite(s.percentile)) {
      const state = positioningStateText(s.positioning_state, s.series.title, s.value)
      const extended = state ? ` — ${state[0].toLowerCase()}${state.slice(1)}` : ''
      if (extended || s.percentile <= 15 || s.percentile >= 85) warnings.push(`${label} at the ${ordinal(s.percentile)} 3Y percentile${extended} (${s.period}).`)
    }
  }
  const volRegime = volatility?.available ? volatility.regime : null
  if (volRegime && /elevated|high|extreme/i.test(volRegime)) warnings.push(`Volatility regime: ${volRegime}${volatility?.basis ? ` — ${volatility.basis}` : ''}`)
  if (options?.available && options.regime && !/insufficient/i.test(options.regime)) warnings.push(`Options: ${options.regime}.`)
  const parts = [
    positioning?.available ? `Positioning ${dimensionReading(positioning) === 'unknown' ? 'insufficient' : positioning.direction}${positioning.confidence ? ` (${positioning.confidence})` : ''}` : 'Positioning not assessed',
    volatility?.available ? `volatility ${volRegime ?? 'unknown'}` : 'volatility not assessed',
    options?.available ? `options ${options.regime ?? options.state ?? 'unknown'}` : 'options not assessed'
  ]
  const any = positioning?.available || volatility?.available || options?.available || managed.length
  const financial = votes(pool).filter(change => change.layer === 'financial')
  return {
    key: 'risk', label: 'Positioning & volatility', reading: !any ? 'unavailable' : warnings.length ? 'elevated' : 'normal',
    state: !any ? 'no data' : warnings.length ? `${warnings.length} risk flag${warnings.length === 1 ? '' : 's'}` : 'no extremes',
    summary: `${parts.join(' · ')}. Financial evidence is shown separately from physical fundamentals.`,
    confidence: weakest([positioning?.confidence, volatility?.confidence]), counts: counts(financial), warnings,
    evidence: [{ id: 'dimension:positioning', label: 'COT positioning', link: '/cot/wti/managed-money' },
      { id: 'dimension:volatility', label: 'Options volatility', link: '/options-flow/volatility' }, ...financial.slice(0, 2).map(ref)]
  }
}

// Bullish vs bearish evidence ----------------------------------------------------------------------------------
const LAYER_ORDER: Record<EvidenceLayer, number> = { physical: 0, market: 1, financial: 2 }
function point(change: PulseChange): EvidencePoint {
  const detail = [change.changeLabel, change.context[0], change.rationale].filter(Boolean).join(' · ')
  return { id: change.id, layer: change.layer, implication: change.implication, title: change.title, detail, tier: change.tier,
    date: change.observationDate, source: change.source, link: change.link, stale: change.stale }
}
function dimensionPoint(d: DimensionSummary, layer: EvidenceLayer): EvidencePoint {
  return { id: `dimension:${d.name}`, layer, implication: implicationOf(d.direction), title: `Assessment · ${d.title}`,
    detail: [d.state, d.confidence ? `${d.confidence} confidence` : null, d.basis !== d.state ? d.basis : null].filter(Boolean).join(' · '),
    tier: null, date: null, source: 'Oil market assessment', link: d.link, stale: d.freshness === 'stale' }
}
const DIMENSION_LAYER: Record<string, EvidenceLayer> = { supply: 'physical', demand: 'physical', inventories: 'physical', products: 'physical',
  physical: 'physical', curve: 'market', positioning: 'financial', options: 'financial', volatility: 'financial', macro: 'financial' }

export function evidenceColumns(pool: PulseChange[], dimensions: DimensionSummary[]) {
  const directional = votes(pool).filter(change => ['bullish', 'bearish', 'mixed'].includes(change.implication)).map(point)
  const dims = dimensions.filter(d => dimensionReading(d) === 'bullish' || dimensionReading(d) === 'bearish')
    .map(d => dimensionPoint(d, DIMENSION_LAYER[d.name] ?? 'physical'))
  const sort = (points: EvidencePoint[]) => points.sort((a, b) => LAYER_ORDER[a.layer] - LAYER_ORDER[b.layer]
    || (a.tier == null ? -1 : b.tier == null ? 1 : TIER_ORDER[a.tier] - TIER_ORDER[b.tier]))
  const column = (implication: Implication, limit: number) => sort([...dims, ...directional].filter(p => p.implication === implication)).slice(0, limit)
  const byLayer = (layer: EvidenceLayer) => leanOf(votes(pool).filter(change => change.layer === layer))
  const physical = byLayer('physical'), market = byLayer('market'), financial = byLayer('financial')
  const fundamentals = leanOf(votes(pool).filter(change => change.layer !== 'financial'))
  const describe = (name: string, l: ReturnType<typeof leanOf>) => `${name} ${l.weights.bullish}:${l.weights.bearish}`
  const conclusion = fundamentals.lean === 'unknown' ? 'Too little classified evidence to lean either way.'
    : fundamentals.lean === 'mixed' ? 'Evidence is mixed; no directional conclusion is drawn.'
      : `Physical and market-implied evidence leans ${fundamentals.lean}.`
  return {
    bullish: column('bullish', 8),
    bearish: column('bearish', 8),
    mixed: column('mixed', 4),
    lean: fundamentals.lean,
    balance: `Weighted bullish:bearish, medium and high tiers (high 3, medium 2) — ${[
      describe(
        'physical',
        physical
      ),
      describe(
        'market-implied',
        market
      ),
      describe(
        'financial',
        financial
      )
    ].join(' · ')}. ${conclusion}`
  }
}

// Trading implications ------------------------------------------------------------------------------------------
const CONDITIONS: Partial<Record<PulseGroup, { bullish: string; bearish: string }>> = {
  inventories: { bullish: 'stocks keep drawing against the same-season norm', bearish: 'stocks keep building against the same-season norm' },
  supply: { bullish: 'production stays below its prior level', bearish: 'production rises or the recent decline reverses' },
  demand: { bullish: 'consumption stays above its seasonal norm', bearish: 'consumption stays below its seasonal norm' },
  products: { bullish: 'refining margins stay elevated, pulling crude into refineries', bearish: 'refining margins compress' },
  structure: { bullish: 'prompt WTI spreads widen into backwardation', bearish: 'prompt WTI spreads narrow toward contango' },
  disruption: { bullish: 'disruption at monitored chokepoints persists or escalates', bearish: 'transits normalize and warnings lapse' },
  trade: { bullish: 'US crude exports rise, drawing domestic stocks', bearish: 'US crude imports rise, building domestic stocks' }
}
const WEEKLY_GROUPS = new Set<PulseGroup>(['inventories', 'supply', 'demand', 'trade'])
const opposite = (lean: 'bullish' | 'bearish') => lean === 'bullish' ? 'bearish' : 'bullish'

function driverGroups(changes: PulseChange[], direction: 'bullish' | 'bearish') {
  const weights = new Map<PulseGroup, { weight: number; top: PulseChange }>()
  for (const change of changes) {
    if (change.implication !== direction || !CONDITIONS[change.group]) continue
    const entry = weights.get(change.group)
    const weight = (entry?.weight ?? 0) + TIER_WEIGHT[change.tier]
    weights.set(change.group, { weight, top: entry?.top ?? change })
  }
  return [...weights.entries()].sort((a, b) => b[1].weight - a[1].weight).slice(0, 2)
}

export function horizonImplication(horizon: PulseHorizon, pool: PulseChange[], context: { structure: PulseFactor; risk: PulseFactor;
  wpsr: Catalyst | undefined; now: Date }): HorizonImplication {
  const { label, window } = HORIZONS[horizon]
  const changes = pool.filter(change => fitsHorizon(change, horizon, context.now) && !change.stale)
  const fundamentals = votes(changes).filter(change => change.layer !== 'financial')
  const { lean, weights } = leanOf(fundamentals)
  const statements: Statement[] = changes.filter(change => change.implication !== 'unclassified').slice(0, 3).map(change => ({
    kind: 'observation', evidence: [ref(change)],
    text: `${change.title}: ${change.changeLabel}${change.observationDate ? ` (${change.observationDate})` : ''} — classified ${change.implication}.`
  }))
  const gaps: string[] = []
  if (!changes.length) gaps.push('No ranked evidence fits this horizon.')
  const interpretation = lean === 'bullish' || lean === 'bearish'
    ? `Physical and market-implied evidence for ${window} leans ${lean} for WTI (weighted ${weights.bullish} bullish vs ${weights.bearish} bearish): consistent with a ${lean === 'bullish' ? 'tightening' : 'loosening'} balance, not a price target.`
    : lean === 'mixed'
      ? `Evidence for ${window} conflicts (weighted ${weights.bullish} bullish vs ${weights.bearish} bearish). No directional thesis for WTI on this horizon.`
      : `Too little classified evidence for ${window} (weighted ${weights.bullish} bullish vs ${weights.bearish} bearish). No thesis.`
  statements.push({
    kind: 'interpretation',
    text: interpretation,
    evidence: fundamentals.filter(c => c.implication === 'bullish' || c.implication === 'bearish').slice(
      0,
      4
    ).map(ref)
  })
  if (context.structure.reading === 'unavailable') gaps.push('Futures-curve confirmation unavailable for this view.')
  if (horizon !== 'long' && context.risk.reading === 'elevated') {
    statements.push({
      kind: 'interpretation',
      text: `Financial risk flags are active (${context.risk.warnings.length}); positioning and volatility can dominate moves on this horizon regardless of fundamentals.`,
      evidence: context.risk.evidence.slice(
        0,
        2
      )
    })
  }
  const nextCheck = (group: PulseGroup) => WEEKLY_GROUPS.has(group) && horizon !== 'long' && context.wpsr?.at ? ` — next check: EIA WPSR ${context.wpsr.at.slice(
    0,
    10
  )}` : ''
  const condition = (group: PulseGroup, direction: 'bullish' | 'bearish', top: PulseChange, prefix = ''): Statement => ({
    kind: 'scenario',
    evidence: [ref(top)],
    text: `${prefix}${CONDITIONS[group]![direction][0].toUpperCase()}${CONDITIONS[group]![direction].slice(1)}${nextCheck(group)}.`
  })
  const confirms: Statement[] = [], invalidates: Statement[] = []
  if (lean === 'bullish' || lean === 'bearish') {
    for (const [group, { top }] of driverGroups(fundamentals, lean)) {
      confirms.push(condition(group, lean, top))
      invalidates.push(condition(group, opposite(lean), top))
    }
    const curve = { id: 'pricing', label: 'Futures curve', link: '/pricing' }
    confirms.push({ kind: 'scenario', text: `The futures curve moves the same way (${CONDITIONS.structure![lean]}).`, evidence: [curve] })
    invalidates.push({ kind: 'scenario', text: `The curve fails to follow (${CONDITIONS.structure![opposite(lean)]}).`, evidence: [curve] })
  } else {
    for (const direction of ['bullish', 'bearish'] as const) {
      const [driver] = driverGroups(fundamentals, direction)
      if (driver) (direction === 'bullish' ? confirms : invalidates).push(condition(driver[0], direction, driver[1].top, `Hypothetical ${direction} case: `))
    }
    if (!confirms.length && !invalidates.length) gaps.push('No directional drivers to build scenarios from.')
  }
  return { horizon, label, window, lean, weights, statements, confirms, invalidates, gaps }
}

// Catalysts ------------------------------------------------------------------------------------------------------
const RULE_CATALYSTS: Array<{ id: string; schedule: ReleaseScheduleId; title: string; source: string; updates: string; link: string }> = [
  {
    id: 'cftc_cot',
    schedule: 'cftc_cot',
    title: 'CFTC Commitments of Traders',
    source: 'CFTC',
    updates: 'WTI managed money and producer positioning',
    link: '/cot/wti/managed-money'
  },
  { id: 'ice_cot', schedule: 'ice_cot', title: 'ICE Commitments of Traders', source: 'ICE', updates: 'Brent positioning', link: '/cot/brent/managed-money' },
  { id: 'baker_hughes', schedule: 'baker_hughes', title: 'Baker Hughes rig count', source: 'Baker Hughes', updates: 'US oil and gas rigs', link: '/rigs/oil' },
  {
    id: 'jodi',
    schedule: 'jodi_monthly',
    title: 'JODI Oil World Database update',
    source: 'JODI',
    updates: 'Country production, demand and stocks',
    link: '/jodi/overview'
  }
]

const addMonth = (vintage: string) => {
  const [year, month] = vintage.split('-').map(Number)
  return month === 12 ? `${year + 1}-01` : `${year}-${String(month + 1).padStart(2, '0')}`
}

/** Next monthly release estimated from the median release day of the stored reports. Never presented as scheduled. */
export function estimateMonthly(index: ReleaseIndex | null, now: Date) {
  const released = (index?.vintages ?? []).filter(v => v.released && /^\d{4}-\d{2}$/.test(v.vintage) && v.released.startsWith(v.vintage)).slice(-12)
  if (!index?.latest || released.length < 3) return null
  const days = released.map(v => Number(v.released!.slice(8, 10))).sort((a, b) => a - b)
  const median = days[Math.floor(days.length / 2)]
  const next = addMonth(index.latest)
  const at = new Date(`${next}-${String(median).padStart(2, '0')}T12:00:00Z`)
  const late = now.getTime() - at.getTime()
  return { at: at.toISOString(), next, samples: released.length, spread: [days[0], days.at(-1)!],
    status: (late > 10 * DAY ? 'overdue' : late > 0 ? 'awaiting' : 'upcoming') as Catalyst['status'] }
}

export function buildCatalysts(input: { events: UpcomingEvent[] | null; eventsError: string | null; latest: Partial<Record<ReleaseScheduleId, string | null>>
  /** Backend release instants: a rule catalyst's date is the scheduler's (holiday-delayed) one, not the plain weekday. */
  calendars?: ReleaseCalendars
  opec: ReleaseIndex | null; steo: ReleaseIndex | null; contracts: ContractDashboard | null }, now: Date): Catalyst[] {
  const catalysts: Catalyst[] = []
  const perType = new Map<string, number>()
  for (const event of input.events ?? []) {
    const type = event.id.split(':')[0]
    if ((perType.get(type) ?? 0) >= 2) continue
    perType.set(type, (perType.get(type) ?? 0) + 1)
    catalysts.push({ id: `event:${event.id}`, title: event.title, source: event.source, at: event.scheduled_at,
      basis: event.schedule_basis === 'override' ? 'scheduled' : event.scheduled_at ? 'rule' : 'unknown',
      basisNote: `Event calendar (${event.schedule_basis ?? 'unscheduled'})${event.consensus_entered ? '' : ' · no consensus recorded'}`,
      status: event.display_status === 'awaiting' || event.display_status === 'overdue' ? event.display_status : 'upcoming',
      updates: event.id.startsWith('eia_wpsr') ? 'US crude, Cushing, gasoline and distillate stocks; production; refinery runs; product supplied' : event.title,
      link: `/catalysts/${event.id}` })
  }
  if (input.eventsError) catalysts.push({ id: 'event:unavailable', title: 'EIA Weekly Petroleum Status Report', source: 'EIA', at: null, basis: 'unknown',
    basisNote: `Event calendar unavailable: ${input.eventsError}`, status: 'unknown', updates: 'US weekly balance', link: '/events' })
  for (const item of RULE_CATALYSTS) {
    const latest = input.latest[item.schedule]
    const status = latest ? releaseStatus(item.schedule, latest, now.getTime(), input.calendars?.[item.schedule]) : null
    catalysts.push(status
      // Without the backend calendar the plain weekday rule cannot see holiday shifts: shown as an estimate (≈ / ~date).
      ? {
        id: item.id,
        title: item.title,
        source: item.source,
        at: status.expectedAt,
        basis: status.basis === 'calendar' ? 'rule' : 'estimated',
        basisNote: `${status.rule}${status.basis === 'calendar' ? '; date from the publisher calendar (holiday shifts applied)' : '; estimated from the weekday rule (publisher calendar unavailable, holiday shifts not applied)'}. Expected release; covers ${status.nextObservation}.`,
        updates: item.updates,
        link: item.link,
        status: status.state === 'current' ? 'upcoming' : status.state
      }
      : {
        id: item.id,
        title: item.title,
        source: item.source,
        at: null,
        basis: 'unknown',
        basisNote: 'No collected observation to derive the next release from.',
        status: 'unknown',
        updates: item.updates,
        link: item.link
      })
  }
  for (const [id, title, source, index, updates, link] of [
    ['opec_momr', 'OPEC Monthly Oil Market Report', 'OPEC', input.opec, 'OPEC+ production, demand outlook and call on OPEC', '/opec'],
    ['eia_steo', 'EIA Short-Term Energy Outlook', 'EIA', input.steo, 'Global balance and price forecasts (published, not ours)', '/eia/global-balance']
  ] as const) {
    const estimate = estimateMonthly(index, now)
    catalysts.push(estimate
      ? {
        id,
        title,
        source,
        at: estimate.at,
        basis: 'estimated',
        status: estimate.status,
        updates,
        link,
        basisNote: `Estimated: median release day of the last ${estimate.samples} stored reports (days ${estimate.spread[0]}–${estimate.spread[1]}); the publisher's calendar is not collected.${estimate.status !== 'upcoming' ? ` ${estimate.next} not collected yet.` : ''}`
      }
      : { id, title, source, at: null, basis: 'unknown', status: 'unknown', updates, link, basisNote: 'Not enough stored releases to estimate the next date.' })
  }
  const front = input.contracts?.curves.find(c => c.product === 'CL')?.contracts.find(c => c.expiration_date && Date.parse(c.expiration_date) >= now.getTime() - DAY)
  if (front) catalysts.push({ id: 'cl_expiry', title: `WTI ${front.contract_id} last trading day`, source: front.exchange || 'NYMEX',
    at: front.expires_at ?? `${front.expiration_date.slice(0, 10)}T18:30:00Z`, basis: 'scheduled', basisNote: `Contract identity: ${front.identity_source}`,
    status: 'upcoming', updates: 'Front-month roll; prompt spread and settlement continuity', link: '/pricing' })
  return catalysts.sort((a, b) => (a.at ? Date.parse(a.at) : Infinity) - (b.at ? Date.parse(b.at) : Infinity))
}

export function catalystsFor(horizon: PulseHorizon, catalysts: Catalyst[], now: Date) {
  const days = HORIZONS[horizon].catalystDays
  return catalysts.filter(c => !c.at || days == null || c.status !== 'upcoming' || Date.parse(c.at) - now.getTime() <= days * DAY)
}

/** Releases from the tracker that fit the horizon: first-hand values only, so a backfill never reads as news. */
type TrackedRelease = { id: string; title: string; reference_period: string; expected_at: string | null; released_date: string | null
  first_hand: boolean; headline: string[]; deviations: Array<{ label: string; level: 'notable' | 'high'; text: string; chart?: string | null }>
  significance: 'notable' | 'high' | null; picture: Array<{ text: string }>; importance: { level: 'routine' | 'notable' | 'high_impact' }; link: string }

export function confirmedReleases(input: { releases?: TrackedRelease[] } | null, horizon: PulseHorizon, now: Date): PulseRelease[] {
  const maxDays = horizon === 'short' ? 5 : 14
  return (input?.releases ?? [])
    .filter(r => r.first_hand && (r.significance || r.importance.level !== 'routine'))
    .filter(r => {
      const at = r.expected_at ?? r.released_date
      return at != null && now.getTime() - Date.parse(at) <= maxDays * DAY
    })
    .slice(0, 6)
    .map(r => ({ id: r.id, title: r.title, referencePeriod: r.reference_period, at: r.expected_at ?? r.released_date, headline: r.headline,
      deviations: r.deviations.map(d => ({ label: d.label, level: d.level, text: d.text, chart: d.chart ?? null })),
      significance: r.significance, picture: r.picture.map(p => p.text), importance: r.importance.level, link: r.link }))
}

// Data quality and WTI quote --------------------------------------------------------------------------------------
function wtiQuote(contracts: ContractDashboard | null, signals: Signal[] | null): WtiQuote | null {
  const cl = contracts?.status !== 'unavailable' ? contracts?.curves.find(c => c.product === 'CL')?.contracts[0] : undefined
  const snapshot = contracts?.latest
  if (cl && finite(cl.price) && snapshot) {
    const previous = contracts!.frontHistory?.CL?.filter(p => p.contractId === cl.contract_id && p.date < snapshot.trading_date).at(-1)
    const change = previous && finite(previous.value) ? cl.price - previous.value : null
    return {
      value: cl.price,
      unit: cl.unit || 'USD/bbl',
      date: snapshot.trading_date,
      change,
      pctChange: change != null && previous?.value ? change / previous.value * 100 : null,
      source: `${snapshot.source} · ${cl.contract_id}`,
      basis: snapshot.price_type === 'settlement' ? 'Final settlement' : `${snapshot.price_type} quote${snapshot.delay_seconds ? ` (${Math.round(snapshot.delay_seconds / 60)} min delay)` : ''}`,
      link: '/pricing'
    }
  }
  const spot = signals?.find(s => s.series.dataset === 'pricing_wti_spot')
  if (!spot || !finite(spot.value)) return null
  return { value: spot.value, unit: spot.unit, date: spot.period, change: spot.change, pctChange: spot.pct_change, source: 'EIA Cushing WTI spot',
    basis: 'Published daily with a lag; not a live price', link: '/markets/wti' }
}

function qualityOf(sources: PulseSource[], gaps: string[]): MarketPulseResponse['quality'] {
  const ok = sources.filter(s => s.status === 'ok').length
  const unavailable = sources.filter(s => s.status === 'unavailable').length
  const core = sources.filter(s => ['signals', 'eia', 'assessment'].includes(s.id) && s.status === 'unavailable').length
  const reading = core >= 2 || unavailable >= sources.length / 2 ? 'poor' : ok === sources.length ? 'good' : 'degraded'
  const other = sources.length - ok - unavailable
  return {
    reading,
    gaps,
    sources,
    summary: `${ok} of ${sources.length} sources current${other ? ` · ${other} stale or partial` : ''}${unavailable ? ` · ${unavailable} unavailable` : ''}`
  }
}

// Assembly ----------------------------------------------------------------------------------------------------------
type Settled<T> = { value: T | null; error: string | null }
async function settle<T>(promise: () => Promise<T>): Promise<Settled<T>> {
  try {
    return { value: await promise(), error: null }
  }
  catch (error) { return { value: null, error: error instanceof Error ? error.message : String(error) } }
}

/** Active candidate signals for the horizon, kept apart from the fundamentals votes: they never move a reading. */
export function tradingSignalSummary(ts: SignalPulse | null): MarketPulseResponse['tradingSignals'] {
  if (!ts) return null
  const ind = (k: 'bullish' | 'bearish' | 'risk') => ({ active: ts.independent[k]?.active ?? 0, independent: ts.independent[k]?.independent ?? 0 })
  return { evaluatedAt: ts.evaluation.evaluated_at, stale: ts.evaluation.stale, ageHours: ts.evaluation.age_hours,
    active: ts.active, pending: ts.pending, unknown: ts.counts.unknown ?? 0,
    independent: { bullish: ind('bullish'), bearish: ind('bearish'), risk: ind('risk') },
    recent: ts.recent.map(t => ({ id: t.signal_id, title: t.title, transition: t.transition, at: t.evaluated_at })),
    disclaimer: ts.disclaimer, link: ts.link }
}

/** Horizon signal votes per conclusion topic: each physical group, and all physical items together. */
export function topicVotes(pool: PulseChange[]): ConclusionInputs['signalVotes'] {
  const physical = votes(pool).filter(change => change.layer === 'physical')
  const out: ConclusionInputs['signalVotes'] = {}
  for (const [topic, items] of [
    [
      'physical',
      physical
    ],
    ...([
      'supply',
      'demand',
      'inventories'
    ] as const).map(g => [
      g,
      physical.filter(c => c.group === g)
    ] as const)
  ] as const) {
    out[topic] = { ...leanOf(items), items: [...items] }
  }
  return out
}

/** `/api/intelligence`: the conclusions part of one Market Pulse response, unchanged. */
export function intelligenceView(pulse: MarketPulseResponse): IntelligenceResponse {
  return { generatedAt: pulse.generatedAt, futures: pulse.futures, conclusions: pulse.conclusions, disagreements: pulse.disagreements }
}

export function parseHorizon(value: string | null): PulseHorizon | null {
  if (value == null || value === '') return 'swing'
  return value === 'short' || value === 'swing' || value === 'long' ? value : null
}

type SteoIndex = { latest: string | null; vintages: Array<{ vintage: string; released?: string | null; sha256?: string; global_balance_available?: boolean }> }

/** The newest release with a world production/consumption pair; one release only, never stitched with another. */
export async function loadGlobalBalance(index: SteoIndex | null, load: (vintage: string) => Promise<unknown>) {
  if (!index) return null
  const vintages = index.vintages.filter(v => v.global_balance_available).map(v => v.vintage).sort().reverse()
  if (!vintages.length) return null
  return globalBalanceFromSteo(await load(vintages[0]) as SteoBalancePage, { latestVintage: index.latest, vintages })
}

/** Releases read for the point-in-time balance view: enough to cover the longest Physical Market Confirmation range. */
export const BALANCE_RELEASE_COUNT = 26
// Prepared vintages are immutable and checksummed, so a release is reduced to its point once per file.
const releasePointCache = new Map<string, SteoReleasePoint | null>()

/**
 * Each of the newest `count` releases with a world balance, reduced to its newest reported-history month as computed by
 * globalBalanceFromSteo. `released` is the EIA publication date recorded in the prepared STEO index.
 */
export async function loadBalanceReleases(index: SteoIndex | null, load: (vintage: string) => Promise<unknown>, count = BALANCE_RELEASE_COUNT) {
  if (!index) return []
  const items = index.vintages.filter(v => v.global_balance_available).sort((a, b) => b.vintage.localeCompare(a.vintage)).slice(0, count)
  const points = await Promise.all(items.map(async item => {
    const key = `${item.vintage}:${item.sha256 ?? ''}`
    if (!releasePointCache.has(key)) {
      const data = globalBalanceFromSteo(await load(item.vintage) as SteoBalancePage)
      const month = data.months.find(m => m.period === data.observationMonth)
      releasePointCache.set(key, month ? { vintage: item.vintage, released: null, period: month.period, balance: month.balance } : null)
    }
    const point = releasePointCache.get(key)
    return point ? { ...point, released: item.released ?? null } : null
  }))
  return points.filter((p): p is SteoReleasePoint => p != null).reverse()
}

export async function loadMarketPulse(loaders: MarketPulseLoaders, { horizon = 'swing' as PulseHorizon, now = new Date(), signal }: { horizon?: PulseHorizon; now?: Date; signal?: AbortSignal } = {}): Promise<MarketPulseResponse> {
  // Independent of the other engines, so it runs alongside them.
  const jodiPending = loaders.internationalInventories ? settle(loaders.internationalInventories) : Promise.resolve({ value: null, error: null })
  const [feed, ranked, events, contracts, opec, steo, rigs, inventoryRun, sdRun, msRun, releaseRun, tsRun] = await Promise.all([
    settle(loaders.whatChanged), settle(() => loaders.signals({ limit: '300', min_tier: 'low', include_stale: '1' })), settle(loaders.events),
    settle(loaders.contracts), settle(loaders.opec), settle(loaders.steo), settle(loaders.rigs),
    loaders.inventory ? settle(loaders.inventory) : Promise.resolve({ value: null, error: null }),
    loaders.supplyDemand ? settle(loaders.supplyDemand) : Promise.resolve({ value: null, error: null }),
    loaders.marketStructure ? settle(loaders.marketStructure) : Promise.resolve({ value: null, error: null }),
    loaders.releases ? settle(loaders.releases) : Promise.resolve({ value: null, error: null }),
    loaders.tradingSignals ? settle(loaders.tradingSignals) : Promise.resolve({ value: null, error: null })
  ])
  const jodiRun = await jodiPending
  signal?.throwIfAborted()
  const calendars = loaders.releaseCalendars ? (await settle(loaders.releaseCalendars)).value as ReleaseCalendars | null : null
  const balanceRun = loaders.steoRelease ? await settle(async () => {
    const balance = await loadGlobalBalance(steo.value as SteoIndex | null, loaders.steoRelease!)
    // A failed point-in-time read leaves `releases` absent; the chart then disables that view instead of losing the balance.
    const releases = await loadBalanceReleases(steo.value as SteoIndex | null, loaders.steoRelease!).catch(() => undefined)
    return balance && { ...balance, releases }
  }) : { value: null, error: null }
  const ms = msRun.value as MarketStructureSignals | null
  const intel = inventoryRun.value as InventorySignals | null
  const sd = sdRun.value as SupplyDemandSignals | null
  const sdChanges = supplyDemandChanges(sd)
  const signalRun = ranked.value as SignalsRanked | null
  const signals = signalRun?.items ?? null
  const calendar = events.value as { now?: string; events: UpcomingEvent[] } | null
  const dashboard = contracts.value as ContractDashboard | null
  const dimensions = new Map((feed.value?.dimensions ?? []).map(d => [d.name, d]))
  const { pool, changes, stats } = rankChanges(signals, feed.value?.items ?? null, horizon, now, sdChanges)
  // Factors use every ranked change in this horizon, not only the ten shown.
  const supply = withSupplyDemand(dimensionFactor('supply', 'Supply', dimensions.get('supply'), pool), sd, sdRun.error)
  const demand = withSupplyDemand(dimensionFactor('demand', 'Demand', dimensions.get('demand'), pool), sd, sdRun.error)
  const inventories = withInventoryIntel(dimensionFactor('inventories', 'Inventories', dimensions.get('inventories'), pool), intel, inventoryRun.error)
  const verdict = assessmentPhysical(feed.value?.assessment?.overall ?? null,
    { supply: supply.reading as Reading, demand: demand.reading as Reading, inventories: inventories.reading as Reading })
  const physicalVote = leanOf(votes(pool).filter(change => change.layer === 'physical'))
  const physical: PulseFactor = {
    key: 'physical',
    label: 'Physical fundamentals',
    reading: verdict.reading,
    state: stateWord('physical', verdict.reading),
    summary: `Saved assessment: ${verdict.explanation} Signal vote this horizon (physical, medium+ tiers): ${physicalVote.lean} (${physicalVote.weights.bullish}:${physicalVote.weights.bearish}).`,
    confidence: feed.value?.assessment?.overall?.confidence ?? weakest([supply.confidence, demand.confidence, inventories.confidence]),
    counts: counts(votes(pool).filter(change => change.layer === 'physical')),
    warnings: feed.value ? [] : ['Saved assessment unavailable.'],
    evidence: [...[supply, demand, inventories].map(f => ({ id: `factor:${f.key}`, label: `${f.label}: ${f.state}`, link: '/oil-market' })),
      ...(sd ? [{ id: 'supply-demand', label: `Implied global balance: ${SD_WORD[sd.direction]}`, link: sd.link }] : [])]
  }
  const structure = withMarketStructure(structureFactor(verdict.reading, dimensions.get('curve'), dashboard, contracts.error, pool),
    verdict.reading, ms, msRun.error)
  const risk = riskFactor(dimensions, pool, signals)

  const latestOf = (source: string) => signals?.filter(s => s.series.source === source).map(s => s.period).sort().at(-1) ?? null
  // Each COT catalyst follows its own leg's latest report (What Changed: cot_wti / cot_brent). ICE and the CFTC publish on
  // different calendars, so one leg's date is never used for the other.
  const legLatest = (id: string, source: string) => feed.value?.sources.find(s => s.id === id)?.latest ?? latestOf(source)
  const allCatalysts = buildCatalysts({
    events: calendar?.events ?? null,
    eventsError: events.error,
    opec: opec.value as ReleaseIndex | null,
    steo: steo.value as ReleaseIndex | null,
    contracts: dashboard,
    calendars: calendars ?? undefined,
    latest: { cftc_cot: legLatest('cot_wti', 'CFTC'), ice_cot: legLatest('cot_brent', 'ICE'), baker_hughes: rigs.value, jodi_monthly: latestOf('JODI') }
  }, now)
  const wpsr = allCatalysts.find(c => c.id.startsWith('event:eia_wpsr'))

  const sources: PulseSource[] = []
  if (feed.value) {
    for (const source of feed.value.sources) {
      if (source.id !== 'contracts') sources.push(source)
    }
  } else sources.push({
    id: 'what-changed',
    label: 'Change feed (prices, options, shipping, notices)',
    status: 'unavailable',
    latest: null,
    detail: feed.error,
    link: '/what-changed'
  })
  // The listed-contract state comes from the dashboard itself, so a missing curve is never reported as current.
  // Same verdict as What Changed (src/lib/intelligence.ts futuresAvailability).
  const futures = futuresAvailability(dashboard, { today: now.toISOString().slice(0, 10), error: contracts.error })
  sources.unshift({ id: 'contracts', label: 'Listed futures (IBKR)', status: futures.status, latest: futures.tradingDate,
    detail: futures.status === 'ok' ? null : futures.detail, link: '/pricing' })
  const runStatus = signalRun?.status
  const runAge = runStatus?.finished_at ? ageDays(runStatus.finished_at, now) : null
  sources.push({ id: 'signals', label: 'Market signals engine', link: '/data-sources',
    status: ranked.error || !runStatus ? 'unavailable' : runStatus.status !== 'ok' ? 'partial' : runAge != null && runAge > 1.5 ? 'stale' : 'ok',
    latest: runStatus?.finished_at ?? null, detail: ranked.error ?? (runStatus && runStatus.status !== 'ok' ? `Last run ${runStatus.status}` : null) })
  if (loaders.inventory) {
    sources.push({ id: 'inventory-intel', label: 'Inventory Intelligence', link: '/inventories', latest: intel?.latest_weekly_period ?? null,
      status: inventoryRun.error ? 'unavailable' : intel?.metrics.some(m => m.freshness === 'stale') ? 'stale' : 'ok', detail: inventoryRun.error })
  }
  if (loaders.supplyDemand) {
    const steoSource = sd?.sources.find(s => s.id === 'steo')
    sources.push({ id: 'supply-demand', label: 'Supply & Demand Intelligence (EIA STEO)', link: '/supply-demand', latest: sd?.release.released ?? null,
      status: sdRun.error ? 'unavailable' : steoSource?.status === 'stale' ? 'stale' : 'ok', detail: sdRun.error })
  }
  if (loaders.marketStructure) {
    sources.push({
      id: 'market-structure',
      label: 'Market Structure & Spreads',
      link: '/market-structure',
      latest: ms?.reading.date ?? null,
      status: msRun.error ? 'unavailable' : ms?.reading.reading === 'unknown' ? 'partial' : 'ok',
      detail: msRun.error ?? (ms?.reading.reading === 'unknown' ? ms.reading.reason : null)
    })
  }
  const ts = tsRun.value as SignalPulse | null
  if (loaders.tradingSignals) {
    sources.push({
      id: 'trading-signals',
      label: 'Signal Monitor (candidate rules)',
      link: '/signals',
      latest: ts?.evaluation.evaluated_at ?? null,
      status: tsRun.error ? 'unavailable' : ts?.evaluation.stale ? 'stale' : 'ok',
      detail: tsRun.error ?? (ts?.evaluation.stale ? `Last evaluation ${ts.evaluation.age_hours} h ago; run python -m backend.analytics.trading_signals.sync` : null)
    })
  }
  sources.push({
    id: 'events',
    label: 'Release calendar',
    status: events.error ? 'unavailable' : 'ok',
    latest: calendar?.now ?? null,
    detail: events.error,
    link: '/catalysts'
  })
  if (loaders.releases) {
    sources.push({ id: 'releases', label: 'Release tracking (Events & Catalysts)', status: releaseRun.error ? 'unavailable' : 'ok',
      latest: (releaseRun.value as { now?: string } | null)?.now ?? null, detail: releaseRun.error, link: '/catalysts' })
  }

  const gaps = sources.filter(s => s.status !== 'ok' && s.detail).map(s => `${s.label}: ${s.detail}`)
  if (wpsr && /no consensus recorded/.test(wpsr.basisNote)) gaps.push('No analyst consensus recorded for the next EIA WPSR; surprises cannot be measured against expectations.')
  if (balanceRun.error) gaps.push(`Implied global balance chart: ${balanceRun.error}`)
  if (jodiRun.error) gaps.push(`International oil inventories chart: ${jodiRun.error}`)
  if (structure.reading === 'unavailable') gaps.push('Market structure cannot confirm or contradict fundamentals until fresh futures spreads are available.')

  const conclusions = buildConclusions({
    horizon, horizonWindow: HORIZONS[horizon].window, assessment: feed.value?.assessment ?? null, dimensions, inventory: intel, supplyDemand: sd,
    marketStructure: ms, futures, signalVotes: topicVotes(pool), tradingSignals: ts,
    riskWarnings: risk.warnings.map(text => ({ topic: /managed money/i.test(text) ? 'positioning' : /^Options/.test(text) ? 'options' : 'volatility', text }))
  })

  return {
    generatedAt: now.toISOString(), horizon, wti: wtiQuote(dashboard, signals), futures, conclusions, disagreements: conclusionDisagreements(conclusions),
    overview: [physical, supply, demand, inventories, structure, risk],
    quality: qualityOf(sources, gaps),
    changes, changeStats: stats,
    evidence: evidenceColumns(pool.filter(change => !change.stale), [...dimensions.values()]),
    implications: (['short', 'swing', 'long'] as const).map(h => horizonImplication(h,
      rankChanges(signals, feed.value?.items ?? null, h, now, sdChanges).pool, { structure, risk, wpsr, now })),
    catalysts: catalystsFor(horizon, allCatalysts, now),
    releases: confirmedReleases(releaseRun.value as { releases?: TrackedRelease[] } | null, horizon, now),
    inventory: intel ? { outcome: intel.outcome, explanation: intel.explanation, weights: intel.weights, counts: intel.counts,
      latestPeriod: intel.latest_weekly_period, caveat: intel.caveat, link: intel.link,
      notes: intel.notes.slice(0, 4).map(n => ({ severity: n.severity, text: n.text })) } : null,
    supplyDemand: sd ? { direction: sd.direction, state: sd.state, text: sd.text, release: sd.release.vintage, period: sd.balance?.period ?? null,
      avg3: sd.balance?.avg3 ?? null, change: sd.balance?.change ?? null, uncertainty: sd.balance?.uncertainty ?? null,
      caveat: sd.caveat, link: sd.link } : null,
    marketStructure: ms ? { reading: ms.reading.reading, state: ms.reading.state ?? null, front: ms.reading.front ?? null,
      date: ms.reading.date ?? null, reason: ms.reading.reason, overall: ms.summary.overall, counts: ms.summary.counts,
      divergences: ms.divergences.map(d => ({ title: d.title, strength: d.strength })), caveat: ms.caveat, link: ms.link } : null,
    tradingSignals: tradingSignalSummary(ts),
    globalBalance: balanceRun.value,
    internationalInventories: jodiRun.value as JodiBasket | null,
    assessment: feed.value?.assessment ? { asOf: feed.value.assessment.asOf, methodology: feed.value.assessment.methodology } : null
  }
}
