import type { JodiVintagePoint } from '../../shared/types/inventoryIntel.ts'
import type { GlobalBalanceMonth, SteoReleasePoint } from '../../shared/types/marketPulse.ts'
import { addMonths } from '../../shared/lib/globalBalance.ts'
import { rangeStart, type StructureRow } from './wtiStructure.ts'

// Physical Market Confirmation chart: WTI price, CL1 − CL2, the STEO implied global balance and the JODI fixed-basket
// crude stock change on one date axis. Inputs are the already-prepared Market Pulse datasets (wtiStructure rows,
// globalBalance months, the jodi_basket totals); this module only places them on shared rows.
//  - Daily rows are the structure rows unchanged; nothing is filled.
//  - A monthly observation sits on exactly one row (its marker): the first session on or after the 15th of its month,
//    else the month's last session, else an inserted empty row on the 15th. It is never spread over the month's days.
//  - Months in the window without an observation are listed as missing and shown as gaps.
// Two views share the daily rows (confirmationView picks one; 'known' is the default so the panel opens point-in-time):
//  - 'reference' (confirmationRows): monthly values sit in the month they describe, which is earlier than anyone knew them,
//    and come from the newest STEO release and today's revised JODI basket. Descriptive only; never the default.
//  - 'known' (knownRows): only values with a recorded public release date, each on the first session on or after it.
//    STEO releases qualify (EIA archive date per release). JODI qualifies only as verified vintages (jodi/vintages.py):
//    the basket rebuilt from one captured set of annual files, on the first session after those files were proven
//    public. JODI's annual files carry no per-observation dates and are revised, so today's basket never enters this
//    view and nothing before the first captured vintage is shown.

export const CONFIRMATION_RANGES = [6, 12, 24] as const
export type ConfirmationRange = typeof CONFIRMATION_RANGES[number]
export const DEFAULT_CONFIRMATION_RANGE: ConfirmationRange = 12

export const CONFIRMATION_MODES = ['reference', 'known'] as const
export type ConfirmationMode = typeof CONFIRMATION_MODES[number]
export const DEFAULT_CONFIRMATION_MODE: ConfirmationMode = 'known'

/** Month-on-month change of the fixed-basket closing stocks, million bbl. Only consecutive months are differenced. */
export type StockChange = { period: string; change: number; value: number; previous: number }

export function stockChanges(totals: Array<{ period: string; value: number }>): StockChange[] {
  const sorted = [...totals].sort((a, b) => a.period.localeCompare(b.period))
  return sorted.flatMap((t, i) => {
    const prev = sorted[i - 1]
    return prev && addMonths(prev.period, 1) === t.period ? [{ period: t.period, change: t.value - prev.value, value: t.value, previous: prev.value }] : []
  })
}

export type ConfirmationRow = StructureRow & {
  /** Calendar month of the row; tooltips read that month's observation from it. */
  month: string
  /** An inserted marker row with no daily observation. */
  inserted: boolean
  /** Implied balance (mb/d) on its marker row only, split by STEO status so the two can be styled apart. */
  balanceHistorical: number | null
  balanceForecast: number | null
  /** Basket crude stock change (million bbl) on its marker row only. */
  stockChange: number | null
  /** 'known' view only: the STEO release first public on this row (balanceHistorical holds its value). */
  release: SteoReleasePoint | null
  /** 'known' view only: the JODI vintage first proven public before this row (stockChange holds its change). */
  stockVintage: JodiVintagePoint | null
}

export type MonthGap = { period: string; x1: string; x2: string }

export type Confirmation = {
  start: string | null; end: string | null; rows: ConfirmationRow[]
  balance: Map<string, GlobalBalanceMonth>; stocks: Map<string, StockChange>
  /** Window months with no published observation, with the rows they span for shading. */
  balanceGaps: MonthGap[]; stockGaps: MonthGap[]
}

const emptyRow = (date: string): StructureRow => ({ date, spot: null, cl1: null, cl1Contract: null, archivalSpread: null, listedSpread: null,
  legs: null, roll: false, missing: 'no_observation' })

