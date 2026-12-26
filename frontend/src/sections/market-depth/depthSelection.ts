export type DateRange = { from: string; through: string }
export type SavedRange = DateRange | 'all' | 'latest'
export type PriceOverlay = 'last' | 'midpoint' | 'quotes' | 'none'
export const depthTimeZones = ['UTC', 'America/Chicago', 'America/New_York', 'Europe/Ljubljana', 'local'] as const
export type DepthTimeZone = typeof depthTimeZones[number]

export type Preferences = {
  timeZone?: DepthTimeZone
  overlays?: Partial<Record<string, PriceOverlay>>
  source?: string
  instrument?: string
  contract?: string
  crypto?: string
  ranges?: Record<string, SavedRange>
}

export const defaultInstrument = 'CME:ES'
export const instrumentKey = (item: { exchange: string; root: string }) => `${item.exchange}:${item.root}`

export function validDate(value: string) {
  const ms = Date.parse(`${value}T00:00:00Z`)
  return /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(ms) &&
    new Date(ms).toISOString().slice(0, 10) === value
}

export function shiftDate(value: string, days: number) {
  return new Date(Date.parse(`${value}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10)
}

export function rangeLength(range: DateRange) {
  return (Date.parse(range.through) - Date.parse(range.from)) / 86_400_000 + 1
}

type ContractDates = { earliest_date: string; latest_date: string | null; from_date: string; through: string }

/** A contract opens on all of its history. A saved range applies only where the contract has data. */
export function contractRange(contract: ContractDates, saved: SavedRange | undefined, allowAll = true): DateRange & { all: boolean } {
  const latest = { from: contract.from_date, through: contract.through, all: false }
  if (!contract.latest_date || saved === 'latest') return latest
  if (saved && saved !== 'all' && saved.from <= contract.latest_date && saved.through >= contract.earliest_date) {
    return { ...saved, all: false }
  }
  return allowAll ? { from: contract.earliest_date, through: contract.latest_date, all: true } : latest
}

export type CoverageDay = {
  session_date: string; session_status: string; coverage_pct: number | null
  first_recorded_ns: string | null; last_recorded_ns?: string | null
}
export type DateState = 'complete' | 'partial' | 'quarantined' | 'indexing' | 'closed' | 'expired' | 'missing'

export function dateState(date: string, day: CoverageDay | undefined, closed: Set<string>, lastTradingDate?: string | null): DateState {
  if (day?.session_status === 'quarantined') return 'quarantined'
  if (day?.first_recorded_ns != null) return day.coverage_pct != null && day.coverage_pct < 100 ? 'partial' : 'complete'
  if (day?.session_status === 'indexing') return 'indexing'
  if (lastTradingDate && date > lastTradingDate) return 'expired'
  return closed.has(date) ? 'closed' : 'missing'
}
