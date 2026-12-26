// South America: crude production vs. exports. Pure arithmetic shared by the
// server adapter (server/southAmericaProductionExports.ts), the panel and the tests. Nothing is collected for this view.
//
// Production, one value per country and month, never summed across sources:
//   1. JODI CRUDEOIL / INDPROD in kb/d: the same national questionnaire and crude definition (crude oil including lease
//      condensate, NGL excluded) as the JODI exports, so the two lines compare like with like.
//   2. EIA international "Crude oil including lease condensate" (kb/d), only where JODI has no value.
// Exports: the country's cell from the South American crude exports panel (lib/southAmericaCrude.ts: JODI, then the
// reporter's UN Comtrade HS 270900; JODI placeholder zeros are missing).
// Cross-check: an independent production estimate shown beside, never mixed into, the production line: EIA for
// Brazil and Guyana, OPEC MOMR secondary sources for Venezuela (whose JODI figure is the government's own number).
//
// Every comparison (YoY, ratio, export change minus production change) uses one calendar month in which both
// production and exports have a value: the latest common month. A newer month for only one series is shown with its
// own date and never compared against the other series' older month.

import { monthRange, shiftPeriod, suspectZero, type MonthSeries } from './globalTrade.ts'
import type { SourceKey as ExportSource } from './southAmericaCrude.ts'

export type ProductionSource = 'jodi' | 'eia'
export type { ExportSource }

export type CountrySpec = { iso2: string; eia: string; name: string; crossCheck: 'eia' | 'opec_secondary' }

/** The three countries compared: production vs exports. */
export const COUNTRIES: CountrySpec[] = [
  { iso2: 'BR', eia: 'BRA', name: 'Brazil', crossCheck: 'eia' },
  { iso2: 'GY', eia: 'GUY', name: 'Guyana', crossCheck: 'eia' },
  { iso2: 'VE', eia: 'VEN', name: 'Venezuela', crossCheck: 'opec_secondary' }
]

export const CROSS_CHECK_LABELS: Record<CountrySpec['crossCheck'], string> = {
  eia: 'EIA crude incl. lease condensate',
  opec_secondary: 'OPEC MOMR secondary sources'
}

export const FIRST_PERIOD = '2013-01'

/** Ratios above this are flagged: exports cannot exceed production for long without stock draws or a definition gap. */
export const RATIO_FLAG_ABOVE = 1

export type Cell<S extends string> = { kbd: number; source: S } | null

export type CountryMonth = {
  period: string
  production: Cell<ProductionSource>
  exports: Cell<ExportSource>
  /** Independent production estimate (CountrySpec.crossCheck), kb/d. */
  crossCheck: number | null
  /** Exports ÷ production when both are present and production > 0; never capped. */
  ratio: number | null
  /** The JODI export value this month is a placeholder zero (shown as missing). */
  exportPlaceholder: boolean
}

export type CountryInputs = {
  jodiProduction?: MonthSeries
  eiaProduction?: Map<string, number>
  exports: Map<string, NonNullable<Cell<ExportSource>>>
  /** Months whose JODI export value is a placeholder zero. */
  exportPlaceholders?: Set<string>
  crossCheck?: Map<string, number>
}

const round = (value: number) => Math.round(value * 1000) / 1000
const signed = (kbd: number) => `${kbd > 0 ? '+' : kbd < 0 ? '−' : ''}${Math.abs(Math.round(kbd))}`

/** JODI first (placeholder zeros skipped), then EIA. */
export function selectProduction(period: string, jodi: MonthSeries | undefined, eia: Map<string, number> | undefined): Cell<ProductionSource> {
  const get = (p: string) => jodi?.get(p)?.value ?? null
  const observed = get(period)
  if (observed != null && !(observed === 0 && suspectZero(get, period))) return { kbd: observed, source: 'jodi' }
  const fallback = eia?.get(period)
  return fallback != null && Number.isFinite(fallback) && fallback >= 0 ? { kbd: fallback, source: 'eia' } : null
}

