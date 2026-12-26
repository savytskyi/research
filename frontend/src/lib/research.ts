import type { EnergySeries, EnergyHistory } from '../../shared/types/energy.ts'
import { withGaps } from './energy.ts'
import { priorYear, fiveYearCutoff, freshness } from '../../shared/lib/energyIntegrity.ts'

const balanceMetrics = ['production','consumption','product_supplied','imports','exports','net_imports','net_exports','throughput','stocks','stock_change']
export const hasNumericData = (s: EnergySeries) => s.summary?.latest_value != null

export function sectionMatches(s: EnergySeries, section: string): boolean {
  switch (section) {
    case 'overview': return true
    case 'prices': return s.metric === 'price'
    case 'positioning': return ['positioning', 'open_interest'].includes(s.metric)
    case 'oil': return s.commodity === 'oil'
    case 'oil-balance': return s.commodity === 'oil' && balanceMetrics.includes(s.metric)
    case 'supply': return s.commodity === 'oil' && ['production', 'supply'].includes(s.metric)
    case 'production': return s.commodity === 'oil' && s.metric === 'production'
    case 'consumption': case 'demand': return s.commodity === 'oil' && ['consumption', 'product_supplied'].includes(s.metric)
    case 'products': return s.commodity === 'oil' && balanceMetrics.includes(s.metric) && ![
      'crude',
      'crude_and_feedstocks',
      'total_oil',
      'total_petroleum_products'
    ].includes(s.product)
    case 'refining': return s.commodity === 'oil' && [
      'crude',
      'crude_and_feedstocks',
      'total_oil',
      'total_petroleum_products',
      'refinery_feedstocks',
      'ngl',
      'additives_oxygenates',
      'other_hydrocarbons',
      'biofuels_blending'
    ].includes(s.product) && [
      'capacity',
      'throughput',
      'utilization'
    ].includes(s.metric)
    case 'trade': return ['imports', 'exports', 'net_imports', 'net_exports'].includes(s.metric)
    case 'inventories': return ['stocks', 'stock_change', 'storage'].includes(s.metric)
    case 'drilling': return s.source === 'BakerHughes' && s.country === 'US' && s.metric === 'rig_count'
    case 'shipping': return ['shipping_activity', 'port_activity'].includes(s.metric)
    case 'aviation': return s.metric === 'flights' && s.product === 'aviation'
    case 'gas-lng': return ['gas', 'lng'].includes(s.commodity)
    case 'macro': return ['World Bank', 'FRED'].includes(s.source)
    case 'long-term': return s.source === 'Energy Institute' && s.frequency === 'annual'
    case 'weather': return s.commodity === 'weather'
    default: return false
  }
}
export function preference(a: EnergySeries, b: EnergySeries) {
  return Number(!a.summary) - Number(!b.summary) || a.priority - b.priority || a.source.localeCompare(b.source) || a.id.localeCompare(b.id)
}
export function displayUnit(unit: string) {
  return unit === 'mb' ? 'million barrels' : unit === 'kb' ? 'thousand barrels' : unit
}
export function cohort(s: EnergySeries) {
  return JSON.stringify([s.source, s.commodity, s.product, s.frequency, s.unit, s.scope, s.facility, s.origin_country, s.destination_country])
}
export function mergeHistory(histories: EnergyHistory[]) {
  const dates = new Map<string, { date: string; [key: string]: string | number | null }>()
  histories.forEach(h => withGaps(h.points, h.meta.frequency).forEach(p => {
    const row = dates.get(p.date) || { date: p.date }
    row[h.meta.id] = p.value
    dates.set(p.date, row)
  }))
  return [...dates.values()].sort((a,b) => a.date.localeCompare(b.date)).map(row => {
    histories.forEach(h => {
      row[h.meta.id] ??= null
    })
    return row
  })
}
export function percentile5y(history: EnergyHistory) {
  const valid = history.points.filter(p => p.value != null)
  const last = valid.at(-1)
  if (!last || ['annual', 'quarterly', 'hourly'].includes(history.meta.frequency)) return null
  const cutoff = fiveYearCutoff(last.date)
  const minimum = { monthly: 48, weekly: 208, daily: 1460, annual: Infinity, quarterly: Infinity, hourly: Infinity }[history.meta.frequency]
  const values = valid.filter(p => p.date >= cutoff && p.date < last.date).map(p => p.value!)
  if (values.length < minimum || valid[0].date > cutoff) return null
  return 100 * (values.filter(v => v < last.value!).length + values.filter(v => v === last.value).length / 2) / values.length
}

