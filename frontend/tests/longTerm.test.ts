import test from 'node:test'
import assert from 'node:assert/strict'
import { annualDefinitionKey, annualGrowth, mergeAnnual, structuralBalance, structuralPair, usefulAnnualPoints } from '../src/lib/longTerm.ts'
import { availableRanges, rangePoints } from '../src/lib/energy.ts'
import type { EnergyHistory, EnergySeries } from '../shared/types/energy.ts'

const points = [{ date: '1965-01-01', value: 0 }, { date: '2010-01-01', value: 100 }, { date: '2015-01-01', value: 200 }, { date: '2020-01-01', value: 400 }]
test('CAGR uses exact calendar endpoints and invalid bases stay missing', () => {
  assert.ok(Math.abs(annualGrowth(points, 5).at(-1)!.value! - (Math.pow(2, 1 / 5) - 1) * 100) < 1e-10)
  assert.equal(annualGrowth(points, 1).at(-1)?.value, null)
  assert.equal(annualGrowth(points, 55).at(-1)?.value, null)
  assert.equal(annualGrowth([{ date: '2010-01-01', value: 1 }, { date: '2015-01-01', value: 0 }], 5).at(-1)?.value, -100)
  assert.throws(() => annualGrowth(points, 0))
})
test('annual ranges default options and union histories preserve every gap', () => {
  assert.deepEqual(availableRanges(points, 'annual'), ['10Y', '20Y', '30Y', 'MAX'])
  assert.equal(rangePoints(points, '20Y')[0].date, '2010-01-01')
  assert.equal(rangePoints(points, 'MAX').length, 4)
  const data = mergeAnnual([{ key: 'US', points }, { key: 'SA', points: [{ date: '2019-01-01', value: 4 }] }], '10Y')
  assert.equal(data.length, 11)
  assert.equal(data[9].SA, 4)
  assert.equal(data[9].US, null)
  assert.equal(data[10].SA, null)
})
test('implied balance is definition gated, exact-year aligned and never a trade metric', () => {
  const p = {
    meta: {
      source: 'Energy Institute',
      frequency: 'annual',
      commodity: 'oil',
      country: 'US',
      unit: 'kb/d',
      product: 'total_oil',
      scope: 'ei_statistical_review',
      metric: 'production'
    },
    points
  } as EnergyHistory
  const c = { meta: { ...p.meta, metric: 'consumption' }, points: [{ date: '2020-01-01', value: 200 }] } as EnergyHistory
  assert.equal(structuralBalance(p, c).at(-1)?.value, 200)
  assert.equal(structuralBalance(p, c, true).at(-1)?.value, 2)
  assert.equal(structuralBalance(p, c)[0].value, null)
  assert.deepEqual(structuralBalance(p, { ...c, meta: { ...c.meta, country: 'CN' } }), [])
  assert.deepEqual(structuralBalance(p, { ...c, meta: { ...c.meta, unit: 'Mt' } }), [])
  assert.equal(structuralBalance(p, { ...c, points: [{ date: '2020-01-01', value: 0 }] }, true).at(-1)?.value, null)
})

test('annual charts trim unavailable endpoints but preserve internal gaps and ratio overflow stays null', () => {
  const history = [
    {
      date: '1965-01-01',
      value: null
    },
    {
      date: '1990-01-01',
      value: 2
    },
    {
      date: '1991-01-01',
      value: null
    },
    {
      date: '1992-01-01',
      value: 4
    },
    {
      date: '2025-01-01',
      value: null
    }
  ]
  assert.deepEqual(usefulAnnualPoints(history), history.slice(1, 4))
  const merged = mergeAnnual([{ key: 'a', points: history }], 'MAX')
  assert.equal(merged.length, 3)
  assert.equal(merged[1].a, null)
  assert.deepEqual(mergeAnnual([{ key: 'a', points: [{ date: '2020-01-01', value: null }] }], 'MAX'), [])
  const p = {
    meta: {
      source: 'Energy Institute',
      frequency: 'annual',
      commodity: 'oil',
      country: 'US',
      unit: 'kb/d',
      product: 'total_oil',
      scope: 'ei_statistical_review',
      metric: 'production'
    },
    points: [{
      date: '2020-01-01',
      value: 1e308
    }]
  } as EnergyHistory
  const c = { meta: { ...p.meta, metric: 'consumption' }, points: [{ date: '2020-01-01', value: 1e-308 }] } as EnergyHistory
  assert.equal(structuralBalance(p, c, true)[0].value, null)
})

test('gas and coal balances require matching fuel, units, scope, country and edition', () => {
  for (const [commodity, product, unit] of [['gas', 'natural_gas', 'bcm'], ['coal', 'coal', 'EJ']]) {
    const production = {
      id: 'p',
      source: 'Energy Institute',
      frequency: 'annual',
      commodity,
      product,
      country: 'US',
      unit,
      scope: 'ei_statistical_review',
      metric: 'production',
      metadata: { edition: 2026 }
    } as EnergySeries
    const consumption = { ...production, id: 'c', metric: 'consumption' }
    assert.deepEqual(structuralPair([production, consumption], commodity), { production, consumption })
    const p = { meta: production, points: [{ date: '2025-01-01', value: 100 }] } as EnergyHistory
    const c = { meta: consumption, points: [{ date: '2025-01-01', value: 80 }] } as EnergyHistory
    assert.equal(structuralBalance(p, c)[0].value, 20)
    assert.equal(structuralBalance(p, c, true)[0].value, 1.25)
    for (const change of [{ country: 'CN' }, { unit: 'Mt' }, { scope: 'different' }, { commodity: 'oil' }, { metadata: { edition: 2025 } }]) {
      const mismatched = { ...consumption, ...change }
      assert.equal(structuralPair([production, mismatched], commodity), null)
      assert.deepEqual(structuralBalance(p, { ...c, meta: mismatched }), [])
    }
  }
})

test('country comparisons require the same annual definition, scope and edition', () => {
  const base = {
    source_series_id: 'Primary energy cons - EJ',
    unit: 'EJ',
    scope: 'ei_primary_energy_fossil_fuel_equivalent_2024',
    commodity: 'energy',
    product: 'all_energy',
    metric: 'consumption',
    metadata: { edition: 2024 },
    country: 'US'
  } as EnergySeries
  assert.equal(annualDefinitionKey(base), annualDefinitionKey({ ...base, country: 'CN' }))
  for (const change of [{ scope: 'ei_statistical_review' }, { metadata: { edition: 2026 } }, { metric: 'supply' }, { unit: 'TWh' }]) {
    assert.notEqual(annualDefinitionKey(base), annualDefinitionKey({ ...base, ...change }))
  }
})