export function ratioOf(production: Cell<ProductionSource>, exported: Cell<ExportSource>) {
  if (!production || !exported || !(production.kbd > 0)) return null
  return round(exported.kbd / production.kbd)
}

/** One row per month from `first` to `last`, missing values kept as null. */
export function buildCountry(inputs: CountryInputs, first: string, last: string): CountryMonth[] {
  return monthRange(first, last).map(period => {
    const p = selectProduction(period, inputs.jodiProduction, inputs.eiaProduction)
    const x = inputs.exports.get(period) ?? null
    const production = p ? { kbd: round(p.kbd), source: p.source } : null
    const exported = x ? { kbd: round(x.kbd), source: x.source } : null
    const cross = inputs.crossCheck?.get(period)
    return {
      period, production, exports: exported,
      crossCheck: cross != null && Number.isFinite(cross) ? round(cross) : null,
      ratio: ratioOf(production, exported),
      exportPlaceholder: inputs.exportPlaceholders?.has(period) ?? false
    }
  })
}

/** Newest month that has a value in any input, from `first`. */
export function lastPeriod(inputs: CountryInputs[], first = FIRST_PERIOD) {
  let last: string | null = null
  const consider = (keys: Iterable<string>) => {
    for (const p of keys) if (p >= first && (!last || p > last)) last = p
  }
  for (const input of inputs) {
    consider(input.jodiProduction?.keys() ?? [])
    consider(input.eiaProduction?.keys() ?? [])
    consider(input.exports.keys())
  }
  return last
}

export type Yoy = {
  from: string
  value: number
  pct: number | null
  /** The two months come from different sources, so part of the change may be a source difference. */
  mixedSources: boolean
}

export type Missing = { reason: string }

function yoyOf<S extends string>(rows: Map<string, CountryMonth>, period: string, pick: (r: CountryMonth) => Cell<S>, label: string): Yoy | Missing {
  const from = shiftPeriod(period, -12)
  const now = rows.get(period)
  const then = rows.get(from)
  const a = now ? pick(now) : null
  const b = then ? pick(then) : null
  if (!a) return { reason: `no ${label} value for ${period}` }
  if (!b) return { reason: then?.exportPlaceholder && label === 'export' ? `${from} export value is a JODI placeholder zero` : `no ${label} value for ${from}` }
  return { from, value: round(a.kbd - b.kbd), pct: b.kbd > 0 ? round((a.kbd / b.kbd - 1) * 100) : null, mixedSources: a.source !== b.source }
}

export const isYoy = (value: Yoy | Missing | null | undefined): value is Yoy => !!value && 'value' in value

export type Ratio = {
  value: number
  /** Both inputs from the same JODI questionnaire (same definition and conversion). */
  comparable: boolean
  /** Why the ratio needs care; null when unremarkable. Values are never capped. */
  flag: string | null
}

export type Comparison = {
  period: string
  production: NonNullable<Cell<ProductionSource>>
  exports: NonNullable<Cell<ExportSource>>
  productionYoy: Yoy | Missing
  exportsYoy: Yoy | Missing
  /** Export YoY change minus production YoY change (kb/d); null unless both changes exist. */
  exportMinusProduction: number | null
  ratio: Ratio | null
  crossCheck: { label: string; kbd: number | null; yoy: Yoy | Missing } | null
}

