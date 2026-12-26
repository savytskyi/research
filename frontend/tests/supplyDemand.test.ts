import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadSupplyDemand, SupplyDemandApiError, supplyDemandParameters } from '../server/research/supplyDemand.ts'
import { fitsHorizon, loadMarketPulse, rankChanges, supplyDemandChanges, withSupplyDemand, type MarketPulseLoaders } from '../server/research/marketPulse.ts'
import {
  countryFromSearch, directionTone, formatKbd, formatMbd, formatShare, groupLabel, mergeSeries, movers, waterfallBars
} from '../src/lib/supplyDemand.ts'
import type { PulseFactor } from '../shared/types/marketPulse.ts'
import type { SdSignal, SupplyDemandSignals } from '../shared/types/supplyDemand.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const NOW = new Date('2026-10-25T14:00:00Z')

test('formats rates, levels and shares', () => {
  assert.equal(formatKbd(1580.2, true), '+1,580 kb/d')
  assert.equal(formatKbd(-299.9, true), '−300 kb/d')
  assert.equal(formatKbd(0.2, true), '0 kb/d')
  assert.equal(formatKbd(null), '—')
  assert.equal(formatKbd(101303.8, false, false), '101,304')
  assert.equal(formatMbd(101303.8), '101.30 mb/d')
  assert.equal(formatShare(-57.2), '−57%')
  assert.equal(formatShare(null), '—')
})

test('direction tones, country parameter and group labels', () => {
  assert.equal(directionTone('tightening'), 'positive')
  assert.equal(directionTone('loosening'), 'negative')
  assert.equal(directionTone('no_clear_direction'), 'warning')
  assert.equal(directionTone('unknown'), 'muted')
  assert.equal(countryFromSearch('sa'), 'SA')
  assert.equal(countryFromSearch('SAU'), null)
  assert.equal(countryFromSearch(null), null)
  assert.equal(groupLabel(true, 'exempt'), 'OPEC (exempt)')
  assert.equal(groupLabel(false, null), 'Non-OPEC+')
})

test('waterfall bars float between running totals and close on the end value', () => {
  const { bars, domain } = waterfallBars([
    { id: 'start', label: '2026-08', type: 'total', value: 100000 },
    { id: 'SA', label: 'Saudi Arabia', type: 'increase', value: 1500 },
    { id: 'IR', label: 'Iran', type: 'decrease', value: -300 },
    { id: 'end', label: '2026-09', type: 'total', value: 101200 }
  ])
  assert.deepEqual(bars[1].range, [100000, 101500])
  assert.deepEqual(bars[2].range, [101200, 101500])
  assert.equal(bars[2].running, bars[3].value)
  assert.equal(bars[0].range[0], domain[0])  // totals rise from the axis floor
  assert.ok(domain[0] < 100000 && domain[1] > 101500)
})

test('movers split increases and decreases and skip missing changes', () => {
  const rows = [{ id: 'a', mom: 10, yoy: -5 }, { id: 'b', mom: -40, yoy: null }, { id: 'c', mom: null, yoy: 3 }, { id: 'd', mom: 25, yoy: 1 }]
  const m = movers(rows, 'mom')
  assert.deepEqual(m.increases.map(r => r.id), ['d', 'a'])
  assert.deepEqual(m.decreases.map(r => r.id), ['b'])
  assert.deepEqual(movers(rows, 'yoy').decreases.map(r => r.id), ['a'])
})

test('merged country series keep gaps and mark forecasts', () => {
  const rows = mergeSeries([
    { id: 'steo', points: [{ period: '2026-08', value: 1, status: 'historical' }, { period: '2026-10', value: 2, status: 'estimate_forecast' }] },
    { id: 'eia', points: [{ period: '2026-08', value: 3 }, { period: '2026-09', value: 4 }] }
  ])
  assert.deepEqual(rows.map(r => r.period), ['2026-08', '2026-09', '2026-10'])
  assert.equal(rows[1].steo, undefined)
  assert.equal(rows[2].steo_forecast, 1)
})

