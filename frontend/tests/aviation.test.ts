import test from 'node:test'
import assert from 'node:assert/strict'
import type { EnergyHistory, EnergyPoint } from '../shared/types/energy.ts'
import { aviationComparison, aviationData, aviationChartRows } from '../src/lib/aviation.ts'

function history(points: EnergyPoint[], frequency = 'daily', fuel = false): EnergyHistory {
  return { meta: { country: 'US', product: fuel ? 'jet_kerosene' : 'aviation', metric: fuel ? 'consumption' : 'flights',
    frequency, unit: fuel ? 'kb/d' : 'departures' }, points, warnings: [] } as EnergyHistory
}

test('rolling windows require consecutive calendar days and preserve real zero counts', () => {
  const points = Array.from({ length: 31 }, (_, i) => ({ date: `2024-01-${String(i + 1).padStart(2, '0')}`, value: i === 30 ? 0 : 10 }))
  assert.equal(aviationData(history(points)).at(-1)!.average30, 290 / 30)
  const missing = points.filter(p => p.date !== '2024-01-29')
  const stats = aviationData(history(missing)).at(-1)!
  assert.equal(stats.average7, null)
  assert.equal(stats.average30, null)
  const gaps = aviationChartRows(aviationData(history(missing)), 'daily')
  assert.equal(gaps.find(p => p.date === '2024-01-29')!.value, null)
  assert.equal(gaps.find(p => p.date === '2024-01-29')!.average7, null)
})

test('YoY, 2019 and seasonal normal use exact calendar periods, with no leap-day fallback', () => {
  const points = Array.from({ length: 7 }, (_, i) => ({ date: `${2019 + i}-02-01`, value: i === 6 ? 200 : 100 }))
  const stats = aviationData(history(points, 'monthly')).at(-1)!
  assert.equal(stats.yoy, 100)
  assert.equal(stats.versus2019, 100)
  assert.equal(stats.normal, 100)
  assert.equal(stats.average7, null)
  assert.equal(aviationData(history(points.filter(p => p.date !== '2022-02-01'), 'monthly')).at(-1)!.normal, null)
  const leap = aviationData(history([{ date: '2023-03-01', value: 50 }, { date: '2024-02-29', value: 100 }])).at(-1)!
  assert.equal(leap.yoy, null)
  assert.equal(leap.versus2019, null)
  assert.equal(aviationData(history([{ date: '2023-02-01', value: 0 }, { date: '2024-02-01', value: 10 }])).at(-1)!.yoy, null)
})

test('daily flights sum only complete months and remain distinct from fuel units', () => {
  const daily = Array.from({ length: 29 }, (_, i) => ({ date: `2024-02-${String(i + 1).padStart(2, '0')}`, value: 10 }))
  const fuel = history([{ date: '2024-02-01', value: 50 }], 'monthly', true)
  const result = aviationComparison(history(daily), fuel)
  assert.equal(result.points[0].activity, 290)
  assert.equal(result.points[0].fuel, 50)
  assert.equal(result.points[0].activityIndex, 100)
  assert.equal(result.points[0].fuelIndex, 100)
  assert.equal(aviationComparison(history(daily.slice(1)), fuel).points[0].activity, null)
  assert.equal(aviationComparison(history(daily.map((p, i) => i === 4 ? { ...p, value: null } : p)), fuel).points[0].activity, null)
  assert.equal(aviationComparison(history(daily), { ...fuel, meta: { ...fuel.meta, country: 'DE' } }).points.length, 0)
})

