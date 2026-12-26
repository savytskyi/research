import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { loadOptionsVolatility, loadOptionsVolatilityHistory } from '../server/options/optionsVolatility.ts'
import { contractHistory, curveAt, dailyHistoryRows, hasSeries, metricStatus, termStructureRows, volPoints } from '../src/lib/optionsVolatility.ts'
import type { VolatilityContract, VolatilityDailyRow, VolatilityHistoryRun } from '../src/types/options.ts'
import { percent } from '../src/lib/numbers.ts'

const contract = (name: string, iv: number | null, forward: number | null, quality: VolatilityContract['quality'] = 'good') => ({
  contract: name, rank: 1, dte: 30, futurePrice: 90, impliedVolatility: iv, atmVolatility: iv == null ? null : iv - 1,
  forwardVolatility: forward, forwardFrom: 'now', forwardQuality: quality, quality, flags: []
}) as unknown as VolatilityContract

const history: VolatilityHistoryRun[] = [
  {
    runId: 1,
    timestamp: '2026-10-05T15:00:00.000Z',
    tradingDate: '2026-10-05',
    granularity: 'daily',
    contracts: [
      contract(
        'CLZ6',
        50,
        48
      ),
      contract(
        'CLF7',
        45,
        40
      )
    ]
  },
  { runId: 2, timestamp: '2026-10-11T15:00:00.000Z', tradingDate: '2026-10-11', granularity: 'intraday', contracts: [contract('CLZ6', 52, null, 'invalid')] },
  {
    runId: 3,
    timestamp: '2026-10-12T15:00:00.000Z',
    tradingDate: '2026-10-12',
    granularity: 'intraday',
    contracts: [
      contract(
        'CLZ6',
        55,
        53
      ),
      contract(
        'CLF7',
        47,
        41
      )
    ]
  }
]

