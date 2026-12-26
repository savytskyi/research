// The two adapters this phase ships: Energy explorer series (EIA, JODI, Eurostat, … via /api/energy/series) and
// continuous front-month futures bars (/api/charts/futures-bars). Search goes through /api/charts/datasets.

import { energyApi } from '../../lib/energy.ts'
import { cachedJson } from '../../lib/http.ts'
import type { EnergyHistory } from '../../../shared/types/energy.ts'
import { parseTime } from '@savytskyi/charts/core/time'
import type { ChartDataset, CurveDataset, DataQuality, Frequency, OhlcvDataset, SeriesDataset } from '@savytskyi/charts/core/types'
import { getJson, registerAdapter, type DatasetAdapter, type DatasetDescriptor } from './adapters.ts'

/** Shape of /api/charts/futures-bars (server/chartBars.ts). */
export type FuturesBarsPayload = {
  product: string; name: string; unit: string; interval: '1d' | '15m'; timezone: string
  bars: Array<{ t: string; o: number | null; h: number | null; l: number | null; c: number; v: number | null; contract: string }>
  rolls: Array<{ t: string; from: string; to: string }>
  coverageStart: string | null; source: string; error: string | null
  /** Bar-quality statement (server/chartBars.ts BarQuality); absent from older servers. */
  quality?: {
    basis: string; description: string; session: string; priceClose: string; volume: string; frontRule: string
    adjustment: string; frontVerified: boolean; singleContract?: boolean; completedSessionsOnly: boolean; lastBar: string | null
    holidayGaps: string[]; missingSessions: string[]; missingFrontBars: string[]; revisedBars: number; duplicateBars: number
  }
}

/** Server bar-quality block → the dataset's engine-neutral quality statement. */
export function barQuality(q: NonNullable<FuturesBarsPayload['quality']>): DataQuality {
  const list = (xs: string[]) => (xs.length > 4 ? `${xs.slice(0, 4).join(', ')} … (${xs.length})` : xs.join(', '))
  return {
    basis: q.basis === 'exchange-trades-bars' ? 'Exchange trade bars (IBKR TRADES), not snapshots' : q.basis,
    statements: [q.description, q.session, q.priceClose, q.volume, ...(q.singleContract ? [q.frontRule] : [
        `Front month: ${q.frontRule}`, `Prices are ${q.adjustment}: roll gaps are real price differences between contracts.`
      ]),
      ...(q.holidayGaps.length ? [`Exchange holidays without a session: ${list(q.holidayGaps)}.`] : [])],
    warnings: [
      ...(q.missingSessions.length ? [`Missing sessions (weekday, not a holiday): ${list(q.missingSessions)}.`] : []),
      ...(q.missingFrontBars.length ? [`No bar for the front contract on: ${list(q.missingFrontBars)}.`] : []),
      ...(q.revisedBars ? [`${q.revisedBars} bars were revised after first collection (latest values shown).`] : []),
      ...(q.duplicateBars ? [`${q.duplicateBars} duplicate bars were dropped.`] : []),
      ...(!q.singleContract && !q.frontVerified ? ['Front month is not verified for this interval: only the contracts collected intraday are available.'] : []),
      ...(!q.completedSessionsOnly ? ['The latest bars may belong to a session that is still trading.'] : []),
    ],
  }
}

/** Strictly increasing rows only; later duplicates and unparseable dates are dropped and counted. */
function increasing<T>(rows: T[], time: (row: T) => number | null): { kept: Array<[number, T]>; dropped: number } {
  const kept: Array<[number, T]> = []
  let dropped = 0
  for (const row of rows) {
    const t = time(row)
    if (t == null || (kept.length && t <= kept[kept.length - 1][0])) dropped++
    else kept.push([t, row])
  }
  return { kept, dropped }
}

