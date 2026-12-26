import type { ProductionPoint } from '../../shared/types/officialProduction'

export function commonGrowthPeriod(rows: { country: string; period: string; growth_kbd: number | null }[], countries = ['CA', 'BR', 'NO']): string | null {
  const months = [...new Set(rows.map(r => r.period))].sort()
  return months.filter(month => countries.every(country => rows.some(r => r.country === country && r.period === month && r.growth_kbd != null))).at(-1) || null
}

/** Materialize absent calendar months so charts cannot connect across missing returns. */
export function productionChartPoints(points: ProductionPoint[], cutoff = '') {
  const selected = points.filter(p => p.period >= cutoff)
  if (!selected.length) return []
  const lookup = new Map(selected.map(p => [p.period, p]))
  const result: (Partial<ProductionPoint> & { date: string })[] = []
  let month = selected[0].period
  const last = selected.at(-1)!.period
  while (month <= last) {
    const point = lookup.get(month)
    result.push(point ? {
      ...point,
      date: `${month}-01`
    } : {
      date: `${month}-01`,
      value: null,
      mom: null,
      yoy: null,
      mom_pct: null,
      yoy_pct: null,
      ma3: null,
      ma12: null
    })
    const [year, m] = month.split('-').map(Number)
    month = m === 12 ? `${year + 1}-01` : `${year}-${String(m + 1).padStart(2, '0')}`
  }
  return result
}
