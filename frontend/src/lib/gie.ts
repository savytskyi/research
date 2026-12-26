import type { EnergyPoint, EnergySeries } from '../../shared/types/energy.ts'

export const gieRanges = ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX']
export const isGie = (series: EnergySeries) => ['GIE AGSI', 'GIE ALSI'].includes(series.source)

// Calendar-day alignment avoids shifting March onward in leap years.
// Require all five prior years for each statistic; never fill missing days.
export function gasSeasonal(points: EnergyPoint[], year = new Date().getUTCFullYear()) {
  const lookup = new Map(points.map(p => [p.date, p.value]))
  const rows: Array<{
    date: string;
    current: number | null;
    previous: number | null;
    average: number | null;
    minimum: number | null;
    maximum: number | null
  }> = []
  for (let day = 0; day < 366; day++) {
    const calendar = new Date(Date.UTC(2000, 0, 1 + day)).toISOString().slice(5, 10)
    const historical = Array.from({ length: 5 }, (_, i) => lookup.get(`${year - i - 1}-${calendar}`))
    const complete = historical.every((v): v is number => v != null)
    rows.push({ date: calendar, current: lookup.get(`${year}-${calendar}`) ?? null,
      previous: lookup.get(`${year - 1}-${calendar}`) ?? null,
      average: complete ? historical.reduce((a, b) => a + b, 0) / 5 : null,
      minimum: complete ? Math.min(...historical) : null, maximum: complete ? Math.max(...historical) : null })
  }
  return rows
}
