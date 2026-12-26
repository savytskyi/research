import type { EnergySeries, EnergyPoint } from '../../shared/types/energy.ts'

export function pipelineSeries(series: EnergySeries[], country?: string, view: 'corridors' | 'points' = 'corridors') {
  return series.filter(s => s.source === 'ENTSOG' && s.metadata.indicator === 'Physical Flow' && s.metadata.kind !== 'virtual_aggregate' &&
    (country ? s.metadata.level === 'point' && (s.origin_country === country || s.destination_country === country) : s.metadata.level === (view === 'points' ? 'point' : 'corridor')))
    .sort((a, b) => Number(a.metadata.kind === 'cross_border') - Number(b.metadata.kind === 'cross_border') || String(a.metadata.name).localeCompare(String(b.metadata.name)))
}

export function pipelineRelation(series: EnergySeries, country: string) {
  if (series.origin_country == null) return 'LNG → grid'
  return series.destination_country === country ? 'Imports' : 'Exports'
}

/** Backend totals share the exact same observations/summaries on every page. */
export function countryGasSeries(series: EnergySeries[], country: string) {
  return series.filter(s => s.source === 'ENTSOG' && s.country === country && s.metadata.level === 'country' && s.metadata.indicator === 'Physical Flow')
    .sort((a, b) => String(a.metadata.kind).localeCompare(String(b.metadata.kind)))
}

export function countryGasPartners(series: EnergySeries[], country: string) {
  return series.filter(s => s.source === 'ENTSOG' && s.metadata.level === 'partner' && s.metadata.indicator === 'Physical Flow' && (s.origin_country === country || s.destination_country === country))
    .sort((a, b) => (b.pipeline_summary?.current ?? -1) - (a.pipeline_summary?.current ?? -1))
}


/** Break chart lines at a scope change without modifying source observations. */
export function flowCoverageBreaks(points: EnergyPoint[]) {
  return points.flatMap((point, index) => {
    const previous = points[index - 1]
    return previous?.metadata?.coverage_signature && point.metadata?.coverage_signature && previous.metadata.coverage_signature !== point.metadata.coverage_signature
      ? [{ date: point.date, value: null }, point] : [point]
  })
}