test('annual fuel rates are day-weighted, quantities summed, and all 12 months required', () => {
  const months = Array.from({ length: 12 }, (_, i) => ({ date: `2024-${String(i + 1).padStart(2, '0')}-01`, value: i === 1 ? 200 : 100 }))
  const annual = history([{ date: '2024-01-01', value: 10000 }], 'annual')
  const fuel = history(months, 'monthly', true)
  assert.equal(aviationComparison(annual, fuel).points[0].fuel, (337 * 100 + 29 * 200) / 366)
  assert.equal(aviationComparison(annual, { ...fuel, points: months.slice(1) }).points[0].fuel, null)
  assert.equal(aviationComparison(annual, { ...fuel, meta: { ...fuel.meta, unit: 'kt' } }).points[0].fuel, 1300)
  assert.equal(aviationComparison(history(months, 'monthly'), history([{ date: '2024-01-01', value: 10 }], 'annual', true)).points.length, 0)
})

test('comparison retains missing months instead of connecting across gaps', () => {
  const activity = history([{ date: '2024-01-01', value: 100 }, { date: '2024-03-01', value: 300 }], 'monthly')
  const fuel = history([{ date: '2024-01-01', value: 10 }, { date: '2024-03-01', value: 20 }], 'monthly', true)
  const result = aviationComparison(activity, fuel)
  assert.equal(result.points.length, 3)
  assert.equal(result.points[1].activity, null)
  assert.equal(result.points[1].fuel, null)
  assert.equal(result.points[2].activityIndex, 300)
  assert.equal(result.points[2].fuelIndex, 200)
})

test('aviation ranges match the observation frequency and retain the latest observation', async () => {
  const { aviationRangesFor } = await import('../src/lib/aviation.ts')
  const { rangePoints } = await import('../src/lib/energy.ts')
  assert.deepEqual(aviationRangesFor('daily'), ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX'])
  assert.deepEqual(aviationRangesFor('monthly'), ['1Y', '3Y', '5Y', '10Y', 'MAX'])
  assert.deepEqual(aviationRangesFor('annual'), ['10Y', '20Y', '30Y', 'MAX'])
  const annual = [{ date: '2022-01-01', value: 10 }, { date: '2023-01-01', value: 20 }]
  for (const range of aviationRangesFor('annual')) assert.equal(rangePoints(annual, range).at(-1)?.value, 20)
})

test('weekly movement comparisons use 52 weeks and airport activity cannot match national fuel', () => {
  const weekly = history([{date:'2025-10-04',value:100},{date:'2026-10-03',value:120}], 'weekly')
  assert.ok(Math.abs(aviationData(weekly).at(-1)!.yoy! - 20) < 1e-9)
  const airport = history([{date:'2024-01-01',value:100}], 'monthly')
  airport.meta.facility = 'KJFK'
  assert.equal(aviationComparison(airport, history([{date:'2024-01-01',value:50}], 'monthly', true)).points.length, 0)
  assert.equal(aviationComparison(weekly, history([{date:'2024-01-01',value:50}], 'monthly', true)).points.length, 0)
})

test('synchronized indicators are used as the frontend analytical dataset', () => {
  const h = history([{date:'2026-10-09',value:20}])
  h.aviation_indicators = {
    frequency:'daily',
    points:[{
      date:'2026-10-09',
      value:20,
      average7:15,
      average30:10,
      yoy:2,
      normal:null,
      versus_normal:null,
      versus2019:null
    }],
    aggregates:{},
    interpretation:'Observed',
    yoy_method:'calendar',
    seasonal_method:'prior five years'
  }
  assert.equal(aviationData(h)[0].average7, 15)
})

test('weekly 2019 uses matching ISO week, and annual data have no seasonal deviation', () => {
  const weekly = history([{date:'2019-10-05',value:100},{date:'2026-10-03',value:120}], 'weekly')
  assert.ok(Math.abs(aviationData(weekly).at(-1)!.versus2019! - 20) < 1e-9)
  assert.equal(aviationData(history([{date:'2020-12-31',value:120}], 'weekly'))[0].versus2019, null)
  const annual = history(Array.from({length:7}, (_,i)=>({date:`${2019+i}-01-01`,value:100})), 'annual')
  assert.equal(aviationData(annual).at(-1)!.normal, null)
  assert.equal(aviationData(annual).at(-1)!.versus_normal, null)
})
