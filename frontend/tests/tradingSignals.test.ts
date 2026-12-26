import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadTradingSignals, TradingSignalsApiError, tradingSignalParameters } from '../server/research/tradingSignals.ts'
import { loadMarketPulse, tradingSignalSummary, type MarketPulseLoaders } from '../server/research/marketPulse.ts'
import { classTone, formatValue, leafText, nodeHeading, observationStamp, stateTone, toCompact } from '../src/lib/tradingSignals.ts'
import type { ConditionNode, SignalPulse, SignalRecord } from '../shared/types/tradingSignals.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'

// Fixtures are plain CSV files at the legacy dataset paths of a temp root (no Python storage layer in tests).
setDatasetBackend(fileDatasetBackend)

const NOW = new Date('2026-10-28T12:00:00Z')

test('parameters are whitelisted per endpoint and never repeated', () => {
  assert.deepEqual(tradingSignalParameters('pulse', new URLSearchParams({ horizon: 'swing' })), { horizon: 'swing' })
  assert.throws(() => tradingSignalParameters('monitor', new URLSearchParams({ horizon: 'swing' })), TradingSignalsApiError)
  assert.throws(() => tradingSignalParameters('signal', new URLSearchParams([['id', 'a'], ['id', 'b']])), /Repeated/)
  assert.throws(() => tradingSignalParameters('registry', new URLSearchParams({ x: '1' })), /Unknown/)
})

test('the loader relays envelopes, maps errors and never caches a fresh evaluation', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    if (args[2] === 'signal') return JSON.stringify({ ok: false, status: 404, error: 'unknown signal: x' })
    return JSON.stringify({ ok: true, data: { endpoint: args[2], params: JSON.parse(args[3]) } })
  }
  const root = '/nonexistent-root'
  assert.deepEqual(await loadTradingSignals(root, 'pulse', new URLSearchParams({ horizon: 'long' }), run), { endpoint: 'pulse', params: { horizon: 'long' } })
  await loadTradingSignals(root, 'pulse', new URLSearchParams({ horizon: 'long' }), run)
  assert.equal(calls.filter(c => c[2] === 'pulse').length, 1)  // cached until the database or registry changes
  await loadTradingSignals(root, 'evaluate', new URLSearchParams(), run)
  await loadTradingSignals(root, 'evaluate', new URLSearchParams(), run)
  assert.equal(calls.filter(c => c[2] === 'evaluate').length, 2)
  await assert.rejects(
    loadTradingSignals(
      root,
      'signal',
      new URLSearchParams({ id: 'x' }),
      run
    ),
    (e: unknown) => e instanceof TradingSignalsApiError && e.status === 404
  )
  await assert.rejects(loadTradingSignals(root, 'trade', new URLSearchParams(), run), (e: unknown) => e instanceof TradingSignalsApiError && e.status === 404)
})

test('risk flags are amber, never a direction colour', () => {
  assert.equal(classTone('bullish'), 'positive')
  assert.equal(classTone('bearish'), 'negative')
  assert.equal(classTone('risk'), 'warning')
  assert.equal(stateTone('unknown'), 'muted')
  assert.equal(stateTone('pending_confirmation'), 'warning')
})

test('values keep their units and leaves state value, operator and named threshold', () => {
  assert.equal(formatValue(-2, 'z'), '−2.00σ')
  assert.equal(formatValue(1659.8, 'kb/d'), '1,660 kb/d')
  assert.equal(formatValue(13.06, 'percentile'), '13.06 pct')
  assert.equal(formatValue(true, 'bool'), 'yes')
  assert.equal(formatValue(['moderate', 'strong']), 'moderate / strong')
  assert.equal(formatValue(null), '—')
  const leaf: ConditionNode = {
    kind: 'metric',
    result: true,
    metric: 'inv.crude.change_z',
    label: 'Draw',
    op: '<=',
    threshold: -1.5,
    threshold_name: 'draw_z',
    observation: {
      metric: 'inv.crude.change_z',
      label: 'z',
      unit: 'z',
      cadence: 'weekly',
      value: -2,
      period: '2026-10-16',
      available_at: '2026-10-21T14:30:00Z',
      source: 'EIA',
      source_status: 'current',
      flags: [],
      vintage: null,
      detail: {},
      status: 'ok',
      reason: null
    }
  }
  assert.equal(leafText(leaf), '−2.00σ ≤ −1.50σ ($draw_z)')
  assert.equal(leafText({ ...leaf, result: null, observation: { ...leaf.observation!, status: 'stale' } }), 'stale ≤ −1.50σ ($draw_z)')
  assert.equal(observationStamp(leaf.observation!), 'weekly 2026-10-16 · published 2026-10-21 14:30 UTC')
  assert.equal(observationStamp({ cadence: 'monthly', period: '2026-09-01', available_at: null }), 'monthly 2026-09')
  assert.equal(nodeHeading({ kind: 'at_least', result: null, k: 2, n: 3, satisfied: 1 }), 'At least 2 of 3 (1 met)')
})

