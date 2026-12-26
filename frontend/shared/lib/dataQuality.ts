import type { AggregationLevel, EnergyCatalog, EnergySeries, NormalizationPlan, QualityFinding } from '../types/energy.ts'
import { RETIRED_SOURCES } from './energyIntegrity.ts'

/**
 * Mirrors energy/quality.py (comparability, delay_status). Quality findings and
 * normalization plans are computed in Python at publish time; this module only
 * reads them, classifies time-dependent freshness, and gates comparisons.
 */

export type DelayStatus = 'current' | 'awaiting_release' | 'source_delayed' | 'unverified_delay'
  | 'sync_failed' | 'sync_stale' | 'missing' | 'invalid' | 'archival'

export const SYNC_STALE_DAYS: Record<string, number> = { hourly: 2, daily: 4, weekly: 9, monthly: 15, quarterly: 15, annual: 15 }
const GEOGRAPHIC_REGIONS = new Set(['Africa', 'Americas', 'Antarctica', 'Asia', 'Europe', 'Oceania'])
const DAY = 86_400_000

export const delayInfo: Record<DelayStatus, { label: string; tone: 'positive' | 'neutral' | 'warning' | 'negative'; detail: string }> = {
  current: { label: 'Current', tone: 'positive', detail: 'Latest observation is within the source’s normal reporting lag.' },
  awaiting_release: {
    label: 'Release due',
    tone: 'neutral',
    detail: 'A scheduled release time has passed; it is still within the normal holiday/collection grace period.'
  },
  source_delayed: {
    label: 'Source delayed',
    tone: 'warning',
    detail: 'Our collector ran successfully, but the publisher has not released the expected period. This is a reporting delay, not a broken sync.'
  },
  unverified_delay: {
    label: 'Stale · sync unverified',
    tone: 'warning',
    detail: 'Data is older than expected and no upstream collection evidence exists, so a late publisher cannot be told apart from a collector problem.'
  },
  sync_failed: { label: 'Sync failed', tone: 'negative', detail: 'The latest refresh failed or was blocked. The last successful snapshot is shown.' },
  sync_stale: {
    label: 'Sync not running',
    tone: 'negative',
    detail: 'No successful sync within the expected cadence for this frequency. The job may not be scheduled or is failing silently.'
  },
  missing: { label: 'No numeric data', tone: 'warning', detail: 'The series has no numeric observation.' },
  invalid: { label: 'Invalid date', tone: 'negative', detail: 'The latest observation date is in the future or malformed; freshness cannot be confirmed.' },
  archival: { label: 'Archival', tone: 'neutral', detail: 'Discontinued or archival series; no further releases are expected.' },
}

export const findingLabels: Record<string, string> = {
  negative_value: 'Impossible negative value', out_of_range: 'Implausible value', unit_metric_mismatch: 'Unit cannot measure metric',
  scale_break: 'Suspected ×1000 unit slip', level_shift: 'Level shift', outlier_spike: 'Isolated spike', future_period: 'Future period',
  mixed_original_units: 'Mixed source units', large_revision: 'Large revision', duplicate_series: 'Duplicates another series',
}

const days = (value: string | null | undefined, now: number) => value ? (now - Date.parse(value)) / DAY : NaN

export function delayStatus(meta: EnergySeries, now = Date.now()): {
  status: DelayStatus;
  broken: boolean;
  syncEvidence: 'upstream' | 'normalization' | 'none';
  syncAgeDays: number | null
} {
  const upstream = meta.last_upstream_success_at
  const syncEvidence = upstream ? 'upstream' : meta.last_success_at ? 'normalization' : 'none'
  const syncAge = days(upstream || meta.last_success_at, now)
  const base = { syncEvidence, syncAgeDays: Number.isFinite(syncAge) ? Math.round(syncAge * 100) / 100 : null } as const
  const result = (status: DelayStatus) => ({ ...base, status, broken: status === 'sync_failed' || status === 'sync_stale' })
  if (meta.metadata?.archival) return result('archival')
  if (meta.freshness_status === 'missing' || !meta.summary?.latest_date) return result('missing')
  if (meta.freshness_status === 'future' || meta.freshness_status === 'invalid') return result('invalid')
  if ((meta.sync_status && meta.sync_status !== 'ok') || meta.upstream_fetch_status === 'error') return result('sync_failed')
  if (base.syncAgeDays != null && base.syncAgeDays > (SYNC_STALE_DAYS[meta.frequency] ?? 15)) return result('sync_stale')
  if (meta.freshness_status !== 'stale') return result(meta.release_state === 'awaiting' ? 'awaiting_release' : 'current')
  return result(syncEvidence === 'upstream' ? 'source_delayed' : 'unverified_delay')
}

