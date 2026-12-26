import assert from 'node:assert/strict'
import { test } from 'node:test'
import { quantLabInitial, quantLabParameters, quantLabSavedForm } from '../src/lib/quantlab.ts'

test('QuantLab keeps optional validation settings out of ordinary study queries', () => {
  const params = quantLabParameters('conditional', { ...quantLabInitial, validation_mode: 'walk_forward' })
  assert.equal(params.validation_mode, undefined)
  assert.equal(params.validation_start, undefined)
  assert.equal(params.family_horizons, undefined)
  assert.equal(params.provenance, undefined)
})

test('Price research preserves its explicit pricing mode in saved studies', () => {
  for (const study of ['events', 'cross'] as const) {
    assert.equal(quantLabParameters(study, quantLabInitial).provenance, 'strict')
    const params = quantLabParameters(study, {
      ...quantLabInitial, price_provenance: 'retrospective',
    })
    assert.equal(params.provenance, 'retrospective')
    assert.deepEqual(quantLabParameters(study, quantLabSavedForm(params, study)), params)
  }
})

test('QuantLab saves and restores a declared horizon family with the primary exactly once', () => {
  const params = quantLabParameters('conditional', {
    ...quantLabInitial, horizon: '10', family_horizons: '3,10,20', validation_start: '2026-01-01', validation_mode: 'walk_forward',
  })
  assert.equal(params.family_horizons, '3,10,20')
  assert.equal(params.validation_mode, 'walk_forward')
  assert.equal(params.validation_start, '2026-01-01')
  const restored = quantLabSavedForm(params, 'conditional')
  assert.equal(restored.family_horizons, '3,20')
  assert.deepEqual(quantLabParameters('conditional', restored), params)
})

test('QuantLab pairs EIA analogs with the corresponding market and omits unrelated study settings', () => {
  const params = quantLabParameters('analogs', {
    ...quantLabInitial, indicator: 'gas', market: 'GC', target_date: '2025-12-01',
    validation_start: '2025-06-01', family_horizons: '3,10',
  })
  assert.deepEqual(params, { study: 'analogs', market: 'NG', start: '2025-01-01', indicator: 'gas', horizon: '5', target_date: '2025-12-01' })
})

test('CL options uses the fixed market and round-trips the chosen holdout boundary', () => {
  const params = quantLabParameters('cl_options', {
    ...quantLabInitial, market: 'NG', validation_start: '2026-11-23', validation_mode: 'walk_forward',
  })
  assert.deepEqual(params, { study: 'cl_options', market: 'CL', start: '2025-01-01', validation_start: '2026-11-23' })
  assert.deepEqual(quantLabParameters('cl_options', quantLabSavedForm(params, 'cl_options')), params)
})

test('QuantLab saves and restores multi-feature analog selections', () => {
  const market = {
    ...quantLabInitial, market: 'NG', analog_comparison: 'market', features: 'inventory,curve',
  }
  const params = quantLabParameters('analogs', market)
  assert.deepEqual(params, { study: 'analogs', market: 'NG', start: '2025-01-01', horizon: '5', features: 'inventory,curve' })
  assert.equal(quantLabSavedForm(params, 'analogs').analog_comparison, 'market')
  assert.equal(quantLabSavedForm(params, 'analogs').features, 'inventory,curve')
  assert.equal(quantLabSavedForm({ indicator: 'gas' }, 'analogs').analog_comparison, 'release')
})

test('Chronological QuantLab studies submit verified inputs after switching from reconstructed history', () => {
  const historical = {
    ...quantLabInitial,
    exploratory: '1',
    indicator: 'cot',
    validation_start: '2026-01-01',
    validation_mode: 'walk_forward',
  }
  const conditional = quantLabParameters('conditional', historical)
  assert.equal(conditional.exploratory, '0')
  assert.equal(conditional.indicator, 'momentum')
  const strategy = quantLabParameters('strategy', historical)
  assert.equal(strategy.provenance, undefined)
  assert.equal(strategy.indicator, 'momentum')
  assert.equal(quantLabParameters('conditional', { ...historical, validation_mode: 'fixed' }).indicator, 'cot')
})
