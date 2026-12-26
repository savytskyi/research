// South American crude export growth. Pure arithmetic over the
// monthly rows of /api/south-america-crude-exports (lib/southAmericaCrude.ts buildRows): no new data, sources or units.
//
// Matched coverage. A comparison takes a current window and a base window of months. A country contributes only when
// it has a value in every month of both windows; its contribution is (mean of current window − mean of base window)
// in kb/d. A country missing any month in either window is excluded and listed with the missing months, never counted
// as zero, so a reporting gap can never show up as a supply loss. Others is matched member by member the same way.
// The net change is the sum of the displayed (rounded) contributions, so the total always equals the bars.

import { shiftPeriod } from '../../shared/lib/globalTrade.ts'
import { NAMED, OTHERS, SERIES, type MonthRow, type SourceKey } from '../../shared/lib/southAmericaCrude.ts'

export const MODES = ['MoM', 'YoY', '3M YoY'] as const
export type GrowthMode = typeof MODES[number]
export const DEFAULT_MODE: GrowthMode = 'YoY'

type ModeSpec = {
  /** Months in each window. */
  window: number
  /** Months between the current window and the base window. */
  lag: number
  /** Months back to the prior comparison used for acceleration: the previous month, or the previous 3-month block. */
  priorStep: number
  describe: string
}

export const MODE_SPEC: Record<GrowthMode, ModeSpec> = {
  MoM: { window: 1, lag: 1, priorStep: 1, describe: 'reference month vs the previous month' },
  YoY: { window: 1, lag: 12, priorStep: 1, describe: 'reference month vs the same month a year earlier' },
  '3M YoY': { window: 3, lag: 12, priorStep: 3, describe: 'three-month average to the reference month vs the same three months a year earlier' }
}

/** Changes smaller than this (kb/d) are not named in the narrative and count as "steady" for acceleration. */
export const MATERIAL_KBD = 10
/** Months searched back from the newest month with data when choosing the default reference month. */
export const DEFAULT_SEARCH_MONTHS = 12
/** Reference months shown in the net-change history. */
export const HISTORY_MONTHS = 12

const NAME: Record<string, string> = Object.fromEntries([...SERIES.map(s => [s.iso2, s.name]), ...OTHERS.members.map(m => [m.iso2, m.name])])
export const countryName = (iso2: string) => NAME[iso2] ?? iso2

export function windows(reference: string, mode: GrowthMode) {
  const { window, lag } = MODE_SPEC[mode]
  const current = Array.from({ length: window }, (_, k) => shiftPeriod(reference, k - window + 1))
  return { current, base: current.map(p => shiftPeriod(p, -lag)) }
}

export type Contribution = {
  iso2: string
  name: string
  /** Window means in kb/d (unrounded inputs, rounded to 0.1 for display). */
  current: number
  base: number
  /** Displayed contribution, whole kb/d. The net change is the sum of these. */
  change: number
  pct: number | null
  sources: { current: SourceKey[]; base: SourceKey[] }
  /** The two windows use different source tiers (e.g. Comtrade then JODI): a level shift is possible. */
  sourceChange: boolean
  /** Others only: the members that are matched in both windows. */
  members?: string[]
}

export type Exclusion = {
  iso2: string
  name: string
  /** Months in either window with no value. */
  missingCurrent: string[]
  missingBase: string[]
  /** 'lag': the country has not reported the current window yet; 'gap': a historical hole. */
  kind: 'lag' | 'gap'
}

export type Comparison = {
  mode: GrowthMode
  reference: string
  current: string[]
  base: string[]
  /** Included series, largest positive to largest negative contribution. */
  contributions: Contribution[]
  excluded: Exclusion[]
  /** Others members excluded because they miss a month in either window. */
  othersExcluded: string[]
  /** Sum of `contributions[].change`, and the matched window totals. */
  total: { change: number; current: number; base: number; pct: number | null }
  /** Named exporters (of seven) in the matched total. */
  namedCompared: number
}

const round1 = (v: number) => Math.round(v * 10) / 10
const mean = (values: number[]) => values.reduce((a, b) => a + b, 0) / values.length
const uniq = <T,>(values: T[]) => [...new Set(values)]

