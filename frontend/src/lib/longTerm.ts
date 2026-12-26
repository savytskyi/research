import type { EnergyHistory, EnergyPoint, EnergySeries } from '../../shared/types/energy.ts'

export const annualDefinitionKey = (s: EnergySeries) => JSON.stringify([
  s.source_series_id,
  s.unit,
  s.scope,
  s.commodity,
  s.product,
  s.metric,
  s.metadata.edition
])

export function usefulAnnualPoints(points: EnergyPoint[]): EnergyPoint[] {
  const first = points.findIndex(p => p.value != null)
  if (first < 0) return []
  let last = points.length - 1
  while (points[last].value == null) last--
  return points.slice(first, last + 1)
}

export function annualGrowth(points: EnergyPoint[], years: number): EnergyPoint[] {
  if (!Number.isInteger(years) || years < 1) throw new Error('Growth needs a positive calendar-year interval')
  const values = new Map(points.map(p => [Number(p.date.slice(0, 4)), p.value]))
  return points.map(p => {
    const prior = values.get(Number(p.date.slice(0, 4)) - years)
    const value = p.value != null && p.value >= 0 && prior != null && prior > 0
      ? (Math.pow(p.value / prior, 1 / years) - 1) * 100 : null
    return { date: p.date, value: value != null && Number.isFinite(value) ? value : null }
  })
}

const fuelProducts: Record<string, string> = { oil: 'total_oil', gas: 'natural_gas', coal: 'coal' }

export function structuralPair(series: EnergySeries[], commodity: string) {
  const units = commodity === 'oil' ? ['kb/d', 'Mt', 'EJ'] : commodity === 'gas' ? ['bcm', 'bcf/d', 'EJ'] : commodity === 'coal' ? ['EJ', 'Mt'] : []
  for (const unit of units) {
    const production = series.find(s => s.source === 'Energy Institute' && s.frequency === 'annual' && s.commodity === commodity && s.product === fuelProducts[commodity] && s.metric === 'production' && s.unit === unit)
    const consumption = production && series.find(s => s.source === production.source && s.frequency === production.frequency && s.country === production.country && s.commodity === production.commodity && s.product === production.product && s.metric === 'consumption' && s.unit === unit && s.scope === production.scope && s.metadata.edition === production.metadata.edition)
    if (production && consumption) return { production, consumption }
  }
  return null
}

export function structuralBalance(production: EnergyHistory, consumption: EnergyHistory, ratio = false): EnergyPoint[] {
  const a = production.meta, b = consumption.meta
  if (a.source !== 'Energy Institute' || b.source !== a.source || a.frequency !== 'annual' || b.frequency !== a.frequency ||
    !a.country || a.country !== b.country || a.unit !== b.unit || a.commodity !== b.commodity || a.product !== fuelProducts[a.commodity] || b.product !== a.product ||
    a.metadata?.edition !== b.metadata?.edition ||
    a.scope !== b.scope || a.metric !== 'production' || b.metric !== 'consumption') return []
  const values = new Map(consumption.points.map(p => [p.date, p.value]))
  return production.points.map(p => {
    const demand = values.get(p.date)
    const value = p.value == null || demand == null || (ratio && demand <= 0) ? null
      : ratio ? p.value / demand : p.value - demand
    return { date: p.date, value: value != null && Number.isFinite(value) ? value : null }
  })
}

export function mergeAnnual(histories: Array<{ key: string; points: EnergyPoint[] }>, range: string) {
  const dates = histories.flatMap(h => usefulAnnualPoints(h.points).map(p => Number(p.date.slice(0, 4))))
  if (!dates.length) return []
  const last = Math.max(...dates)
  const first = Math.max(Math.min(...dates), range === 'MAX' ? -Infinity : last - Number.parseInt(range))
  const maps = histories.map(h => ({ key: h.key, values: new Map(h.points.map(p => [Number(p.date.slice(0, 4)), p.value])) }))
  return Array.from({ length: last - first + 1 }, (_, i) => {
    const year = first + i
    return Object.fromEntries([
      [
        'date',
        `${year}-01-01`
      ],
      ...maps.map(h => [
        h.key,
        h.values.get(year) ?? null
      ])
    ]) as {
      date: string;
      [key: string]: string | number | null
    }
  })
}
