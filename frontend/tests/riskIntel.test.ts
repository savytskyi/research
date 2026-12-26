import test from 'node:test'
import assert from 'node:assert/strict'
import { loadRiskIntel, RiskIntelApiError, riskIntelParameters } from '../server/research/riskIntel.ts'

test('risk query rejects duplicate, unknown and nonfinite parameters', () => {
  for (const query of ['source=broker', 'price=NaN', 'price=Infinity', 'price=', 'days=1&days=2', 'trade=buy']) {
    assert.throws(() => riskIntelParameters(new URLSearchParams(query)), RiskIntelApiError)
  }
  assert.deepEqual(riskIntelParameters(new URLSearchParams('price=-5&vol=10&days=7&source=latest')), { price: '-5', vol: '10', days: '7', source: 'latest' })
})
test('risk bridge uses argument arrays, propagates errors and does not cache portfolios', async () => {
  let calls = 0
  const runner = async (args: string[]) => {
    calls++
    assert.deepEqual(
      args.slice(
        0,
        3
      ),
      [
        '-m',
        'backend.analytics.risk_intel.api',
        'overview'
      ]
    )
    return JSON.stringify({
      ok: true,
      data: { read_only: true }
    })
  }
  for (let i = 0; i < 2; i++) assert.deepEqual(await loadRiskIntel('/tmp', 'overview', new URLSearchParams(), runner), { read_only: true })
  assert.equal(calls, 2)
  await assert.rejects(loadRiskIntel('/tmp', 'orders', new URLSearchParams(), runner), { status: 404 })
  await assert.rejects(
    loadRiskIntel(
      '/tmp',
      'scenario',
      new URLSearchParams(),
      async () => JSON.stringify({
        ok: false,
        status: 503,
        error: 'No portfolio'
      })
    ),
    { status: 503 }
  )
})
