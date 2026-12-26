import assert from 'node:assert/strict'
import test from 'node:test'
import { OPTIONS_ANALYTICS_ENDPOINTS, optionsParameters } from '../server/options/optionsAnalytics.ts'
import { dealerStrikeRows, fmtFutures, fmtMove, hedgeText } from '../src/lib/optionsGamma.ts'
import type { DealerHedge, DealerScenarioResult } from '../shared/types/optionsGamma.ts'

test('gamma-dealer-scenarios is routed and its selection passes the parameter whitelist', () => {
  assert.ok((OPTIONS_ANALYTICS_ENDPOINTS as readonly string[]).includes('gamma-dealer-scenarios'))
  assert.deepEqual(optionsParameters(new URLSearchParams('future=CLZ6&expiry=20261117&class=LO&as_of=2026-11-05T23:59:59Z')),
    { future: 'CLZ6', expiry: '20261117', class: 'LO', as_of: '2026-11-05T23:59:59Z' })
})

const hedge = (hedge_futures: number, move = 1): DealerHedge => ({
  move, dealer_delta_change: -hedge_futures, hedge_futures, hedge_barrels: hedge_futures * 1000,
  action: hedge_futures === 0 ? 'none' : hedge_futures > 0 ? 'buy' : 'sell', with_move: hedge_futures === 0 ? null : (hedge_futures > 0) === (move > 0)
})

test('hedge and futures labels keep the sign and say buy / sell', () => {
  assert.equal(hedgeText(hedge(-919)), 'Sell ~919 futures')
  assert.equal(hedgeText(hedge(12.34, -1)), 'Buy ~12.3 futures')
  assert.equal(hedgeText(hedge(0)), 'No change')
  assert.equal(hedgeText(null), '—')
  assert.equal(fmtFutures(1146.8), '+1,147 fut')
  assert.equal(fmtFutures(-919), '−919 fut')
  assert.equal(fmtFutures(null), '—')
  assert.equal(fmtMove(1), '+$1.00')
  assert.equal(fmtMove(-1), '−$1.00')
})

test('dealer strike rows carry the API values unchanged (no client-side math)', () => {
  const scenario = { strikes: [{
      strike: 90,
      distance_pct: -10,
      dealer_gamma_futures: -2,
      dealer_gex: -200_000,
      call_dealer_gex: 100_000,
      put_dealer_gex: -300_000
    }] } as unknown as DealerScenarioResult
  assert.deepEqual(
    dealerStrikeRows(scenario),
    [{
      strike: 90,
      moneyness_pct: -10,
      call_dealer_gex: 100_000,
      put_dealer_gex: -300_000,
      dealer_gex: -200_000,
      dealer_gamma_futures: -2
    }]
  )
  assert.deepEqual(dealerStrikeRows(null), [])
})
