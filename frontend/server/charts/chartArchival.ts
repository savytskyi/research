/**
 * Archival futures rank curves (/api/charts/archival-curve?product=wti|rbob|ulsd), the dashboard's source for
 * Platform's "archival futures rank" visualization.
 *
 * Inputs (read-only): data/clean/eia/pricing_<product>_m1..m4.csv, EIA's daily NYMEX futures price series by contract
 * rank (WTI Cushing RCLC1–4; RBOB and ULSD contracts 1–4), collected by the EIA pricing collector. EIA discontinued
 * these series (WTI ends 2024-04-05), so the curves are historical.
 *
 * What a point is: EIA's published daily futures price for contract rank N (1 = the prompt contract) on that date.
 * The dated contract, its delivery month and the roll dates are not in the data: M1 on two dates can be different
 * contracts. Snapshots: the latest date with any rank, and the latest dates on or before 7, 30 and 365 days earlier.
 * A rank without a value on a snapshot date is a gap.
 */
import { readDatasetTexts } from '../storage/datasets.ts'
import { resolve } from 'node:path'

export const ARCHIVAL_PRODUCTS: Record<string, { name: string; unit: string }> = {
  wti: { name: 'WTI (EIA archival, Cushing)', unit: 'USD/barrel' },
  rbob: { name: 'RBOB gasoline (EIA archival, NY Harbor)', unit: 'USD/gallon' },
  ulsd: { name: 'ULSD (EIA archival, NY Harbor)', unit: 'USD/gallon' },
}

export const RANKS = ['M1', 'M2', 'M3', 'M4'] as const

export interface ArchivalCurveResponse {
  product: string; name: string; unit: string
  /** Category keys in rank order. */
  months: string[]
  basis: 'rank'
  snapshots: Array<{ id: 'latest' | 'week' | 'month' | 'year'; label: string; session: string; points: Array<{ month: string; close: number; volume: null }> }>
  notes: string[]
  error: string | null
}

/** period → value from an EIA clean CSV (period,series,series-description,value,units,first_seen_at; quoted fields). */
export function parseEiaCsv(text: string): Map<string, number> {
  const out = new Map<string, number>()
  const lines = text.split(/\r?\n/)
  const header = splitCsvLine(lines[0] ?? '')
  const iPeriod = header.indexOf('period'), iValue = header.indexOf('value')
  if (iPeriod < 0 || iValue < 0) throw new Error('Unexpected EIA CSV header')
  for (let i = 1; i < lines.length; i++) {
    if (!lines[i]) continue
    const f = splitCsvLine(lines[i])
    const period = f[iPeriod], value = Number(f[iValue])
    if (/^\d{4}-\d{2}-\d{2}$/.test(period ?? '') && f[iValue] !== '' && Number.isFinite(value)) out.set(period!, value)
  }
  return out
}

function splitCsvLine(line: string): string[] {
  const out: string[] = []
  let field = '', quoted = false
  for (let i = 0; i < line.length; i++) {
    const c = line[i]
    if (quoted) {
      if (c === '"' && line[i + 1] === '"') {
        field += '"'
        i++
      }
      else if (c === '"') quoted = false
      else field += c
    } else if (c === '"') quoted = true
    else if (c === ',') {
      out.push(field)
      field = ''
    }
    else field += c
  }
  out.push(field)
  return out
}

const minusDays = (date: string, days: number) => new Date(Date.parse(`${date}T00:00:00Z`) - days * 86_400_000).toISOString().slice(0, 10)

/** Snapshots from the rank series (index = rank − 1). Pure; unit-tested. */
export function archivalSnapshots(ranks: Array<Map<string, number>>): Pick<ArchivalCurveResponse, 'months' | 'snapshots' | 'notes'> {
  const dates = [...new Set(ranks.flatMap(r => [...r.keys()]))].sort()
  const latest = dates.at(-1)
  if (!latest) return { months: [...RANKS], snapshots: [], notes: ['No archival observations.'] }
  const atOrBefore = (date: string) => {
    let lo = 0, hi = dates.length - 1, found: string | undefined
    while (lo <= hi) {
      const mid = (lo + hi) >> 1
      if (dates[mid] <= date) {
        found = dates[mid]
        lo = mid + 1
      } else hi = mid - 1
    }
    return found
  }
  const picks: Array<[ArchivalCurveResponse['snapshots'][number]['id'], string, string | undefined]> = [
    ['latest', 'latest', latest], ['week', '1 week earlier', atOrBefore(minusDays(latest, 7))],
    ['month', '1 month earlier', atOrBefore(minusDays(latest, 30))], ['year', '1 year earlier', atOrBefore(minusDays(latest, 365))],
  ]
  const snapshots = picks.flatMap(([id, label, date]) => {
    if (!date) return []
    const points = ranks.flatMap((r, i) => (r.has(date) ? [{ month: RANKS[i], close: r.get(date)!, volume: null }] : []))
    return points.length ? [{ id, label: `${date} (${label})`, session: date, points }] : []
  })
  const notes = [
    'EIA archival futures prices by contract rank (M1 = prompt). Dated contracts, delivery months and roll dates are not in the data.',
    `Historical: the series end on ${latest} (discontinued by EIA).`,
  ]
  const short = snapshots.filter(s => s.points.length < ranks.length)
  if (short.length) notes.push(`Ranks without a value are gaps: ${short.map(s => `${s.session} has ${s.points.length} of ${ranks.length}`).join('; ')}.`)
  return { months: [...RANKS], snapshots, notes }
}

export async function loadArchivalCurve(root: string, product: string): Promise<ArchivalCurveResponse> {
  const p = ARCHIVAL_PRODUCTS[product]
  const base = { product, name: p?.name ?? product, unit: p?.unit ?? 'USD/barrel', months: [...RANKS], basis: 'rank' as const, snapshots: [], notes: [] }
  if (!p) return { ...base, error: `Unknown archival product ${product}` }
  try {
    // data/clean/** are datasets stored in DuckDB (storage/paths.py); no CSV file exists at these paths.
    const paths = RANKS.map((_, i) => resolve(root, `data/clean/eia/pricing_${product}_m${i + 1}.csv`))
    const texts = await readDatasetTexts(root, paths)
    const missing = paths.filter(path => texts[path] == null)
    if (missing.length === paths.length) return { ...base, notes: ['No EIA archival futures prices are stored yet.'], error: null }
    const ranks = paths.map(path => (texts[path] == null ? new Map<string, number>() : parseEiaCsv(texts[path]!)))
    const result = archivalSnapshots(ranks)
    if (missing.length) result.notes.push(`Not stored: ${missing.map(path => path.split('/').at(-1)).join(', ')}.`)
    return { ...base, ...result, error: null }
  } catch (err) {
    return { ...base, error: `Archival curve unavailable: ${err instanceof Error ? err.message : String(err)}` }
  }
}