/** Value of a named series or one Others member in one month; null when not reported. */
function valueOf(row: MonthRow | undefined, iso2: string): { kbd: number; source: SourceKey } | null {
  if (!row) return null
  if (iso2 in row.othersValues) return { kbd: row.othersValues[iso2], source: row.values[OTHERS.iso2]?.source ?? 'jodi' }
  return row.values[iso2] ?? null
}

/**
 * One comparison at `reference`. With `restrict` (iso2 codes, Others members by their own code), only those series are
 * considered and every one of them must be comparable, else null: used for the history and acceleration, which must
 * stay on the headline country set.
 */
export function compare(rows: MonthRow[], reference: string, mode: GrowthMode, restrict?: Set<string>): Comparison | null {
  const at = new Map(rows.map(r => [r.period, r]))
  const { current, base } = windows(reference, mode)
  const newest = new Map<string, string>()
  for (const r of rows) for (const s of [...NAMED.map(c => c.iso2), ...OTHERS.members.map(m => m.iso2)]) if (valueOf(r, s)) newest.set(s, r.period)

  const measure = (iso2: string) => {
    const cur = current.map(p => valueOf(at.get(p), iso2))
    const bas = base.map(p => valueOf(at.get(p), iso2))
    return {
      cur, bas,
      missingCurrent: current.filter((_, k) => !cur[k]),
      missingBase: base.filter((_, k) => !bas[k])
    }
  }

  const contributions: Contribution[] = []
  const excluded: Exclusion[] = []
  for (const { iso2, name } of NAMED) {
    if (restrict && !restrict.has(iso2)) continue
    const m = measure(iso2)
    if (m.missingCurrent.length || m.missingBase.length) {
      if (restrict) return null
      excluded.push({
        iso2,
        name,
        missingCurrent: m.missingCurrent,
        missingBase: m.missingBase,
        kind: m.missingCurrent.length && (newest.get(iso2) ?? '') < m.missingCurrent.at(-1)! ? 'lag' : 'gap'
      })
      continue
    }
    const curMean = mean(m.cur.map(c => c!.kbd))
    const baseMean = mean(m.bas.map(c => c!.kbd))
    const sources = { current: uniq(m.cur.map(c => c!.source)), base: uniq(m.bas.map(c => c!.source)) }
    contributions.push({
      iso2, name, current: round1(curMean), base: round1(baseMean), change: Math.round(curMean - baseMean),
      pct: baseMean > 0 ? round1((curMean / baseMean - 1) * 100) : null,
      sources, sourceChange: uniq([...sources.current, ...sources.base]).length > 1
    })
  }

  // Others: each member matched on its own; the row exists when at least one member is matched.
  const members: string[] = []
  const othersExcluded: string[] = []
  let oCur = 0, oBase = 0
  const oSources = { current: [] as SourceKey[], base: [] as SourceKey[] }
  for (const { iso2 } of OTHERS.members) {
    if (restrict && !restrict.has(iso2)) continue
    const m = measure(iso2)
    if (m.missingCurrent.length || m.missingBase.length) {
      if (restrict) return null
      othersExcluded.push(iso2)
      continue
    }
    members.push(iso2)
    oCur += mean(m.cur.map(c => c!.kbd))
    oBase += mean(m.bas.map(c => c!.kbd))
    oSources.current.push(...m.cur.map(c => c!.source))
    oSources.base.push(...m.bas.map(c => c!.source))
  }
  if (members.length) {
    const sources = { current: uniq(oSources.current), base: uniq(oSources.base) }
    contributions.push({
      iso2: OTHERS.iso2, name: OTHERS.name, current: round1(oCur), base: round1(oBase), change: Math.round(oCur - oBase),
      pct: oBase > 0 ? round1((oCur / oBase - 1) * 100) : null, sources,
      sourceChange: uniq([...sources.current, ...sources.base]).length > 1, members
    })
  } else if (!restrict && OTHERS.members.length) {
    // No Others member is comparable: list Others itself among the exclusions.
    const missingCurrent = current.filter(p => !Object.keys(at.get(p)?.othersValues ?? {}).length)
    const missingBase = base.filter(p => !Object.keys(at.get(p)?.othersValues ?? {}).length)
    excluded.push({ iso2: OTHERS.iso2, name: OTHERS.name, missingCurrent, missingBase, kind: missingCurrent.length && !missingBase.length ? 'lag' : 'gap' })
  }
  if (restrict && contributions.length === 0) return null

  contributions.sort((a, b) => b.change - a.change || b.current - a.current)
  const change = contributions.reduce((sum, c) => sum + c.change, 0)
  const curTotal = contributions.reduce((sum, c) => sum + c.current, 0)
  const baseTotal = contributions.reduce((sum, c) => sum + c.base, 0)
  return {
    mode, reference, current, base, contributions, excluded, othersExcluded,
    total: { change, current: round1(curTotal), base: round1(baseTotal), pct: baseTotal > 0 ? round1((curTotal / baseTotal - 1) * 100) : null },
    namedCompared: contributions.filter(c => c.iso2 !== OTHERS.iso2).length
  }
}

