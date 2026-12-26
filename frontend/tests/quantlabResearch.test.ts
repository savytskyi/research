import assert from 'node:assert/strict'
import test from 'node:test'
import { chartTimeframe, inventoryActions, positioningActions, technicalActions } from '../src/lib/researchActions.ts'
import {
  binLabel, defaultConfig, edgeDigits, horizonLabel, matrixMetrics, number, parseBins, parseResearch, researchLink, researchProblem, researchRequest,
  resultCsv, signalName, tone, validHorizon, type ResearchConfig, type ResearchResult, type SignalDefinition,
} from '../src/lib/quantlabResearch.ts'

const definition = (kind: SignalDefinition['kind'], timeframes = ['1h', '1d'], parameters: SignalDefinition['parameters'] = []): SignalDefinition => ({
  id: 'technical.test', kind, category: 'technical', description: '', output: { type: 'number', unit: '' }, parameters, timeframes,
  instruments: [], availability: '', history: '', version: 1, owner: 'core',
})
const period: SignalDefinition['parameters'][number] = {
  name: 'period', type: 'integer', default: 14, minimum: 2, maximum: 100, choices: [], description: '',
}

test('a research link carries the whole configuration', () => {
  const config: ResearchConfig = {
    mode: 'matrix', instruments: ['futures:CL', 'binance:spot:BTCUSDT'], signal: 'technical.rsi', params: { period: 7 },
    condition: { op: '>=', value: 70 }, timeframes: ['1h', '4h'], horizons: ['sessions:3'], side: 'short', availability: 'strict',
    outcome: { outcome: 'forward.exceeds', params: { threshold: 2, side: 'gain' } }, from: '2020-01-01', holdout_from: '2024-01-01',
  }
  const url = new URL(researchLink(config), 'http://local')
  assert.equal(url.pathname, '/quantlab/signals')
  assert.equal(url.searchParams.get('run'), '1')
  assert.deepEqual(parseResearch(url.searchParams), config)
  const bins: ResearchConfig = { ...defaultConfig, mode: 'feature', signal: 'x', bins: { type: 'edges', edges: [-5, 0, 5] } }
  assert.deepEqual(parseResearch(new URL(researchLink(bins, false), 'http://local').searchParams), bins)
  assert.deepEqual(parseResearch(new URLSearchParams('signal=a.b&value=true')).condition, { value: true })
})

test('a request holds only the fields that apply to its signal and mode', () => {
  const config: ResearchConfig = {
    ...defaultConfig, instruments: ['futures:CL'], signal: 'technical.test', params: { period: 5, stale: 1 }, timeframes: ['1h', '1d'],
    condition: { op: '>', value: 5 }, bins: { type: 'quantile', count: 5 }, horizons: [],
  }
  const event = researchRequest(config, definition('event', undefined, [period]))
  assert.deepEqual(event.params, { period: 5 })
  assert.deepEqual(event.timeframes, ['1h'])
  assert.ok(!('condition' in event) && !('bins' in event) && !('horizons' in event))
  assert.deepEqual(researchRequest(config, definition('feature')).condition, { op: '>', value: 5 })
  const feature = researchRequest({ ...config, mode: 'feature' }, definition('feature', []))
  assert.ok(!('condition' in feature))
  assert.deepEqual([feature.timeframes, feature.bins], [[], { type: 'quantile', count: 5 }])
})

test('the form explains what is missing', () => {
  const config = { ...defaultConfig, instruments: ['futures:CL'], signal: 'technical.test' }
  assert.equal(researchProblem(config, definition('event')), null)
  assert.match(researchProblem({ ...config, instruments: [] }, definition('event'))!, /instrument/)
  assert.match(researchProblem(config, definition('feature'))!, /threshold/)
  assert.match(researchProblem({ ...config, mode: 'feature' }, definition('event'))!, /numeric/)
  assert.match(researchProblem({ ...config, mode: 'matrix' }, definition('event'))!, /one forward horizon/)
  assert.match(researchProblem({ ...config, horizons: ['soon'] }, definition('event'))!, /soon/)
  assert.ok(['5m', '4h', '1d', 'bars:12', 'sessions:3'].every(validHorizon))
  assert.ok(!['0m', 'bars:0', 'sessions', '5'].some(validHorizon))
})

