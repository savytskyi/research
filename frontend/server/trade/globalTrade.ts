import { createReadCache } from '../../shared/lib/readCache.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { datasetStamp, readDatasetTexts } from '../storage/datasets.ts'
import { readProductTradeIndex } from './jodiProductTrade.ts'
import { readBilateralShard, readTradeMirrorIndex } from './tradeMirror.ts'
import {
  basketHistory, basketMembers, changePercentile, changes, LARGE_CHANGE_PERCENTILE, monthRange,
  periodIndex, referenceMonth, reportingStatus, shiftPeriod, touchesSuspectZero,
  type BilateralPair, type MonthSeries, type PairSide
} from '../../shared/lib/globalTrade.ts'
import type {
  CountrySeries, GlobalTradeBilateral, GlobalTradeCountry, GlobalTradeOverview, GlobalTradeRelevance, ManifestFreshness,
  MetricDefinition, MetricOverview, NotRankedRow, RankRow, RelevanceGroup, TradeCountry, TradeMetricKey
} from '../../shared/types/globalTrade.ts'

// Global Oil Trade Flows: an adapter over data already collected, no collector of its own.
// National flows: JODI Oil World Database in kb/d (data/clean/jodi, prepared by jodi/1x_*.py and 20_product_trade.py).
// Bilateral flows: the canonical pairs of the trade mirror layer (data/derived/trade_mirror, trade_mirror/bilateral.py),
// mass in tonnes; matching, precedence and EU aggregation happen there, not here. Rankings, baskets and highlights use
// the arithmetic in src/lib/globalTrade.ts.

/** The countries the section is built around; every other reporting country is shown too, unmarked. */
export const SCOPE = [
  'US',
  'CA',
  'MX',
  'CN',
  'IN',
  'JP',
  'KR',
  'SG',
  'TW',
  'ID',
  'SA',
  'IQ',
  'AE',
  'KW',
  'IR',
  'OM',
  'QA',
  'RU',
  'NO',
  'KZ',
  'GB',
  'NL',
  'BR',
  'VE',
  'GY',
  'NG',
  'AO',
  'LY',
  'DZ',
  'EG'
]
const IN_SCOPE = new Set(SCOPE)

type MetricSpec = MetricDefinition & { product: string; flow: string }
export const METRICS: Record<TradeMetricKey, MetricSpec> = {
  crude_production: {
    key: 'crude_production',
    label: 'Crude production',
    code: 'CRUDEOIL / INDPROD',
    file: 'crude_production_kbd.csv',
    product: 'CRUDEOIL',
    flow: 'INDPROD',
    definition: 'JODI indigenous production of crude oil (NGL and other liquids are separate JODI products and not included).'
  },
  crude_imports: {
    key: 'crude_imports',
    label: 'Crude imports',
    code: 'CRUDEOIL / TOTIMPSB',
    file: 'crude_imports_kbd.csv',
    product: 'CRUDEOIL',
    flow: 'TOTIMPSB',
    definition: 'JODI total crude oil imports as reported by the importing country.'
  },
  crude_exports: {
    key: 'crude_exports',
    label: 'Crude exports',
    code: 'CRUDEOIL / TOTEXPSB',
    file: 'crude_exports_kbd.csv',
    product: 'CRUDEOIL',
    flow: 'TOTEXPSB',
    definition: 'JODI total crude oil exports as reported by the exporting country.'
  },
  refinery_intake: {
    key: 'refinery_intake',
    label: 'Refinery crude intake',
    code: 'CRUDEOIL / REFINOBS',
    file: 'crude_refinery_intake_kbd.csv',
    product: 'CRUDEOIL',
    flow: 'REFINOBS',
    definition: 'JODI refinery intake of crude oil (observed refinery throughput of crude).'
  },
  product_imports: {
    key: 'product_imports',
    label: 'Product imports',
    code: 'TOTPRODS / TOTIMPSB',
    file: 'product_trade_kbd.csv',
    product: 'TOTPRODS',
    flow: 'TOTIMPSB',
    definition: 'JODI total oil products imports as reported (TOTPRODS), never a sum of product groups.'
  },
  product_exports: {
    key: 'product_exports',
    label: 'Product exports',
    code: 'TOTPRODS / TOTEXPSB',
    file: 'product_trade_kbd.csv',
    product: 'TOTPRODS',
    flow: 'TOTEXPSB',
    definition: 'JODI total oil products exports as reported (TOTPRODS), never a sum of product groups.'
  }
}
const METRIC_KEYS = Object.keys(METRICS) as TradeMetricKey[]
const SOURCE = 'Joint Organisations Data Initiative Oil · World Database (primary and secondary)'

