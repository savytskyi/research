import test from 'node:test'
import assert from 'node:assert/strict'
import { valueAt, unresolved, tradeSeries } from '../src/lib/trade.ts'
import type { EnergySeries } from '../shared/types/energy.ts'

test('trade distinguishes zero, missing measure, and absent reporting at the exact period', () => {
  const points = [{ date: '2025-01-01', value: 0 }, { date: '2025-02-01', value: null }]
  assert.equal(valueAt(points, '2025-01-01').status, 'Reported zero')
  assert.equal(valueAt(points, '2025-02-01').status, 'Missing value')
  assert.equal(valueAt(points, '2025-03-01').status, 'Not reported in synchronized data')
  assert.equal(valueAt(points, '2025-03-01').value, null)
})
test('product limitations and comparable trade scopes are explicit', () => {
  for (const p of ['gasoline', 'diesel_gasoil', 'jet_kerosene', 'fuel_oil', 'naphtha']) assert.ok(unresolved[p])
  const a = { source: 'UN Comtrade', country: 'CN', product: 'crude', metric: 'imports', unit: 'tonnes', scope: 'national' } as EnergySeries
  assert.equal(tradeSeries([a, { ...a, scope: 'bilateral' }, { ...a, source: 'JODI' }, { ...a, unit: 'USD' }], 'CN', 'crude', 'imports', 'tonnes').length, 1)
})

test('alternate physical quantity never doubles a primary quantity in the same unit', () => {
  const primary = {
    source: 'UN Comtrade',
    country: 'US',
    product: 'crude',
    metric: 'imports',
    unit: 'bbl',
    scope: 'national',
    metadata: { measure: 'qty' }
  } as EnergySeries
  const alternate = { ...primary, metadata: { measure: 'altQty' } }
  assert.deepEqual(tradeSeries([primary, alternate], 'US', 'crude', 'imports', 'bbl'), [primary])
  assert.deepEqual(tradeSeries([alternate], 'US', 'crude', 'imports', 'bbl'), [alternate])
})

test('consignment partners retain alternate quantities belonging to another country', () => {
  const primary = {
    source: 'UN Comtrade',
    country: 'IN',
    product: 'crude',
    metric: 'imports',
    unit: 'kg',
    scope: 'bilateral',
    origin_country: null,
    destination_country: 'IN',
    metadata: {
      measure: 'qty',
      partner_code: 643,
      shipment_country: 'RU'
    }
  } as EnergySeries
  const alternate = { ...primary, metadata: { measure: 'altQty', partner_code: 682, shipment_country: 'SA' } }
  assert.deepEqual(tradeSeries([primary, alternate], 'IN', 'crude', 'imports', 'kg', 'bilateral'), [primary, alternate])
})
