import { findDisagreements, METHODS } from '../../shared/lib/intelligence.ts'
import type { Conclusion, ConclusionReading, ConclusionTopic, FuturesAvailability, QualityStatus } from '../../shared/types/intelligence.ts'
import type { InventorySignals } from '../../shared/types/inventoryIntel.ts'
import type { PulseChange, PulseHorizon, Reading } from '../../shared/types/marketPulse.ts'
import type { SupplyDemandSignals } from '../../shared/types/supplyDemand.ts'
import type { MarketStructureSignals } from '../../shared/types/marketStructure.ts'
import type { SignalPulse } from '../../shared/types/tradingSignals.ts'
import type { AssessmentOverall, DimensionSummary } from '../../shared/types/whatChanged.ts'

// Conclusions registry. Built once per Market Pulse request from the engine outputs Pulse
// already loaded, so every page that shows a reading (Pulse, /api/intelligence, Inventory and Supply & Demand pages)
// references the same object. Nothing is re-derived: each conclusion restates its engine's own result with its scope,
// horizon, source period, method, calibration and supporting/opposing evidence.

export type ConclusionInputs = {
  horizon: PulseHorizon
  horizonWindow: string
  assessment: { asOf: string | null; methodology: string | null; overall: AssessmentOverall | null } | null
  dimensions: Map<string, DimensionSummary>
  inventory: InventorySignals | null
  supplyDemand: SupplyDemandSignals | null
  marketStructure: MarketStructureSignals | null
  futures: FuturesAvailability
  /** Fresh medium/high horizon items (Pulse `votes`) with their lean, per topic. */
  signalVotes: Partial<Record<ConclusionTopic, { lean: Reading; weights: { bullish: number; bearish: number }; items: PulseChange[] }>>
  tradingSignals: SignalPulse | null
  riskWarnings: Array<{ topic: ConclusionTopic; text: string }>
}

const method = (id: keyof typeof METHODS) => METHODS[id]
const ASSESSMENT_DATASET = 'Saved oil market assessment (EIA weekly, JODI, Eurostat, EIA International, official national sources)'
const ASSESSMENT_WINDOW = 'mixed cadences: 4 weekly reports vs prior 4; monthly m/m'

/** Assessment direction word → reading. Insufficient evidence is unknown, never neutral. */
export function assessmentReading(direction: string | null | undefined, confidence: string | null | undefined, state: string | null | undefined): ConclusionReading {
  if (!direction || confidence === 'insufficient' || /insufficient/.test(state ?? '')) return 'unknown'
  if (direction === 'bullish' || direction === 'bearish') return direction
  return direction === 'not_directional' ? 'not_directional' : /conflict/.test(state ?? '') ? 'mixed' : 'neutral'
}

const familySplit = (votes: Record<string, string>, reading: ConclusionReading) => {
  const entries = Object.entries(votes)
  const fmt = ([name, vote]: [string, string]) => `${name}: ${vote}`
  if (reading === 'bullish' || reading === 'bearish') {
    const other = reading === 'bullish' ? 'bearish' : 'bullish'
    return { supporting: entries.filter(([, v]) => v === reading).map(fmt), opposing: entries.filter(([, v]) => v === other).map(fmt) }
  }
  return { supporting: entries.filter(([, v]) => v === 'bullish').map(fmt), opposing: entries.filter(([, v]) => v === 'bearish').map(fmt) }
}

const TIGHTNESS: Record<string, ConclusionReading> = { tightening: 'bullish', loosening: 'bearish', mixed: 'mixed', neutral: 'neutral', unknown: 'unknown' }
const BALANCE: Record<string, ConclusionReading> = { tightening: 'bullish', loosening: 'bearish', no_clear_direction: 'neutral', unknown: 'unknown' }
const STATE_WORD: Record<string, string> = {
  deficit: 'deficit (implied draw)',
  surplus: 'surplus (implied build)',
  within_uncertainty: 'within revision uncertainty',
  unknown: 'state unknown'
}
const monthEnd = (period: string | null | undefined) => {
  if (!period || !/^\d{4}-\d{2}/.test(period)) return null
  const [y, m] = period.slice(0, 7).split('-').map(Number)
  return new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10)
}
const quality = (status: QualityStatus, confidence: string | null, notes: string[] = []) => ({ status, confidence, notes })

