// Global Country Production Growth on Market Pulse. One source and one definition for every country:
// EIA International Energy Statistics, product 57 / activity 1, "Crude oil including lease condensate", monthly, kb/d,
// served by /api/eia-international?id=monthly_57_1_<ISO3> (checksum-verified, prepared by eia/international_build.py).
// MoM/YoY come prepared by the shared `indicators` (exact prior calendar month/year, never the previous available row);
// this module only checks the definition, lays out calendar-year overlays and selects windows. Nothing is filled.

export const COUNTRIES = [
  { iso3: 'USA', name: 'United States' }, { iso3: 'RUS', name: 'Russia' }, { iso3: 'BRA', name: 'Brazil' },
  { iso3: 'CAN', name: 'Canada' }, { iso3: 'GUY', name: 'Guyana' }, { iso3: 'ARG', name: 'Argentina' },
  { iso3: 'COL', name: 'Colombia' }, { iso3: 'VEN', name: 'Venezuela' }
] as const
export type CountryCode = typeof COUNTRIES[number]['iso3']

export const DEFINITION = { product: 'crude_and_condensate', unit: 'kb/d', frequency: 'monthly', title: 'Crude oil including lease condensate' } as const
export const seriesId = (iso3: string) => `monthly_57_1_${iso3}`
export const OVERLAY_YEARS = 5
export const MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export type IntlMeta = {
  id: string;
  country?: string | null;
  geography?: string;
  product?: string;
  title?: string;
  unit?: string;
  frequency?: string;
  last_numeric_period?: string | null;
  reporting_delay_days?: number | null;
  freshness?: string;
  checked_at?: string;
  sync_status?: string
}
export type IntlPoint = {
  date: string;
  value: number | null;
  yoy?: number | null;
  yoy_pct?: number | null;
  data_flag?: string | null;
  data_flag_description?: string | null
}
export type IntlSeries = { meta: IntlMeta; points: IntlPoint[] }

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

/** Why a served series cannot be shown under the common definition, or null when it matches. */
export function definitionProblem(series: IntlSeries, iso3: string): string | null {
  const m = series.meta
  if (m.id !== seriesId(iso3) || (m.geography && m.geography !== iso3)) return `served ${m.id} for ${iso3}`
  if (m.product !== DEFINITION.product) return `definition ${m.product ?? 'unknown'}, expected ${DEFINITION.product}`
  if (m.unit !== DEFINITION.unit) return `unit ${m.unit ?? 'unknown'}, expected ${DEFINITION.unit}`
  if (m.frequency !== DEFINITION.frequency) return `frequency ${m.frequency ?? 'unknown'}, expected monthly`
  return null
}

/** Numeric months, oldest first. Reported nulls (e.g. Russia before 1992) stay out; they are not zero. */
export function reported(points: IntlPoint[]) {
  return points.filter(p => finite(p.value)).map(p => ({ ...p, date: p.date.slice(0, 7), value: p.value as number }))
    .sort((a, b) => a.date.localeCompare(b.date))
}

/** The latest calendar year with an observation and the `n − 1` years before it, newest first. */
export function overlayYears(points: IntlPoint[], n = OVERLAY_YEARS) {
  const last = reported(points).at(-1)
  if (!last) return []
  const year = Number(last.date.slice(0, 4))
  return Array.from({ length: n }, (_, i) => year - i)
}

/** Twelve rows (Jan–Dec), one key per year; a month the year does not report is null so its line breaks. */
export function seasonalRows(points: IntlPoint[], years: number[]) {
  const byMonth = new Map(reported(points).map(p => [p.date, p.value]))
  return MONTH_LABELS.map((label, i) => {
    const row: Record<string, number | string | null> = { month: label }
    for (const y of years) row[String(y)] = byMonth.get(`${y}-${String(i + 1).padStart(2, '0')}`) ?? null
    return row
  })
}

/** Published year-ago change per month from `startMonth`; a month without a base keeps a null so bars leave a hole. */
export function yoyRows(points: IntlPoint[], startMonth: string) {
  return reported(points).filter(p => p.date >= startMonth).map(p => ({
    month: p.date, kbd: finite(p.yoy) ? p.yoy : null, pct: finite(p.yoy_pct) ? p.yoy_pct : null, value: p.value
  }))
}

/** The newest month every loaded country reports, so the headline growth figures compare like with like. */
export function commonMonth(series: IntlSeries[]) {
  if (!series.length) return null
  const sets = series.map(s => new Set(reported(s.points).map(p => p.date)))
  const candidates = [...sets[0]].sort().reverse()
  return candidates.find(m => sets.every(set => set.has(m))) ?? null
}

/** Level and published year-ago change of one month. */
export function monthReading(points: IntlPoint[], month: string | null) {
  const p = month ? reported(points).find(r => r.date === month) : undefined
  return p ? { month: p.date, value: p.value, yoy: finite(p.yoy) ? p.yoy : null, yoyPct: finite(p.yoy_pct) ? p.yoy_pct : null } : null
}

/** First month of a window of `years` ending at `endMonth` (YYYY-MM), inclusive. */
export function windowStartMonth(endMonth: string, years: number) {
  const y = Number(endMonth.slice(0, 4)), m = Number(endMonth.slice(5, 7))
  const index = y * 12 + (m - 1) - years * 12 + 1
  return `${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, '0')}`
}