const pulseFixture = (over: Partial<SignalPulse> = {}): SignalPulse => ({
  evaluation: { id: 2, evaluated_at: '2026-10-28T10:00:00Z', last_confirmed_at: '2026-10-28T10:00:00Z', captured_at: '2026-10-28T10:00:00Z',
    engine_version: 'trading_signals_v1', registry_digest: 'r', snapshot_digest: 's', result_digest: 'd', age_hours: 2, stale: false,
    stale_after_hours: 26, providers: {} },
  horizon: 'swing', link: '/signals', disclaimer: 'Candidate rules only.',
  active: [{ id: 'pos.mm_net_extreme_short', title: 'MM extreme low', classification: 'risk', usage: 'risk_flag', state: 'active', strength: 0.13,
    confidence: 'high', observed_through: '2026-10-20', cadences: ['weekly'], missing: [] }],
  pending: [],
  counts: { active: 1, pending_confirmation: 0, inactive: 5, unknown: 3, invalidated: 0, expired: 0 },
  independent: { bullish: { active: 0, independent: 0, overlapping: {} }, bearish: { active: 0, independent: 0, overlapping: {} },
    risk: { active: 2, independent: 1, overlapping: { 'pos.mm_net_extreme_short': ['cmp.crowded_short_vs_physical_tightening'] } },
    neutral: { active: 0, independent: 0, overlapping: {} } },
  recent: [{ signal_id: 'pos.mm_net_extreme_short', title: 'MM extreme low', state: 'active', previous_state: null, transition: 'triggered',
    classification: 'risk', strength: 0.13, observed_through: '2026-10-20', evaluation_id: 1, evaluated_at: '2026-10-28T09:00:00Z' }],
  ...over
})

test('the Pulse summary keeps candidate signals apart and counts independent clusters', () => {
  const s = tradingSignalSummary(pulseFixture())!
  assert.equal(s.active[0].id, 'pos.mm_net_extreme_short')
  assert.deepEqual(s.independent.risk, { active: 2, independent: 1 })
  assert.equal(s.unknown, 3)
  assert.equal(s.recent[0].transition, 'triggered')
  assert.equal(tradingSignalSummary(null), null)
})

test('Market Pulse lists the Signal Monitor as a source and never lets it vote', async () => {
  const fail = () => Promise.reject(new Error('offline'))
  const base: MarketPulseLoaders = { whatChanged: fail, signals: fail, events: fail, contracts: fail, opec: fail, steo: fail, rigs: fail }
  const without = await loadMarketPulse(base, { now: NOW })
  const pulse = await loadMarketPulse({ ...base, tradingSignals: async () => pulseFixture() }, { now: NOW })
  assert.equal(pulse.tradingSignals?.active.length, 1)
  assert.equal(pulse.quality.sources.find(s => s.id === 'trading-signals')?.status, 'ok')
  assert.deepEqual(pulse.overview.map(f => [f.key, f.reading]), without.overview.map(f => [f.key, f.reading]))
  assert.deepEqual(pulse.evidence, without.evidence)
  const stale = await loadMarketPulse(
    {
      ...base,
      tradingSignals: async () => pulseFixture({ evaluation: {
          ...pulseFixture().evaluation,
          stale: true,
          age_hours: 40
        } })
    },
    { now: NOW }
  )
  assert.equal(stale.quality.sources.find(s => s.id === 'trading-signals')?.status, 'stale')
  const down = await loadMarketPulse({ ...base, tradingSignals: fail }, { now: NOW })
  assert.equal(down.tradingSignals, null)
  assert.equal(down.quality.sources.find(s => s.id === 'trading-signals')?.status, 'unavailable')
  assert.equal(without.tradingSignals, null)
})

test('a full record compacts to the stored list shape', () => {
  const obs = { metric: 'm', label: 'm', unit: 'z', cadence: 'weekly' as const, value: 1, period: '2026-10-16', available_at: null, source: null,
    source_status: 'current', flags: [], vintage: null, detail: {}, status: 'ok' as const, reason: null }
  const r = { id: 'x', title: 'X', family: 'f', classification: 'bullish', usage: 'fundamental_context', horizons: ['swing'], research_status: 'candidate',
    entry_trigger: false, state: 'active', previous_state: null, transition: 'triggered', activated_at: null, active_since: null, strength: 0.5,
    confidence: null, observed_through: '2026-10-16', cadences: ['weekly'], evidence_groups: ['g'], triggered_by: [], missing_confirmations: [],
    missing_data: [], stale_data: [], alignment: { checked: false, gap_days: 0, ok: true }, reasons: [], observations: [obs],
    activation: { kind: 'all', result: true, children: [] }, confirmation: null, invalidation: null, invalidation_checked: false,
    supporting: [{ label: 's', result: true, cadences: ['weekly'], context: false, observations: [] }], contradicting: [] } as SignalRecord
  const c = toCompact(r)
  assert.equal(c.supporting, 1)
  assert.deepEqual(c.inputs, [{ metric: 'm', value: 1, unit: 'z', period: '2026-10-16', status: 'ok' }])
})
