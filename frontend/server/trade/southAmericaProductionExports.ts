import { resolve } from 'node:path'
import { datasetStamp, readDatasetText } from '../storage/datasets.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { indexJodiFlow } from './globalTrade.ts'
import { loadEiaInternational } from '../energy/eiaInternational.ts'
import { loadOpec } from '../energy/opec.ts'
import { loadSouthAmericaCrude } from './southAmericaCrude.ts'
import type { MonthSeries } from '../../shared/lib/globalTrade.ts'
import {
  buildCountry, COUNTRIES, CROSS_CHECK_LABELS, FIRST_PERIOD, lastPeriod, summarizeCountry,
  type CountryInputs, type ExportSource
} from '../../shared/lib/southAmericaProductionExports.ts'
import type { ProductionExportsInput, SouthAmericaProductionExports } from '../../shared/types/southAmericaProductionExports.ts'

// South America: crude production vs. exports. An adapter over stored data:
//   - JODI crude production, data/clean/jodi/crude_production_kbd.csv (jodi/10_crude_production.py)
//   - EIA international monthly crude incl. lease condensate, data/derived/eia_international (checksum-verified series)
//   - OPEC MOMR secondary-source crude production, data/derived/opec (checksum-verified vintages; Venezuela only)
//   - Crude exports from the South American crude exports adapter (server/southAmericaCrude.ts), unchanged.

const JODI_PRODUCTION = ['data', 'clean', 'jodi', 'crude_production_kbd.csv']
const EIA_CATALOG = ['data', 'derived', 'eia_international', 'catalog.json']
const OPEC_INDEX = ['data', 'derived', 'opec', 'index.json']
const OPEC_NAMES: Record<string, string> = { VE: 'Venezuela' }

type EiaPoint = { date?: string; value?: number | null }

async function eiaSeries(root: string, eia: string): Promise<Map<string, number>> {
  const out = new Map<string, number>()
  try {
    const history = await loadEiaInternational(root, `monthly_57_1_${eia}`) as { points?: EiaPoint[] }
    for (const p of history.points ?? []) if (p.date && typeof p.value === 'number' && Number.isFinite(p.value)) out.set(p.date.slice(0, 7), p.value)
  } catch { /* not synchronized or checksum failed: no EIA fallback or cross-check */ }
  return out
}

type OpecRow = { basis?: string; country?: string; quantity?: string; period?: string; value?: number | null }

/** Secondary-source crude production per country; the newest release wins for each month. */
async function opecSecondary(root: string): Promise<Map<string, Map<string, number>>> {
  const out = new Map<string, Map<string, number>>()
  let vintages: Array<{ vintage: string }>
  try {
    vintages = ((await loadOpec(root)) as { vintages: Array<{ vintage: string }> }).vintages
  } catch {
    return out
  }
  for (const { vintage } of [...vintages].sort((a, b) => a.vintage.localeCompare(b.vintage))) {
    let report: { production?: OpecRow[] }
    try {
      report = await loadOpec(root, vintage) as { production?: OpecRow[] }
    } catch {
      continue
    }
    for (const [iso2, name] of Object.entries(OPEC_NAMES)) {
      for (const r of report.production ?? []) {
        if (r.country !== name || r.basis !== 'secondary' || r.quantity !== 'crude_production' || !r.period || typeof r.value !== 'number') continue
        if (!out.has(iso2)) out.set(iso2, new Map())
        out.get(iso2)!.set(r.period, r.value)
      }
    }
  }
  return out
}

let cache: { key: string; result: SouthAmericaProductionExports } | null = null

