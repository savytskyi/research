/** Shared rules for analytical conclusions: the futures availability verdict, the method
 * registry with its calibration status, and the explanation of disagreements between readings. Pure functions, used by
 * the servers (marketPulse.ts, whatChanged.ts) and by the pages. */
import type {
  Calibration, Conclusion, ConclusionReading, ConclusionTopic, Disagreement, DisagreementReasonKind, FuturesAvailability
} from '../types/intelligence.ts'

const DAY = 86_400_000

// Futures availability ------------------------------------------------------------------------------------------
/** Calendar-day fallback for legacy snapshots without a published settlement cutoff. */
export const FUTURES_STALE_DAYS = 4
/** Products the contract collector is configured for whose absence makes the dashboard partial (config/contract_prices.json). */
export const FUTURES_PRODUCTS = ['CL', 'BZ', 'HO', 'RB'] as const

/** CME Globex closure after the latest live quote, while that quote was current (pricing/contracts.py market_closed_window). */
export type MarketClosed = { closedAt: string; reopensAt: string; until: string }

/**
 * Contract-dashboard freshness at `now` (pricing/contracts.py freshness). A settlement ages at the cutoff published with the snapshot. A live/delayed quote is current within its delay plus `liveStaleSeconds`; past that it is 'closed' only
 * while CME Globex has been closed since the quote was current and the published window (calendar-derived) has not
 * ended, and 'stale' otherwise: an old quote is never current because the market is shut.
 */
export function contractFreshness(
  latest: { price_type?: string | null; trading_date?: string | null; observed_at?: string | null; delay_seconds?: number | null } | null | undefined,
  liveStaleSeconds: number, closed: MarketClosed | null | undefined, now: number, settlementStaleAt?: string | null
): 'current' | 'closed' | 'stale' | 'unavailable' {
  if (!latest) return 'unavailable'
  if (latest.price_type === 'settlement') {
    if (settlementStaleAt === null) return 'stale'
    if (settlementStaleAt) return now >= Date.parse(settlementStaleAt) ? 'stale' : 'current'
    return Date.parse(new Date(now).toISOString().slice(0, 10)) - Date.parse(latest.trading_date ?? '') > FUTURES_STALE_DAYS * DAY ? 'stale' : 'current'
  }
  if (now - Date.parse(latest.observed_at ?? '') <= ((latest.delay_seconds ?? 0) + liveStaleSeconds) * 1000) return 'current'
  if (closed && Date.parse(closed.closedAt) <= now && now < Date.parse(closed.until)) return 'closed'
  return 'stale'
}

/** The contract-dashboard fields the verdict reads (src/types/pricing.ts ContractDashboard). */
export type FuturesDashboardLike = {
  status?: string | null
  marketClosed?: MarketClosed | null
  settlementStaleAt?: string | null
  limitation?: string | null
  latest?: { trading_date?: string | null; observed_at?: string | null; price_type?: string | null } | null
  curves?: Array<{ product: string; reason?: string | null; contracts: Array<{ price?: number | null }> }>
}

const priced = (curve: NonNullable<FuturesDashboardLike['curves']>[number] | undefined) =>
  (curve?.contracts ?? []).filter(c => typeof c.price === 'number' && Number.isFinite(c.price)).length

/**
 * One verdict for the listed futures dashboard. Precedence: unavailable (load error, no retained snapshot, or no usable
 * CL curve) > stale (dashboard says stale, or the session is older than FUTURES_STALE_DAYS) > partial (CL usable but a
 * configured product has no priced contract) > ok. A missing curve is never reported as current.
 */
