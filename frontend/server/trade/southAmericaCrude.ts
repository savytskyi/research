import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { datasetStamp, readDatasetTextOrNull } from '../storage/datasets.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { indexJodiFlow } from './globalTrade.ts'
import type { MonthSeries } from '../../shared/lib/globalTrade.ts'
import {
  ALL_MEMBERS, buildRows, COMTRADE_EXCLUDED, SOURCE_LABELS, summarize, type ComtradeExport
} from '../../shared/lib/southAmericaCrude.ts'
import type { SouthAmericaCrudeExports, SouthAmericaCrudeInput } from '../../shared/types/southAmericaCrude.ts'

// South American crude oil exports: an adapter over stored data, no collector.
// JODI crude exports (data/clean/jodi/crude_exports_kbd.csv, jodi/11_crude_exports.py) and the UN Comtrade reporter
// snapshots (data/clean/comtrade/<ISO2>.json, comtrade/sync.py). Source tiers and conversions: src/lib/southAmericaCrude.ts.

const JODI_FILE = ['data', 'clean', 'jodi', 'crude_exports_kbd.csv']
const COMTRADE_DIR = ['data', 'clean', 'comtrade']
const HS_CRUDE = '270900'
/** Comtrade quantity unit codes that are volumes (12 = m³, 19 = barrels). */
const VOLUME_UNITS: Record<number, 'm3' | 'bbl'> = { 12: 'm3', 19: 'bbl' }

type ComtradeRow = Record<string, unknown>
type Snapshot = { periods?: Record<string, { rows?: ComtradeRow[] }> }

const finite = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null

/**
 * The reporter's exports to World for HS 270900 (all customs procedures, all modes of transport), one record per
 * period. A period whose rows conflict, or that has no such row, yields nothing for that period.
 */
export function comtradeExports(snapshot: Snapshot): Map<string, ComtradeExport> {
  const out = new Map<string, ComtradeExport>()
  for (const [period, partition] of Object.entries(snapshot.periods ?? {})) {
    if (!/^\d{6}$/.test(period)) continue
    const rows = (partition.rows ?? []).filter(r => r.flowCode === 'X' && String(r.partnerCode) === '0' && String(r.partner2Code ?? '0') === '0'
      && String(r.cmdCode) === HS_CRUDE && (r.customsCode ?? 'C00') === 'C00' && String(r.motCode ?? '0') === '0')
    const distinct = new Set(rows.map(r => JSON.stringify(r)))
    if (distinct.size !== 1) continue
    const row = rows[0]
    let volume: ComtradeExport['volume'] = null
    for (const [value, code] of [[row.qty, row.qtyUnitCode], [row.altQty, row.altQtyUnitCode]] as const) {
      const unit = VOLUME_UNITS[Number(code)]
      const amount = finite(value)
      if (unit && amount != null && !volume) volume = { value: amount, unit }
    }
    const kg = finite(row.netWgt)
    // A zero volume beside a positive weight is an unfilled volume field, not zero exports.
    if (volume?.value === 0 && kg != null && kg > 0) volume = null
    out.set(`${period.slice(0, 4)}-${period.slice(4)}`, { volume, tonnes: kg == null ? null : kg / 1000 })
  }
  return out
}

let cache: { stamp: string; result: SouthAmericaCrudeExports } | null = null

export async function loadSouthAmericaCrude(root: string): Promise<SouthAmericaCrudeExports> {
  const jodiPath = JODI_FILE.join('/')
  const comtradeCountries = ALL_MEMBERS.filter(iso2 => !(iso2 in COMTRADE_EXCLUDED))
  const comtradePaths = comtradeCountries.map(iso2 => resolve(root, ...COMTRADE_DIR, `${iso2}.json`))
  // The JODI dataset is stored in DuckDB (server/datasets.ts): its stamp starts with its database's commit marker, whose
  // mtime is reported as the input's modification time.
  const stamps = await Promise.all([datasetStamp(root, jodiPath), ...comtradePaths.map(fileStamp)])
  const stamp = stamps.join('|')
  if (cache?.stamp === stamp) return cache.result

  const jodi = new Map<string, MonthSeries>()
  let jodiText = ''
  try {
    jodiText = await readDatasetTextOrNull(root, jodiPath) ?? ''
  } catch { /* absent: every country falls back or is missing */ }
  if (jodiText) for (const [iso2, series] of indexJodiFlow(jodiText, 'CRUDEOIL', 'TOTEXPSB')) if (ALL_MEMBERS.includes(iso2)) jodi.set(iso2, series)

  const comtrade = new Map<string, Map<string, ComtradeExport>>()
  const inputs: SouthAmericaCrudeInput[] = [{ name: 'JODI crude exports (CRUDEOIL / TOTEXPSB, KBD)', path: JODI_FILE.join('/'), modified: modified(stamps[0]) }]
  for (const [k, iso2] of comtradeCountries.entries()) {
    const snapshot = await readFile(comtradePaths[k], 'utf8').then(text => JSON.parse(text) as Snapshot, () => null)
    const records = snapshot ? comtradeExports(snapshot) : new Map<string, ComtradeExport>()
    if (records.size) comtrade.set(iso2, records)
    inputs.push({
      name: `UN Comtrade ${iso2} exports, HS 270900`,
      path: [
        ...COMTRADE_DIR,
        `${iso2}.json`
      ].join('/'),
      modified: modified(stamps[k + 1]),
      newestPeriod: [...records.keys()].sort().at(-1) ?? null
    })
  }

  const rows = buildRows({ jodi, comtrade })
  const result: SouthAmericaCrudeExports = {
    title: 'South American Crude Oil Exports',
    unit: 'kb/d',
    seaborne: false,
    rows,
    summary: summarize(rows),
    sources: SOURCE_LABELS,
    inputs,
    notes: [
      'Crude oil only (JODI CRUDEOIL; HS 270900). NGL, condensate reported separately by JODI, and refined products are excluded.',
      'JODI and Comtrade exports cover all modes of transport.',
      'One source per country and month, by precedence JODI → Comtrade volume → Comtrade mass × JODI factor; sources are never added together.',
      'Missing values are never zero. A month is complete when all seven named exporters report; the regional total is shown only for complete months.',
      ...Object.values(COMTRADE_EXCLUDED),
      'Venezuela publishes nothing to Comtrade; JODI zeros reported for Jul 2025–Mar 2026 are placeholders and shown as missing.'
    ],
    generatedAt: new Date().toISOString()
  }
  cache = { stamp, result }
  return result
}

function modified(stamp: string) {
  if (stamp === '-') return null
  const ms = Number(stamp.split(':')[0])
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null
}