/** The series codes a comparison used (named iso2 + matched Others members), to hold the set fixed elsewhere. */
export function seriesSet(c: Comparison) {
  return new Set(c.contributions.flatMap(x => x.members ?? [x.iso2]))
}

export type ReferenceOption = { period: string; namedCompared: number; excluded: string[] }

/** Candidate reference months, newest first: the newest month with any data and the `months` − 1 before it. */
export function referenceOptions(rows: MonthRow[], mode: GrowthMode, months = 24): ReferenceOption[] {
  const last = rows.at(-1)?.period
  if (!last) return []
  return Array.from({ length: months }, (_, k) => shiftPeriod(last, -k))
    .filter(p => p >= rows[0].period)
    .map(period => {
      const c = compare(rows, period, mode)!
      return { period, namedCompared: c.namedCompared, excluded: c.excluded.map(e => e.iso2) }
    })
}

/**
 * Default reference month: within the newest DEFAULT_SEARCH_MONTHS months, the month where the most named exporters
 * are comparable; the newest such month on ties. Coverage is ragged (JODI lags 2–3 months, Comtrade more, several
 * countries have multi-year holes), so "the newest month" alone would often compare Brazil only.
 */
export function defaultReference(rows: MonthRow[], mode: GrowthMode): string | null {
  const options = referenceOptions(rows, mode, DEFAULT_SEARCH_MONTHS)
  let best: ReferenceOption | null = null
  for (const o of options) if (!best || o.namedCompared > best.namedCompared) best = o
  return best?.period ?? null
}

export type Momentum = {
  /** The prior comparison (previous month, or the previous 3-month block for 3M YoY). */
  priorReference: string
  current: number
  prior: number
  /** Series both comparisons share; smaller than the headline set when some country is not comparable earlier. */
  series: string[]
  verdict: 'accelerating' | 'slowing' | 'steady' | 'declines deepening' | 'declines easing' | 'turned to growth' | 'turned to decline'
}

export function momentumVerdict(current: number, prior: number): Momentum['verdict'] {
  if (Math.abs(current - prior) < MATERIAL_KBD) return 'steady'
  // A sign flip counts only when both changes are material: −1 kb/d after +143 is slowing, not a turn to decline.
  const material = Math.abs(current) >= MATERIAL_KBD && Math.abs(prior) >= MATERIAL_KBD
  if (material && prior < 0 && current > 0) return 'turned to growth'
  if (material && prior > 0 && current < 0) return 'turned to decline'
  if (current < 0 && prior < 0) return current > prior ? 'declines easing' : 'declines deepening'
  return current > prior ? 'accelerating' : 'slowing'
}

/** Acceleration on the headline set; drops series not comparable at the prior reference, and says which remain. */
export function momentum(rows: MonthRow[], headline: Comparison): Momentum | null {
  const priorReference = shiftPeriod(headline.reference, -MODE_SPEC[headline.mode].priorStep)
  const prior = compare(rows, priorReference, headline.mode)
  if (!prior) return null
  const shared = new Set([...seriesSet(headline)].filter(s => seriesSet(prior).has(s)))
  if (!shared.size) return null
  const now = compare(rows, headline.reference, headline.mode, shared)
  const then = compare(rows, priorReference, headline.mode, shared)
  if (!now || !then) return null
  return {
    priorReference,
    current: now.total.change,
    prior: then.total.change,
    series: [...shared],
    verdict: momentumVerdict(
      now.total.change,
      then.total.change
    )
  }
}

