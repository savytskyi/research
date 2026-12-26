import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadPositioningResearch, PositioningResearchApiError } from '../server/research/positioningResearch.ts'
import {
  boxDomain, boxRows, curveRows, describeTest, distributionKey, pctFmt, rankedTests, rejectedHypotheses, selectionFor, selectionIds
} from '../src/lib/positioningResearch.ts'
import type { Hypothesis, PositioningResearch, Test } from '../src/types/positioningResearch.ts'
import { pValue } from '../src/lib/numbers.ts'

const hyp = (id: string, kind: Hypothesis['kind'], group = 'mm', feature = 'mm.z'): Hypothesis =>
  ({
  id,
  market: id.startsWith('brent') ? 'brent' : 'wti',
  group,
  feature,
  pct: kind === 'continuous' ? null : 'mm.pct',
  kind,
  timing: 'own',
  label: `label ${id}`
})
const t = (hypId: string, h: number, status: Test['status'], p: number, q: number, effect = -0.01): Test => ({
  id: `${hypId}@${h}`,
  hyp: hypId,
  h,
  status,
  q,
  q_oos: 0.5,
  p_oos: 0.2,
  passed: 2,
  eras_agree: 3,
  eras_n: 4,
  insample: {
    n: 500,
    n_indep: 120,
    p,
    effect,
    regimes: {},
    slope: effect,
    diff_neutral: effect,
    event: {
      n: 40,
      n_indep: 12,
      mean: 0.01,
      hit: 0.6
    },
    neutral: {
      n: 200,
      mean: 0.0,
      hit: 0.5
    }
  },
  checks: { insample_fdr: false, controls: true }
})
const quant = (m: number) => ({ '5': m - 0.1, '10': m - 0.07, '25': m - 0.03, '50': m, '75': m + 0.03, '90': m + 0.07, '95': m + 0.12 })
const data = {
  settings: { horizon_labels: { '5': '1w', '20': '4w' }, high: 90, low: 10, neutral: [25, 75], core_checks: ['insample_fdr', 'controls'] },
  hypotheses: [hyp('wti.mm.z', 'continuous'), hyp('wti.mm.extreme_high', 'extreme_high'), hyp('wti.oth.z', 'continuous', 'oth', 'oth.z'),
    hyp('wti.div.mm_pmpu.extreme_high', 'extreme_high', 'div', 'div.mm_pmpu')],
  tests: [t('wti.mm.z', 5, 'rejected', 0.4, 0.9), t('wti.mm.z', 20, 'rejected', 0.2, 0.9), t('wti.oth.z', 5, 'fragile', 0.003, 0.56),
    t('wti.mm.extreme_high', 20, 'rejected', 0.48, 0.98, 0.009), t('wti.div.mm_pmpu.extreme_high', 20, 'fragile', 0.03, 0.7)],
  verdict: { ranking: ['wti.oth.z@5', 'wti.div.mm_pmpu.extreme_high@20', 'wti.mm.z@20', 'wti.mm.extreme_high@20', 'wti.mm.z@5'] },
  distributions: { 'wti.mm@20': {
      edges: [],
      low: {
        n: 100,
        mean: -0.04,
        median: -0.01,
        hit: 0.45,
        quantiles: quant(-0.01)
      },
      neutral: {
        n: 400,
        mean: 0,
        median: 0.004,
        hit: 0.51,
        quantiles: quant(0)
      },
    high: { n: 0 },
      all: { n: 999, mean: -0.005, median: 0.007, hit: 0.53, quantiles: quant(0.007) }
    } }
} as unknown as PositioningResearch

