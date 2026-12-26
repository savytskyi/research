import type { EnergyCatalog, SourceHealth } from '../types/energy.ts'
import { RETIRED_SOURCES } from './energyIntegrity.ts'

export function assessFeed(row: SourceHealth, now = Date.now()): SourceHealth {
  const age = (date?: string | null) => date ? (now - Date.parse(date)) / 86400000 : NaN
  const days = age(row.latest_observation)
  return { ...row, freshness_status: !row.numeric_records || !Number.isFinite(days) ? 'missing'
    : days < -1 ? 'future' : row.stale_after_days != null && days > row.stale_after_days ? 'stale' : 'fresh',
    sync_freshness: !Number.isFinite(age(row.last_success)) ? 'unknown'
      : age(row.last_success) > (row.sync_stale_after_days ?? 7) ? 'stale' : 'fresh' }
}

export function sourceHealthRows(catalog: EnergyCatalog, extra: Record<string,SourceHealth> = {}, now = Date.now()) {
  const summaries = catalog.source_summaries || {}
  const names = new Set([
    'JODI',
    'EIA',
    'CFTC',
    'ICE',
    'BakerHughes',
    'UN Comtrade',
    'Eurostat',
    'Energy Institute',
    'World Bank',
    'GIE AGSI',
    'GIE ALSI',
    'ENTSOG',
    'BTS',
    'NOAA Weather',
    ...Object.keys(summaries),
    ...Object.keys(catalog.source_health || {}),
    ...Object.keys(extra),
    ...catalog.sync_runs.map(r => r.source)
  ])
  return [...names].sort().map(source => {
    if (RETIRED_SOURCES.has(source)) {
      const summary = summaries[source]
      return { source, latest:summary?.latest_observation, lastSync:summary?.last_sync, frequency:summary?.frequencies.join(', '),
        records:summary?.records, status:'retired · archive retained, not collected', warning:false,
        detail:'Collection has ended. Stored history keeps its original source identity.' }
    }
    const summary = summaries[source]
    const feed = extra[source] ? assessFeed(
      extra[source],
      now
    ) : catalog.source_health?.[source] || (source.startsWith('GIE ') ? catalog.source_health?.GIE : undefined)
    const runs = catalog.sync_runs.filter(r => r.source === source || (source.startsWith('GIE ') && r.source === 'GIE'))
    const errors = runs.filter(r => !['ok','up_to_date'].includes(r.status))
    const numeric = summary?.numeric_series ?? extra[source]?.numeric_records ?? 0
    const collection = errors.length ? 'failed / partial' : feed?.status || (runs.length ? 'ok' : 'unknown')
    const stale = (summary?.stale_series || 0) > 0 || feed?.freshness_status === 'stale'
    const cached = numeric > 0 && (Boolean(summary?.cached_series) || !['ok','up_to_date'].includes(collection) || feed?.sync_freshness === 'stale')
    return {
      source,
      latest:summary?.latest_observation || feed?.latest_observation,
      lastSync:feed?.last_success || feed?.last_success_at || summary?.last_sync,
      frequency:summary?.frequencies.join(', ') || feed?.frequency,
      records:summary?.records ?? feed?.records,
      status:`${collection} · ${numeric ? stale ? 'stale data' : 'data available' : 'missing coverage'}${summary?.missing_series ? ` · ${summary.missing_series} missing series` : ''}${cached ? ' · cached fallback' : ''}${feed?.sync_freshness === 'stale' ? ' · stale sync' : ''}`,
      warning:!numeric || stale || cached || !['ok','up_to_date'].includes(collection),
      detail:[
        feed?.detail,
        ...errors.map(r => `${r.dataset}: ${r.detail || r.status}`),
        `${summary?.warning_count || 0} validation warnings`
      ].filter(Boolean).join('; ')
    }
  })
}