export type HistoryPoint = { reference: string; change: number | null }

/** Net change for the HISTORY_MONTHS reference months to `headline.reference`, all on the headline series set. */
export function history(rows: MonthRow[], headline: Comparison, months = HISTORY_MONTHS): HistoryPoint[] {
  const set = seriesSet(headline)
  return Array.from({ length: months }, (_, k) => shiftPeriod(headline.reference, k - months + 1)).map(reference => ({
    reference, change: compare(rows, reference, headline.mode, set)?.total.change ?? null
  }))
}

const list = (names: string[]) => names.length <= 1 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`
const label = (c: Contribution) => c.iso2 === OTHERS.iso2 ? 'other South American producers' : c.name

/**
 * One-sentence reading from the numbers. Countries below MATERIAL_KBD are not named; at most three per side.
 * Excluded countries are named so a missing report is never read as a change.
 */
export function narrative(c: Comparison): string {
  const up = c.contributions.filter(x => x.change >= MATERIAL_KBD)
  const down = c.contributions.filter(x => x.change <= -MATERIAL_KBD).reverse()
  const ups = list(up.slice(0, 3).map(label))
  const downs = list(down.slice(0, 3).map(label))
  let sentence: string
  if (!c.contributions.length) sentence = 'No country is comparable for this period.'
  else if (Math.abs(c.total.change) < MATERIAL_KBD && !up.length && !down.length) sentence = `Matched exports were broadly unchanged (${signed(c.total.change)} kb/d).`
  else if (c.total.change >= 0) {
    sentence = up.length ? `${ups} added export supply` : 'Matched exports rose slightly'
    if (down.length) sentence += `, ${c.total.change >= MATERIAL_KBD ? 'partially' : 'largely'} offset by lower exports from ${downs}`
    sentence += '.'
  } else {
    sentence = down.length ? `Lower exports from ${downs} reduced supply` : 'Matched exports fell slightly'
    if (up.length) sentence += `, ${c.total.change <= -MATERIAL_KBD ? 'partially' : 'largely'} offset by higher exports from ${ups}`
    sentence += '.'
  }
  const out = c.excluded.filter(e => e.iso2 !== OTHERS.iso2).map(e => e.name)
  if (out.length) sentence += ` ${list(out)} ${out.length === 1 ? 'is' : 'are'} not included (no comparable data).`
  return sentence
}

export const signed = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : '±'}${Math.abs(v).toLocaleString('en-US')}`

/**
 * Approximate share of regional exports the matched total covers: each series weighted by its newest value at or
 * before the reference month. Null when some series has never reported by then (its weight is unknown).
 */
export function coverageShare(rows: MonthRow[], c: Comparison): number | null {
  const upTo = rows.filter(r => r.period <= c.reference)
  const latest = (iso2: string) => {
    for (let k = upTo.length - 1; k >= 0; k--) {
      const v = valueOf(upTo[k], iso2)
      if (v) return v.kbd
    }
    return null
  }
  const codes = [...NAMED.map(n => n.iso2), ...OTHERS.members.map(m => m.iso2)]
  const included = seriesSet(c)
  let all = 0, covered = 0
  for (const code of codes) {
    const v = latest(code)
    if (v == null) {
      if (NAMED.some(n => n.iso2 === code)) return null
      continue
    }
    all += v
    if (included.has(code)) covered += v
  }
  return all > 0 ? Math.round(covered / all * 100) : null
}

export type Growth = {
  comparison: Comparison
  largestPositive: Contribution | null
  largestNegative: Contribution | null
  momentum: Momentum | null
  history: HistoryPoint[]
  narrative: string
  coverageShare: number | null
}

export function growth(rows: MonthRow[], mode: GrowthMode, reference: string): Growth | null {
  const comparison = compare(rows, reference, mode)
  if (!comparison) return null
  const pos = comparison.contributions[0]
  const neg = comparison.contributions.at(-1)
  return {
    comparison,
    largestPositive: pos && pos.change > 0 ? pos : null,
    largestNegative: neg && neg.change < 0 ? neg : null,
    momentum: momentum(rows, comparison),
    history: history(rows, comparison),
    narrative: narrative(comparison),
    coverageShare: coverageShare(rows, comparison)
  }
}
