import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadMarketStructure, MarketStructureApiError, marketStructureParameters } from '../server/research/marketStructure.ts'
import { withMarketStructure } from '../server/research/marketPulse.ts'
import {
  BASIS_TAG, coverageLabel, curveBaselines, curveRows, formatSpread, formatUsd, histogramRows, noteGroups, preferredChange, qualityLabel, qualityTone
} from '../src/lib/marketStructure.ts'
import type { CurveProduct, MarketStructureSignals, Note, SpreadRow } from '../shared/types/marketStructure.ts'
import type { PulseFactor } from '../shared/types/marketPulse.ts'

test('spreads keep their quoted units: gallons four decimals, barrels two', () => {
  assert.equal(formatSpread(0.0345, 'USD/gallon', true), '+0.0345')
  assert.equal(formatSpread(-1.954, 'USD/barrel', true), '−1.95')
  assert.equal(formatSpread(null, 'USD/barrel'), '—')
  assert.equal(formatUsd(1950), '$1,950')
  assert.equal(formatUsd(-195), '−$195')
})

test('listed changes prefer the same-contracts value, else report the roll', () => {
  const row = {
    changes: {
      daily: { value: 0.3, baseline_date: '2026-10-21', roll: false, reason: null },
      weekly: { value: 0.76, baseline_date: '2026-10-14', roll: true, reason: null },
      weekly_same_contracts: { value: 0.88, baseline_date: '2026-10-14', legs: ['CLZ26', 'CLF27'], reason: null },
      daily_same_contracts: { value: null, baseline_date: '2026-10-21', legs: ['CLZ26', 'CLF27'], reason: 'missing leg' }
    }
  } as unknown as SpreadRow
  assert.deepEqual(preferredChange(row, 'weekly'), { value: 0.88, baseline: '2026-10-14', sameContracts: true, roll: true, reason: null })
  const daily = preferredChange(row, 'daily')
  assert.equal(daily.value, 0.3)
  assert.equal(daily.sameContracts, false)
})

const product = {
  product: 'CL', name: 'WTI', unit: 'USD/barrel', available: true, reason: null,
  history: [
    {
      date: '2026-10-09',
      observed_at: '',
      price_type: 'settlement',
      contracts: [
        {
          rank: 1,
          contract_id: 'CLX26',
          delivery_month: '2026-11',
          price: 91.85
        },
        {
          rank: 2,
          contract_id: 'CLZ26',
          delivery_month: '2026-12',
          price: 91.01
        }
      ]
    },
    {
      date: '2026-10-15',
      observed_at: '',
      price_type: 'settlement',
      contracts: [
        {
          rank: 1,
          contract_id: 'CLX26',
          delivery_month: '2026-11',
          price: null
        },
        {
          rank: 2,
          contract_id: 'CLZ26',
          delivery_month: '2026-12',
          price: 96.5
        }
      ]
    },
    { date: '2026-10-21', observed_at: '', price_type: 'settlement', contracts: [{ rank: 1, contract_id: 'CLZ26', delivery_month: '2026-12', price: 97.15 }] },
    {
      date: '2026-10-22',
      observed_at: '',
      price_type: 'settlement',
      contracts: [
        {
          rank: 1,
          contract_id: 'CLZ26',
          delivery_month: '2026-12',
          price: 99.47
        },
        {
          rank: 2,
          contract_id: 'CLF27',
          delivery_month: '2027-01',
          price: 97.52
        }
      ]
    }
  ]
} as unknown as CurveProduct

test('curve rows align by delivery month so earlier curves compare the same contracts', () => {
  const rows = curveRows(product, ['2026-10-22', '2026-10-09'])
  assert.deepEqual(rows.map(r => r.month), ['2026-11', '2026-12', '2027-01'])
  assert.equal(rows[1]['2026-10-22'], 99.47)
  assert.equal(rows[1]['2026-10-09'], 91.01)  // CLZ26 then, not the rank-2 contract
  assert.equal(rows[0]['2026-10-22'], null)   // CLX26 expired: no point, never a filled value
  assert.deepEqual(curveBaselines(product), ['2026-10-21', '2026-10-15', '2026-10-09'])
})

test('histogram marks the bin holding the current value, including the top edge', () => {
  const d = { summary: null, start: null, end: '', histogram: [{ low: 0, high: 1, count: 2 }, { low: 1, high: 2, count: 3 }] }
  assert.deepEqual(histogramRows(d, 2).map(b => b.current), [false, true])
  assert.deepEqual(histogramRows(d, 0.5).map(b => b.current), [true, false])
})

test('parameters are validated before Python runs', async () => {
  assert.deepEqual(marketStructureParameters(new URLSearchParams('id=cl1_cl2&basis=listed')), { id: 'cl1_cl2', basis: 'listed' })
  assert.throws(() => marketStructureParameters(new URLSearchParams('window=5')), MarketStructureApiError)
  assert.throws(() => marketStructureParameters(new URLSearchParams('id=../x')), MarketStructureApiError)
  await assert.rejects(loadMarketStructure('/nonexistent', 'nope', new URLSearchParams()), /not found/)
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: false, status: 404, error: 'unknown spread: x' })
  }
  await assert.rejects(
    loadMarketStructure(
      '/nonexistent',
      'spread',
      new URLSearchParams('id=x'),
      run
    ),
    (e: unknown) => e instanceof MarketStructureApiError && e.status === 404
  )
  assert.deepEqual(calls[0], ['-m', 'backend.analytics.market_structure.api', 'spread', '{"id":"x"}'])
})

