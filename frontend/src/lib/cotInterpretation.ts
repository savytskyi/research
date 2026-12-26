import { adjacentCotReports } from '../../shared/lib/cotChanges.ts'
import { netPositionText } from '../../shared/lib/positioningTerms.ts'
import type { TimePoint } from '../../shared/types/data'
import { priceAt } from './specPositioning.ts'

// Both series are daily EIA spot prices. Use the Risk Intelligence positioning lag
// (config/risk_intel.json), in calendar days, including the boundary.
export const COT_SPOT_MAX_LAG_DAYS = 3

export function matchCotPrices<T extends TimePoint>(reports: T[], quotes: TimePoint[]) {
  return reports.map(report => {
    const match = priceAt(quotes, report.date, COT_SPOT_MAX_LAG_DAYS)
    return { ...report, price: match?.price ?? null, priceDate: match?.date ?? null }
  })
}

function change(start: TimePoint, end: TimePoint, key: 'price' | 'managedNet') {
  const first = start[key]
  const last = end[key]
  if (typeof first !== 'number' || typeof last !== 'number') return null
  const difference = last - first
  return Number.isFinite(difference) ? difference : null
}

export function cotPriceObservation(points: TimePoint[]) {
  const reports = points.slice(-5)
  if (reports.length < 5) return 'Price and positioning comparison unavailable. Five reports are needed'

  if (reports.some((report, index) => index > 0 && !adjacentCotReports(reports[index - 1].date, report.date))) {
    return 'Price and positioning comparison unavailable. Five consecutive reports are needed'
  }

  const start = reports[0]
  const end = reports[4]
  const price = start.priceDate && end.priceDate && start.priceDate !== end.priceDate
    ? change(start, end, 'price')
    : null
  const net = change(start, end, 'managedNet')
  if (price == null || net == null) {
    return 'Price and positioning comparison unavailable. A price or managed-money net endpoint is missing'
  }
  if (price === 0 && net === 0) return 'Price and managed-money net were both flat between the first and last reports'
  if (price === 0) return 'Price was flat between the first and last reports'
  if (net === 0) return 'Managed-money net was flat between the first and last reports'
  if (price > 0 && net < 0) return 'Price rose while managed-money net fell'
  if (price < 0 && net > 0) return 'Price fell while managed-money net rose'
  return 'Price and positioning moved in the same direction between the first and last reports'
}

export function commercialPositionObservation(net: number | null, shortChange: number | null, unit: string, changeTitle = 'Weekly change'): string {
  const position = netPositionText(net, unit)
  if (shortChange == null) return `${position}. ${changeTitle} in reported commercial shorts is unavailable.`
  const direction = shortChange > 0 ? 'increased' : shortChange < 0 ? 'decreased' : 'were unchanged'
  return `${position}. Reported commercial shorts ${direction} from the previous report.`
}
