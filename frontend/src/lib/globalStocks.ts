import { monthRange, shiftPeriod } from '../../shared/lib/globalTrade.ts'
import type { GlobalStockRow, GlobalStocks } from '../../shared/types/inventoryIntel.ts'
import { AVERAGE_COLOR, BIG_FOUR_COLORS } from './usInventoryDetail.ts'
import { monthLabel } from '../../shared/lib/format.ts'

// Presentation helpers for the world stock change section on /inventories. Every value comes from
// /api/inventory-intel/global_stocks (inventory_intel/global_stocks.py); this file only selects, accumulates and formats.

/** Observed components use the validated palette; the unobserved residual is neutral grey so it never reads as data. */
export const STOCK_COLORS = {
  us_commercial: BIG_FOUR_COLORS[0],
  us_spr: BIG_FOUR_COLORS[4],
  other_oecd: BIG_FOUR_COLORS[2],
  residual: '#64748b',
  world: AVERAGE_COLOR,
  observed: BIG_FOUR_COLORS[1],
} as const

export const STOCK_LABELS = {
  us_commercial: 'US commercial',
  us_spr: 'US SPR',
  other_oecd: 'Other OECD commercial',
  residual: 'Unobserved residual',
  world: 'World implied stock change',
  observed: 'Observed OECD total',
} as const

export const RANGES = { '3y': 36, '5y': 60, all: Infinity } as const
export type Range = keyof typeof RANGES

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const shortMonth = (period: string) => `${MONTHS[Number(period.slice(5, 7)) - 1]} ${period.slice(2, 4)}`

/** Signed million barrels with a true minus sign; zero after rounding is unsigned. */
export function formatSigned(v: number | null | undefined, digits = 0) {
  if (v == null || !Number.isFinite(v)) return '—'
  const text = Math.abs(v).toFixed(digits)
  if (Number(text) === 0) return text
  return `${v > 0 ? '+' : '−'}${text}`
}

export type ChartRow = {
  period: string
  label: string
  forecast: boolean
} & GlobalStockRow['mb']

const MISSING_STOCK_CHANGE: GlobalStockRow['mb'] = {
  us_commercial: null, us_spr: null, other_oecd: null, residual: null, world: null, observed: null,
}

/** Monthly changes for a calendar range, with blank values for missing months. */
export function chartRows(data: Pick<GlobalStocks, 'history' | 'forecast'>, range: Range, withForecast: boolean): ChartRow[] {
  const rows = withForecast ? [...data.history, ...data.forecast] : data.history
  if (rows.length === 0) return []

  const n = RANGES[range]
  const first = rows[0].period
  const lastHistory = data.history.at(-1)?.period
  const rangeStart = Number.isFinite(n) && lastHistory ? shiftPeriod(lastHistory, 1 - n) : first
  const start = rangeStart > first ? rangeStart : first
  const byPeriod = new Map(rows.map(row => [row.period, row]))
  return monthRange(start, rows.at(-1)!.period).map(period => {
    const row = byPeriod.get(period)
    const forecast = row?.status === 'estimate_forecast'
    const mb = row?.mb ?? MISSING_STOCK_CHANGE
    return { period, label: shortMonth(period), forecast, ...mb, observed: forecast ? null : mb.observed }
  })
}

export type CumulativeRow = Pick<ChartRow, 'period' | 'label' | 'forecast' | 'world' | 'observed' | 'residual'>

function accumulate(total: number | null, change: number | null) {
  return total === null || change === null ? null : total + change
}

function roundVolume(value: number | null) {
  return value === null ? null : Math.round(value * 10) / 10
}

/** Running totals from the start of the displayed range require every intervening month. */
export function cumulativeRows(rows: ChartRow[]): CumulativeRow[] {
  let world: number | null = 0
  let observed: number | null = 0
  let residual: number | null = 0
  return rows.map(({ period, label, forecast, ...mb }) => {
    world = accumulate(world, mb.world)
    observed = accumulate(observed, mb.observed)
    residual = accumulate(residual, mb.residual)
    return { period, label, forecast, world: roundVolume(world), observed: roundVolume(observed), residual: roundVolume(residual) }
  })
}

/** Start of the cumulative baseline: the end of the month before the first row. */
export function baselineLabel(rows: ChartRow[]) {
  return rows.length ? `end ${monthLabel(shiftPeriod(rows[0].period, -1))}` : null
}