export type CountrySummary = {
  iso2: string
  name: string
  latestProduction: (NonNullable<Cell<ProductionSource>> & { period: string }) | null
  latestExports: (NonNullable<Cell<ExportSource>> & { period: string }) | null
  /** The latest month with both values; every comparison uses it. */
  common: Comparison | null
  /** Newest production and export months differ: both dates must be shown. */
  datesDiffer: boolean
  /** Newest month in which both YoY changes can be computed, when it is older than the common month. */
  lastFullComparison: string | null
  /** Exports equal a constant multiple of production in many recent months (e.g. Guyana JODI 0.98): exports look derived. */
  fixedRatio: { value: number; months: number; window: number } | null
  /** Months since FIRST_PERIOD with a value, and by source. */
  coverage: {
    months: number;
    production: number;
    exports: number;
    both: number;
    productionBySource: Partial<Record<ProductionSource, number>>;
    exportsBySource: Partial<Record<ExportSource, number>>
  }
  flags: string[]
}

export function ratioDetail(row: CountryMonth): Ratio | null {
  if (row.ratio == null || !row.production || !row.exports) return null
  const comparable = row.production.source === 'jodi' && row.exports.source === 'jodi'
  const flags: string[] = []
  if (row.ratio > RATIO_FLAG_ABOVE) flags.push('Exports exceed production: possible stock draw, lifting timing or a definition difference')
  if (!comparable) flags.push(`Different sources (production ${row.production.source.toUpperCase()}, exports ${row.exports.source.replace(
    '_',
    ' '
  )}): not directly comparable`)
  return { value: row.ratio, comparable, flag: flags.length ? flags.join('; ') : null }
}

export const FIXED_RATIO_WINDOW = 24
export const FIXED_RATIO_MIN_MONTHS = 6

/**
 * A constant export-to-production ratio (to 3 decimals, from unrounded inputs) in at least FIXED_RATIO_MIN_MONTHS of
 * the newest FIXED_RATIO_WINDOW months with both values. Independent measurements never repeat a ratio that exactly.
 */