test('volatility server reports unavailable, validates generations and filters history', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-volatility-'))
  try {
    assert.equal((await loadOptionsVolatility(root)).status, 'unavailable')
    assert.deepEqual((await loadOptionsVolatilityHistory(root)).history, [])
    await mkdir(join(root, 'data/derived/options'), { recursive: true })
    const file = join(root, 'data/derived/options/volatility_cl.json')
    const generation = { schemaVersion: 1, id: 'wti_futures_iv', name: 'WTI Futures Implied Volatility', underlying: 'CL', methodVersion: 'vix-style-1',
      generatedAt: '2026-10-12T15:01:00.000Z', lastAttempt: { runId: 3, status: 'ok', calculatedAt: '2026-10-12T15:01:00.000Z', error: null },
      latest: { runId: 3, timestamp: '2026-10-12T15:00:00.000Z', contracts: history[2].contracts }, history }
    await writeFile(file, JSON.stringify(generation))
    const latest = await loadOptionsVolatility(root, 'CL', Date.parse('2026-10-12T15:10:00Z')) as Record<string, unknown>
    assert.equal(latest.freshness, 'current')
    assert.equal(latest.historyPoints, 3)
    assert.equal('history' in latest, false)
    // 2026-10-12 is a Monday; windows (ET) 07:15-08:30, 11:30-13:00, 14:45-16:45 = 11:15, 15:30, 18:45 UTC (EDT).
    type VolWindow = { name?: string; start?: string }
    type VolReport = {
      freshness?: string; nextExpected?: VolWindow; lastDueWindow?: VolWindow
      lastCollectionAt?: string; lastFailure?: unknown; historyPoints?: number; history?: unknown
    }
    const at = async (iso: string) => await loadOptionsVolatility(root, 'CL', Date.parse(iso)) as VolReport
    assert.equal((await at('2026-10-12T16:00:00Z')).freshness, 'current')  // hours old, but no window has ended since
    assert.equal((await at('2026-10-12T16:00:00Z')).nextExpected?.name, 'intraday')  // open window without a calculation
    const missed = await at('2026-10-12T17:00:00Z')  // the intraday window closed without a newer calculation
    assert.equal(missed.freshness, 'stale')
    assert.equal(missed.lastDueWindow?.name, 'intraday')
    assert.equal(missed.nextExpected?.start, '2026-10-12T18:45:00.000Z')
    assert.equal(missed.lastCollectionAt, '2026-10-12T15:01:00.000Z')
    assert.equal(missed.lastFailure, null)
    // A post-settlement curve on Friday stays current all weekend; Monday's morning window is the next expected one.
    await writeFile(file, JSON.stringify({ ...generation, latest: { ...generation.latest, timestamp: '2026-10-16T19:00:00.000Z' },
      lastAttempt: { runId: 4, status: 'failed', calculatedAt: '2026-10-16T19:30:00.000Z', error: 'TWS unreachable' } }))
    const weekend = await at('2026-10-18T12:00:00Z')
    assert.equal(weekend.freshness, 'current')
    assert.equal(weekend.nextExpected.start, '2026-10-19T11:15:00.000Z')
    assert.deepEqual(weekend.lastFailure, { at: '2026-10-16T19:30:00.000Z', error: 'TWS unreachable' })
    assert.equal((await at('2026-10-19T12:31:00Z')).freshness, 'stale')  // Monday morning window missed
    // Winter time: 07:15 EST is 12:15 UTC.
    assert.equal((await at('2026-12-05T12:00:00Z')).nextExpected.start, '2026-12-07T12:15:00.000Z')
    await writeFile(file, JSON.stringify(generation))
    const one = await loadOptionsVolatilityHistory(root, 'CL', 'CLF7')
    assert.deepEqual(one.history.map(run => run.runId), [1, 3])
    await assert.rejects(loadOptionsVolatilityHistory(root, 'CL', '../x'), /not found/)
    await assert.rejects(loadOptionsVolatility(root, '../CL'), /not found/)
    await writeFile(file, JSON.stringify({ ...generation, schemaVersion: 2, metrics: { status: 'ok', daily: [], ovx: { status: 'unavailable' } } }))
    assert.equal(((await loadOptionsVolatility(root)) as { metrics?: { status: string } }).metrics?.status, 'ok')
    await writeFile(file, JSON.stringify({ ...generation, schemaVersion: 3 }))
    await assert.rejects(loadOptionsVolatility(root), /Invalid/)
    await writeFile(file, JSON.stringify({ ...generation, id: 'something_else' }))
    await assert.rejects(loadOptionsVolatility(root), /Invalid/)
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('term structure rows hide invalid values and compare earlier curves by contract', () => {
  const latest = [contract('CLZ6', 55, 53), contract('CLF7', 47, 41), contract('CLG7', 44, null, 'invalid')]
  const earlier = curveAt(history, Date.parse('2026-10-12T15:00:00Z') - 7 * 86_400_000)
  assert.equal(earlier?.runId, 1)
  const rows = termStructureRows(latest, earlier)
  assert.deepEqual(rows.map(row => [row.date, row.iv, row.forward, row.compare]), [['CLZ6', 55, 53, 50], ['CLF7', 47, 41, 45], ['CLG7', null, null, null]])
  assert.equal(curveAt(history, Date.parse('2026-01-01T00:00:00Z')), null)
  assert.equal('compare' in termStructureRows(latest)[0], false)
})

test('contract history skips missing contracts and invalid values', () => {
  assert.deepEqual(contractHistory(history, 'CLF7').map(point => [point.date, point.iv]), [['2026-10-05T15:00:00.000Z', 45], ['2026-10-12T15:00:00.000Z', 47]])
  assert.deepEqual(contractHistory(history, 'CLZ6').map(point => point.iv), [50, null, 55])
  assert.equal(percent(null), '—')
  assert.equal(percent(48.66), '48.7%')
})

test('metric statuses explain missing values instead of showing zeros', () => {
  assert.equal(metricStatus({ status: 'insufficient_history', observations: 1, required: 21 }), 'Insufficient history · 1 of 21')
  assert.equal(metricStatus({ status: 'stale' }), 'Latest settlement missing')
  assert.equal(metricStatus({ status: 'something_new' }), 'something new')
  assert.equal(metricStatus(null), 'Not published')
  assert.equal(volPoints(2.49), '+2.5 vp')
  assert.equal(volPoints(-1.04), '-1.0 vp')
  assert.equal(volPoints(null), '—')
})

test('daily history rows keep gaps as null and hide empty series', () => {
  const day = (date: string, rv: number | null, ovx: number | null) => ({ tradingDate: date, timestamp: `${date}T15:00:00Z`, runId: 1, contract: 'CLZ6',
    atmIv: 45, vixStyleIv: 49, rv, rvStatus: rv == null ? 'insufficient_history' : 'ok', ivRvSpread: rv == null ? null : 45 - rv,
    atmIv30d: 45.3, vixStyle30d: 49.2, riskReversal: 2.5, butterfly: 1.8, ovx }) as VolatilityDailyRow
  const rows = dailyHistoryRows([day('2026-10-12', null, 48.5), day('2026-10-13', 30, null)])
  assert.deepEqual(rows.map(row => [row.date, row.atm, row.rv, row.spread, row.ovx]), [['2026-10-12', 45, null, null, 48.5], ['2026-10-13', 45, 30, 15, null]])
  assert.equal(hasSeries(rows, 'rv'), true)
  assert.equal(hasSeries(dailyHistoryRows([day('2026-10-12', null, null)]), 'rv'), false)
})
