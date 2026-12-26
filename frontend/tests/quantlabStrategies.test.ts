import assert from 'node:assert/strict'
import test from 'node:test'
import type { SignalDefinition } from '../src/lib/quantlabResearch.ts'
import {
  cleaned, comparedCurves, conditionFor, defaultStrategy, describeStrategy, editable, fromTemplate, leavesOf, moved, parseStrategy, retargeted,
  strategyFromResearch, strategyLink, strategyProblem, tradesCsv, type BacktestResult, type RunSummary, type Strategy,
} from '../src/lib/quantlabStrategies.ts'

const signal = (id: string, kind: SignalDefinition['kind'], parameters: [string, string | number, string[]?][] = [], timeframes = ['1h', '1d']): SignalDefinition => ({
  id, kind, category: 'technical', description: '', output: { type: 'number', unit: id.endsWith('rsi') ? '0-100' : '' }, timeframes, instruments: [], availability: '', history: '',
  version: 1, owner: 'core', parameters: parameters.map(([name, value, choices = []]) => ({ name, type: choices.length ? 'string' : 'integer', default: value, minimum: null, maximum: null, choices, description: '' })),
})
const signals = new Map([
  signal('technical.macd_cross', 'event', [['direction', 'up', ['up', 'down']], ['fast', 12]]), signal('technical.rsi', 'feature', [['period', 14]]),
  signal('technical.rsi_state', 'state'), signal('eia.report', 'event', [], []),
].map(item => [item.id, item]))
const strategy: Strategy = {
  ...defaultStrategy, risk: { stop_loss: { type: 'atr', value: 2, period: 14 }, max_holding: 'sessions:5' }, sizing: { type: 'risk', value: 1 },
  long: {
    entry: { all: [{ signal: 'technical.macd_cross', params: { direction: 'up' }, within: 'bars:3' }, { any: [{ signal: 'technical.rsi', op: '<', value: 30, timeframe: '1h' }, { signal: 'technical.rsi_state', value: false }] }] },
    exit: { any: [{ signal: 'technical.rsi', op: 'crosses_above', other: { signal: 'technical.rsi', params: { period: 50 } } }] },
  },
}

test('a strategy reads as plain sentences', () => {
  assert.deepEqual(describeStrategy(strategy, signals, 'CL'), [
    'Enter long CL when MACD cross up (12) within the last 3 bars and (RSI (14) is below 30 on 1H bars or not RSI state), on 1D bars.',
    'Exit when RSI (14) crosses above RSI (50), or when the stop loss at 2 × ATR (14) is reached, or when 5 sessions have passed.',
    'Trade 1% of equity at risk to the stop, starting with 100,000. Orders fill at the open after the signal.',
  ])
  assert.match(describeStrategy({ ...defaultStrategy, long: { entry: { all: [{ signal: 'technical.rsi_state' }] } } }, signals)[1], /no exit/)
})

test('the form explains what is missing', () => {
  assert.equal(strategyProblem(strategy, signals), null)
  assert.match(strategyProblem(defaultStrategy, signals)!, /Add an entry condition/)
  assert.match(strategyProblem({ ...strategy, risk: {} }, signals)!, /needs a stop loss/)
  assert.match(strategyProblem({ ...strategy, long: { entry: { all: [{ any: [] }] } } }, signals)!, /every group/)
  assert.match(strategyProblem({ ...strategy, long: { entry: { all: [{ signal: '' }] } } }, signals)!, /Choose a signal/)
  assert.match(strategyProblem({ ...strategy, long: { entry: { all: [{ signal: 'private.alpha' }] } } }, signals)!, /not available/)
})

test('conditions can be created, moved and listed in reading order', () => {
  assert.deepEqual(conditionFor(signals.get('technical.rsi')!, '1h'), { signal: 'technical.rsi', params: {}, timeframe: '1h', op: '<', value: 30 })
  assert.equal(conditionFor(signals.get('eia.report')!, '1h').within, '1d')
  assert.deepEqual(moved(['a', 'b', 'c'], 1, -1), ['b', 'a', 'c'])
  assert.deepEqual(moved(['a', 'b'], 1, 1), ['a', 'b'])
  assert.deepEqual(leavesOf(strategy.long!.entry).map(item => item.signal), ['technical.macd_cross', 'technical.rsi', 'technical.rsi_state'])
})

test('a link holds the whole strategy and a damaged one is refused', () => {
  const url = new URL(strategyLink(strategy), 'http://local')
  assert.deepEqual(cleaned(parseStrategy(url.searchParams.get('strategy'))!), cleaned(strategy))
  for (const text of ['{', '[]', '{"long":{}}', '{"long":{"entry":{"all":[1]}}}', 'null']) assert.equal(parseStrategy(text), null, text)
  assert.equal('exit' in cleaned({ ...strategy, long: { ...strategy.long!, exit: { any: [] } } }).long!, false)
})

