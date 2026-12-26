import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { gulfForDrivers, MARKET_INTEL_ENDPOINTS, MARKET_INTEL_WRITE_ENDPOINTS, MarketIntelApiError, postMarketIntel } from '../server/research/marketIntelligence.ts'
import type { GulfShippingResponse } from '../shared/lib/gulfShipping.ts'
import { probabilityTotal, scenarioProblems, summarizeScenarios, type ScenarioInput } from '../src/lib/marketIntelScenarios.ts'

test('MARKET_INTEL_ENDPOINTS contains all expected endpoints', () => {
  assert.deepEqual(
    [...MARKET_INTEL_ENDPOINTS].sort(),
    [
      'driver',
      'drivers',
      'expectations',
      'observations',
      'polymarket',
      'polymarket_market',
      'review',
      'scenario_chart',
      'scenarios',
      'status'
    ]
  )
  assert.deepEqual(
    [...MARKET_INTEL_WRITE_ENDPOINTS].sort(),
    [
      'driver_expectation',
      'observation_approve',
      'observation_save',
      'polymarket_mapping',
      'review_decision',
      'scenario_save'
    ]
  )
})

// The TypeScript layer is only a gate in front of `python -m market_intelligence.api`: every Python endpoint must be
// reachable through exactly one of GET (read) or POST (WRITE_ENDPOINTS), and nothing else.
test('endpoint lists match the Python API dispatcher (reads via GET, writes via POST only)', () => {
  const source = readFileSync(new URL('../../backend/analytics/market_intelligence/api.py', import.meta.url), 'utf8')
  const tuple = (name: string) => {
    const match = source.match(new RegExp(`^${name} = \\(([^)]*)\\)`, 'm'))
    assert.ok(match, `${name} not found in backend/analytics/market_intelligence/api.py`)
    return [...match[1].matchAll(/(['"])([a-z_]+)\1/g)].map(m => m[2]).sort()
  }
  const all = tuple('ENDPOINTS')
  const writes = tuple('WRITE_ENDPOINTS')
  assert.deepEqual([...MARKET_INTEL_WRITE_ENDPOINTS].sort(), writes)
  assert.deepEqual([...MARKET_INTEL_ENDPOINTS].sort(), all.filter(e => !writes.includes(e)))
  for (const endpoint of MARKET_INTEL_ENDPOINTS) assert.ok(!writes.includes(endpoint), `${endpoint} is a write endpoint exposed via GET`)
})

test('physical observations: list via GET, save/approve POST-only with their own parameters', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  for (const endpoint of ['observation_save', 'observation_approve']) {
    await assert.rejects(() => loadMarketIntel('/nonexistent/root', endpoint, new URLSearchParams('id=1')),
      (err: unknown) => err instanceof MarketIntelApiError && err.status === 404)
  }
  // The list takes indicator/status/limit (PhysicalObservationsPanel sends ?status=); anything else is refused.
  await assert.rejects(() => loadMarketIntel('/nonexistent/root', 'observations', new URLSearchParams('status=draft&sql=1')),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'observations', {}),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 405)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'observation_approve', { id: 1, status: 'approved' }),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'observation_save', { indicator_id: 'x', probability_pct: 50 }),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'observation_save', { indicator_id: { nested: true } }),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
})

test('mapping decisions are not reachable via GET', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'polymarket_mapping', new URLSearchParams('id=1&decision=approve')),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 404,
  )
})

test('postMarketIntel only accepts the mapping endpoint and its parameters', async () => {
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'drivers', {}),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 405)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'polymarket_mapping', { id: 1, decision: 'approve', sql: 'x' }),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'polymarket_mapping', [1]),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
})

test('review decisions are POST-only and accept only kind, key and decision', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'review_decision', new URLSearchParams('kind=unmatched_event&key=x&decision=dismiss')),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 404,
  )
  await assert.rejects(() => postMarketIntel('/nonexistent/root', 'review_decision', { kind: 'unmatched_event', key: 'x', decision: 'dismiss', id: 1 }),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
})

test('MarketIntelApiError carries the given status code', () => {
  const err = new MarketIntelApiError('not found', 404)
  assert.equal(err.status, 404)
  assert.equal(err.message, 'not found')
  assert.ok(err instanceof Error)
})

test('loadMarketIntel rejects unknown endpoints with 404', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'unknown_endpoint', new URLSearchParams()),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 404,
  )
})

test('loadMarketIntel rejects unknown query parameters with 400', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'status', new URLSearchParams('badparam=1')),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400,
  )
})

test('loadMarketIntel rejects repeated parameters with 400', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  const params = new URLSearchParams()
  params.append('category', 'supply')
  params.append('category', 'demand')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'drivers', params),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400,
  )
})

test('loadMarketIntel rejects overly long parameter values with 400', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'drivers', new URLSearchParams(`direction=${'x'.repeat(201)}`)),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400,
  )
})

test('loadMarketIntel accepts direction and id parameters without rejecting', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  // These will fail at the Python layer (no DB), but must not be rejected by the TS parameter whitelist.
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'drivers', new URLSearchParams('direction=bearish')),
    (err: unknown) => !(err instanceof MarketIntelApiError && err.status === 400),
  )
  await assert.rejects(
    () => loadMarketIntel('/nonexistent/root', 'driver', new URLSearchParams('id=1')),
    (err: unknown) => !(err instanceof MarketIntelApiError && err.status === 400),
  )
})