test('server rejects unknown, repeated and oversized parameters and relays errors', async () => {
  assert.throws(() => supplyDemandParameters(new URLSearchParams('window=5')), SupplyDemandApiError)
  assert.throws(() => supplyDemandParameters(new URLSearchParams('country=SA&country=RU')), SupplyDemandApiError)
  assert.throws(() => supplyDemandParameters(new URLSearchParams(`as_of=${'x'.repeat(41)}`)), SupplyDemandApiError)
  const calls: string[][] = []
  const ok = await loadSupplyDemand(
    '/nonexistent',
    'country',
    new URLSearchParams('country=SA'),
    async args => {
      calls.push(args)
      return JSON.stringify({
        ok: true,
        data: { a: 1 }
      })
    }
  )
  assert.deepEqual(ok, { a: 1 })
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.supply_demand.api', 'country', '{"country":"SA"}'])
  await assert.rejects(loadSupplyDemand('/nonexistent', 'country', new URLSearchParams('country=ZZ'),
    async () => JSON.stringify({
      ok: false,
      status: 404,
      error: 'no supply data for country ZZ'
    })), (e: unknown) => e instanceof SupplyDemandApiError && e.status === 404)
  await assert.rejects(loadSupplyDemand('/nonexistent', 'nope', new URLSearchParams()), (e: unknown) => e instanceof SupplyDemandApiError && e.status === 404)
})

test('historical responses can pick up repaired editions under the same index', async () => {
  let included = 1
  const load = () => loadSupplyDemand('/nonexistent', 'overview', new URLSearchParams('as_of=2025-12-01'),
    async () => JSON.stringify({ ok: true, data: { steo_history_coverage: { included_editions: included } } }))
  assert.deepEqual(await load(), { steo_history_coverage: { included_editions: 1 } })
  included = 2
  assert.deepEqual(await load(), { steo_history_coverage: { included_editions: 2 } })
})

const sdSignal = (over: Partial<SdSignal> = {}): SdSignal => ({
  id: 'country:SA', title: 'Saudi Arabia production +1,580 kb/d m/m', change: 1580, unit: 'kb/d', percentile: 99, score: 96, tier: 'high',
  effect: 'loosening', detail: '2026-09; 178% of world change', period: '2026-09', source: 'EIA STEO 2026-10', link: '/supply-demand?country=SA',
  kind: 'country', current: 9000, previous: 7420, ...over
})
const sd = (over: Partial<SupplyDemandSignals> = {}): SupplyDemandSignals => ({
  as_of: NOW.toISOString(),
  link: '/supply-demand',
  release: { vintage: '2026-10', released: '2026-10-06', history_end: '2026-09' },
  direction: 'loosening',
  state: 'deficit',
  text: 'x',
  balance: { avg3: -1882, prior_avg3: -3542, change: 1660, uncertainty: 554, period: '2026-09' },
  supply: {
    period: '2026-09',
    value: 101304,
    mom: 890,
    yoy: -7532
  },
  demand: {
    period: '2026-09',
    value: 104241,
    mom: 853,
    yoy: -1757,
    seasonal_deviation: 578
  },
  signals: [
    sdSignal(),
    sdSignal({
      id: 'balance:direction',
      kind: 'balance',
      effect: 'loosening',
      tier: 'medium',
      score: 50,
      title: 'Implied balance loosening'
    }),
    sdSignal({ id: 'demand:m/m', kind: 'demand', effect: 'tightening', tier: 'medium', score: 38, title: 'World demand m/m +853 kb/d' })
  ],
  sources: [{ id: 'steo', label: 'EIA STEO', status: 'ok' }],
  caveat: 'implied, not measured',
  ...over
})

