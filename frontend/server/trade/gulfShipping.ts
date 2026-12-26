import { datasetStamp, readDatasetText } from '../storage/datasets.ts'
import { loadPortWatch, loadPortWatchSeries } from './portwatch.ts'
import { indexJodiFlow, loadGlobalTrade } from './globalTrade.ts'
import {
  baselineWindows, buildEntity, CHOKEPOINT_FIELDS, CHOKEPOINTS, GROUP, monthlyMeans, partnerPanel, portGroups, PORT_FIELDS,
  qualityFlags, saudiCrossCheck, strictSum, summaryView, type DailyRow, type GulfShippingResponse, type PortMeta, type SaudiCrossCheck
} from '../../shared/lib/gulfShipping.ts'
import type { PortWatchSeriesRow } from '../../shared/types/portwatch.ts'

// /api/hormuz/shipping: the one backend for the Hormuz & Gulf Oil Flows page and
// the Market Pulse summary. Chokepoints and Gulf/Red Sea/Gulf of Oman terminal groups vs pre-disruption normal, plus a
// monthly Saudi cross-check against JODI and partner-reported imports. Reads committed data only; collects nothing.

const SINCE = '2023-01-01'
const CROSS_CHECK_SINCE = '2025-03'
const message = (error: unknown) => error instanceof Error ? error.message : 'Unavailable'
const text = (value: unknown) => typeof value === 'string' ? value : ''

function daily(rows: PortWatchSeriesRow[], fields: string[]): DailyRow[] {
  return rows.map(r => ({
    date: r.date, observed: r.observed === true, provisional: r.provisional === true,
    values: Object.fromEntries(fields.map(f => [f, typeof r[f] === 'number' ? r[f] as number : null]))
  }))
}

const JODI_FILE = 'data/clean/jodi/crude_exports_kbd.csv'

async function crossCheck(root: string, saudiGulf: DailyRow[], yanbu: DailyRow[], window: { from: string; to: string } | null): Promise<SaudiCrossCheck> {
  const jodiAll = indexJodiFlow(await readDatasetText(root, JODI_FILE), 'CRUDEOIL', 'TOTEXPSB').get('SA') ?? new Map()
  const jodi = new Map([...jodiAll].map(([k, v]) => [k, v.value]))
  const lastJodi = [...jodi.keys()].sort().at(-1) ?? ''
  let partner: ReturnType<typeof partnerPanel> | null = null
  if (window && lastJodi) {
    try {
      const bilateral = await loadGlobalTrade(
        root,
        'bilateral',
        new URLSearchParams({
          product: 'crude',
          country: 'SA'
        })
      ) as { pairs: Parameters<typeof partnerPanel>[0] }
      const months: string[] = []
      for (let k = window.from.slice(0, 7); k <= lastJodi; k = nextMonth(k)) months.push(k)
      const panel = partnerPanel(bilateral.pairs, months)
      partner = panel.panel.length ? panel : null
    } catch { partner = null }
  }
  return saudiCrossCheck({
    saudiGulf: monthlyMeans(saudiGulf, PORT_FIELDS.loading), yanbu: monthlyMeans(yanbu, PORT_FIELDS.loading),
    jodi, partner, window, since: CROSS_CHECK_SINCE
  })
}
const nextMonth = (k: string) => {
  const y = +k.slice(0, 4), m = +k.slice(5, 7)
  return m === 12 ? `${y + 1}-01` : `${y}-${String(m + 1).padStart(2, '0')}`
}

let cache: { key: string; value: GulfShippingResponse } | null = null

export async function loadGulfShipping(root: string, view: 'full' | 'summary' = 'full'): Promise<GulfShippingResponse> {
  const value = await loadFull(root)
  return view === 'summary' ? summaryView(value) : value
}

async function loadFull(root: string): Promise<GulfShippingResponse> {
  const empty: GulfShippingResponse = {
    loadedAt: new Date().toISOString(), error: null, attribution: '', windows: [], provisionalDays: 14, freshnessDays: 14,
    datasets: { chokepoints: { lastDate: '', lastSuccessAt: '', sourceUpdatedAt: '' }, ports: { lastDate: '', lastSuccessAt: '', sourceUpdatedAt: '' } },
    chokepoints: [], ports: [], crossCheck: null, crossCheckError: null, flags: []
  }
  try {
    const overview = await loadPortWatch(root)
    if (!overview.available) return { ...empty, error: overview.error }
    // Generation-keyed: content-addressed objects only change when a collector commits a new generation.
    const jodiStamp = await datasetStamp(root, JODI_FILE)
    const key = `${overview.committed_at}|${jodiStamp}`
    if (cache?.key === key) return { ...cache.value, loadedAt: empty.loadedAt }
    const windows = baselineWindows(overview.events)
    const dataset = (d: 'chokepoints' | 'ports') => ({
      lastDate: overview.dataset_dates[d].last_date,
      lastSuccessAt: text(overview.datasets[d]?.last_success_at),
      sourceUpdatedAt: text(overview.datasets[d]?.source_updated_at),
      status: text(overview.datasets[d]?.status),
      lastAttemptAt: text(overview.datasets[d]?.last_attempt_at)
    })
    const chokeFields = Object.values(CHOKEPOINT_FIELDS)
    const chokepoints = await Promise.all(CHOKEPOINTS.map(async c => {
      const series = await loadPortWatchSeries(root, 'chokepoints', c.id)
      return buildEntity({ id: c.id, label: c.label, kind: 'chokepoint', note: '', members: [{ id: c.id, name: c.label }] },
        daily(series.rows, chokeFields), CHOKEPOINT_FIELDS, windows, SINCE, overview.dataset_dates.chokepoints.last_date)
    }))
    const ports = overview.entities.filter(e => e.dataset === 'ports') as PortMeta[]
    const portFields = Object.values(PORT_FIELDS)
    const memberRows = new Map<string, DailyRow[]>()
    const groups = portGroups(ports)
    await Promise.all([...new Set(groups.flatMap(g => g.members.map(m => m.entity_id)))].map(async id => {
      memberRows.set(id, daily((await loadPortWatchSeries(root, 'ports', id)).rows, portFields))
    }))
    const sums = new Map(groups.map(g => [g.id, strictSum(g.members.map(m => memberRows.get(m.entity_id) ?? []), portFields)]))
    const portEntities = groups.map(g => buildEntity(
      { id: g.id, label: g.label, kind: 'ports', note: g.note, members: g.members.map(m => ({ id: m.entity_id, name: m.entity_name })) },
      sums.get(g.id)!, PORT_FIELDS, windows, SINCE, overview.dataset_dates.ports.last_date))
    const pre = windows.find(w => w.id === 'pre_hormuz') ?? null
    let check: SaudiCrossCheck | null = null, checkError: string | null = null
    try {
      check = await crossCheck(root, sums.get(GROUP.saudiGulf) ?? [], sums.get(GROUP.yanbu) ?? [], pre && { from: pre.from, to: pre.to })
    }
    catch (error) { checkError = message(error) }
    const value: GulfShippingResponse = {
      ...empty, attribution: overview.attribution, windows, provisionalDays: overview.provisional_days, freshnessDays: overview.freshness_days,
      datasets: { chokepoints: dataset('chokepoints'), ports: dataset('ports') }, chokepoints, ports: portEntities,
      crossCheck: check, crossCheckError: checkError, flags: qualityFlags(portEntities, check, chokepoints, windows)
    }
    cache = { key, value }
    return value
  } catch (error) { return { ...empty, error: message(error) } }
}