/** Same-source exact-period subtraction. Never substitutes missing counterpart with zero. */
export function netHistory(histories: EnergyHistory[], now = Date.now()): EnergyHistory | null {
  const left = histories.find(h => h.meta.metric === 'imports')
  const right = left && histories.find(h => h.meta.metric === 'exports' && balanceCohort(h.meta) === balanceCohort(left.meta) && h.meta.country === left.meta.country)
  if (!left || !right || histories.some(h => h.meta.metric === 'net_imports')) return null
  const a = new Map(left.points.map(p => [p.date, p.value]))
  const b = new Map(right.points.map(p => [p.date, p.value]))
  const points = [...new Set([
    ...a.keys(),
    ...b.keys()
  ])].sort().map(date => ({
    date,
    value:a.get(date) != null && b.get(date) != null ? a.get(date)!-b.get(date)! : null
  }))
  const latest = points.filter(p => p.value != null).at(-1)
  const previousDate = latest ? priorYear(latest.date, left.meta.frequency) : null
  const previous = points.find(p => p.date === previousDate)?.value
  const summary = latest ? { latest_date:latest.date, latest_value:latest.value!, previous_change:null, previous_pct:null,
    yoy_pct:previous != null && previous !== 0 ? (latest.value!-previous)/Math.abs(previous)*100 : null,
    yoy_basis:left.meta.frequency === 'weekly' ? '52 weeks' : 'same calendar period last year',
    seasonal_average:null, seasonal_min:null, seasonal_max:null, seasonal_difference:null, seasonal_years:0, percentile_5y:null as number | null } : null
  const inputs = [left, right].map(h => freshness(h.meta, now))
  const earliest = (key: 'last_success_at' | 'last_upstream_success_at') => inputs.every(s => s[key]) ? inputs.map(s => s[key]!).sort()[0] : null
  const warning_counts: Record<string, number> = {}
  inputs.forEach(s => Object.entries(s.warning_counts || {}).forEach(([key, count]) => {
    warning_counts[key] = (warning_counts[key] || 0) + count
  }))
  const derived_inputs = inputs.map(s => ({ id:s.id, metric:s.metric, latest_date:s.summary?.latest_date || null,
    last_period:s.last_period, freshness_status:s.freshness_status!, sync_status:s.sync_status || 'unknown',
    last_success_at:s.last_success_at || null, last_upstream_success_at:s.last_upstream_success_at || null }))
  let meta = freshness({ ...left.meta, id:`net-${left.meta.id}-${right.meta.id}`, metric:'net_imports',
    title:`${left.meta.product} net imports (imports − exports)`,
    source_series_id:`${left.meta.source_series_id} minus ${right.meta.source_series_id}`,
    metadata:{ definition:'Imports minus exports at matching periods; both inputs required.' },
    derived_inputs, summary, observations:points.length, first_date:points[0]?.date || '', last_period:points.at(-1)?.date || '',
    stale_after_days:Math.min(left.meta.stale_after_days, right.meta.stale_after_days),
    last_success_at:earliest('last_success_at'), last_upstream_success_at:earliest('last_upstream_success_at'),
    sync_status:inputs.every(s => s.sync_status === 'ok') ? 'ok' : 'partial', warning_counts,
    file:undefined, sha256:undefined, trade_points:undefined, pipeline_summary:undefined,
    upstream_fetch_status:undefined, normalization_status:undefined, cached_fallback:inputs.some(s => s.cached_fallback),
  }, now)
  const badInput = inputs.find(s => s.freshness_status !== 'fresh')
  if (meta.freshness_status === 'fresh' && badInput) meta = { ...meta, stale:true, freshness_status:badInput.freshness_status }
  const result = {
    meta,
    points,
    warnings:[
      ...left.warnings.map(w => ({
        ...w,
        detail:`Imports: ${w.detail}`
      })),
      ...right.warnings.map(w => ({
        ...w,
        detail:`Exports: ${w.detail}`
      }))
    ]
  }
  if (summary) summary.percentile_5y = percentile5y(result)
  return result
}

/** Bound concurrent history requests for large cross-country cohorts. */
export async function loadHistories(series: EnergySeries[], loader: (id: string) => Promise<EnergyHistory>) {
  const results: EnergyHistory[] = []
  let cursor = 0
  await Promise.all(Array.from({ length:Math.min(4,series.length) }, async () => {
    while (cursor < series.length) {
      const index = cursor++
      results[index] = await loader(series[index].id)
    }
  }))
  return results
}

/** Only the documented Eurostat monthly oil-balance components share a balance scope.
 * Keep the native SIEC code: bio-blended and non-blended products must not merge.
 * Emergency/territorial stock ownership and separate trade tables stay separate.
 */
export function balanceCohort(s: EnergySeries) {
  const parts = s.scope.split(':')
  if (s.source === 'Eurostat' && s.metadata.dataset === 'nrg_cb_oilm' &&
      ['IPRD','IMP','EXP','RI_OBS','GID_OBS','ND_TP','TO_RPI_RO','STK_CHG'].includes(parts[1])) {
    return cohort({ ...s, scope:`eurostat:monthly_balance:${parts.slice(2).join(':')}` })
  }
  return cohort(s)
}