/** Per-country caveats that change how a series may be read. */
export function seriesNote(metric: TradeMetricKey, country: string): string | null {
  // Found by testing stored data: JODI China intake equals production + imports − exports every month since 2021.
  if (metric === 'refinery_intake' && country === 'CN') return 'Calculated by the reporter (production + imports − exports), not measured; NBS crude processing is the measured series.'
  return null
}

const numeric = (value: string | undefined) => {
  if (value == null || value.trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

/** country -> period -> observation for one JODI product/flow in KBD. Blank and non-numeric values are not observations. */
export function indexJodiFlow(text: string, product: string, flow: string) {
  const lines = text.split(/\r?\n/)
  const header = lines[0].split(',')
  const at = (name: string) => {
    const index = header.indexOf(name)
    if (index < 0) throw new Error(`JODI file lacks column ${name}`)
    return index
  }
  const [area, period, energy, breakdown, unit, value, assessment] = [
    'REF_AREA',
    'TIME_PERIOD',
    'ENERGY_PRODUCT',
    'FLOW_BREAKDOWN',
    'UNIT_MEASURE',
    'OBS_VALUE',
    'ASSESSMENT_CODE'
  ].map(at)
  const series = new Map<string, MonthSeries>()
  for (let line = 1; line < lines.length; line += 1) {
    if (!lines[line]) continue
    const cells = lines[line].split(',')
    if (cells[energy] !== product || cells[breakdown] !== flow || cells[unit] !== 'KBD') continue
    const observed = numeric(cells[value])
    if (observed == null) continue
    if (!series.has(cells[area])) series.set(cells[area], new Map())
    series.get(cells[area])!.set(cells[period], { value: observed, assessment: numeric(cells[assessment]) })
  }
  return series
}

type JodiIndex = { metrics: Record<TradeMetricKey, Map<string, MonthSeries>>; lastPeriod: string | null }
const jodiCache = createReadCache<JodiIndex>({ maxEntries: 1 })

async function readJodi(root: string, signal?: AbortSignal): Promise<JodiIndex> {
  const dir = 'data/clean/jodi'
  const files = [...new Set(METRIC_KEYS.map(key => METRICS[key].file))]
  const stamp = `${root}|${(await Promise.all(files.map(async file => `${file}:${await datasetStamp(root, `${dir}/${file}`)}`))).join('|')}`
  return jodiCache(stamp, async shared => {
    // Stored datasets (server/datasets.ts): the crude flows in one storage CLI call; product trade via its shared index.
    const flowFiles = [...new Set(METRIC_KEYS.filter(key => METRICS[key].product !== 'TOTPRODS').map(key => `${dir}/${METRICS[key].file}`))]
    const texts = await readDatasetTexts(root, flowFiles, { signal: shared })
    const metrics = {} as JodiIndex['metrics']
    for (const key of METRIC_KEYS) {
      shared.throwIfAborted()
      const spec = METRICS[key]
      if (spec.product === 'TOTPRODS') {
        // Shared with /api/jodi-product-trade: one cached parse of the 26 MB secondary extract.
        const products = await readProductTradeIndex(root, `${dir}/${spec.file}`, shared)
        const side = spec.flow === 'TOTIMPSB' ? 'imports' : 'exports'
        metrics[key] = new Map([...products.countries].flatMap(([code, groups]) => {
          const points = groups.get('TOTPRODS')?.[side]
          return points?.size ? [[code, points] as [string, MonthSeries]] : []
        }))
      } else {
        const text = texts[`${dir}/${spec.file}`]
        if (text == null) throw new Error(`ENOENT: dataset not stored: ${dir}/${spec.file}`)
        metrics[key] = indexJodiFlow(text, spec.product, spec.flow)
      }
    }
    const lastPeriod = METRIC_KEYS.flatMap(key => [...metrics[key].values()].flatMap(points => [...points.keys()])).reduce<string | null>(
      (max, p) => max == null || p > max ? p : max,
      null
    )
    return { metrics, lastPeriod }
  }, signal)
}

async function readJson<T>(path: string): Promise<T | null> {
  try {
    return JSON.parse(await readFile(path, 'utf8')) as T
  } catch {
    return null
  }
}

type CountryRef = { iso2: string; display_name: string; region?: string; subregion?: string }
/** Compact names for the longest official ones; every other country uses config/countries.json display_name. */
const SHORT_NAMES: Record<string, string> = {
  GB: 'United Kingdom', US: 'United States', KR: 'South Korea', VE: 'Venezuela', NL: 'Netherlands', HK: 'Hong Kong', MO: 'Macao',
  BO: 'Bolivia', IR: 'Iran', RU: 'Russia', SY: 'Syria', TZ: 'Tanzania', MD: 'Moldova', LA: 'Laos', VN: 'Vietnam', CD: 'DR Congo'
}
async function countryRefs(root: string) {
  const mapping = await readJson<{ countries: CountryRef[] }>(resolve(root, 'config', 'countries.json'))
  return new Map((mapping?.countries ?? []).map(item => [item.iso2, { ...item, display_name: SHORT_NAMES[item.iso2] ?? item.display_name }]))
}

/** The newest annual file's collector record: when it was last downloaded and when JODI last changed it. */
async function manifest(root: string, kind: 'primary' | 'secondary'): Promise<ManifestFreshness> {
  const data = await readJson<{ files?: Record<string, {
      checked_at_utc?: string;
      last_modified?: string
    }> }>(resolve(
    root,
    'state',
    `jodi_${kind}_manifest.json`
  ))
  const files = data?.files ?? {}
  const newest = files[Object.keys(files).sort().at(-1) ?? '']
  return { checkedAt: newest?.checked_at_utc ?? null, lastModified: newest?.last_modified ?? null }
}

const latestPeriod = (points: MonthSeries | undefined) => points?.size ? [...points.keys()].sort().at(-1)! : null

function tradeCountries(index: JodiIndex, refs: Map<string, CountryRef>): TradeCountry[] {
  const codes = new Set(METRIC_KEYS.flatMap(key => [...index.metrics[key].keys()]))
  return [...codes].map(code => ({
    code,
    name: refs.get(code)?.display_name ?? code,
    region: refs.get(code)?.region ?? null,
    inScope: IN_SCOPE.has(code),
    latest: Object.fromEntries(METRIC_KEYS.flatMap(key => {
      const last = latestPeriod(index.metrics[key].get(code))
      return last ? [[key, last]] : []
    }))
  })).sort((a, b) => a.name.localeCompare(b.name))
}

const BASKET_MONTHS = 60

/** Reporting countries per month, the newest month and the ranking month for one metric. */
function reporting(series: Map<string, MonthSeries>) {
  const counts = new Map<string, number>()
  for (const points of series.values()) for (const period of points.keys()) counts.set(period, (counts.get(period) ?? 0) + 1)
  const last = [...counts.keys()].sort().at(-1) ?? null
  return { counts, last, reference: last ? referenceMonth(counts, last) : null }
}

export function metricOverview(spec: MetricDefinition, series: Map<string, MonthSeries>, names: (code: string) => string, requested?: string | null): MetricOverview {
  const { counts, last, reference } = reporting(series)
  const periods = [...counts.keys()].sort()
  const month = requested && counts.has(requested) ? requested : reference ?? last ?? ''
  const lookup = (code: string) => (period: string) => series.get(code)?.get(period)?.value ?? null
  const rows: RankRow[] = [...series].filter(([, points]) => points.has(month)).map(([code, points]) => ({
    code, name: names(code), inScope: IN_SCOPE.has(code), value: points.get(month)!.value, assessment: points.get(month)!.assessment,
    note: seriesNote(spec.key, code), zeroFlag: touchesSuspectZero(lookup(code), month), ...changes(lookup(code), month)
  })).sort((a, b) => b.value - a.value)
  const ranked = new Set(rows.map(row => row.code))
  // Countries outside the ranking: every scope country, plus others that reported within two years of the month.
  const notRanked: NotRankedRow[] = [...new Set([...series.keys(), ...SCOPE])].filter(code => !ranked.has(code)).map(code => {
    const lastPeriod = latestPeriod(series.get(code))
    return {
      code,
      name: names(code),
      inScope: IN_SCOPE.has(code),
      status: reportingStatus(
        lastPeriod,
        month
      ),
      lastPeriod,
      lastValue: lastPeriod ? series.get(code)!.get(lastPeriod)!.value : null
    }
  }).filter(row => row.inScope || (row.lastPeriod != null && periodIndex(month) - periodIndex(row.lastPeriod) <= 24))
    .sort((a, b) => Number(b.inScope) - Number(a.inScope) || (b.lastPeriod ?? '').localeCompare(a.lastPeriod ?? ''))
  const members = month ? basketMembers(series, month, BASKET_MONTHS) : []
  const history = periods.length && month ? basketHistory(series, members, periods[0], month) : []
  const firstComplete = history.findIndex(point => point.value != null)
  const trimmed = firstComplete < 0 ? [] : history.slice(firstComplete)
  const basketLookup = new Map(trimmed.map(point => [point.period, point.value]))
  const statuses = [...series.keys()].map(code => reportingStatus(latestPeriod(series.get(code)), month))
  return {
    definition: { key: spec.key, label: spec.label, code: spec.code, file: spec.file, definition: spec.definition },
    month,
    referenceMonth: reference,
    datasetLastPeriod: last,
    monthCounts: last ? Array.from({ length: 13 }, (_, k) => shiftPeriod(last, -k)).map(period => ({ period, count: counts.get(period) ?? 0 })) : [],
    rows,
    notRanked,
    basket: {
      months: BASKET_MONTHS,
      endMonth: month,
      members: members.map(code => ({ code, name: names(code) })),
      history: trimmed,
      changes: changes(period => basketLookup.get(period) ?? null, month)
    },
    coverage: {
      everReported: series.size,
      current: statuses.filter(s => s === 'current').length,
      lagging: statuses.filter(s => s === 'lagging').length,
      stale: statuses.filter(s => s === 'stale').length,
      scopeMissing: SCOPE.filter(code => !ranked.has(code)).map(code => ({ code, name: names(code), lastPeriod: latestPeriod(series.get(code)) }))
    }
  }
}

async function overview(root: string, params: URLSearchParams, signal?: AbortSignal): Promise<GlobalTradeOverview> {
  const [index, refs, primary, secondary] = await Promise.all([readJodi(root, signal), countryRefs(root), manifest(root, 'primary'), manifest(root, 'secondary')])
  const names = (code: string) => refs.get(code)?.display_name ?? code
  const month = params.get('month')
  if (month && !/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) throw new HttpRequestError('Invalid month', 400)
  const keys = ['crude_imports', 'crude_exports', 'product_imports', 'product_exports'] as const
  return {
    meta: {
      source: SOURCE,
      unit: 'kb/d (JODI KBD, average over the month)',
      primary,
      secondary,
      scope: SCOPE,
      notes: [
        'Reporting countries only: JODI covers the countries that submit data, so no ranking or basket is a world total.',
        'Rankings use one month for every country. Countries without that month are listed separately with their last report, never ranked on older data.',
        `The basket is the set of countries reporting every one of the ${BASKET_MONTHS} months up to the ranking month; its history is summed only in months where every member reported.`,
        'Crude (primary file) and total products (secondary file) are separate JODI definitions and are never added together.',
        'A reported zero in a series that normally runs above 50 kb/d is treated as a possible placeholder (“0?”): its changes are shown but never listed as movers or highlights.'
      ]
    },
    countries: tradeCountries(index, refs),
    metrics: Object.fromEntries(keys.map(key => [key, metricOverview(METRICS[key], index.metrics[key], names, month)])) as GlobalTradeOverview['metrics']
  }
}

async function country(root: string, params: URLSearchParams, signal?: AbortSignal): Promise<GlobalTradeCountry> {
  const [index, refs, primary, secondary] = await Promise.all([readJodi(root, signal), countryRefs(root), manifest(root, 'primary'), manifest(root, 'secondary')])
  const countries = tradeCountries(index, refs)
  const code = (params.get('country') || 'US').toUpperCase()
  const selected = countries.find(item => item.code === code)
  if (!selected) throw new HttpRequestError(`No JODI trade data for country ${code}`, 404)
  const firsts = METRIC_KEYS.flatMap(key => {
    const points = index.metrics[key].get(code)
    return points?.size ? [[...points.keys()].sort()[0]] : []
  }).sort()
  const grid = firsts.length && index.lastPeriod ? monthRange(firsts[0], index.lastPeriod) : []
  const fiveYears = index.lastPeriod ? new Set(Array.from({ length: 60 }, (_, k) => shiftPeriod(index.lastPeriod!, -k))) : new Set<string>()
  const series = Object.fromEntries(METRIC_KEYS.map(key => {
    const spec = METRICS[key]
    const points = index.metrics[key].get(code) ?? new Map()
    const reported = [...points.keys()].sort()
    const result: CountrySeries = {
      definition: { key, label: spec.label, code: spec.code, file: spec.file, definition: spec.definition },
      points: grid.map(period => ({ period, value: points.get(period)?.value ?? null, assessment: points.get(period)?.assessment ?? null })),
      firstPeriod: reported[0] ?? null,
      lastPeriod: reported.at(-1) ?? null,
      referenceMonth: reporting(index.metrics[key]).reference,
      reportedMonths: reported.length,
      missingLast5y: reported.length ? [...fiveYears].filter(period => period >= reported[0] && !points.has(period)).length : 0,
      note: seriesNote(key, code)
    }
    return [key, result]
  })) as GlobalTradeCountry['series']
  return { meta: { source: SOURCE, unit: 'kb/d', datasetLastPeriod: index.lastPeriod, primary, secondary }, country: selected, countries, series }
}

// Market relevance ---------------------------------------------------------------------------------------------------

const ASIAN_SUBREGIONS = new Set(['Eastern Asia', 'South-eastern Asia', 'Southern Asia'])
/** Atlantic Basin crude exporters: the Americas, the North Sea, West Africa and North African Mediterranean suppliers. */
export const ATLANTIC_BASIN = [
  'US',
  'CA',
  'MX',
  'BR',
  'GY',
  'VE',
  'CO',
  'AR',
  'EC',
  'TT',
  'SR',
  'NO',
  'GB',
  'DK',
  'NG',
  'AO',
  'CG',
  'GA',
  'GQ',
  'CM',
  'GH',
  'CI',
  'SN',
  'LY',
  'DZ'
]

const fmt = (value: number) => `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(Math.round(value)).toLocaleString('en-US')} kb/d`
const monthName = (period: string) => new Date(`${period}-01T00:00:00Z`).toLocaleString('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' })

export function relevanceGroup(key: RelevanceGroup['key'], title: string, metric: TradeMetricKey, members: string[], series: Map<string, MonthSeries>, names: (code: string) => string, increasesOnly = false): RelevanceGroup {
  const { last, reference } = reporting(series)
  const month = reference ?? last ?? ''
  const present = members.filter(code => series.has(code))
  const lookup = (code: string) => (period: string) => series.get(code)?.get(period)?.value ?? null
  const rows = present.filter(code => series.get(code)!.has(month)).map(code => {
    const get = lookup(code)
    const percentile1 = changePercentile(get, month, 1)
    const percentile12 = changePercentile(get, month, 12)
    const changeSet = changes(get, month)
    const zeroFlag = touchesSuspectZero(get, month)
    const large = !zeroFlag && [
      [
        percentile1,
        changeSet.d1
      ],
      [
        percentile12,
        changeSet.d12
      ]
    ].some(([p, d]) => p != null && p >= LARGE_CHANGE_PERCENTILE && (!increasesOnly || (d ?? 0) > 0))
    return {
      code,
      name: names(code),
      value: series.get(code)!.get(month)!.value,
      ...changeSet,
      percentile1,
      percentile12,
      large,
      zeroFlag,
      note: seriesNote(
        metric,
        code
      )
    }
  }).sort((a, b) => increasesOnly ? (b.d12 ?? -Infinity) - (a.d12 ?? -Infinity) : Math.abs(b.d12 ?? 0) - Math.abs(a.d12 ?? 0))
  const sum = (horizon: 1 | 12) => {
    const both = rows.filter(row => !row.zeroFlag && lookup(row.code)(shiftPeriod(month, -horizon)) != null)
    return {
      value: both.length ? both.reduce(
        (total, row) => total + row.value - lookup(row.code)(shiftPeriod(
          month,
          -horizon
        ))!,
        0
      ) : null,
      members: both.length
    }
  }
  const d1 = sum(1), d12 = sum(12)
  const gaps = members.map(code => ({
    code,
    name: names(code),
    lastPeriod: latestPeriod(series.get(code)),
    status: reportingStatus(
      latestPeriod(series.get(code)),
      month
    )
  }))
    .filter(gap => gap.status !== 'current' && (gap.status !== 'none' || IN_SCOPE.has(gap.code)))
  const highlights = rows.filter(row => row.large).map(row => {
    const parts: string[] = []
    if (row.percentile1 != null && row.percentile1 >= LARGE_CHANGE_PERCENTILE && row.d1 != null && (!increasesOnly || row.d1 > 0)) parts.push(`${fmt(row.d1)} on the month (larger than ${Math.round(row.percentile1)}% of its monthly changes over the prior ten years)`)
    if (row.percentile12 != null && row.percentile12 >= LARGE_CHANGE_PERCENTILE && row.d12 != null && (!increasesOnly || row.d12 > 0)) parts.push(`${fmt(row.d12)} year on year (larger than ${Math.round(row.percentile12)}% of its YoY changes)`)
    return `${row.name}: ${Math.round(row.value).toLocaleString('en-US')} kb/d in ${monthName(month)}, ${parts.join('; ')}.${row.note ? ` ${row.note}` : ''}`
  })
  const suspectZeros = rows.filter(row => row.zeroFlag).map(row => ({ code: row.code, name: row.name }))
  return {
    key,
    title,
    metric,
    members: present,
    month,
    rows,
    aggregate: {
      d1: d1.value,
      d1Members: d1.members,
      d12: d12.value,
      d12Members: d12.members,
      of: present.length
    },
    gaps,
    suspectZeros,
    highlights
  }
}

async function relevance(root: string, signal?: AbortSignal): Promise<GlobalTradeRelevance> {
  const [index, refs, mirror] = await Promise.all([readJodi(root, signal), countryRefs(root), readTradeMirrorIndex(root, signal).catch(() => null)])
  const names = (code: string) => refs.get(code)?.display_name ?? code
  const asian = [...new Set(METRIC_KEYS.flatMap(key => [...index.metrics[key].keys()]))].filter(code => ASIAN_SUBREGIONS.has(refs.get(code)?.subregion ?? '') && code !== 'IR').sort()
  const groups = [
    relevanceGroup('asian_crude_imports', 'Asian crude imports', 'crude_imports', asian, index.metrics.crude_imports, names),
    relevanceGroup(
      'atlantic_crude_exports',
      'Atlantic Basin crude exports (increases)',
      'crude_exports',
      ATLANTIC_BASIN,
      index.metrics.crude_exports,
      names,
      true
    ),
    relevanceGroup('refinery_intake', 'Refinery crude intake', 'refinery_intake', SCOPE, index.metrics.refinery_intake, names),
    relevanceGroup('product_exports', 'Refined-product exports', 'product_exports', SCOPE, index.metrics.product_exports, names)
  ]
  const bilateralLimits = mirror?.bilateral?.products.length ? bilateralCoverage(mirror.bilateral) : ['Prepared bilateral pairs are unavailable.']
  return {
    meta: {
      rule: `A change is highlighted when it is larger than ${LARGE_CHANGE_PERCENTILE}% of the same country's changes of that horizon over the prior ten years (at least 36 earlier changes needed). Descriptive only: no forecast, signal or trade recommendation.`,
      notes: [
        'Group changes sum only the members reporting both months; the member count is shown with every figure.',
        'Each group uses its metric\'s ranking month (the newest month with at least 90% as many reporters as the month before).'
      ]
    },
    groups,
    bilateralLimits
  }
}

// Bilateral ------------------------------------------------------------------------------------------------------------

type Catalog = NonNullable<Awaited<ReturnType<typeof readTradeMirrorIndex>>['bilateral']>

const CRUDE_CLASS = new Set(['crude', 'condensate'])
const PRODUCT_DEFINITIONS: Record<string, string> = {
  crude: 'Crude petroleum. HS 2709 (UN Comtrade, Japan Customs, India) can include condensate; Comext crude (CN 27090090) excludes it.',
  condensate: 'Natural-gas condensate, Comext CN 27090010 only; never added to crude.'
}

/** One line per source across all product families, plus every quantity left out of the tonnes view. */
function bilateralCoverage(catalog: Catalog) {
  const bySource = new Map<string, { first: string | null; last: string | null; reporters: number }>()
  for (const product of catalog.products) for (const item of product.sources) {
    const seen = bySource.get(item.source) ?? { first: null, last: null, reporters: 0 }
    bySource.set(item.source, {
      first: [seen.first, item.first_period].filter(Boolean).sort()[0] ?? null,
      last: [seen.last, item.last_period].filter(Boolean).sort().at(-1) ?? null,
      reporters: Math.max(seen.reporters, item.reporters)
    })
  }
  const lines = [...bySource].sort(([a], [b]) => a.localeCompare(b)).map(([source, s]) => `${source}: up to ${s.reporters} reporter${s.reporters === 1 ? '' : 's'} per product, ${s.first} to ${s.last}.`)
  const excluded = [...new Set(catalog.excluded.map(item => `${item.source} ${item.reporter} (${item.unit})`))]
  if (excluded.length) lines.push(`Not in tonnes, so not in this view: ${excluded.join(', ')}. Crude in barrels is in the crude mirror layer.`)
  return lines
}

export function bilateralProducts(catalog: Catalog) {
  return catalog.products.map(entry => ({
    code: entry.product,
    name: entry.product.replace(/_/g, ' ').replace(/^\w/, c => c.toUpperCase()),
    class: CRUDE_CLASS.has(entry.product) ? 'crude' as const : 'refined' as const,
    sources: entry.sources.map(item => item.source).sort(),
    definition: PRODUCT_DEFINITIONS[entry.product] ?? 'Native product family of the listed sources (config/petroleum_trade.json). Families from different classifications are shown separately and never added.'
  })).sort((a, b) => (a.class === b.class ? 0 : a.class === 'crude' ? -1 : 1) || (a.code === 'crude' ? -1 : b.code === 'crude' ? 1 : a.name.localeCompare(b.name)))
}

/** The canonical pairs involving `code`, oriented around it: its exports go out to importers, its imports come in. */
export function orientPairs(columns: string[], rows: Array<Array<string | number | boolean | null>>, code: string): BilateralPair[] {
  const at = Object.fromEntries(columns.map((column, i) => [column, i]))
  const side = (row: Array<string | number | boolean | null>, name: 'importer' | 'exporter'): PairSide | null => row[at[`${name}_t`]] == null ? null : {
    source: row[at[`${name}_source`]] as string, reporter: row[at[name]] as string, t: row[at[`${name}_t`]] as number,
    estimated: row[at[`${name}_estimated`]] as boolean | null, basis: row[at[`${name}_basis`]] as string
  }
  const result: BilateralPair[] = []
  for (const row of rows) {
    const exporter = row[at.exporter], importer = row[at.importer]
    if (exporter !== code && importer !== code) continue
    const out = exporter === code
    result.push({
      dir: out ? 'out' : 'in', cp: (out ? importer : exporter) as string, period: row[at.period] as string,
      importer: side(row, 'importer'), exporter: side(row, 'exporter'), preferred: row[at.preferred_basis] as 'importer' | 'exporter',
      withinAggregate: row[at[out ? 'subsumed_in_exporter_view' : 'subsumed_in_importer_view']] as string | null
    })
  }
  return result
}

async function bilateral(root: string, params: URLSearchParams, signal?: AbortSignal): Promise<GlobalTradeBilateral> {
  const [index, refs] = await Promise.all([readTradeMirrorIndex(root, signal), countryRefs(root)])
  if (!index.bilateral) throw new HttpRequestError('Bilateral pairs not found: the trade mirror build has not published them yet', 404)
  const products = bilateralProducts(index.bilateral)
  const productCode = params.get('product') || 'crude'
  const product = products.find(item => item.code === productCode)
  if (!product) throw new HttpRequestError(`Bilateral product not found: ${productCode}`, 404)
  const code = (params.get('country') || 'US').toUpperCase()
  if (!/^[A-Z0-9_]{2,10}$/.test(code)) throw new HttpRequestError('Invalid country', 400)
  const shard = (await readBilateralShard(root, index, product.code, signal))!
  const names: Record<string, string> = {}
  const name = (iso: string) => names[iso] ??= iso in index.aggregate_markets ? `${iso === 'EU27_2020' ? 'EU-27' : iso} (aggregate report)` : refs.get(iso)?.display_name ?? iso
  const pairs = orientPairs(shard.columns, shard.pairs, code)
  for (const pair of pairs) name(pair.cp)
  const countries = [...new Set(shard.pairs.flatMap(row => [
    row[0] as string,
    row[1] as string
  ]))].map(iso => ({
    code: iso,
    name: name(iso)
  })).sort((a, b) => a.name.localeCompare(b.name))
  const mirrorEntry = CRUDE_CLASS.has(product.code) ? index.exporters.find(entry => entry.exporter === code) : undefined
  const excluded = index.bilateral.excluded.filter(item => item.product === product.code)
  return {
    meta: {
      country: code,
      countryName: name(code),
      product,
      unit: 'tonnes',
      publishedAt: index.published_at ?? null,
      sources: shard.sources.map(item => ({
        source: item.source,
        measure: item.measures.join(', '),
        firstPeriod: item.first_period ?? '',
        lastPeriod: item.last_period ?? '',
        reporters: item.reporters,
        basis: item.partner_bases.slice(0, 2).map(b => b.text).join('; ')
      })),
      duplicatesDropped: shard.duplicates_dropped,
      notes: [
        ...shard.notes,
        ...(excluded.length ? [`Not in tonnes, so not shown: ${excluded.map(item => `${item.source} ${item.reporter} ${item.flow} (${item.unit})`).join(', ')}.`] : [])
      ],
      mirror: mirrorEntry ? {
        exporter: mirrorEntry.exporter,
        name: mirrorEntry.name,
        mirror: mirrorEntry.mirror,
        direct: mirrorEntry.direct,
        blind_spots: mirrorEntry.blind_spots
      } : null
    },
    products,
    countries,
    names,
    pairs,
    reportedTotals: shard.totals.filter(([reporter]) => reporter === code).map(([, flow, period, source, t]) => ({
      dir: flow === 'imports' ? 'in' as const : 'out' as const,
      period,
      t,
      source
    }))
  }
}

export async function loadGlobalTrade(root: string, view: string, params: URLSearchParams, signal?: AbortSignal) {
  if (view === 'overview') return overview(root, params, signal)
  if (view === 'country') return country(root, params, signal)
  if (view === 'bilateral') return bilateral(root, params, signal)
  if (view === 'relevance') return relevance(root, signal)
  throw new HttpRequestError(`Unknown global trade view: ${view}`, 404)
}
