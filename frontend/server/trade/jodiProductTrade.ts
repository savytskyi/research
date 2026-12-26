import { createReadCache } from '../../shared/lib/readCache.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { datasetStamp, readDatasetText } from '../storage/datasets.ts'
import type { ProductGroup, ProductTradeCountry, ProductTradePoint } from '../../shared/types/jodiProductTrade.ts'

// JODI refined-product trade (secondary file, KBD) prepared by jodi/20_product_trade.py.
// Every value is the source's own figure: totals are TOTPRODS as reported, never a sum
// of the product groups. A month without a numeric observation stays null.

// JODI Oil World Database secondary-product definitions (jodidata.org, "JODI Oil Manual").
export const PRODUCT_GROUPS: ProductGroup[] = [
  {
    code: 'TOTPRODS',
    name: 'Total products',
    role: 'total',
    definition: 'JODI-reported total oil products: LPG, naphtha, motor and aviation gasoline, kerosenes, gas/diesel oil, fuel oil and other products.'
  },
  { code: 'LPG', name: 'LPG', role: 'group', definition: 'Liquefied petroleum gases: propane and butane, from refineries and gas plants.' },
  { code: 'NAPHTHA', name: 'Naphtha', role: 'group', definition: 'Light distillate used as petrochemical feedstock or gasoline blendstock.' },
  { code: 'GASOLINE', name: 'Motor and aviation gasoline', role: 'group', definition: 'Motor gasoline and aviation gasoline, including blending components.' },
  { code: 'KEROSENE', name: 'Kerosenes', role: 'group', definition: 'Kerosene-type jet fuel plus other kerosene.' },
  {
    code: 'JETKERO',
    name: 'of which: kerosene-type jet fuel',
    role: 'of-which',
    parent: 'KEROSENE',
    definition: 'Kerosene-type jet fuel only. Already included in Kerosenes.'
  },
  { code: 'GASDIES', name: 'Gas/diesel oil', role: 'group', definition: 'Road diesel, heating oil and other gasoils.' },
  { code: 'RESFUEL', name: 'Fuel oil', role: 'group', definition: 'Residual fuel oil, including bunker fuel.' },
  {
    code: 'ONONSPEC',
    name: 'Other products',
    role: 'group',
    definition: 'Refinery gas, ethane, lubricants, bitumen, petroleum coke, waxes and other products.'
  }
]

const PRODUCT_CODES = new Set<string>(PRODUCT_GROUPS.map((group) => group.code))
const FLOWS = { TOTIMPSB: 'imports', TOTEXPSB: 'exports' } as const

type Observation = { value: number; assessment: number | null }
type FlowSeries = { imports: Map<string, Observation>; exports: Map<string, Observation> }
export type ProductTradeIndex = {
  /** country -> product -> flow -> period -> observation (numeric values only) */
  countries: Map<string, Map<string, FlowSeries>>
  firstPeriod: string | null
  lastPeriod: string | null
}