export async function loadSouthAmericaProductionExports(root: string): Promise<SouthAmericaProductionExports> {
  const exportsPanel = await loadSouthAmericaCrude(root)
  const stamps = await Promise.all([datasetStamp(root, JODI_PRODUCTION.join('/')), ...[EIA_CATALOG, OPEC_INDEX].map(p => fileStamp(resolve(root, ...p)))])
  const key = `${exportsPanel.generatedAt}|${stamps.join('|')}`
  if (cache?.key === key) return cache.result

  let jodi = new Map<string, MonthSeries>()
  try {
    jodi = indexJodiFlow(await readDatasetText(root, JODI_PRODUCTION.join('/')), 'CRUDEOIL', 'INDPROD')
  } catch { /* absent: EIA only */ }
  const opec = await opecSecondary(root)

  const inputs: CountryInputs[] = []
  for (const spec of COUNTRIES) {
    const exports = new Map<string, { kbd: number; source: ExportSource }>()
    const placeholders = new Set<string>()
    for (const row of exportsPanel.rows) {
      const cell = row.values[spec.iso2]
      if (cell) exports.set(row.period, cell)
      if (row.placeholderZeros.includes(spec.iso2)) placeholders.add(row.period)
    }
    const eia = await eiaSeries(root, spec.eia)
    inputs.push({
      jodiProduction: jodi.get(spec.iso2), eiaProduction: eia, exports, exportPlaceholders: placeholders,
      crossCheck: spec.crossCheck === 'eia' ? eia : opec.get(spec.iso2)
    })
  }
  const last = lastPeriod(inputs) ?? FIRST_PERIOD
  const newest = (keys: Iterable<string> | undefined) => [...(keys ?? [])].sort().at(-1) ?? null
  const sourceInputs: ProductionExportsInput[] = [
    {
      name: 'JODI crude production (CRUDEOIL / INDPROD, KBD)',
      path: JODI_PRODUCTION.join('/'),
      newestPeriod: newest(COUNTRIES.flatMap(c => [...(jodi.get(c.iso2)?.keys() ?? [])]))
    },
    ...COUNTRIES.map((c, k) => ({
      name: `EIA international ${c.name} crude incl. lease condensate`,
      path: `data/derived/eia_international/…/monthly_57_1_${c.eia}.json`,
      newestPeriod: newest(inputs[k].eiaProduction?.keys())
    })),
    { name: 'OPEC MOMR secondary sources, Venezuela crude production', path: OPEC_INDEX.join('/'), newestPeriod: newest(opec.get('VE')?.keys()) },
    {
      name: 'South American crude exports (JODI, then UN Comtrade HS 270900)',
      path: '/api/south-america-crude-exports',
      newestPeriod: exportsPanel.rows.at(-1)?.period ?? null
    }
  ]
  const result: SouthAmericaProductionExports = {
    title: 'South America: Crude Production vs. Exports',
    unit: 'kb/d',
    firstPeriod: FIRST_PERIOD,
    countries: COUNTRIES.map((spec, k) => {
      const rows = buildCountry(inputs[k], FIRST_PERIOD, last)
      return { ...summarizeCountry(spec, rows), crossCheckLabel: CROSS_CHECK_LABELS[spec.crossCheck], rows }
    }),
    inputs: sourceInputs,
    notes: [
      'Production: JODI crude oil (incl. lease condensate, excl. NGL), the same questionnaire and definition as JODI exports; EIA crude incl. lease condensate only where JODI has no value.',
      'Exports: crude oil only, all transport modes, from the South American crude exports panel (JODI, then the reporter\'s own UN Comtrade HS 270900; Guyana Comtrade not used).',
      'All comparisons use the latest month in which both production and exports have a value. A newer month for one series is shown with its date, never compared with an older month of the other.',
      'Production minus exports is not domestic consumption: it also reflects refinery intake, stock changes, imports for blending, lifting timing and source definitions.',
      'The export-to-production ratio is called comparable only when both come from JODI. It is never capped; a value above 1 is flagged.',
      'Venezuela: JODI production equals the government figure OPEC publishes as "direct communication"; OPEC secondary sources (the cross-check) have been 60–200 kb/d lower since 2025. JODI export values carry assessment code 3 (not assessed); Jul 2025–Mar 2026 are placeholder zeros and shown as missing.',
      'Guyana: JODI exports equal exactly 0.98 × JODI production in every month Jan 2025–Mar 2026 (1.02 in Apr–May 2026), so they look estimated from production rather than measured. JODI production for Jan–Jul 2025 (~890–990 kb/d) is 240–360 kb/d above EIA (625–650 kb/d, a level consistent with the three FPSOs in service before Yellowtail started in Aug 2025), so YoY changes against those months are uncertain.',
      'Missing months are gaps, never zero: Brazil production 2023–24 is EIA; Guyana exports 2017–24 and Venezuela exports 2017–21 have no free monthly source.'
    ],
    generatedAt: new Date().toISOString()
  }
  cache = { key, result }
  return result
}
