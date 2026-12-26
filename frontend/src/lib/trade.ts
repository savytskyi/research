import type { EnergySeries, EnergyPoint, EnergyCatalog } from '../../shared/types/energy.ts'

export const tradeProducts = [
  ['crude', 'Crude petroleum (may include condensate)'], ['condensate', 'Separately reported condensate'], ['gasoline', 'Gasoline / motor spirit'],
  ['diesel_gasoil', 'Diesel / gasoil'], ['jet_kerosene', 'Jet fuel / kerosene'],
  ['fuel_oil', 'Fuel oil'], ['lpg', 'LPG (propane + butanes)'], ['naphtha', 'Naphtha'],
  ['light_oils', 'Light oils (HS 271012)'], ['other_petroleum_oils', 'Other petroleum oils (HS 271019)'],
  ['propane', 'Propane'], ['butane', 'Butanes'], ['biodiesel_petroleum_blends', 'Petroleum containing biodiesel'],
  ['other_liquefied_gases', 'Other liquefied petroleum gases'], ['liquefied_olefins', 'Liquefied olefins'],
  ['petroleum_coke_uncalcined', 'Petroleum coke, not calcined'], ['petroleum_coke_calcined', 'Petroleum coke, calcined'],
  ['petroleum_bitumen', 'Petroleum bitumen'], ['petroleum_residues', 'Other petroleum residues'],
] as const
export const unresolved: Record<string, string> = {
  gasoline: 'HS 271012 combines gasoline with other light oils, including naphtha.',
  naphtha: 'HS 271012 combines naphtha with gasoline and other light oils.',
  diesel_gasoil: 'HS 271019 does not isolate diesel/gasoil from jet, fuel oil and other oils.',
  jet_kerosene: 'HS 271019 does not isolate jet/kerosene from diesel, fuel oil and other oils.',
  fuel_oil: 'HS 271019 does not isolate fuel oil from diesel, jet and other oils.',
}
export function tradeSeries(series: EnergySeries[], country: string, product: string, metric: string, unit: string, scope = 'national') {
  const matches = series.filter(s => s.source === 'UN Comtrade' && s.country === country && s.product === product && s.metric === metric && s.unit === unit && s.scope === scope)
  // Primary and alternate quantities are separate audited measures. Prefer the
  // primary measure when both use the same unit; never add them together.
  return matches.filter(s => s.metadata?.measure !== 'altQty' || !matches.some(other => other.metadata?.measure === 'qty' && other.origin_country === s.origin_country && other.destination_country === s.destination_country && other.metadata?.partner_code === s.metadata?.partner_code))
}
export function valueAt(points: EnergyPoint[], date: string): { value: number | null; status: string } {
  const point = points.find(p => p.date === date)
  return !point || point.metadata?.value_status === 'not_reported' ? { value: null, status: 'Not reported in synchronized data' }
    : point.value == null ? { value: null, status: 'Missing value' }
    : { value: point.value, status: point.value === 0 ? 'Reported zero' : 'Available' }
}

export function hasTradeData(catalog: EnergyCatalog, country?: string) {
  return catalog.series.some(s => s.source === 'UN Comtrade' && (!country || s.country === country)) ||
    (country ? !!catalog.trade_shards?.[country] : Object.keys(catalog.trade_shards || {}).length > 0)
}

export function partnerPeriod(national: EnergySeries | undefined, bilateral: EnergySeries[]) {
  return national?.last_period || bilateral.map(s => s.last_period).filter(Boolean).sort().at(-1)
}