function numeric(value: string | undefined) {
  if (value == null || value.trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

/** Builds the index from the prepared CSV text. Codes contain no commas or quotes, so a plain split is exact. */
export function indexProductTrade(text: string): ProductTradeIndex {
  const lines = text.split(/\r?\n/)
  const header = lines[0].split(',')
  const at = (name: string) => {
    const index = header.indexOf(name)
    if (index < 0) throw new Error(`JODI product trade file lacks column ${name}`)
    return index
  }
  const [area, period, product, flow, unit, value, assessment] = [
    'REF_AREA',
    'TIME_PERIOD',
    'ENERGY_PRODUCT',
    'FLOW_BREAKDOWN',
    'UNIT_MEASURE',
    'OBS_VALUE',
    'ASSESSMENT_CODE'
  ].map(at)
  const countries = new Map<string, Map<string, FlowSeries>>()
  let firstPeriod: string | null = null
  let lastPeriod: string | null = null
  for (let line = 1; line < lines.length; line += 1) {
    if (!lines[line]) continue
    const cells = lines[line].split(',')
    const flowKey = FLOWS[cells[flow] as keyof typeof FLOWS]
    if (!flowKey || cells[unit] !== 'KBD' || !PRODUCT_CODES.has(cells[product])) continue
    const observed = numeric(cells[value])
    if (observed == null) continue
    const month = cells[period]
    if (!countries.has(cells[area])) countries.set(cells[area], new Map())
    const products = countries.get(cells[area])!
    if (!products.has(cells[product])) products.set(cells[product], { imports: new Map(), exports: new Map() })
    products.get(cells[product])![flowKey].set(month, { value: observed, assessment: numeric(cells[assessment]) })
    if (firstPeriod == null || month < firstPeriod) firstPeriod = month
    if (lastPeriod == null || month > lastPeriod) lastPeriod = month
  }
  return { countries, firstPeriod, lastPeriod }
}

function nextMonth(period: string) {
  const [year, month] = period.split('-').map(Number)
  return month === 12 ? `${year + 1}-01` : `${year}-${String(month + 1).padStart(2, '0')}`
}

/** Every calendar month from `start` to `end` inclusive (YYYY-MM). */
export function monthRange(start: string, end: string) {
  const months: string[] = []
  for (let month = start; month <= end; month = nextMonth(month)) months.push(month)
  return months
}

/**
 * Continuous monthly series from the country's first reported month for the product to the
 * latest month in the whole file, so a country that has not yet reported shows trailing nulls.
 */
export function productTradeSeries(index: ProductTradeIndex, country: string, product: string): ProductTradePoint[] {
  const series = index.countries.get(country)?.get(product)
  if (!series || !index.lastPeriod) return []
  const reported = [...series.imports.keys(), ...series.exports.keys()].sort()
  if (!reported.length) return []
  return monthRange(reported[0], index.lastPeriod).map((period) => {
    const imports = series.imports.get(period) ?? null
    const exports = series.exports.get(period) ?? null
    return {
      date: `${period}-01`,
      period,
      imports: imports?.value ?? null,
      exports: exports?.value ?? null,
      net: imports && exports ? imports.value - exports.value : null,
      importsAssessment: imports?.assessment ?? null,
      exportsAssessment: exports?.assessment ?? null
    }
  })
}

/** Every country with at least one numeric import or export observation for any product group. */
export function productTradeCountries(index: ProductTradeIndex, names: Record<string, string>): ProductTradeCountry[] {
  return [...index.countries].map(([code, products]) => {
    const all = [...products.values()].flatMap((series) => [...series.imports.keys(), ...series.exports.keys()]).sort()
    const total = products.get('TOTPRODS')
    const totalMonths = new Set(total ? [...total.imports.keys(), ...total.exports.keys()] : [])
    return {
      code,
      name: names[code] ?? code,
      firstPeriod: all[0],
      lastPeriod: all.at(-1)!,
      reportedMonths: totalMonths.size,
      products: PRODUCT_GROUPS.map((group) => group.code).filter((item) => {
        const series = products.get(item)
        return series != null && (series.imports.size > 0 || series.exports.size > 0)
      })
    }
  }).sort((a, b) => a.name.localeCompare(b.name))
}

/** One month's imports, exports and net for every product group the country reports. */
export function productBreakdown(index: ProductTradeIndex, country: string, period: string) {
  const products = index.countries.get(country)
  return PRODUCT_GROUPS.map((group) => {
    const series = products?.get(group.code)
    const imports = series?.imports.get(period)?.value ?? null
    const exports = series?.exports.get(period)?.value ?? null
    return { code: group.code, name: group.name, role: group.role, imports, exports, net: imports != null && exports != null ? imports - exports : null }
  })
}

const indexCache = createReadCache<ProductTradeIndex>({ maxEntries: 4 })

/** Index of a stored product-trade dataset (server/datasets.ts), rebuilt only after its database committed. */
export async function readProductTradeIndex(root: string, path: string, signal?: AbortSignal) {
  const stamp = await datasetStamp(root, path)
  return indexCache(JSON.stringify([root, path, stamp]), async shared => {
    const text = await readDatasetText(root, path, { signal: shared })
    shared.throwIfAborted()
    return indexProductTrade(text)
  }, signal)
}

async function readJson(path: string) {
  try {
    return JSON.parse(await readFile(path, 'utf8')) as Record<string, unknown>
  } catch {
    return null
  }
}

export async function loadJodiProductTrade(repoRoot: string, params: URLSearchParams, signal?: AbortSignal) {
  const index = await readProductTradeIndex(repoRoot, 'data/clean/jodi/product_trade_kbd.csv', signal)
  const mapping = await readJson(resolve(repoRoot, 'config', 'countries.json'))
  const names = Object.fromEntries(((mapping?.countries ?? []) as Array<{ iso2: string; display_name: string }>).map((item) => [item.iso2, item.display_name]))
  const countries = productTradeCountries(index, names)
  const country = (params.get('country') || 'US').toUpperCase()
  const product = (params.get('product') || 'TOTPRODS').toUpperCase()
  const group = PRODUCT_GROUPS.find((item) => item.code === product)
  if (!group) throw new Error(`JODI product group not found: ${product}`)
  if (!countries.some((item) => item.code === country)) throw new Error(`JODI product trade country not found: ${country}`)
  const points = productTradeSeries(index, country, product)
  const latestReported = [...points].reverse().find((point) => point.imports != null || point.exports != null)?.period ?? null
  const breakdownPeriod = latestReported
    ?? [...productTradeSeries(index, country, 'TOTPRODS')].reverse().find((point) => point.imports != null || point.exports != null)?.period ?? null
  // The newest annual file's collector record: when this snapshot was downloaded and when JODI last changed it.
  const manifest = await readJson(resolve(repoRoot, 'state', 'jodi_secondary_manifest.json'))
  const files = (manifest?.files ?? {}) as Record<string, Record<string, string>>
  const newest = files[Object.keys(files).sort().at(-1) ?? '']
  return {
    meta: {
      id: 'product-trade',
      source: 'Joint Organisations Data Initiative Oil · World Database, secondary products',
      sourceShort: 'JODI Oil',
      sourceCode: `${product} / TOTIMPSB, TOTEXPSB`,
      frequency: 'monthly' as const,
      unit: 'KBD',
      unitLabel: 'thousand barrels per day (JODI KBD, average over the month)',
      releaseSchedule: 'jodi_monthly' as const,
      selectedCountry: country,
      product,
      productName: group.name,
      datasetFirstPeriod: index.firstPeriod,
      datasetLastPeriod: index.lastPeriod,
      latestReportedPeriod: latestReported,
      availableDate: newest?.checked_at_utc ?? null,
      sourceLastModified: newest?.last_modified ?? null,
      availabilityQuality: 'first-seen collector download; historical publication dates unknown'
    },
    countries,
    products: PRODUCT_GROUPS,
    points,
    breakdown: breakdownPeriod ? { period: breakdownPeriod, rows: productBreakdown(index, country, breakdownPeriod) } : null
  }
}