export function aggregationLevel(meta: EnergySeries): AggregationLevel {
  if (meta.provenance?.aggregation_level) return meta.provenance.aggregation_level
  if (meta.origin_country && meta.destination_country) return 'bilateral'
  if (meta.facility) return 'facility'
  if (meta.country) return 'country'
  const region = (meta.region || '').trim()
  if (['world', 'global'].includes(region.toLowerCase())) return 'world'
  return GEOGRAPHIC_REGIONS.has(region) ? 'region' : 'analytical_region'
}

export function normalizationPlan(meta: EnergySeries): NormalizationPlan {
  return meta.provenance?.normalization || { target_unit: meta.unit, method: 'identity', factor: 1, note: null }
}

function periodDays(date: string, frequency: string) {
  const d = new Date(`${date.slice(0, 10)}T00:00:00Z`)
  const monthDays = (offset: number) => new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + offset + 1, 0)).getUTCDate()
  switch (frequency) {
    case 'daily': return 1
    case 'weekly': return 7
    case 'monthly': return monthDays(0)
    case 'quarterly': return monthDays(0) + monthDays(1) + monthDays(2)
    case 'annual': return new Date(Date.UTC(d.getUTCFullYear(), 2, 0)).getUTCDate() === 29 ? 366 : 365
    default: return null
  }
}

/** Value in the plan's canonical unit; period_days uses each period's exact calendar days. */
export function normalizedValue(value: number | null, plan: NormalizationPlan, date: string, frequency: string) {
  if (value == null) return null
  if (plan.method !== 'period_days') return value * plan.factor
  const n = periodDays(date, frequency)
  return n ? value * plan.factor / n : null
}

const CRUDE = new Set(['crude', 'crude_and_condensate', 'crude_and_equivalents', 'crude_ngl_other', 'crude_and_feedstocks', 'condensate'])
const LIQUIDS = new Set(['total_liquids', 'total_oil', 'other_liquids', 'total_petroleum_products', 'crude_ngl_other'])
const FLOWS = new Set([
  'production',
  'consumption',
  'imports',
  'exports',
  'net_imports',
  'net_exports',
  'throughput',
  'product_supplied',
  'supply',
  'stock_change'
])
const STOCKS = new Set(['stocks', 'storage', 'reserves'])

function productReason(a: string, b: string) {
  const crudeOnly = (p: string) => CRUDE.has(p) && !LIQUIDS.has(p), liquidsOnly = (p: string) => LIQUIDS.has(p) && !CRUDE.has(p)
  if ((crudeOnly(a) && liquidsOnly(b)) || (crudeOnly(b) && liquidsOnly(a))) {
    const [crude, total] = crudeOnly(a) ? [a, b] : [b, a]
    return `Crude (${crude}) and total liquids/products (${total}) are different concepts`
  }
  if ((CRUDE.has(a) && CRUDE.has(b)) || (LIQUIDS.has(a) && LIQUIDS.has(b))) return `Related but non-identical definitions: ${a} vs ${b}`
  return `Different products: ${a} vs ${b}`
}

function metricReason(a: string, b: string) {
  if (new Set([
    a,
    b
  ]).size === 2 && [
    a,
    b
  ].includes('consumption') && [
    a,
    b
  ].includes('product_supplied')) return 'Product supplied is a demand proxy, not measured consumption'
  const stock = STOCKS.has(a) ? a : STOCKS.has(b) ? b : null
  const flow = FLOWS.has(a) ? a : FLOWS.has(b) ? b : null
  if (stock && flow) return `Stock level (${stock}) and flow (${flow}) are different quantities`
  return `Different measures: ${a} vs ${b}`
}

export type Comparability = { status: 'comparable' | 'convertible' | 'not_comparable'; reasons: string[]; unit: string | null }

/** Can b share an axis with a? Mirrors energy.quality.comparability. Never resamples. */
export function comparability(a: EnergySeries, b: EnergySeries): Comparability {
  const reasons: string[] = []
  if (a.commodity !== b.commodity) reasons.push(`Different commodities: ${a.commodity} vs ${b.commodity}`)
  else if (a.product !== b.product) reasons.push(productReason(a.product, b.product))
  if (a.metric !== b.metric) reasons.push(metricReason(a.metric, b.metric))
  const la = aggregationLevel(a), lb = aggregationLevel(b)
  if (la !== lb) reasons.push(`Different aggregation levels: ${la} vs ${lb}`)
  else if (([
    'country',
    'region',
    'facility',
    'origin_country',
    'destination_country'
  ] as const).some(k => (a[k] ?? null) !== (b[k] ?? null))) reasons.push('Different geography')
  else if ([
    'region',
    'analytical_region',
    'world'
  ].includes(la) && a.source !== b.source) reasons.push(`Regional aggregates from ${a.source} and ${b.source} may cover different member countries`)
  if (a.scope !== b.scope) reasons.push(`Different scopes: ${a.scope} vs ${b.scope}`)
  if (a.frequency !== b.frequency) reasons.push(`Different frequencies: ${a.frequency} vs ${b.frequency} (no resampling is applied)`)
  const pa = normalizationPlan(a), pb = normalizationPlan(b)
  if (pa.target_unit !== pb.target_unit) reasons.push(`Incompatible units: ${a.unit} vs ${b.unit}`)
  if (reasons.length) return { status: 'not_comparable', reasons, unit: null }
  if (a.unit === b.unit) return { status: 'comparable', reasons: [], unit: a.unit }
  return { status: 'convertible', reasons: [`Both shown in ${pa.target_unit}: ${a.unit} and ${b.unit} normalized`], unit: pa.target_unit }
}