function assessmentConclusions(i: ConclusionInputs): Conclusion[] {
  const out: Conclusion[] = []
  const asOf = i.assessment?.asOf ?? null
  const overall = i.assessment?.overall
  if (overall) {
    const reading = assessmentReading(overall.direction, overall.confidence, overall.state)
    out.push({
      id: 'assessment:physical', engine: 'assessment', layer: 'interpretation', title: 'Assessment overall', topic: 'physical', reading,
      label: `${overall.direction ?? '—'} (${overall.state ?? 'no state'})`,
      scope: 'Observed supply, demand and inventory dimensions (fixed cohorts, global where reported)', horizon: 'current balance (latest completed periods)',
      window: ASSESSMENT_WINDOW, source: { name: 'Oil market assessment', dataset: ASSESSMENT_DATASET, periodStart: null, periodEnd: null, released: asOf },
      method: method('assessment_overall'), quality: quality('ok', overall.confidence, [`Methodology ${i.assessment?.methodology ?? '—'}`]),
      ...familySplit(overall.familyVotes ?? {}, reading), link: '/oil-market'
    })
  }
  for (const topic of ['supply', 'demand', 'inventories'] as const) {
    const d = i.dimensions.get(topic)
    if (!d?.available) continue
    const reading = assessmentReading(d.direction, d.confidence, d.state)
    out.push({
      id: `assessment:${topic}`, engine: 'assessment', layer: 'interpretation', title: `Assessment ${topic}`, topic, reading,
      label: `${d.direction ?? '—'} (${d.state ?? 'no state'})`, scope: `${topic[0].toUpperCase()}${topic.slice(1)} families of the saved assessment`,
      horizon: 'current balance (latest completed periods)', window: ASSESSMENT_WINDOW,
      source: { name: 'Oil market assessment', dataset: ASSESSMENT_DATASET, periodStart: null, periodEnd: null, released: asOf },
      method: method('assessment_dimension'), quality: quality(d.freshness === 'stale' ? 'stale' : 'ok', d.confidence),
      ...familySplit(d.familyVotes ?? {}, reading), link: d.link
    })
  }
  const curve = i.dimensions.get('curve')
  if (curve?.available) {
    const reading = assessmentReading(curve.direction, curve.confidence, curve.state)
    out.push({
      id: 'assessment:curve', engine: 'assessment', layer: 'interpretation', title: 'Assessment curve', topic: 'curve', reading,
      label: curve.regime ?? curve.state ?? '—', scope: 'Listed CL1−CL2, CL1−CL3, CL1−CL6 settlements', horizon: 'prompt structure (latest session)',
      window: 'latest settlement session', source: { name: 'IBKR listed contracts', dataset: 'Listed CL settlements (contract dashboard)', periodStart: null,
        periodEnd: curve.latestObservation ?? null, released: asOf },
      method: method('assessment_curve'), quality: quality(curve.freshness === 'stale' ? 'stale' : 'ok', curve.confidence, curve.basis ? [curve.basis] : []),
      supporting: [], opposing: [], link: curve.link
    })
  }
  return out
}

function inventoryConclusion(intel: InventorySignals): Conclusion {
  const reading = TIGHTNESS[intel.outcome] ?? 'unknown'
  const side = (direction: string) => intel.signals.filter(s => s.direction === direction).map(s => s.label)
  const stale = intel.metrics.filter(m => m.freshness === 'stale').map(m => m.label)
  return {
    id: 'inventory_intel:inventories',
    engine: 'inventory_intel',
    layer: 'interpretation',
    title: 'Inventory Intelligence',
    topic: 'inventories',
    reading,
    label: `${intel.outcome} (${intel.weights.tightening}:${intel.weights.loosening} weighted)`,
    scope: intel.methodology?.scope ?? 'US weekly commercial crude, Cushing, gasoline, distillate and OECD commercial stocks',
    horizon: intel.methodology?.horizon ?? 'latest WPSR week, 4-week trend and seasonal level',
    window: intel.methodology?.window ?? 'latest week and 4-week trend vs same season',
    source: { name: 'EIA WPSR, EIA STEO (OECD)', dataset: 'US weekly inventories (EIA WPSR) + OECD commercial stocks (STEO)', periodStart: null,
      periodEnd: intel.latest_weekly_period, released: null },
    method: {
      ...method('inventory_tightness'),
      ...(intel.methodology ? {
        thresholds: intel.methodology.thresholds,
        calibration: intel.methodology.calibration
      } : {})
    },
    quality: quality(stale.length ? 'partial' : 'ok', null, stale.length ? [`Stale: ${stale.join(', ')}`] : []),
    supporting: reading === 'bearish' ? side('loosening') : side('tightening'),
    opposing: reading === 'bearish' ? side('tightening') : side('loosening'),
    link: intel.link
  }
}

