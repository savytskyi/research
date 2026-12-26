import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bestBroker, defaults, scanPreset, type Broker, type Margin, type Setup } from '../src/sections/options/scans/data.ts'

function preview(id: string, initial: string | null, currency = 'USD', unavailable: string | null = null): Broker {
  return {
    estimate: {
      broker: id, method: 'fixture', currency, estimated_at: '2026-08-03', account_specific: true,
      initial_change: initial, maintenance_change: null, generic_margin_impact: null, unavailable_reason: unavailable
    },
    comparison: {
      currency, initial_capital: initial, maintenance_impact: null, return_on_margin: null,
      annualized_return_on_margin: null, return_numerator: null, fx_rates: []
    }
  }
}

test('broker highlight requires comparable positive estimates from every selected broker', () => {
  const ibkr = preview('ibkr', '1000')
  const saxo = preview('saxo', '800')
  const selections = ['ibkr', 'saxo']
  const result = (...brokers: Broker[]) => bestBroker({ brokers, comparison_currency: 'USD' } as Margin, selections)
  assert.equal(result(ibkr, saxo)?.id, 'saxo')
  assert.ok(Math.abs((result(ibkr, saxo)?.savings ?? 0) - 0.2) < 1e-10)
  assert.equal(result(ibkr), null)
  assert.equal(result(ibkr, preview('saxo', '0')), null)
  assert.equal(result(ibkr, preview('saxo', '1000')), null)
  assert.equal(result(ibkr, preview('saxo', null, 'USD', 'missing')), null)
  assert.equal(result(ibkr, preview('saxo', '800', 'EUR')), null)
})

test('short-option preset preserves exact expiration and independent data and preview providers', () => {
  const setup = { providers: ['ibkr', 'saxo'], brokers: ['ibkr', 'saxo'],
    defaults: { instruments: ['stock:fixture'], strategies: [] } } as Setup
  const settings = { ...defaults(setup, 'margin'), provider: 'saxo', expiration: '2026-09-11', quantity: 3 }
  const preset = scanPreset(settings, 'margin', ['ibkr'])
  assert.equal(preset.provider, 'saxo')
  assert.deepEqual(preset.margin.brokers, ['ibkr'])
  assert.equal(preset.expiration, '2026-09-11')
  assert.equal(preset.quantity, 3)
})
