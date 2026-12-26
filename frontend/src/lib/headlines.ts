import type { EnergySeries } from '../../shared/types/energy.ts'
import { hasNumericData, preference } from './research.ts'

/** National headlines only. Eurostat flow and ownership distinctions stay explicit. */
export function headlineEligible(s: EnergySeries) {
  if (!hasNumericData(s) || s.facility || s.origin_country || s.destination_country) return false
  if (s.scope === 'national' || s.scope === 'ei_statistical_review') return true
  if (s.source !== 'Eurostat' || s.commodity !== 'oil' || s.frequency !== 'monthly' || s.unit !== 'kt') return false
  const [prefix, flow, product] = s.scope.split(':')
  if (prefix !== 'eurostat') return false
  if (s.metadata.dataset === 'nrg_cb_oilm') {
    const codes: Record<string,string[]> = { production:['IPRD'], imports:['IMP'], exports:['EXP'], throughput:['RI_OBS'], consumption:['GID_OBS'] }
    return !!codes[s.metric]?.includes(flow) && (s.metric === 'consumption' ? product === 'O4600' : product === 'O4100_TOT')
  }
  // National stocks, not emergency ownership subcategories or days of cover.
  return s.metadata.dataset === 'nrg_stk_oilm' && s.metric === 'stocks' && flow === 'STKCL_NAT' && product === 'O4100_TOT'
}
export function headlineOrder(a:EnergySeries, b:EnergySeries) {
  const ranked = (s:EnergySeries) => s.source === 'Eurostat' && s.scope.startsWith('eurostat:') ? {...s,priority:Math.max(s.priority,120)} : s
  return Number(a.frequency === 'annual') - Number(b.frequency === 'annual') || preference(ranked(a),ranked(b))
}
export function countryHeadlines(series:EnergySeries[]) {
  const candidates = series.filter(headlineEligible)
  const heads = ['production','consumption','throughput','imports','exports','net_imports','stocks','rig_count'].map(metric =>
    candidates.filter(s => s.metric === metric && s.commodity === 'oil' && (metric === 'consumption'
      ? ['total_petroleum_products','total_oil','total_liquids'].includes(s.product)
      : ['crude','total_oil','crude_and_condensate'].includes(s.product))).sort(headlineOrder)[0]).filter((s):s is EnergySeries => !!s)
  const gasCandidates = series.filter(s => hasNumericData(s) && !s.facility && !s.origin_country && !s.destination_country && s.country && s.source !== 'ENTSOG' &&
    (s.scope === 'national' || s.scope === 'ei_statistical_review' || s.metadata.level === 'country') && ['gas','lng'].includes(s.commodity))
  for (const metric of ['production','consumption','storage']) {
    const gas = gasCandidates.filter(s => s.metric === metric).sort(headlineOrder)[0]
    if (gas) heads.push(gas)
  }
  return heads
}