export function futuresAvailability(dashboard: FuturesDashboardLike | null, { today, error = null }: {
  today: string;
  error?: string | null
}): FuturesAvailability {
  const tradingDate = dashboard?.latest?.trading_date ?? null
  const observedAt = dashboard?.latest?.observed_at ?? null
  const live = !!dashboard?.latest && dashboard.latest.price_type !== 'settlement'
  const cl = dashboard?.curves?.find(c => c.product === 'CL')
  const usableCurve = priced(cl) >= 2
  const missingProducts = FUTURES_PRODUCTS.filter(p => priced(dashboard?.curves?.find(c => c.product === p)) === 0)
  const base = { tradingDate, observedAt, live, usableCurve, missingProducts }
  if (error) return { ...base, usableCurve: false, status: 'unavailable', detail: `Listed futures could not be loaded: ${error}` }
  if (!dashboard || dashboard.status === 'unavailable' || !dashboard.latest) {
    return { ...base, status: 'unavailable', detail: dashboard?.limitation ?? 'No retained futures snapshot' }
  }
  if (!usableCurve) {
    return {
      ...base,
      status: 'unavailable',
      detail: `No usable CL curve${cl?.reason ? ` (${cl.reason})` : ''}: fewer than two priced contracts in the ${tradingDate ?? 'latest'} snapshot`
    }
  }
  if (!live && dashboard.settlementStaleAt === null) {
    return { ...base, status: 'stale', detail: 'The exchange settlement calendar is unavailable for this snapshot' }
  }
  const age = tradingDate ? Math.floor((Date.parse(today) - Date.parse(tradingDate)) / DAY) : null
  if (!dashboard.settlementStaleAt && age != null && age > FUTURES_STALE_DAYS) {
    return { ...base, status: 'stale', detail: `Latest futures session ${tradingDate} is ${age} days old (limit ${FUTURES_STALE_DAYS})` }
  }
  if (dashboard.status === 'stale') {
    return {
      ...base,
      status: 'stale',
      detail: live ? `Live feed not updating; last marks from ${tradingDate}` : `Pricing loader marks the ${tradingDate} snapshot stale`
    }
  }
  const basis = dashboard.status === 'closed'
    ? `CME Globex closed since ${dashboard.marketClosed?.closedAt ?? 'the last quote'}: last marks of the ${tradingDate} session (not live) vs the previous final settlement`
    : live ? 'Live marks vs the previous final settlement' : 'Final settlements'
  if (missingProducts.length) return { ...base, status: 'partial', detail: `${basis}; no priced ${missingProducts.join(', ')} contracts` }
  return { ...base, status: 'ok', detail: basis }
}

// Method registry -----------------------------------------------------------------------------------------------
export type MethodInfo = { id: string; summary: string; calibration: Calibration; thresholds: string[]; doc: string }

/** Every bullish/bearish/mixed classification shown on the dashboard, with how its thresholds were set. */
export const METHODS: Record<string, MethodInfo> = {
  assessment_dimension: {
    id: 'assessment_dimension', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'Family votes over 4-report (weekly) or month-on-month (monthly) changes; a direction needs two agreeing families and none opposing.',
    thresholds: ['production ±1%', 'flows ±1% with seasonal percentile ≥60 / ≤40', 'inventory percentile ≤20 / ≥80', '75% of family inputs eligible']
  },
  assessment_overall: {
    id: 'assessment_overall', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'The same consensus rule over the supply, demand and inventory dimensions; confidence capped at medium.',
    thresholds: ['two agreeing dimensions', 'no opposing dimension']
  },
  assessment_curve: {
    id: 'assessment_curve', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'CL1−CL2/3/6 per-month slope vs a flat band of 0.10% of the front price; two agreeing spreads, none opposing.',
    thresholds: ['flat band 0.10% of front', 'fresh listed settlements only']
  },
  inventory_tightness: {
    id: 'inventory_tightness',
    calibration: 'editorial',
    doc: 'docs/oil-research.md',
    summary: 'Weighted level, 4-week trend and latest-week signals per metric; a side needs 2× the opposing weight and a 1.5 margin.',
    thresholds: [
      'level percentile ≤20 / ≥80',
      'trend and week z ≤−1 / ≥+1',
      'metric weights crude 1.0, Cushing 0.8, OECD 0.8, gasoline 0.6, distillate 0.6',
      'signal weights level 1, trend 1, week 0.5'
    ]
  },
  sd_balance_direction: {
    id: 'sd_balance_direction', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'STEO 3-month average implied balance vs the prior 3 months (one release); direction only beyond the larger of 150 kb/d and typical revision.',
    thresholds: ['150 kb/d minimum', 'typical revision of the months (archive median)']
  },
  market_signals_direction: {
    id: 'market_signals_direction', calibration: 'statistical', doc: 'docs/oil-research.md',
    summary: 'Per-series change against same-season or robust change distribution; tiers from significance score.',
    thresholds: ['neutral within ±0.5σ (inventories)', 'directional ≥1σ', 'tiers high ≥50, medium ≥30, low ≥15 (editorial cut-offs)']
  },
  pulse_vote: {
    id: 'pulse_vote', calibration: 'unvalidated', doc: 'docs/oil-research.md',
    summary: 'Fresh medium/high market-signals items in the horizon, weighted high 3 / medium 2; a lean needs ≥4 total, 2× the other side and a margin of 3.',
    thresholds: ['weights high 3, medium 2', 'lean ≥4 total, 2×, margin 3']
  },
  market_structure_listed: {
    id: 'market_structure_listed', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'Listed CL1−CL2 and CL1−CL6 state and front percentile; unknown when the listed curve is stale.',
    thresholds: ['fresh listed settlement required']
  },
  market_structure_matrix: {
    id: 'market_structure_matrix', calibration: 'editorial', doc: 'docs/oil-research.md',
    summary: 'Spread/fundamental confirmation rows; confirming or diverging needs two moderate-or-strong rows one way and 2× the other.',
    thresholds: ['two moderate-or-strong rows', '2× the other side']
  },
  trading_candidate: {
    id: 'trading_candidate', calibration: 'unvalidated', doc: 'docs/oil-research.md',
    summary: 'Registered candidate rule evaluated with three-valued logic; research status candidate, not validated.',
    thresholds: ['per-rule thresholds in config/trading_signals.json']
  },
  risk_flags: {
    id: 'risk_flags', calibration: 'descriptive', doc: 'docs/oil-research.md',
    summary: 'Managed-money net at or beyond the 15th/85th 3-year percentile, elevated volatility regime, classified options regime.',
    thresholds: ['positioning percentile ≤15 / ≥85', 'CL IV percentile ≥80 elevated']
  }
}