/** Aligns `months` calendar months of daily rows ending at `end` (default: last daily row) with the monthly series. */
export function confirmationRows(daily: StructureRow[], balanceMonths: GlobalBalanceMonth[], changes: StockChange[], months: number,
  end = daily.at(-1)?.date): Confirmation {
  const balance = new Map(balanceMonths.map(m => [m.period, m])), stocks = new Map(changes.map(c => [c.period, c]))
  if (!end) return { start: null, end: null, rows: [], balance, stocks, balanceGaps: [], stockGaps: [] }
  const start = rangeStart(end, months)
  const rows = daily.filter(r => r.date > start && r.date <= end).map(r => ({ ...r, inserted: false }))
  const periods: string[] = []
  for (let p = start.slice(0, 7); p <= end.slice(0, 7); p = addMonths(p, 1)) periods.push(p)
  for (const period of periods) {
    const inMonth = rows.filter(r => r.date.startsWith(period))
    if (inMonth.length) continue
    const mid = `${period}-15`
    if ((balance.has(period) || stocks.has(period)) && mid > start && mid <= end) rows.push({ ...emptyRow(mid), inserted: true })
  }
  rows.sort((a, b) => a.date.localeCompare(b.date))
  const marker = new Map<string, string>()
  for (const period of periods) {
    const inMonth = rows.filter(r => r.date.startsWith(period))
    const at = inMonth.find(r => r.date >= `${period}-15`) ?? inMonth.at(-1)
    if (at) marker.set(period, at.date)
  }
  const out: ConfirmationRow[] = rows.map(r => {
    const month = r.date.slice(0, 7), here = marker.get(month) === r.date
    const b = here ? balance.get(month) : undefined, s = here ? stocks.get(month) : undefined
    return { ...r, month, balanceHistorical: b?.status === 'historical' ? b.balance : null,
      balanceForecast: b && b.status !== 'historical' ? b.balance : null, stockChange: s?.change ?? null, release: null, stockVintage: null }
  })
  const gaps = (has: (period: string) => boolean) => periods.flatMap(period => {
    const inMonth = out.filter(r => r.month === period)
    return !has(period) && inMonth.length ? [{ period, x1: inMonth[0].date, x2: inMonth.at(-1)!.date }] : []
  })
  return { start, end, rows: out, balance, stocks, balanceGaps: gaps(p => balance.has(p)), stockGaps: gaps(p => stocks.has(p)) }
}

export type KnownConfirmation = {
  start: string | null; end: string | null; rows: ConfirmationRow[]
  /** Releases plotted in the window, oldest first. */
  releases: SteoReleasePoint[]
  /** Releases in the input without a recorded release date; never plotted. */
  undated: SteoReleasePoint[]
  /** Verified JODI vintages plotted in the window, oldest first. */
  vintages: JodiVintagePoint[]
}

/**
 * The 'known' view: each STEO release's point sits on the first session on or after its release date, and each verified
 * JODI vintage on the first session on or after its `available` date (the day after its files were proven public); with
 * no such session an empty row is inserted on that date. No value appears before it was public. Points after `end` are
 * omitted, undated STEO releases are listed and not plotted, and nothing carries forward between releases or vintages.
 */
export function knownRows(daily: StructureRow[], releases: SteoReleasePoint[], months: number, end = daily.at(-1)?.date,
  jodi: JodiVintagePoint[] = []): KnownConfirmation {
  const undated = releases.filter(r => !r.released)
  if (!end) return { start: null, end: null, rows: [], releases: [], undated, vintages: [] }
  const start = rangeStart(end, months)
  const inWindow = (date: string) => date > start && date <= end
  const shown = releases.filter((r): r is SteoReleasePoint & { released: string } => !!r.released && inWindow(r.released))
    .sort((a, b) => a.released.localeCompare(b.released))
  const vintages = jodi.filter(v => v.status === 'verified' && inWindow(v.available)).sort((a, b) => a.available.localeCompare(b.available))
  const blank = { balanceHistorical: null, balanceForecast: null, stockChange: null, release: null, stockVintage: null }
  const rows: ConfirmationRow[] = daily.filter(r => inWindow(r.date)).map(r => ({ ...r, inserted: false, month: r.date.slice(0, 7), ...blank }))
  // A session already holding an earlier point of the same series gets an inserted row instead, so neither value moves.
  const place = (date: string, taken: (row: ConfirmationRow) => boolean) => {
    const first = rows.find(r => r.date >= date)
    if (first && !taken(first)) return first
    const row: ConfirmationRow = { ...emptyRow(date), inserted: true, month: date.slice(0, 7), ...blank }
    rows.push(row)
    rows.sort((a, b) => a.date.localeCompare(b.date))
    return row
  }
  for (const release of shown) {
    const row = place(release.released, r => r.release != null)
    row.release = release
    row.balanceHistorical = release.balance
  }
  for (const vintage of vintages) {
    const row = place(vintage.available, r => r.stockVintage != null)
    row.stockVintage = vintage
    row.stockChange = vintage.change
  }
  return { start, end, rows, releases: shown, undated, vintages }
}

/** Rows and gap shading for one alignment mode; the reference and known alignments are both returned for captions. */
export function confirmationView(mode: ConfirmationMode, daily: StructureRow[],
  balance: { months: GlobalBalanceMonth[]; releases?: SteoReleasePoint[] } | null, changes: StockChange[], months: number,
  jodi: JodiVintagePoint[] = []) {
  const reference = confirmationRows(daily, balance?.months ?? [], changes, months)
  const known = knownRows(daily, balance?.releases ?? [], months, undefined, jodi)
  const asKnown = mode === 'known'
  return { reference, known, rows: asKnown ? known.rows : reference.rows,
    balanceGaps: asKnown ? [] : reference.balanceGaps, stockGaps: asKnown ? [] : reference.stockGaps }
}