test('another market drops the costs and prices of the first', () => {
  const own: Strategy = { ...strategy, costs: { per_unit: 2.5 }, price_timeframe: '1h', execution: { roll: 'exit', params: { slippage_ticks: 1 } } }
  const next = retargeted(own, { instrument: 'binance:spot:BTCUSDT' })
  assert.deepEqual([next.costs, next.price_timeframe, next.execution?.params, next.execution?.roll], [undefined, undefined, undefined, 'exit'])
  assert.deepEqual(retargeted(own, { timeframe: '4h' }).costs, { per_unit: 2.5 })
  const short = fromTemplate({ id: 'x', name: 'X', description: '', strategy: { short: { entry: { all: [{ signal: 'technical.rsi_state' }] } } } }, own)
  assert.equal(short.long, undefined)
  assert.equal(short.instrument, own.instrument)
})

test('a stored run can be edited without its cutoff or repeated defaults', () => {
  const leaf = { signal: 'technical.rsi_state', instrument: 'futures:CL', timeframe: '1d', within: null, value: true }
  const config = { ...strategy, long: { entry: { all: [leaf, { ...leaf, instrument: 'futures:NG', timeframe: '1h' }] }, exit: null }, from: '1990-01-01T00:00:00Z', to: '2026-12-01T00:00:00Z', as_of: '2026-12-01T00:00:00Z' }
  const draft = editable(config as RunSummary['config'])
  assert.deepEqual([draft.from, draft.to, 'as_of' in draft], [undefined, undefined, false])
  assert.deepEqual(draft.long!.entry, { all: [{ signal: 'technical.rsi_state', value: true }, { signal: 'technical.rsi_state', value: true, instrument: 'futures:NG', timeframe: '1h' }] })
})

test('research becomes a strategy with the same signal, side and horizon', () => {
  const made = strategyFromResearch({
    mode: 'signal', instruments: ['futures:NG'], signal: 'technical.rsi', params: { period: 7 }, condition: { op: '>=', value: 70 }, timeframes: ['1h'], horizons: ['sessions:3'],
    outcome: { outcome: 'forward.return', params: {} }, side: 'short', availability: 'strict', holdout_from: '2026-01-01',
  }, signals.get('technical.rsi'))
  assert.equal(made.long, undefined)
  assert.deepEqual(made.short!.entry, { all: [{ signal: 'technical.rsi', params: { period: 7 }, op: '>=', value: 70 }] })
  assert.deepEqual([made.instrument, made.timeframe, made.availability, made.risk?.max_holding, made.out_of_sample_from], ['futures:NG', '1h', 'strict', 'sessions:3', '2026-01-01'])
})

const run = (time: string[], equity: number[]) => ({ curve: { time, equity }, config: { capital: 100 } }) as unknown as BacktestResult

test('compared curves share dates and stop at the end of each run', () => {
  const rows = comparedCurves([run(['2026-01-01T05:00:00Z', '2026-01-01T22:00:00Z', '2026-01-03T22:00:00Z'], [101, 102, 104]), run(['2026-01-02T00:00:00Z'], [90])])
  assert.deepEqual(rows.map(row => row.values), [[2, null], [2, -10], [4, null]])
})

test('the exported ledger names every condition and escapes text', () => {
  const trade = { number: 1, side: 'long', units: 1, entry_time: 'a', exit_time: 'b', reason: 'signal', net: 5, rolls: [], entry_conditions: [{ holds: true, value: 1 }, { holds: null, value: null }, { holds: false, value: 0 }] }
  const text = tradesCsv({ config: strategy, trades: [trade] } as unknown as BacktestResult, signals)
  const [head, row] = text.trim().split('\n')
  assert.equal(head.split(',').length, 23)
  assert.match(row, /MACD cross up \(12\) within the last 3 bars: true \(1\); RSI \(14\) is below 30 on 1H bars: unknown; not RSI state: false/)
})

test('an exported cell is never a spreadsheet formula and numbers keep their sign', () => {
  const trade = { number: 1, side: 'short', units: 2, entry_time: 'a', entry_price: 1, entry_contract: '=HYPERLINK("x")', exit_time: 'line\rbreak', exit_price: 2, exit_contract: '-5.5',
    stop: null, target: null, reason: '@stop', bars: 1, gross: -3, slippage: 0, commission: 0, funding: -0.25, net: -2.75, return_pct: -1, same_bar: null, unobserved_hours: 0, rolls: [], entry_conditions: [] }
  const text = tradesCsv({ config: {}, trades: [trade] } as never, new Map())
  const row = text.slice(text.indexOf('\n') + 1)
  assert.ok(row.includes(`"'=HYPERLINK(""x"")"`) && row.includes("'@stop") && row.includes('"line\rbreak"'))
  assert.ok(row.includes(',-5.5,') && row.includes(',-0.25,') && row.includes(',-2.75,'))
})