test('labels name signals, horizons and bins without ambiguity', () => {
  assert.equal(signalName('technical.macd_cross'), 'MACD cross')
  assert.equal(signalName('eia.inventory_change'), 'EIA inventory change')
  assert.equal(horizonLabel('4h'), '4H')
  assert.equal(horizonLabel('30m'), '30m')
  assert.equal(horizonLabel('sessions:1'), '1 session')
  assert.equal(horizonLabel('bars:5'), '5 bars')
  assert.deepEqual([binLabel(null, 30), binLabel(30, 50), binLabel(-5, null)], ['< 30', '30 to 50', '≥ −5'])
  assert.equal(edgeDigits([20, 30, 40]), 0)
  assert.equal(edgeDigits([-0.012, 0.003]), 4)
  assert.deepEqual([number(-0.004), number(1.5, 2, true), number(-0), number(null)], ['−0.004', '+1.50', '0.00', '—'])
  assert.deepEqual(parseBins('quantile:10'), { type: 'quantile', count: 10 })
  assert.equal(parseBins('a,b'), undefined)
})

test('only a difference that survives the correction for repeated tests is coloured', () => {
  assert.equal(tone({ value: 1, ci95: null, p: 0.01, p_holm: 0.2 }), 'neutral')
  assert.equal(tone({ value: -1, ci95: null, p: 0.001, p_holm: 0.01 }), 'negative')
  assert.equal(tone(null), 'neutral')
})

test('exports keep one row per horizon or bin with its provenance', () => {
  const side = { n: 2, independent: 2, mean: 1 }
  const result = {
    config: { ...defaultConfig, as_of: '2026-12-01T00:00:00Z' }, result_sha256: 'abc', signal: { id: 'technical.rsi' },
    outcome: { id: 'forward.return', unit: '%', directional: true },
    analyses: [{
      instrument: 'futures:CL', timeframe: '1d', status: 'ok', horizons: [
        { horizon: 'sessions:1', status: 'ok', bins: [
          { low: null, high: 30, signal: side, baseline: side, warnings: ['small_sample'] }, { low: 30, high: null, signal: side, baseline: side, warnings: [] },
        ] },
        { horizon: '5m', status: 'unavailable', reason: 'The finest stored bars are 15m, not 5m' },
      ],
    }],
  } as unknown as ResearchResult
  const lines = resultCsv(result).trim().split('\n')
  assert.equal(lines.length, 4)
  assert.match(lines[0], /^instrument,timeframe,horizon,/)
  assert.match(lines[3], /"The finest stored bars are 15m, not 5m"/)
  assert.ok(lines.slice(1).every(line => line.endsWith('abc')))
  const volatility = matrixMetrics({ id: 'forward.realized_volatility', description: '', unit: '%', directional: false })
  assert.ok(!volatility.some(metric => metric.id === 'win'), 'a win rate needs a direction')
})

test('chart actions open research on what the chart shows', () => {
  const [macd, rsi] = technicalActions('futures:CL', '1d').map(action => parseResearch(new URL(researchLink(action.config), 'http://local').searchParams))
  assert.deepEqual([macd.signal, macd.instruments, macd.timeframes, macd.params], ['technical.macd_cross', ['futures:CL'], ['1d'], { direction: 'up' }])
  assert.equal(rsi.mode, 'feature')
  assert.deepEqual([60_000, 420_000, 3_600_000, 86_400_000].map(chartTimeframe), ['1m', '5m', '1h', '1d'])
  assert.equal(inventoryActions('gas-storage')[0].config.instruments![0], 'futures:NG')
  assert.deepEqual([inventoryActions('imports'), positioningActions('brent')], [[], []])
})