const factor = (reading: PulseFactor['reading'], state = 'cannot confirm'): PulseFactor => ({
  key: 'structure', label: 'Market structure', reading, state, summary: 'Base.', confidence: null,
  counts: { bullish: 0, bearish: 0, mixed: 0 }, evidence: [], warnings: ['Listed CL curve missing.']
} as unknown as PulseFactor)

const signals = (reading: MarketStructureSignals['reading']['reading']): MarketStructureSignals => ({
  as_of: '',
  link: '/market-structure',
  reading: {
    reading,
    reason: reading === 'unknown' ? 'No listed CL1 − CL2 value' : null,
    state: 'strengthening backwardation',
    front: 'tight front',
    date: '2026-10-22',
    percentile: { value: 94, basis: 'reference', n: 1000, cross_basis: true }
  },
  summary: { counts: { agree: 7, disagree: 2, neutral: 1, unavailable: 2 }, overall: 'confirming', rule: '' },
  backwardation: {} as MarketStructureSignals['backwardation'],
  front: {} as MarketStructureSignals['front'],
  divergences: [{ id: 'cushing', title: 'Cushing stocks vs CL1 − CL2', strength: 'moderate', fundamental: 'Cushing high', market: 'CL1−CL2 high' }],
  confirmations: [],
  listed: { status: 'current', sessions: 10, limitation: null },
  caveat: ''
})

test('Market Structure supplies the curve reading only when the assessment has none', () => {
  const filled = withMarketStructure(factor('unavailable'), 'bullish', signals('bullish'), null)
  assert.equal(filled.reading, 'confirms')
  assert.match(filled.state, /Market Structure/)
  assert.ok(!filled.warnings.some(w => /Listed CL curve missing/.test(w)))
  assert.ok(filled.warnings.some(w => /Divergence \(moderate\)/.test(w)))
  assert.ok(filled.evidence.some(e => e.link === '/market-structure'))
  assert.equal(withMarketStructure(factor('unavailable'), 'bearish', signals('bullish'), null).reading, 'contradicts')
  assert.equal(withMarketStructure(factor('unavailable'), 'mixed', signals('bullish'), null).reading, 'unconfirmed')
  // The assessment keeps its own reading; a disagreement is a warning, not an override.
  const kept = withMarketStructure(factor('confirms', 'curve bearish'), 'bearish', signals('bullish'), null)
  assert.equal(kept.reading, 'confirms')
  assert.ok(kept.warnings.some(w => /against the assessment/.test(w)))
  assert.equal(withMarketStructure(factor('unavailable'), 'bullish', signals('unknown'), null).reading, 'unavailable')
  assert.ok(withMarketStructure(factor('unavailable'), 'bullish', null, 'boom').warnings.some(w => /Market Structure unavailable: boom/.test(w)))
})

test('observation quality and coverage labels never present a fallback as a settlement', () => {
  assert.equal(qualityLabel('settlement'), 'settlement')
  assert.equal(qualityLabel('derived_settlement'), 'fallback settlement')
  assert.equal(qualityLabel('live'), 'live quote')
  assert.equal(qualityLabel(null), null)
  assert.equal(qualityTone('derived_settlement'), 'warning')
  assert.equal(qualityTone('settlement'), 'neutral')
  const coverage = {
    reason: null,
    latestSettlement: null,
    settlementQuality: null,
    latestLive: null,
    collectorStatus: null,
    collectorRun: null,
    transfer: null
  }
  assert.equal(coverageLabel({ ...coverage, state: 'not_entitled' }), 'no permission')
  assert.equal(coverageLabel({ ...coverage, state: 'not_collected' }), 'not collected')
  assert.equal(coverageLabel(undefined), 'n/a')
})

test('interpretation grouping keeps every note, its text and its order within a topic', () => {
  const notes: Note[] = [
    { id: 'a', topic: 'products', severity: 'info', text: 'crack' },
    { id: 'b', topic: 'structure', severity: 'info', text: 'shape' },
    { id: 'c', topic: 'quality', severity: 'warning', text: 'stale' },
    { id: 'd', topic: 'structure', severity: 'warning', text: 'expiry' },
  ]
  const groups = noteGroups(notes)
  assert.deepEqual(groups.map(g => g.topic), ['structure', 'products', 'quality'])
  assert.deepEqual(groups.find(g => g.topic === 'structure')!.notes.map(n => n.id), ['b', 'd'])
  assert.deepEqual(groups.flatMap(g => g.notes).sort((x, y) => x.id.localeCompare(y.id)), notes.sort((x, y) => x.id.localeCompare(y.id)))
  assert.deepEqual(noteGroups([]), [])
})

test('listed, spot and archival observations carry distinct labels and styles', () => {
  const tags = Object.values(BASIS_TAG)
  assert.equal(new Set(tags.map(t => t.label)).size, 3)
  assert.equal(new Set(tags.map(t => t.className)).size, 3)
  assert.match(BASIS_TAG.spot.title, /not futures/)
  assert.match(BASIS_TAG.archival.title, /2024-04-05/)
})
