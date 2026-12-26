// Market Intelligence -> Scenarios: live checks and arithmetic while a scenario table is edited.
// Mirrors market_intelligence/scenarios.py (validate / summarize), which stays authoritative on save.

export type ScenarioDirection = 'bullish' | 'bearish' | 'neutral'

export interface ScenarioInput {
  id: number | null; slug: string | null; title: string; description: string; direction: ScenarioDirection
  exclusive: boolean; active: boolean
  probability_pct: number | null; wti_low: number | null; wti_high: number | null; note: string | null
}

export interface ScenarioSummary {
  probability_total: number; weighted_price: number; weighted_low: number; weighted_high: number
  range_low: number; range_high: number; reference_price: number | null
  expected_change?: number; expected_change_pct?: number; weighted_upside?: number; weighted_downside?: number
  probability_above?: number; probability_below?: number; max_upside?: number; max_downside?: number
}

export const SUM_TOLERANCE = 0.05
const round2 = (n: number) => Math.round(n * 100) / 100

export const exclusiveRows = (rows: ScenarioInput[]) => rows.filter(r => r.active && r.exclusive)

export function probabilityTotal(rows: ScenarioInput[]) {
  return round2(exclusiveRows(rows).reduce((sum, r) => sum + (r.probability_pct ?? 0), 0))
}

export function scenarioProblems(rows: ScenarioInput[]): string[] {
  const problems: string[] = []
  for (const r of rows.filter(x => x.active)) {
    const name = r.title.trim() || 'Untitled scenario'
    if (!r.title.trim()) problems.push('Every scenario needs a title')
    const nan = (['probability_pct', 'wti_low', 'wti_high'] as const).filter(k => Number.isNaN(r[k]))
    if (nan.length) {
      problems.push(`${name}: probability and prices must be numbers`)
      continue
    }
    if (r.probability_pct != null && (r.probability_pct < 0 || r.probability_pct > 100)) problems.push(`${name}: probability must be 0–100`)
    if ((r.wti_low == null) !== (r.wti_high == null)) problems.push(`${name}: enter both WTI low and high`)
    else if (r.wti_low != null && r.wti_high != null) {
      if (r.wti_low < 1 || r.wti_high > 500) problems.push(`${name}: WTI range must be within 1–500`)
      if (r.wti_low > r.wti_high) problems.push(`${name}: WTI low is above WTI high`)
    }
    if (r.exclusive) {
      if (r.probability_pct == null) problems.push(`${name}: probability is required`)
      else if (r.probability_pct > 0 && r.wti_low == null) problems.push(`${name}: a WTI range is required when the probability is above 0`)
    }
  }
  const exclusive = exclusiveRows(rows)
  if (exclusive.length < 2) problems.push('At least two mutually exclusive scenarios are needed')
  const total = probabilityTotal(rows)
  if (exclusive.length && Math.abs(total - 100) > SUM_TOLERANCE) problems.push(`Mutually exclusive probabilities sum to ${total}%, not 100%`)
  return [...new Set(problems)]
}

export const midpoint = (r: Pick<ScenarioInput, 'wti_low' | 'wti_high'>) =>
  r.wti_low != null && r.wti_high != null ? (r.wti_low + r.wti_high) / 2 : null

export function summarizeScenarios(rows: ScenarioInput[], referencePrice: number | null): ScenarioSummary | null {
  const exclusive = exclusiveRows(rows)
  if (!exclusive.length || exclusive.some(r => r.probability_pct == null)) return null
  const total = exclusive.reduce((s, r) => s + (r.probability_pct ?? 0), 0)
  if (Math.abs(total - 100) > SUM_TOLERANCE) return null
  const weighted = exclusive.filter(r => (r.probability_pct ?? 0) > 0)
  if (weighted.some(r => r.wti_low == null || r.wti_high == null)) return null
  const w = (r: ScenarioInput) => (r.probability_pct ?? 0) / total
  const mid = (r: ScenarioInput) => midpoint(r) as number
  const out: ScenarioSummary = {
    probability_total: round2(total),
    weighted_price: round2(weighted.reduce((s, r) => s + w(r) * mid(r), 0)),
    weighted_low: round2(weighted.reduce((s, r) => s + w(r) * (r.wti_low as number), 0)),
    weighted_high: round2(weighted.reduce((s, r) => s + w(r) * (r.wti_high as number), 0)),
    range_low: Math.min(...weighted.map(r => r.wti_low as number)),
    range_high: Math.max(...weighted.map(r => r.wti_high as number)),
    reference_price: referencePrice,
  }
  if (referencePrice) {
    const ref = referencePrice
    Object.assign(out, {
      expected_change: round2(out.weighted_price - ref),
      expected_change_pct: round2((out.weighted_price / ref - 1) * 100),
      weighted_upside: round2(weighted.reduce((s, r) => s + w(r) * Math.max(mid(r) - ref, 0), 0)),
      weighted_downside: round2(weighted.reduce((s, r) => s + w(r) * Math.min(mid(r) - ref, 0), 0)),
      probability_above: round2(weighted.filter(r => mid(r) > ref).reduce((s, r) => s + (r.probability_pct ?? 0), 0)),
      probability_below: round2(weighted.filter(r => mid(r) < ref).reduce((s, r) => s + (r.probability_pct ?? 0), 0)),
      max_upside: round2(out.range_high - ref),
      max_downside: round2(out.range_low - ref),
    })
  }
  return out
}

// Text input -> number | null (empty = unknown, not zero).
export function parseNumber(text: string): number | null {
  const t = text.trim()
  if (!t) return null
  const n = Number(t)
  return Number.isFinite(n) ? n : NaN
}