export const CALIBRATION_LABEL: Record<Calibration, string> = {
  statistical: 'statistical',
  editorial: 'editorial thresholds',
  unvalidated: 'unvalidated weights',
  descriptive: 'descriptive'
}

// Disagreements -------------------------------------------------------------------------------------------------
const DIRECTIONAL = new Set<ConclusionReading>(['bullish', 'bearish'])

/** Opposite (bullish vs bearish), partial (one directional, the other mixed/neutral) or null (no disagreement to explain). */
export function disagreementSeverity(a: ConclusionReading, b: ConclusionReading): Disagreement['severity'] | null {
  if (a === b || a === 'unknown' || b === 'unknown' || a === 'not_directional' || b === 'not_directional') return null
  if (DIRECTIONAL.has(a) && DIRECTIONAL.has(b)) return 'opposite'
  if (DIRECTIONAL.has(a) || DIRECTIONAL.has(b)) return 'partial'
  return null
}

const dayGap = (a: string | null, b: string | null) => a && b ? Math.round(Math.abs(Date.parse(a) - Date.parse(b)) / DAY) : null

/**
 * Why two readings of the same topic differ. Every applicable reason is listed; `conflicting_observations` is used only
 * when nothing else separates them (same dataset, same period, same window), i.e. the data genuinely disagree.
 */
export function explainDisagreement(a: Conclusion, b: Conclusion): Disagreement | null {
  const severity = disagreementSeverity(a.reading, b.reading)
  if (!severity || a.topic !== b.topic) return null
  const reasons: Disagreement['reasons'] = []
  const add = (kind: DisagreementReasonKind, text: string) => reasons.push({ kind, text })
  const gap = dayGap(a.source.periodEnd, b.source.periodEnd)
  if (a.window !== b.window) add('different_periods', `${a.title} compares ${a.window}; ${b.title} compares ${b.window}.`)
  if (gap != null && gap >= 7) {
    const [older, newer] = Date.parse(a.source.periodEnd!) < Date.parse(b.source.periodEnd!) ? [a, b] : [b, a]
    add('reporting_delay', `${older.title} has data through ${older.source.periodEnd}, ${newer.title} through ${newer.source.periodEnd} (${gap} days apart).`)
  }
  if (a.source.dataset !== b.source.dataset) add('different_datasets', `${a.source.dataset} vs ${b.source.dataset}.`)
  if (a.method.id !== b.method.id) add('different_methodologies', `${a.method.summary} vs ${b.method.summary}`)
  if (!reasons.length) add(
    'conflicting_observations',
    `Same dataset, period and method, yet ${a.title} reads ${a.reading} and ${b.title} reads ${b.reading}: the underlying observations conflict.`
  )
  const kinds = reasons.map(r => r.kind.replaceAll('_', ' '))
  return {
    topic: a.topic, a: a.id, b: b.id, readings: [a.reading, b.reading], severity, reasons,
    summary: `${a.title} (${a.label}) vs ${b.title} (${b.label}): ${kinds.join(', ')}.`
  }
}

/** Every disagreement between conclusions of the same topic. Unknown readings are skipped, not treated as neutral. */
export function findDisagreements(conclusions: Conclusion[]): Disagreement[] {
  const out: Disagreement[] = []
  const topics = new Map<ConclusionTopic, Conclusion[]>()
  for (const c of conclusions) topics.set(c.topic, [...(topics.get(c.topic) ?? []), c])
  for (const group of topics.values()) {
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const d = explainDisagreement(group[i], group[j])
        if (d) out.push(d)
      }
    }
  }
  return out.sort((x, y) => (x.severity === y.severity ? 0 : x.severity === 'opposite' ? -1 : 1))
}

// Number formatting ---------------------------------------------------------------------------------------------
/** Matches a number in scientific notation inside user-facing text (e.g. "-3.187e+04"). Ids and hashes are not text. */
export const SCIENTIFIC = /(?<![0-9a-f])[-+−]?\d(?:\.\d+)?e[-+]\d+(?![0-9a-f])/i