export function energyToDataset(history: EnergyHistory): SeriesDataset {
  const { meta } = history
  const { kept, dropped } = increasing(history.points, p => parseTime(p.date))
  const notes = [`${meta.source} · ${meta.source_series_id ?? meta.id}`]
  if (dropped) notes.push(`${dropped} observations with a repeated or unreadable date were left out.`)
  if (meta.freshness_status === 'stale') notes.push('Stale: the latest observation is past its freshness threshold.')
  const frequency = meta.frequency as Frequency
  return {
    kind: 'series',
    meta: {
      id: `energy:${meta.id}`, title: meta.title, source: meta.source, unit: meta.unit, frequency,
      // Daily prices follow a trading calendar; calendar-day flows and stocks break on any missing day.
      calendar: frequency === 'daily' && /price/i.test(`${meta.metric} ${meta.unit}`) ? 'trading' : 'continuous',
      timeBasis: frequency === 'hourly' ? 'instant' : 'period', notes,
    },
    time: kept.map(([t]) => t),
    value: kept.map(([, p]) => (p.value == null || !Number.isFinite(p.value) ? null : p.value)),
  }
}

function futuresDecimals(product: string, unit: string) {
  return unit === 'USD/lb' || unit === 'USD/gallon' ? 4 : product === 'NG' || product === 'SI' ? 3 : 2
}

export function futuresToDataset(id: string, payload: FuturesBarsPayload): OhlcvDataset {
  if (payload.error) throw new Error(payload.error)
  const { kept, dropped } = increasing(payload.bars, b => parseTime(b.t))
  const intraday = payload.interval === '15m'
  const singleContract = payload.quality?.singleContract
  const notes = [
    singleContract ? payload.source : `${payload.source}. Continuous front month, unadjusted, with roll dates marked.`,
    ...(payload.coverageStart ? [singleContract
      ? `First stored bar ${payload.coverageStart.slice(0, 10)}.`
      : `Front series coverage begins ${payload.coverageStart.slice(0, 10)}.`] : []),
    ...(dropped ? [`${dropped} bars with a repeated time were left out.`] : []),
  ]
  return {
    kind: 'ohlcv',
    meta: {
      id, title: singleContract ? payload.name : `${payload.name} · front month`, source: 'IBKR', unit: payload.unit,
      frequency: intraday ? 'intraday' : 'daily', calendar: 'trading', timeBasis: intraday ? 'instant' : 'period',
      timezone: intraday ? payload.timezone : undefined, decimals: futuresDecimals(payload.product, payload.unit), notes,
      ...(payload.quality ? { quality: barQuality(payload.quality) } : {}),
    },
    time: kept.map(([t]) => t),
    open: kept.map(([, b]) => b.o),
    high: kept.map(([, b]) => b.h),
    low: kept.map(([, b]) => b.l),
    close: kept.map(([, b]) => b.c),
    volume: kept.map(([, b]) => b.v),
    events: payload.rolls.flatMap(r => {
      const t = parseTime(r.t)
      return t == null ? [] : [{
        time: t,
        label: `Roll ${r.from} → ${r.to}`,
        detail: `First bar of ${r.to}; ${r.from} expired. Unadjusted: the price step is the spread between the contracts.`
      }]
    }),
  }
}

/** Shape of /api/charts/futures-curve (server/chartBars.ts FuturesCurveResponse). */
export type FuturesCurvePayload = {
  product: string; name: string; unit: string; months: string[]
  /** 'rank': keys are contract ranks (M1…; server/chartArchival.ts), else delivery months. */
  basis?: 'rank'
  snapshots: Array<{ id: string; label: string; session: string; points: Array<{ month: string; close: number; volume: number | null }> }>
  notes: string[]; error: string | null
}