export function fixedRatio(both: CountryMonth[]): CountrySummary['fixedRatio'] {
  const recent = both.filter(r => r.production && r.exports && r.production.kbd > 0).slice(-FIXED_RATIO_WINDOW)
  const counts = new Map<string, number>()
  for (const r of recent) {
    const key = (r.exports!.kbd / r.production!.kbd).toFixed(3)
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  const [value, months] = [...counts].sort((a, b) => b[1] - a[1])[0] ?? ['0', 0]
  return months >= FIXED_RATIO_MIN_MONTHS ? { value: Number(value), months, window: recent.length } : null
}

export function summarizeCountry(spec: CountrySpec, rows: CountryMonth[]): CountrySummary {
  const at = new Map(rows.map(r => [r.period, r]))
  const withProduction = rows.filter(r => r.production)
  const withExports = rows.filter(r => r.exports)
  const both = rows.filter(r => r.production && r.exports)
  const lp = withProduction.at(-1)
  const lx = withExports.at(-1)
  const commonRow = both.at(-1)
  const flags: string[] = []
  let common: Comparison | null = null
  if (commonRow) {
    const productionYoy = yoyOf(at, commonRow.period, r => r.production, 'production')
    const exportsYoy = yoyOf(at, commonRow.period, r => r.exports, 'export')
    const crossYoy = yoyOf(at, commonRow.period, r => r.crossCheck == null ? null : { kbd: r.crossCheck, source: 'x' }, 'cross-check')
    common = {
      period: commonRow.period,
      production: commonRow.production!,
      exports: commonRow.exports!,
      productionYoy, exportsYoy,
      exportMinusProduction: isYoy(productionYoy) && isYoy(exportsYoy) ? round(exportsYoy.value - productionYoy.value) : null,
      ratio: ratioDetail(commonRow),
      crossCheck: { label: CROSS_CHECK_LABELS[spec.crossCheck], kbd: commonRow.crossCheck, yoy: crossYoy }
    }
    if (isYoy(productionYoy) && productionYoy.mixedSources) flags.push(`Production YoY compares ${productionYoy.from} and ${commonRow.period} from different sources.`)
    if (isYoy(exportsYoy) && exportsYoy.mixedSources) flags.push(`Export YoY compares ${exportsYoy.from} and ${commonRow.period} from different sources.`)
    if (common.ratio?.flag) flags.push(`${commonRow.period} export-to-production ratio ${common.ratio.value.toFixed(2)}: ${common.ratio.flag}.`)
    if (lp && lp.period !== commonRow.period) flags.push(`Production is reported to ${lp.period}; exports only to ${commonRow.period}. Comparisons use ${commonRow.period}.`)
    if (lx && lx.period !== commonRow.period) flags.push(`Exports are reported to ${lx.period}; production only to ${commonRow.period}. Comparisons use ${commonRow.period}.`)
    // An independent estimate whose YoY differs a lot from the plotted production makes the production change uncertain.
    if (isYoy(productionYoy) && isYoy(crossYoy) && Math.abs(productionYoy.value - crossYoy.value) >= 50) {
      flags.push(`Production YoY is uncertain: ${signed(productionYoy.value)} kb/d in the plotted series, ${signed(crossYoy.value)} kb/d in ${CROSS_CHECK_LABELS[spec.crossCheck]}.`)
    }
  } else flags.push('No month has both production and exports.')
  const fixed = fixedRatio(both)
  if (fixed) flags.push(`Exports are exactly ${fixed.value.toFixed(3)} × production in ${fixed.months} of the last ${fixed.window} common months: the reported exports look estimated from production, so they cannot independently show whether production reaches the market.`)
  let lastFullComparison: string | null = null
  if (common && !(isYoy(common.productionYoy) && isYoy(common.exportsYoy))) {
    for (const r of [...both].reverse()) {
      if (isYoy(yoyOf(
        at,
        r.period,
        x => x.production,
        'production'
      )) && isYoy(yoyOf(
        at,
        r.period,
        x => x.exports,
        'export'
      ))) {
        lastFullComparison = r.period
        break
      }
    }
  }
  const count = <S extends string>(list: CountryMonth[], pick: (r: CountryMonth) => Cell<S>) => {
    const out: Partial<Record<S, number>> = {}
    for (const r of list) {
      const s = pick(r)!.source
      out[s] = (out[s] ?? 0) + 1
    }
    return out
  }
  return {
    iso2: spec.iso2, name: spec.name,
    latestProduction: lp ? { period: lp.period, ...lp.production! } : null,
    latestExports: lx ? { period: lx.period, ...lx.exports! } : null,
    common,
    datesDiffer: !!lp && !!lx && lp.period !== lx.period,
    lastFullComparison,
    fixedRatio: fixed,
    coverage: {
      months: rows.length, production: withProduction.length, exports: withExports.length, both: both.length,
      productionBySource: count(withProduction, r => r.production), exportsBySource: count(withExports, r => r.exports)
    },
    flags
  }
}

export type ChartRow = { period: string; prod: number | null; prodAlt: number | null; exp: number | null; expAlt: number | null; cross: number | null }

/**
 * Splits each series into a primary-source line (JODI, solid) and a fallback line (EIA / Comtrade, dashed). A primary
 * point next to a fallback point is drawn on both lines so the segments join; missing months stay gaps.
 */
export function chartRows(rows: CountryMonth[]): ChartRow[] {
  const split = (k: number, pick: (r: CountryMonth) => { kbd: number; source: string } | null) => {
    const cell = pick(rows[k])
    if (!cell) return [null, null] as const
    const value = cell.kbd / 1000
    if (cell.source !== 'jodi') return [null, value] as const
    const neighbourFallback = [rows[k - 1], rows[k + 1]].some(r => {
      const c = r ? pick(r) : null
      return !!c && c.source !== 'jodi'
    })
    return [value, neighbourFallback ? value : null] as const
  }
  return rows.map((r, k) => {
    const [prod, prodAlt] = split(k, x => x.production)
    const [exp, expAlt] = split(k, x => x.exports)
    return { period: r.period, prod, prodAlt, exp, expAlt, cross: r.crossCheck == null ? null : r.crossCheck / 1000 }
  })
}