const scenario = (p: number | null, lo: number | null, hi: number | null, extra: Partial<ScenarioInput> = {}): ScenarioInput => ({
  id: null, slug: null, title: 'S', description: '', direction: 'neutral', exclusive: true, active: true,
  probability_pct: p, wti_low: lo, wti_high: hi, note: null, ...extra,
})
const TABLE = [scenario(20, 60, 72), scenario(25, 75, 88), scenario(35, 82, 95), scenario(15, 95, 115), scenario(5, 110, 140)]

test('scenario summary matches the Python arithmetic', () => {
  const s = summarizeScenarios(TABLE, 84.14)!
  assert.equal(s.weighted_price, 86.55)
  assert.equal(s.expected_change, 2.41)
  assert.deepEqual([s.weighted_low, s.weighted_high, s.range_low, s.range_high], [79.2, 93.9, 60, 140])
  assert.deepEqual([s.probability_above, s.probability_below, s.max_upside, s.max_downside], [55, 45, 55.86, -24.14])
  assert.ok(Math.abs(s.weighted_upside! + s.weighted_downside! - s.expected_change!) < 0.02)
})

test('scenario checks: sum to 100, ranges, non-exclusive and removed rows', () => {
  assert.deepEqual(scenarioProblems(TABLE), [])
  assert.equal(probabilityTotal([...TABLE, scenario(50, 1, 2, { exclusive: false }), scenario(50, 1, 2, { active: false })]), 100)
  assert.match(scenarioProblems(TABLE.slice(0, 4)).join(), /sum to 95%/)
  assert.equal(summarizeScenarios(TABLE.slice(0, 4), 80), null)
  assert.match(scenarioProblems([scenario(50, 90, 80), scenario(50, 80, 90)]).join(), /low is above/)
  assert.match(scenarioProblems([scenario(50, null, null), scenario(50, 80, 90)]).join(), /WTI range is required/)
  assert.deepEqual(scenarioProblems([scenario(0, null, null), scenario(100, 80, 90)]), [])
  assert.match(scenarioProblems([scenario(Number.NaN, 80, 90), scenario(100, 80, 90)]).join(), /must be numbers/)
})

test('scenario_save and driver_expectation POST bodies are checked before Python runs', async () => {
  const bad = (body: unknown, endpoint = 'scenario_save') => assert.rejects(() => postMarketIntel('/nonexistent/root', endpoint, body),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
  await bad({ horizon: '2027-01-31', items: [] })
  await bad({ horizon: '2027-01-31', items: 'x' })
  await bad({ horizon: '2027-01-31', items: Array.from({ length: 13 }, () => ({ title: 'x' })) })
  await bad({ horizon: '2027-01-31', items: [{ title: 'x', sql: 'drop' }] })
  await bad({ horizon: '2027-01-31', items: [{ title: { nested: true } }] })
  await bad({ horizon: '2027-01-31', items: [{ title: 'x'.repeat(501) }] })
  await bad({ horizon: '2027-01-31', items: [], extra: 1 })
  await bad({ driver_id: 1, items: [] }, 'driver_expectation')
  await bad({ driver_id: 1, assumption: ['x'] }, 'driver_expectation')
})

test('scenario reads are GET-only parameters; writes are not reachable via GET', async () => {
  const { loadMarketIntel } = await import('../server/research/marketIntelligence.ts')
  for (const endpoint of ['scenario_save', 'driver_expectation']) {
    await assert.rejects(() => loadMarketIntel('/nonexistent/root', endpoint, new URLSearchParams('horizon=2027-01-31')),
      (err: unknown) => err instanceof MarketIntelApiError && err.status === 404)
  }
  await assert.rejects(() => loadMarketIntel('/nonexistent/root', 'scenarios', new URLSearchParams('items=1')),
    (err: unknown) => err instanceof MarketIntelApiError && err.status === 400)
})

test('gulfForDrivers passes the Gulf Flows cross-check and flags through unchanged, or an error', () => {
  const flag = { entityId: 'saudi_red_sea', kind: 'ais_gap_suspected' as const, since: '2026-07-23', inherited: false, detail: 'gap' }
  const hormuz = { entityId: 'chokepoint6', kind: 'ais_undercoverage_suspected' as const, since: '2026-03-01', inherited: false, detail: 'dark transits' }
  const value = {
    error: null, flags: [hormuz, flag],
    crossCheck: { status: 'ais_gap_suspected', basisMonth: '2026-08', detail: 'd', window: null, panel: [],
      months: [{ month: '2026-08', saudiGulfT: 1, yanbuT: 2, jodiKbd: 3, partnerT: 4, pwPct: 4.1, jodiPct: 67.7, partnerPct: 74.8 }] },
  } as unknown as GulfShippingResponse
  assert.deepEqual(gulfForDrivers(value), {
    crossCheck: {
      status: 'ais_gap_suspected',
      basisMonth: '2026-08',
      detail: 'd',
      months: [{
        month: '2026-08',
        jodiPct: 67.7,
        partnerPct: 74.8,
        pwPct: 4.1
      }]
    },
    flags: [hormuz, flag],
  })
  assert.deepEqual(gulfForDrivers(null, 'boom'), { error: 'boom' })
  assert.deepEqual(gulfForDrivers({ ...value, error: 'no portwatch' }), { error: 'no portwatch' })
})
