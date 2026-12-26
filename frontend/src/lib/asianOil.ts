import type { AsianPoint } from '../../shared/types/asianOil'

export function asianMeasure(mode: string, metric?: string): string {
  if (mode === 'seasonal_deviation' && metric !== 'stocks') return 'value'
  if (metric === 'utilization' && ['mom_pct', 'yoy_pct'].includes(mode)) return 'utilization_change_pp'
  if (mode === 'utilization_change_pp' && metric !== 'utilization') return 'value'
  return mode
}

export function asianChartPoints(points: AsianPoint[], frequency: 'monthly' | 'weekly' | 'annual' = 'monthly') {
  const byPeriod = new Map(points.map(p => [p.period, p]))
  const periods = [...byPeriod.keys()].sort()
  if (!periods.length) return []
  const result = []
  let period = periods[0]
  while (period <= periods.at(-1)!) {
    const p = byPeriod.get(period)
    result.push({
      date: frequency === 'weekly' ? period : frequency === 'annual' ? `${period}-01-01` : `${period}-01`,
      value: p?.value ?? null,
      mom: p?.mom ?? null,
      yoy: p?.yoy ?? null,
      mom_pct: p?.mom_pct ?? null,
      yoy_pct: p?.yoy_pct ?? null,
      utilization_change_pp: p?.utilization_change_pp ?? null,
      ma3: p?.ma3 ?? null,
      ma12: p?.ma12 ?? null,
      seasonal_deviation: p?.seasonal_deviation ?? null
    })
    if (frequency === 'weekly') {
      const next = new Date(`${period}T00:00:00Z`)
      next.setUTCDate(next.getUTCDate() + 7)
      period = next.toISOString().slice(0, 10)
    } else if (frequency === 'annual') period = String(Number(period) + 1)
    else {
    const [year, month] = period.split('-').map(Number)
    period = month === 12 ? `${year + 1}-01` : `${year}-${String(month + 1).padStart(2, '0')}`
    }
  }
  return result
}