const MONTH = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export function curveToDataset(id: string, payload: FuturesCurvePayload): CurveDataset {
  if (payload.error) throw new Error(payload.error)
  const rank = payload.basis === 'rank'
  const decimals = futuresDecimals(payload.product, payload.unit)
  return {
    kind: 'curve',
    meta: {
      id, title: `${payload.name} · ${rank ? 'curve by contract rank' : 'futures curve'}`, source: rank ? 'EIA' : 'IBKR', unit: payload.unit,
      frequency: 'daily', timeBasis: 'period', decimals, notes: payload.notes,
      quality: rank ? {
        basis: 'EIA archival daily futures prices by contract rank (historical)',
        statements: ['One point per contract rank (M1 = prompt) as EIA published it for that date.',
          'The dated contract behind each rank, its delivery month and the roll dates are not in the data.'],
        warnings: ['Historical only: EIA discontinued these series.'],
      } : {
        basis: 'Exchange trade bars (IBKR TRADES) per contract, not snapshots',
        statements: ['One point per delivery month from IBKR daily TRADES bars. The provider close may be the exchange settlement.',
          'Unadjusted contract prices; a missing month means no bar was collected for that contract in that session.'],
        warnings: [],
      },
    },
    keys: rank ? 'rank' : 'contract',
    axis: rank
      ? { kind: 'category', label: 'Contract rank', categories: payload.months.map(m => ({ key: m, label: m })) }
      : {
        kind: 'category',
        label: 'Delivery month',
        categories: payload.months.map(m => ({
          key: m,
          label: `${MONTH[Number(m.slice(
            5,
            7
          )) - 1] ?? m.slice(
            5,
            7
          )} ${m.slice(
            2,
            4
          )}`
        }))
      },
    snapshots: payload.snapshots.map(s => ({
      id: s.id, label: s.label, asOf: Date.parse(`${s.session}T00:00:00Z`),
      points: s.points.map(p => ({ x: p.month, value: p.close, ...(p.volume != null ? { detail: `Volume ${p.volume.toLocaleString('en-US')}` } : {}) })),
    })),
  }
}

let searchAbort: AbortController | null = null

/** Search the chart catalog across all dataset namespaces. */
async function remoteSearch(query: string, signal?: AbortSignal): Promise<DatasetDescriptor[]> {
  const url = `/api/charts/datasets?q=${encodeURIComponent(query)}&limit=40`
  return (await getJson<{ datasets: DatasetDescriptor[] }>(url, signal)).datasets
}

export const energyAdapter: DatasetAdapter = {
  namespace: 'energy',
  async load(nativeId, signal): Promise<ChartDataset> {
    return energyToDataset(await energyApi.chart(nativeId, signal))
  },
}

// Linked charts use the same bars. Share pending reads without caching completed bars.
const getFuturesBars = cachedJson({ ttlMs: 0, maxEntries: 0 })

export const futuresAdapter: DatasetAdapter = {
  namespace: 'futures',
  async load(nativeId, signal) {
    const [product, interval = '1d', contract] = nativeId.split(':')
    const params = new URLSearchParams({ product, interval })
    if (contract) params.set('contract', contract)
    const payload = await getFuturesBars<FuturesBarsPayload>(`/api/charts/futures-bars?${params}`, signal)
    return futuresToDataset(`futures:${nativeId}`, payload)
  },
}

export const curveAdapter: DatasetAdapter = {
  namespace: 'curve',
  async load(nativeId, signal) {
    // `eia-rank:<product>`: EIA archival rank curves; otherwise an IBKR futures product's delivery-month curve.
    const url = nativeId.startsWith('eia-rank:')
      ? `/api/charts/archival-curve?product=${encodeURIComponent(nativeId.slice('eia-rank:'.length))}`
      : `/api/charts/futures-curve?product=${encodeURIComponent(nativeId)}`
    return curveToDataset(`curve:${nativeId}`, await getJson<FuturesCurvePayload>(url, signal))
  },
}

/** Search the builder's picker, aborting the previous keystroke's request. */
export async function searchAll(query: string): Promise<DatasetDescriptor[]> {
  searchAbort?.abort()
  searchAbort = new AbortController()
  return remoteSearch(query, searchAbort.signal)
}

let registered = false
export function registerDefaultAdapters(): void {
  if (registered) return
  registered = true
  registerAdapter(energyAdapter)
  registerAdapter(futuresAdapter)
  registerAdapter(curveAdapter)
}
