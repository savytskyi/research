import type { EnergyHistory, EnergyPoint, EnergySeries } from '../../shared/types/energy.ts'
import { annualGrowth } from './longTerm.ts'

export function oilCandidate(series: EnergySeries[]) {
  return series.find(s => s.source === 'Energy Institute' && s.product === 'total_oil' && s.metric === 'consumption' && s.frequency === 'annual' && s.unit === 'kb/d')
    || series.find(s => s.source === 'JODI' && s.product === 'total_petroleum_products' && s.metric === 'consumption' && s.frequency === 'monthly' && s.unit === 'kb/d')
}
export function energyCandidate(series: EnergySeries[]) {
  const annual = series.filter(s => s.source === 'Energy Institute' && s.product === 'all_energy' && s.frequency === 'annual' && s.unit === 'EJ')
  return annual.find(s => s.metric === 'consumption') || annual.find(s => s.metric === 'supply')
}

/** Independent files must stay usable when another history is unavailable. */
export async function loadMacroHistories(series: Array<Pick<EnergySeries, 'id' | 'title'>>, load: (id: string) => Promise<EnergyHistory>) {
  const results = await Promise.allSettled(series.map(s => load(s.id)))
  const histories: EnergyHistory[] = [], failures: Array<{ id: string; title: string; detail: string }> = []
  results.forEach((result, index) => {
    if (result.status === 'fulfilled') histories.push(result.value)
    else failures.push({
      id: series[index].id,
      title: series[index].title,
      detail: result.reason instanceof Error ? result.reason.message : 'History unavailable'
    })
  })
  return { histories, failures }
}
const days = (year: number) => (Date.UTC(year + 1, 0, 1) - Date.UTC(year, 0, 1)) / 86400000

/** Annual barrels; no mass/volume assumptions and no partial-year extrapolation. */
export function annualOil(history: EnergyHistory): EnergyPoint[] {
  if (!oilCandidate([history.meta])) return []
  if (history.meta.frequency === 'annual') return history.points.map(p => {
    const value = p.value == null || !Number.isFinite(p.value) || p.value < 0 ? null : p.value * 1000 * days(Number(p.date.slice(0, 4)))
    return { date: p.date, value: value != null && Number.isFinite(value) ? value : null }
  })
  const years = new Map<number, Map<number, number | null>>()
  for (const p of history.points) {
    const year = Number(p.date.slice(0, 4)), month = Number(p.date.slice(5, 7))
    if (!Number.isInteger(year) || !Number.isInteger(month) || month < 1 || month > 12 || p.date !== `${year}-${String(month).padStart(
      2,
      '0'
    )}-01`) throw new Error('Invalid calendar month for oil observation')
    const months = years.get(year) || new Map<number, number | null>()
    if (months.has(month)) throw new Error('Duplicate monthly oil observation')
    months.set(month, p.value)
    years.set(year, months)
  }
  return [...years].sort(([a], [b]) => a - b).map(([year, months]) => ({ date: `${year}-01-01`,
    value: months.size !== 12 || [...months.values()].some(v => v == null || !Number.isFinite(v) || v < 0) ? null
      : [...months].reduce((sum, [month, value]) => sum + value! * 1000 * new Date(Date.UTC(year, month, 0)).getUTCDate(), 0) }))
}

export function ratio(numerator: EnergyPoint[], denominator: EnergyPoint[], scale = 1): EnergyPoint[] {
  const values = new Map(denominator.map(p => [p.date.slice(0, 4), p.value]))
  return numerator.map(p => {
    const d = values.get(p.date.slice(0, 4))
    const value = p.value != null && Number.isFinite(p.value) && d != null && Number.isFinite(d) && d > 0 ? p.value / d * scale : null
    return { date: p.date, value: value != null && Number.isFinite(value) ? value : null }
  })
}

export type MacroChart = { id: string; title: string; unit: string; source: string; note: string; stale?: boolean; points: EnergyPoint[] }
export function deriveMacro(histories: EnergyHistory[]): MacroChart[] {
  const national = new Set(histories.map(h => h.meta.country))
  if (national.size !== 1 || national.has(null)) return []
  const wb = (id: string, unit: string) => histories.find(h => h.meta.source === 'World Bank' && h.meta.source_series_id === id && h.meta.unit === unit && h.meta.frequency === 'annual')
  const pop = wb('SP.POP.TOTL', 'people'), gdp = wb('NY.GDP.MKTP.KD', 'constant 2015 USD')
  const candidate = oilCandidate(histories.map(h => h.meta))
  const oil = histories.find(h => h.meta.id === candidate?.id)
  const result: MacroChart[] = []
  if (oil) {
    const annual = annualOil(oil)
    const source = `${oil.meta.source} + World Bank`
    const note = 'Annual barrels = kb/d × 1,000 × calendar days. JODI requires all 12 months, weighted by days. Matching years only; no interpolation. Source definitions are not spliced.'
    if (pop) result.push({ id: 'oil-capita', title: 'Oil consumption per capita', unit: 'bbl/person/year', source, note, points: ratio(annual, pop.points) })
    if (gdp) result.push({
      id: 'oil-gdp',
      title: 'Oil consumption / real GDP',
      unit: 'bbl/1,000 constant 2015 USD',
      source,
      note: `${note} GDP uses constant 2015 US$, not nominal dollars.`,
      points: ratio(
        annual,
        gdp.points,
        1000
      )
    })
    const growth = wb('NY.GDP.MKTP.KD.ZG', '%')
    if (growth) {
      // Average daily rate removes leap-year volume effects from consumption growth.
      const rate = annual.map(p => ({ ...p, value: p.value == null ? null : p.value / days(Number(p.date.slice(0, 4))) }))
      const lookup = new Map(growth.points.map(p => [p.date, p.value]))
      result.push({
        id: 'oil-growth-gap',
        title: 'Oil consumption growth minus real GDP growth',
        unit: 'percentage points',
        source,
        note: 'Year-on-year growth in average daily oil consumption minus World Bank real GDP growth. Exact consecutive years required; this is a difference, not elasticity.',
        points: annualGrowth(rate, 1).map(p => ({ ...p, value: p.value == null || lookup.get(p.date) == null ? null : p.value - lookup.get(p.date)! }))
      })
    }
  }
  const energySeries = energyCandidate(histories.map(h => h.meta))
  const energy = histories.find(h => h.meta.id === energySeries?.id)
  if (energy) {
    const source = 'Energy Institute + World Bank'
    const supply = energy.meta.metric === 'supply'
    const label = supply ? 'Total energy supply' : 'Energy consumption'
    const note = `Same-year EI ${label.toLowerCase()}. ${supply ? 'Supply is a primary-energy balance measure, not final energy consumed by end users. ' : ''}1 EJ = 10⁹ GJ = 10¹² MJ. Constant 2015 market-exchange-rate GDP; differs from World Bank PPP intensity.`
    if (pop) result.push({
      id: 'energy-capita',
      title: `${label} per capita`,
      unit: 'GJ/person/year',
      source,
      note,
      points: ratio(
        energy.points,
        pop.points,
        1e9
      )
    })
    if (gdp) result.push({
      id: 'energy-intensity',
      title: `${supply ? 'Total energy supply intensity' : 'Energy intensity'} / real GDP`,
      unit: 'MJ/constant 2015 USD',
      source,
      note,
      points: ratio(
        energy.points,
        gdp.points,
        1e12
      )
    })
  }
  return result
}
