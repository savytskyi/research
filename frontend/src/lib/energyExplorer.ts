import type { Country, EnergyFrequency, EnergyPoint } from '../../shared/types/energy.ts'

/** Search ranking: exact ISO code, then name prefix, then any substring of name/aliases/region. */
export function searchCountries(countries: Country[], query: string, region = ''): Country[] {
  const q = query.trim().toLowerCase()
  const pool = region ? countries.filter(c => c.region === region) : countries
  if (!q) return [...pool].sort((a, b) => a.display_name.localeCompare(b.display_name))
  const score = (c: Country) => {
    if (c.iso2.toLowerCase() === q || c.iso3.toLowerCase() === q) return 0
    const name = c.display_name.toLowerCase()
    if (name.startsWith(q)) return 1
    if (name.split(/[\s(,-]+/).some(word => word.startsWith(q))) return 2
    if (`${name} ${(c.aliases || []).join(' ')} ${c.region} ${c.subregion || ''}`.toLowerCase().includes(q)) return 3
    return -1
  }
  return pool.map(c => [score(c), c] as const).filter(([s]) => s >= 0)
    .sort((a, b) => a[0] - b[0] || a[1].display_name.localeCompare(b[1].display_name)).map(([, c]) => c)
}

export function regionsOf(countries: Country[]): string[] {
  return [...new Set(countries.map(c => c.region).filter(Boolean))].filter(r => r !== 'Antarctica').sort()
}

/** Most-recent-first, de-duplicated, bounded. */
export function pushRecent(list: string[], iso2: string, max = 8): string[] {
  return [iso2, ...list.filter(code => code !== iso2)].slice(0, max)
}

export function parseCodes(value: string | null | undefined): string[] {
  return [...new Set((value || '').split(',').map(code => code.trim().toUpperCase()).filter(code => /^[A-Z]{2}$/.test(code)))]
}

export function toggleCode(list: string[], iso2: string, max = 6): string[] {
  return list.includes(iso2) ? list.filter(code => code !== iso2) : [...list, iso2].slice(-max)
}

/** Recent window first: long histories open on a useful horizon, full history stays one click away. */
export function defaultRange(frequency: EnergyFrequency, options: string[]): string {
  const preferred: Record<EnergyFrequency, string[]> = {
    hourly: ['3M', '1M'], daily: ['1Y', '6M'], weekly: ['5Y', '3Y'], monthly: ['10Y', '5Y'], quarterly: ['10Y', '5Y'], annual: ['30Y', '20Y']
  }
  return preferred[frequency].find(range => options.includes(range)) || 'MAX'
}

export type WindowChange = { startDate: string; endDate: string; start: number; end: number; abs: number; pct: number | null }

/** First and last numeric observation within the displayed window. Percent is undefined across a zero base. */
export function windowChange(points: Array<Pick<EnergyPoint, 'date' | 'value'>>): WindowChange | null {
  const numeric = points.filter((p): p is { date: string; value: number } => p.value != null && Number.isFinite(p.value))
  if (numeric.length < 2) return null
  const first = numeric[0], last = numeric.at(-1)!
  return {
    startDate: first.date,
    endDate: last.date,
    start: first.value,
    end: last.value,
    abs: last.value - first.value,
    pct: first.value === 0 ? null : (last.value - first.value) / Math.abs(first.value) * 100
  }
}

/** Short period label at the native frequency. */
export function periodLabel(date: string | null | undefined, frequency?: string): string {
  if (!date) return '—'
  if (frequency === 'annual') return date.slice(0, 4)
  if (frequency === 'monthly') return date.slice(0, 7)
  if (frequency === 'quarterly') return `${date.slice(0, 4)}-Q${Math.floor((Number(date.slice(5, 7)) - 1) / 3) + 1}`
  return date.slice(0, 10)
}

export type ComparisonBasis = 'previous' | '1y' | '5y'

/** Exact prior period from the published list; never a nearby substitute except ±3 days for weekly dates. */
export function priorPeriod(periods: string[], current: string, basis: ComparisonBasis): string | null {
  const sorted = [...periods].sort()
  const index = sorted.indexOf(current)
  if (index < 0) return null
  if (basis === 'previous') return sorted[index - 1] || null
  const years = basis === '1y' ? 1 : 5
  const target = new Date(current)
  target.setUTCFullYear(target.getUTCFullYear() - years)
  const want = target.getTime()
  const exact = sorted.find(p => p === target.toISOString().slice(0, 10))
  if (exact) return exact
  const near = sorted.filter(p => Math.abs(Date.parse(p) - want) <= 3 * 86_400_000).sort((a, b) => Math.abs(Date.parse(a) - want) - Math.abs(Date.parse(b) - want))
  return near[0] || null
}

export type RankMode = 'increase' | 'decline' | 'unusual' | 'level' | 'tight'
export type RankInput<M> = { meta: M & { country: string | null }; value: number; percentile: number | null }
export type RankRow<M> = {
  meta: M & { country: string | null };
  value: number;
  prior: number | null;
  abs: number | null;
  pct: number | null;
  percentile: number | null;
  score: number | null
}

function median(values: number[]) {
  const sorted = [...values].sort((a, b) => a - b)
  const mid = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

/**
 * Join current and prior rows by country and rank them. "Unusual" is a robust
 * cross-country z-score of the percent change (distance from the median in
 * MAD units), so one large producer does not dominate by level alone.
 */
export function rankChanges<M>(current: RankInput<M>[], prior: RankInput<M>[], mode: RankMode): RankRow<M>[] {
  const before = new Map(prior.map(row => [row.meta.country, row.value]))
  const rows: RankRow<M>[] = current.map(row => {
    const p = before.get(row.meta.country) ?? null
    const abs = p == null ? null : row.value - p
    return {
      meta: row.meta,
      value: row.value,
      prior: p,
      abs,
      pct: p == null || p === 0 ? null : abs! / Math.abs(p) * 100,
      percentile: row.percentile,
      score: null
    }
  })
  const pcts = rows.map(r => r.pct).filter((v): v is number => v != null)
  if (pcts.length >= 3) {
    const m = median(pcts)
    const mad = median(pcts.map(v => Math.abs(v - m))) * 1.4826
    rows.forEach(r => {
      r.score = r.pct == null || !mad ? null : (r.pct - m) / mad
    })
  }
  const key: Record<RankMode, (r: RankRow<M>) => number | null> = {
    increase: r => r.abs, decline: r => r.abs == null ? null : -r.abs, unusual: r => r.score == null ? null : Math.abs(r.score),
    level: r => r.value, tight: r => r.percentile == null ? null : -r.percentile,
  }
  return rows.filter(r => key[mode](r) != null).sort((a, b) => key[mode](b)! - key[mode](a)!)
}