export type QualityIssue = QualityFinding & { series_id: string; source: string; title: string; geography: string | null; unit: string }
export type SourceQualityRow = {
  source: string;
  series: number;
  current: number;
  delayed: number;
  broken: number;
  missing: number;
  errors: number;
  warnings: number
}
export type QualityOverview = {
  generated_at: string; published_at: string | null; series: number
  delay: Partial<Record<DelayStatus, number>>; quality: Record<string, number>; findings: Record<string, number>
  coverage: { missing_series: number; missing_value_series: number; missing_period_series: number; sources_without_data: string[] }
  failed_syncs: Array<{ source: string; dataset: string; status: string; detail: string | null }>
  sources: SourceQualityRow[]; issues: QualityIssue[]; issues_total: number
}

const SEVERITY: Record<string, number> = { error: 0, warning: 1, info: 2 }
const DELAYED: DelayStatus[] = ['source_delayed', 'unverified_delay']

/** Compact health summary of a catalog whose series already carry freshness(). Retired sources are not collection. */
export function qualityOverview(input: Pick<EnergyCatalog, 'series' | 'sync_runs' | 'published_at'>, now = Date.now(), maxIssues = 60): QualityOverview {
  const catalog = { ...input, series: input.series.filter(s => !RETIRED_SOURCES.has(s.source)),
    sync_runs: input.sync_runs.filter(r => !RETIRED_SOURCES.has(r.source)) }
  const delay: Partial<Record<DelayStatus, number>> = {}, quality: Record<string, number> = {}, findings: Record<string, number> = {}
  const sources = new Map<string, SourceQualityRow & { numeric: number }>()
  const issues: QualityIssue[] = []
  let missingValues = 0, missingPeriods = 0
  for (const s of catalog.series) {
    const d = delayStatus(s, now).status
    delay[d] = (delay[d] || 0) + 1
    const status = s.quality?.status || 'unchecked'
    quality[status] = (quality[status] || 0) + 1
    Object.entries(s.quality?.counts || {}).forEach(([code, n]) => {
      findings[code] = (findings[code] || 0) + n
    })
    if (s.warning_counts?.missing_value) missingValues += 1
    if (s.warning_counts?.missing_periods) missingPeriods += 1
    const row = sources.get(s.source) || { source: s.source, series: 0, current: 0, delayed: 0, broken: 0, missing: 0, errors: 0, warnings: 0, numeric: 0 }
    row.series += 1
    row.current += Number(d === 'current' || d === 'awaiting_release')
    row.delayed += Number(DELAYED.includes(d))
    row.broken += Number(d === 'sync_failed' || d === 'sync_stale')
    row.missing += Number(d === 'missing')
    row.errors += Number(status === 'error')
    row.warnings += Number(status === 'warning')
    row.numeric += Number(s.summary?.latest_value != null)
    sources.set(s.source, row)
    for (const f of s.quality?.findings || []) if (f.severity !== 'info') issues.push({
      ...f,
      series_id: s.id,
      source: s.source,
      title: s.title,
      geography: s.country || s.region,
      unit: s.unit
    })
  }
  issues.sort((a, b) => SEVERITY[a.severity] - SEVERITY[b.severity] || (b.period || '').localeCompare(a.period || '') || a.source.localeCompare(b.source))
  const rows = [...sources.values()]
  return {
    generated_at: new Date(now).toISOString(),
    published_at: catalog.published_at,
    series: catalog.series.length,
    delay,
    quality,
    findings,
    coverage: { missing_series: delay.missing || 0, missing_value_series: missingValues, missing_period_series: missingPeriods,
      sources_without_data: rows.filter(r => !r.numeric).map(r => r.source).sort() },
    failed_syncs: catalog.sync_runs.filter(r => ![
      'ok',
      'up_to_date'
    ].includes(r.status)).map(r => ({
      source: r.source,
      dataset: r.dataset,
      status: r.status,
      detail: r.detail
    }))
      .sort((a, b) => Number(a.status !== 'error') - Number(b.status !== 'error') || a.source.localeCompare(b.source)),
    sources: rows.map(({ numeric: _numeric, ...row }) => row)
      .sort((a, b) => b.broken - a.broken || b.errors - a.errors || b.delayed - a.delayed || a.source.localeCompare(b.source)),
    issues: issues.slice(0, maxIssues),
    issues_total: issues.length,
  }
}
