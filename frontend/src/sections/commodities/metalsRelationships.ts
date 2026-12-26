import { percentile } from '@savytskyi/charts/core/statistics'
import type { TimePoint } from '../../../shared/types/data.ts'

type Pair = { date: string; metal: number | null; driver: number | null }
type Change = { x: number; y: number }

export function monthlyComparison(metal: TimePoint[], driver: TimePoint[]): Pair[] {
  const values = new Map(driver.map(point => [point.date, point.value ?? null]))
  const first = driver.find(point => point.value != null)?.date
  const last = driver.filter(point => point.value != null).at(-1)?.date
  if (!first || !last) return []
  const months = new Map(metal.map(point => [point.date, point.value ?? null]))
  const begin = metal[0]?.date
  const end = metal.at(-1)?.date
  if (!begin || !end) return []
  const date = new Date(first > begin ? first : begin)
  const through = last < end ? last : end
  const rows: Pair[] = []
  for (let month = date.toISOString().slice(0, 10); month <= through; month = date.toISOString().slice(0, 10)) {
    rows.push({ date: month, metal: months.get(month) ?? null, driver: values.get(month) ?? null })
    date.setUTCMonth(date.getUTCMonth() + 1)
  }
  return rows
}

function pearson(changes: Change[]) {
  const n = changes.length
  const meanX = changes.reduce((sum, { x }) => sum + x, 0) / n
  const meanY = changes.reduce((sum, { y }) => sum + y, 0) / n
  let xx = 0, yy = 0, xy = 0
  for (const { x, y } of changes) {
    xx += (x - meanX) ** 2
    yy += (y - meanY) ** 2
    xy += (x - meanX) * (y - meanY)
  }
  return xx > 0 && yy > 0 ? Math.max(-1, Math.min(1, xy / Math.sqrt(xx * yy))) : null
}

export function rollingCorrelation(rows: Pair[], window: number, relativeDriver: boolean): TimePoint[] {
  const recent: Change[] = []
  return rows.map(({ date, metal, driver }, i) => {
    const prev = rows[i - 1]
    if (!prev || metal == null || prev.metal == null || metal <= 0 || prev.metal <= 0
      || driver == null || prev.driver == null || (relativeDriver && (driver <= 0 || prev.driver <= 0))) {
      recent.length = 0
      return { date, value: null }
    }

    recent.push({ x: relativeDriver ? driver / prev.driver - 1 : driver - prev.driver, y: metal / prev.metal - 1 })
    if (recent.length > window) recent.shift()
    return { date, value: recent.length === window ? pearson(recent) : null }
  })
}

export function ratioDistribution(rows: Pair[]) {
  const history = rows.map(({ date, metal, driver }) => ({
    date, value: metal != null && driver != null && metal > 0 && driver > 0 ? metal / driver : null
  }))
  const values = history.flatMap(({ value }) => value == null ? [] : [value])
  const latest = history.filter(({ value }) => value != null).at(-1)
  if (latest?.value == null) return { history, latest: null, count: 0, rank: null, bands: [] }
  const last = latest.value
  return {
    history, latest, count: values.length,
    rank: (values.filter(value => value < last).length + 0.5 * values.filter(value => value === last).length) / values.length * 100,
    bands: [10, 50, 90].map(p => ({ p, value: percentile(values, p) }))
  }
}