function supplyDemandConclusion(sd: SupplyDemandSignals): Conclusion {
  const reading = BALANCE[sd.direction] ?? 'unknown'
  const stale = sd.sources.find(s => s.id === 'steo')?.status === 'stale'
  const effect = (e: string) => sd.signals.filter(s => s.effect === e).map(s => `${s.title} (${s.period})`)
  return {
    id: 'supply_demand:physical',
    engine: 'supply_demand',
    layer: 'interpretation',
    title: 'STEO implied balance',
    topic: 'physical',
    reading,
    label: `${STATE_WORD[sd.state] ?? sd.state} · ${sd.direction.replaceAll('_', ' ')}`,
    scope: sd.methodology?.scope ?? 'World liquids supply minus consumption, one EIA STEO release',
    horizon: sd.methodology?.horizon ?? 'last three reported STEO months',
    window: sd.methodology?.window ?? '3-month average vs the prior 3 months',
    source: { name: `EIA STEO ${sd.release.vintage}`, dataset: 'EIA STEO world balance', periodStart: null, periodEnd: monthEnd(sd.balance?.period),
      released: sd.release.released },
    method: {
      ...method('sd_balance_direction'),
      ...(sd.methodology ? {
        thresholds: sd.methodology.thresholds,
        calibration: sd.methodology.calibration
      } : {})
    },
    quality: quality(stale ? 'stale' : 'estimate', null, ['Recent STEO months are EIA estimates and are revised',
      ...(sd.balance?.uncertainty != null ? [`Typical revision ±${Math.round(sd.balance.uncertainty).toLocaleString('en-US')} kb/d`] : [])]),
    supporting: reading === 'bearish' ? effect('loosening') : effect('tightening'),
    opposing: reading === 'bearish' ? effect('tightening') : effect('loosening'),
    link: sd.link
  }
}

function marketStructureConclusions(ms: MarketStructureSignals): Conclusion[] {
  const r = ms.reading
  const listedStale = ms.listed.status === 'stale'
  const reading: ConclusionReading = r.reading === 'unknown' ? 'unknown' : r.reading
  const base = {
    engine: 'market_structure' as const,
    topic: 'curve' as const,
    link: ms.link,
    source: {
      name: 'IBKR listed contracts, EIA',
      dataset: 'Listed CL spreads (contract dashboard)',
      periodStart: null,
      periodEnd: r.date ?? null,
      released: null
    }
  }
  return [{
    ...base,
    id: 'market_structure:curve',
    layer: 'interpretation',
    title: 'Market Structure listed curve',
    reading,
    label: r.reading === 'unknown' ? `no listed reading (${r.reason ?? 'unknown'})` : `${r.state ?? r.reading}${r.front ? `, front ${r.front}` : ''}`,
    scope: 'Listed CL1−CL2 and CL1−CL6',
    horizon: 'prompt structure (latest session)',
    window: 'latest settlement session',
    method: method('market_structure_listed'),
    quality: quality(
      listedStale ? 'stale' : r.reading === 'unknown' ? 'unavailable' : 'ok',
      null,
      r.reason ? [r.reason] : []
    ),
    supporting: [],
    opposing: []
  }, {
    ...base, id: 'market_structure:matrix', layer: 'interpretation', title: 'Spread/fundamental confirmation matrix', reading: 'not_directional',
    label: `${ms.summary.overall} (${ms.summary.counts.agree} agree · ${ms.summary.counts.disagree} disagree)`,
    scope: 'Spreads and cracks against the matching fundamentals', horizon: 'latest observations of each pair', window: 'latest observation of each pair',
    method: method('market_structure_matrix'),
    quality: quality(listedStale ? 'stale' : 'ok', null, listedStale ? ['Rows use the last listed settlements, which are stale'] : []),
    supporting: ms.confirmations.map(c => `${c.title} (${c.strength})`), opposing: ms.divergences.map(d => `${d.title} (${d.strength})`)
  }]
}