test('maps selections to hypothesis ids and back', () => {
  assert.deepEqual(
    selectionIds({
      market: 'wti',
      group: 'mm',
      feature: 'extreme',
      h: 20
    }),
    {
      continuous: null,
      high: 'wti.mm.extreme_high',
      low: 'wti.mm.extreme_low'
    }
  )
  assert.deepEqual(selectionIds({ market: 'brent', group: 'sd', feature: 'd4z', h: 5 }), { continuous: 'brent.sd.d4z', high: null, low: null })
  assert.deepEqual(
    selectionIds({
      market: 'wti',
      group: 'div',
      feature: 'extreme:mm_pmpu',
      h: 20
    }),
    {
      continuous: null,
      high: 'wti.div.mm_pmpu.extreme_high',
      low: 'wti.div.mm_pmpu.extreme_low'
    }
  )
  assert.deepEqual(selectionIds({ market: 'wti', group: 'div', feature: 'wti_brent', h: 20 }), { continuous: 'wti.div.wti_brent', high: null, low: null })
  assert.equal(distributionKey({ market: 'wti', group: 'div', feature: 'extreme:mm_sd', h: 10 }), 'wti.div.mm_sd@10')
  assert.equal(distributionKey({ market: 'wti', group: 'mm', feature: 'extreme', h: 20 }), 'wti.mm@20')
  assert.deepEqual(selectionFor(data.tests[2], data.hypotheses), { market: 'wti', group: 'oth', feature: 'z', h: 5 })
  assert.deepEqual(selectionFor(data.tests[4], data.hypotheses), { market: 'wti', group: 'div', feature: 'extreme:mm_pmpu', h: 20, side: 'high' })
  const low = hyp('wti.oth.extreme_low', 'extreme_low', 'oth', 'oth.z')
  const picked = t(low.id, 20, 'fragile', 0.018, 0.569)
  const selection = selectionFor(picked, [low])!
  assert.equal(selection.side, 'low')
  assert.equal(`${selectionIds(selection)[selection.side!]}@${selection.h}`, picked.id)
})

test('ranks tests in server order and lists hypotheses rejected at every horizon', () => {
  assert.deepEqual(rankedTests(data, 'fragile').map(x => x.id), ['wti.oth.z@5', 'wti.div.mm_pmpu.extreme_high@20'])
  const rejected = rejectedHypotheses(data)
  assert.deepEqual(rejected.map(r => r.id), ['wti.mm.z', 'wti.mm.extreme_high'])
  assert.equal(rejected[0].minP, 0.2)
  assert.equal(rejected[0].horizons, 2)
})

test('builds distribution rows, skipping empty buckets, with a symmetric domain', () => {
  const rows = boxRows(data, { market: 'wti', group: 'mm', feature: 'extreme', h: 20 })
  assert.deepEqual(rows.map(r => r.key), ['low', 'neutral', 'all'])
  assert.equal(rows[0].label, '≤ 10th pct')
  const [lo, hi] = boxDomain(rows)
  assert.equal(lo, -hi)
  assert.ok(hi >= 0.127 * 1.1 - 1e-9)
  assert.deepEqual(boxRows(data, { market: 'brent', group: 'mm', feature: 'extreme', h: 20 }), [])
})

test('formats and describes results', () => {
  assert.equal(pctFmt(0.0123, 2), '+1.23%')
  assert.equal(pctFmt(-0.05), '−5.0%')
  assert.equal(pctFmt(null), '—')
  assert.equal(pValue(0.0004), '<0.001')
  assert.match(describeTest(data, data.tests[2]), /one-standard-deviation higher reading was followed by −1\.00% .* over 1w/)
  assert.match(describeTest(data, data.tests[3]), /extreme-high readings \(500 decisions, 120 independent\)/)
  assert.deepEqual(
    curveRows({
      test: 'x',
      days: ['2020-01-02'],
      net: [0.1],
      gross: [0.12],
      long_only: [-0.2]
    }),
    [{
      date: '2020-01-02',
      net: 10,
      gross: 12,
      longOnly: -20
    }]
  )
})

test('server loader validates parameters, relays envelopes and caches per test', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { args } })
  }
  const root = '/nonexistent'
  await assert.rejects(loadPositioningResearch(root, 'study', new URLSearchParams('x=1'), run), PositioningResearchApiError)
  await assert.rejects(loadPositioningResearch(root, 'curve', new URLSearchParams('test=../../etc'), run), /valid test id/)
  const a = await loadPositioningResearch(root, 'curve', new URLSearchParams('test=wti.mm.z@20'), run) as { args: string[] }
  assert.deepEqual(a.args, ['-m', 'backend.analytics.positioning_research.api', 'curve', '{"test":"wti.mm.z@20"}'])
  await loadPositioningResearch(root, 'curve', new URLSearchParams('test=wti.mm.z@20'), run)
  assert.equal(calls.length, 1)
  await loadPositioningResearch(root, 'study', new URLSearchParams(), run)
  assert.equal(calls.length, 2)
  const failing = async () => JSON.stringify({ ok: false, status: 503, error: 'not built' })
  await assert.rejects(loadPositioningResearch('/other', 'curve', new URLSearchParams('test=wti.sd.z@5'), failing),
    (e: unknown) => e instanceof PositioningResearchApiError && e.status === 503)
})