test('supply-demand signals become monthly physical Pulse changes', () => {
  const changes = supplyDemandChanges(sd())
  assert.equal(changes.length, 3)
  const saudi = changes[0]
  assert.equal(saudi.origin, 'supply_demand')
  assert.equal(saudi.group, 'supply')
  assert.equal(saudi.implication, 'bearish')  // more supply loosens the balance
  assert.equal(saudi.observationDate, '2026-09-30')
  assert.equal(saudi.changeLabel, '+1,580 kb/d')
  assert.equal(changes[1].group, 'inventories')
  assert.equal(changes[2].implication, 'bullish')
  assert.ok(fitsHorizon(saudi, 'swing', NOW))
  assert.ok(!fitsHorizon(saudi, 'short', NOW))  // monthly evidence never drives the 1-3 day view
  assert.ok(supplyDemandChanges(sd({ sources: [{ id: 'steo', label: 'EIA STEO', status: 'stale' }] })).every(c => c.stale))
  assert.deepEqual(supplyDemandChanges(null), [])
  const ranked = rankChanges(null, null, 'swing', NOW, changes)
  assert.equal(ranked.changes[0].id, 'supply-demand:country:SA')
})

const factor = (key: 'supply' | 'demand', reading: PulseFactor['reading']): PulseFactor => ({
  key,
  label: key,
  reading,
  state: 's',
  summary: 'Assessment: x.',
  confidence: 'medium',
  counts: {
    bullish: 0,
    bearish: 0,
    neutral: 0
  },
  evidence: [],
  warnings: []
})

test('the balance annotates supply and demand factors without replacing them', () => {
  const s = withSupplyDemand(factor('supply', 'bullish'), sd(), null)
  assert.equal(s.reading, 'bullish')
  assert.match(s.summary, /World supply 2026-09: \+890 kb\/d m\/m, −7,532 kb\/d y\/y \(EIA STEO 2026-10\)/)
  assert.match(s.summary, /implied balance −1,882 kb\/d \(3-month avg to 2026-09, ±554\): deficit \(implied draw\), loosening vs the prior 3 months/)
  assert.match(s.warnings[0], /loosening, against the assessment/)
  assert.equal(s.evidence.at(-1)?.link, '/supply-demand')
  assert.match(withSupplyDemand(factor('demand', 'bullish'), null, 'boom').warnings[0], /unavailable: boom/)
  assert.equal(withSupplyDemand(factor('demand', 'bearish'), sd(), null).warnings.length, 0)
})

test('Market Pulse loads the supply-demand summary and lists it as a source', async () => {
  const fail = () => Promise.reject(new Error('offline'))
  const loaders: MarketPulseLoaders = { whatChanged: fail, signals: fail, events: fail, contracts: fail, opec: fail, steo: fail, rigs: fail,
    supplyDemand: async () => {
      const fixture = sd()
      return sd({
        balance: { ...fixture.balance!, period: '2026-08', avg3: 1000, prior_avg3: 0, change: 1000 },
        signals: fixture.signals.map(signal => signal.id === 'balance:direction'
          ? { ...signal, period: '2026-08', current: 1000, previous: 0, change: 1000 }
          : signal)
      })
    } }
  const pulse = await loadMarketPulse(loaders, { horizon: 'swing', now: NOW })
  assert.equal(pulse.supplyDemand?.direction, 'loosening')
  assert.equal(pulse.supplyDemand?.avg3, 1000)
  assert.equal(pulse.supplyDemand?.period, '2026-08')
  assert.equal(pulse.quality.sources.find(s => s.id === 'supply-demand')?.status, 'ok')
  assert.equal(pulse.changes.find(c => c.id === 'supply-demand:balance:direction')?.observationDate, '2026-08-31')
  assert.ok(pulse.overview.find(f => f.key === 'physical')!.evidence.some(e => e.id === 'supply-demand'))
  const down = await loadMarketPulse({ ...loaders, supplyDemand: fail }, { now: NOW })
  assert.equal(down.supplyDemand, null)
  assert.equal(down.quality.sources.find(s => s.id === 'supply-demand')?.status, 'unavailable')
})