function voteConclusions(i: ConclusionInputs): Conclusion[] {
  return Object.entries(i.signalVotes).map(([topic, vote]) => {
    const items = vote!.items
    const ends = items.map(c => c.observationDate).filter((d): d is string => !!d).sort()
    const side = (implication: string) => items.filter(c => c.implication === implication).slice(0, 5).map(c => `${c.title} (${c.observationDate ?? '—'})`)
    const bearish = vote!.lean === 'bearish'
    return {
      id: `market_signals:${topic}`, engine: 'market_signals' as const, layer: 'interpretation' as const, title: `Signal vote (${i.horizon})`,
      topic: topic as ConclusionTopic, reading: vote!.lean as ConclusionReading,
      label: `${vote!.lean} (${vote!.weights.bullish}:${vote!.weights.bearish} weighted)`,
      scope: `Fresh medium/high ranked ${topic} changes across sources`, horizon: i.horizonWindow,
      window: 'latest release vs previous period, per series', source: { name: 'Market signals engine', dataset: 'Per-series latest releases (market signals)',
        periodStart: ends[0] ?? null, periodEnd: ends.at(-1) ?? null, released: null },
      method: method('pulse_vote'), quality: quality(items.length ? 'ok' : 'unavailable', null, [`${items.length} voting items`]),
      supporting: bearish ? side('bearish') : side('bullish'), opposing: bearish ? side('bullish') : side('bearish'), link: '/'
    }
  })
}

/** Registry ids carry their family prefix (pos. positioning, vol./opt. options, cmp. composites). */
function candidateTopic(s: SignalPulse['active'][number]): ConclusionTopic {
  if (/^pos\.|crowd/.test(s.id)) return 'positioning'
  if (/^(vol|opt)\./.test(s.id)) return 'volatility'
  return s.usage === 'market_confirmation' ? 'curve' : s.usage === 'risk_flag' ? 'volatility' : 'physical'
}

function candidateConclusions(ts: SignalPulse): Conclusion[] {
  return [...ts.active, ...ts.pending].map(s => ({
    id: `trading_signals:${s.id}`,
    engine: 'trading_signals' as const,
    layer: 'candidate_signal' as const,
    title: s.title,
    topic: candidateTopic(s),
    reading: (s.classification === 'bullish' || s.classification === 'bearish' ? s.classification : 'not_directional') as ConclusionReading,
    label: `${s.classification} · ${s.state.replaceAll('_', ' ')}`,
    scope: s.usage.replaceAll('_', ' '),
    horizon: ts.horizon,
    window: s.cadences.join(' + ') || '—',
    source: {
      name: 'Signal Monitor',
      dataset: 'Candidate rule registry',
      periodStart: null,
      periodEnd: s.observed_through,
      released: ts.evaluation.evaluated_at
    },
    method: method('trading_candidate'),
    quality: quality(
      ts.evaluation.stale ? 'stale' : 'ok',
      s.confidence,
      s.missing.length ? [`Missing: ${s.missing.join(', ')}`] : []
    ),
    supporting: [],
    opposing: [],
    link: ts.link
  }))
}

/** Every conclusion in this view. Candidate signals and risk warnings are listed but never compared with interpretations. */
export function buildConclusions(i: ConclusionInputs): Conclusion[] {
  return [
    ...assessmentConclusions(i),
    ...(i.inventory ? [inventoryConclusion(i.inventory)] : []),
    ...(i.supplyDemand ? [supplyDemandConclusion(i.supplyDemand)] : []),
    ...(i.marketStructure ? marketStructureConclusions(i.marketStructure) : []),
    ...voteConclusions(i),
    ...(i.tradingSignals ? candidateConclusions(i.tradingSignals) : []),
    ...i.riskWarnings.map((w, n) => ({
      id: `market_pulse:risk:${n}`,
      engine: 'market_pulse' as const,
      layer: 'risk_warning' as const,
      title: 'Market risk flag',
      topic: w.topic,
      reading: 'not_directional' as const,
      label: w.text,
      scope: 'Positioning, volatility and options regimes (financial layer)',
      horizon: i.horizonWindow,
      window: 'latest report or session',
      source: {
        name: 'CFTC/ICE, CL options',
        dataset: 'Positioning and volatility',
        periodStart: null,
        periodEnd: null,
        released: null
      },
      method: method('risk_flags'),
      quality: quality('ok', null),
      supporting: [],
      opposing: [],
      link: '/risk'
    }))
  ]
}

/** Disagreements among interpretations only: candidate signals and risk warnings are a different kind of statement. */
export function conclusionDisagreements(conclusions: Conclusion[]) {
  return findDisagreements(conclusions.filter(c => c.layer === 'interpretation'))
}
