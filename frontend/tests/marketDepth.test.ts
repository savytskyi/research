import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { handleMarketDepth, instantNs, isMarketDepthPath, MarketDepthError } from '../server/markets/marketDepth.ts'

const params = (value: Record<string, string>) => new URLSearchParams(value)

function recorder(outputs: Record<string, string>) {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return outputs[args[0]] ?? ''
  }
  return { calls, run }
}

test('market depth paths and instants', () => {
  assert.ok(isMarketDepthPath('/api/market-depth/bars'))
  assert.ok(!isMarketDepthPath('/api/market-depthx'))
  assert.equal(instantNs('1792252800000000123', 'at'), 1792252800000000123n)
  assert.equal(instantNs('2026-10-16T14:00:00.123456789Z', 'at'), 1792159200123456789n)
  assert.equal(instantNs('2026-10-16T14:00:00Z', 'at'), 1792159200000000000n)
  assert.throws(() => instantNs('yesterday', 'at'), MarketDepthError)
  assert.throws(() => instantNs('99999999999999999999', 'at'), /out of range/)   // beyond int64: 400, not a DuckDB 500
  assert.equal(instantNs('9223372036854775807', 'at'), 9223372036854775807n)
  assert.equal(instantNs('-9223372036854775808', 'at'), -9223372036854775808n)
  assert.equal(instantNs('1969-12-31T23:59:59.999999999Z', 'at'), -1n)
  assert.equal(instantNs('2026-10-16T16:00+02:00', 'at'), 1792159200000000000n)
  for (const invalid of ['2025-02-29T05:30:00Z', '2025-02-28T15:00:00', '2025-01-02T00:00:00.1234567891Z']) {
    assert.throws(() => instantNs(invalid, 'at'), MarketDepthError)
  }
})

test('status reads the collector summary, or reports none yet', async () => {
  const root = await mkdtemp(join(tmpdir(), 'md-'))
  assert.deepEqual(await handleMarketDepth(root, 'GET', '/api/market-depth/status', params({})), { status: 'not_collected' })
  await mkdir(join(root, 'state'))
  await writeFile(join(root, 'state/market_depth_archive.json'), JSON.stringify({ status: 'ok', records: 84 }))
  assert.deepEqual(await handleMarketDepth(root, 'GET', '/api/market-depth/status', params({})), { status: 'ok', records: 84 })
})

test('bars pass a validated window in nanoseconds to python -m market_depth', async () => {
  const { calls, run } = recorder({ bars: JSON.stringify({ alias: 'CLF7', interval_seconds: 300, pips: 0.01, bars: [{ time: 1, close: 70.1 }] }) })
  const out = await handleMarketDepth('/r', 'GET', '/api/market-depth/bars',
    params({ alias: 'CLF7.NYMEX@BMD', start: '2026-10-16T00:00:00Z', end: '2026-10-17T00:00:00Z', interval: '300' }), run)
  assert.equal(out.bars[0].close, 70.1)
  assert.deepEqual(calls[0], ['bars', '--alias', 'CLF7.NYMEX@BMD', '--start-ns', '1792108800000000000', '--end-ns',
    '1792195200000000000', '--interval', '300'])
})

test('native bars reject excessive scan and bucket ranges before launching Python', async () => {
  const { calls, run } = recorder({})
  const call = (query: Record<string, string>) =>
    handleMarketDepth('/r', 'GET', '/api/market-depth/bars', params({ alias: 'TEST', ...query }), run)
  await assert.rejects(call({ start: '0', end: '608400000000001' }), /window too long/)
  await assert.rejects(call({ start: '-1', end: '10000000000000', interval: '1' }), /10,000 bars/)
  assert.equal(calls.length, 0)
})

test('trades are bounded: window, limit, and truncation is reported', async () => {
  const rows = [1, 2, 3].map((n) => JSON.stringify({ timestamp_ns: String(1792108800000000000n + BigInt(n)), sequence: n })).join('\n') + '\n'
  const { calls, run } = recorder({ events: rows })
  const out = await handleMarketDepth('/r', 'GET', '/api/market-depth/trades',
    params({ alias: 'CLF7', start: '2026-10-16T00:00:00Z', end: '2026-10-16T01:00:00Z', limit: '2' }), run)
  assert.equal(out.trades.length, 2)
  assert.equal(out.truncated, true)
  assert.equal(out.trades[0].timestamp_ns, '1792108800000000001')   // nanoseconds stay exact (strings)
  assert.ok(calls[0].includes('--limit') && calls[0][calls[0].indexOf('--limit') + 1] === '3')
  await assert.rejects(handleMarketDepth('/r', 'GET', '/api/market-depth/trades',
    params({ alias: 'CLF7', start: '2026-10-16T00:00:00Z', end: '2026-10-18T00:00:00Z' }), run), /window too long/)
})

test('bad input is rejected before any process starts', async () => {
  const { calls, run } = recorder({})
  await assert.rejects(handleMarketDepth('/r', 'GET', '/api/market-depth/book', params({ alias: 'x;rm -rf', at: '1' }), run), /alias/)
  await assert.rejects(handleMarketDepth('/r', 'GET', '/api/market-depth/bars', params({ alias: 'CL', start: '2', end: '1' }), run), /end must be after/)
  await assert.rejects(handleMarketDepth('/r', 'POST', '/api/market-depth/bars', params({}), run), (e: MarketDepthError) => e.status === 405)
  await assert.rejects(handleMarketDepth('/r', 'GET', '/api/market-depth/nope', params({}), run), (e: MarketDepthError) => e.status === 404)
  assert.equal(calls.length, 0)
})

test('historical coverage passes an exchange contract and a real month to Python', async () => {
  const { calls, run } = recorder({ history: '{"days":[]}' })
  const api = '/api/market-depth/history/calendar'
  assert.deepEqual(await handleMarketDepth('/r', 'GET', api, params({ contract: 'COMEX:HGZ6', month: '2026-10' }), run), { days: [] })
  assert.deepEqual(calls, [['history', 'calendar', '--source', 'depth_archive', '--contract', 'COMEX:HGZ6', '--date', '2026-10-01']])
  await assert.rejects(handleMarketDepth('/r', 'GET', api, params({ contract: 'COMEX:HGZ6', month: '2026-13' }), run), /valid month/)
})

test('history accepts a trading-date range', async () => {
  const { calls, run } = recorder({ history: '{}' })
  const contract = 'CBOT:ZNZ6'
  await handleMarketDepth('/r', 'GET', '/api/market-depth/history/calendar',
    params({ contract, from: '2026-10-16', through: '2026-10-19' }), run)
  assert.deepEqual(calls[0].slice(-4), ['--date', '2026-10-16', '--through', '2026-10-19'])

})

test('history heatmap accepts all history, dates and an independent time viewport', async () => {
  const { calls, run } = recorder({ history: '{}' })
  const api = '/api/market-depth/history/heatmap'
  const contract = 'NYMEX:CLZ6'
  await handleMarketDepth('/r', 'GET', api, params({ contract }), run)
  assert.deepEqual(calls[0], ['history', 'heatmap', '--source', 'depth_archive', '--contract', contract])
  await handleMarketDepth('/r', 'GET', api, params({
    contract, from: '2026-10-16', through: '2026-10-19', start: '1000', end: '2000',
  }), run)
  assert.deepEqual(calls[1].slice(6), ['--date', '2026-10-16', '--through', '2026-10-19', '--start-ns', '1000', '--end-ns', '2000'])
  const archiveGeneration = 'a'.repeat(64)
  await handleMarketDepth('/r', 'GET', api, params({ contract, archiveGeneration }), run)
  assert.deepEqual(calls[2].slice(4), ['--archive-generation', archiveGeneration, '--contract', contract])
  await assert.rejects(handleMarketDepth('/r', 'GET', api, params({ contract, archiveGeneration: 'old' }), run), /Invalid archive generation/)
  await assert.rejects(handleMarketDepth('/r', 'GET', api, params({ contract, from: '2026-10-16' }), run), /valid trading date/)
})

test('archive progress serves the worker snapshot without starting Python', async () => {
  const root = await mkdtemp(join(tmpdir(), 'md-progress-'))
  await mkdir(join(root, 'state'))
  const report = { available: 13, remaining: 12, counts: { heatmap: { ready: 1, remaining: 12 } }, current: { contract: 'NYMEX:CLF7' }, pid: process.pid }
  const priority = { selection: 'CL' }
  await writeFile(join(root, 'state/market_depth_preparation.json'), JSON.stringify(report))
  await writeFile(join(root, 'state/market_depth_priority.json'), JSON.stringify(priority))
  const { calls, run } = recorder({})
  assert.deepEqual(await handleMarketDepth(root, 'GET', '/api/market-depth/history/progress', params({}), run),
    { ...report, priority })
  assert.equal(calls.length, 0)
})

test('validates and forwards bounded Market Depth viewport reads', async () => {
  const { calls, run } = recorder({ 'crypto-viewport': '{}', history: '{}' })
  const crypto = '/api/market-depth/history/crypto-viewport'
  const range = { instrument: 'kraken:spot:XXBTZUSD', start: '2026-10-16T14:00:00Z', end: '2026-10-16T14:15:00Z' }
  await handleMarketDepth('/tmp', 'GET', crypto, params({ ...range, lowPrice: '50', highPrice: '100', against: 'coinbase:spot:BTC-USD' }), run)
  assert.deepEqual(calls[0], ['crypto-viewport', '--instrument', range.instrument, '--start-ms', '1792159200000',
    '--end-ms', '1792160100000', '--method', 'latest', '--trade-seconds', '0', '--low-price', '50', '--high-price', '100',
    '--against', 'coinbase:spot:BTC-USD'])
  await assert.rejects(handleMarketDepth('/tmp', 'GET', crypto, params({ ...range, highPrice: '50' }), run), MarketDepthError)
  await assert.rejects(handleMarketDepth('/tmp', 'GET', crypto, params({ ...range, method: 'average', against: 'coinbase:spot:BTC-USD', end: '2026-10-16T16:00:00Z' }), run), MarketDepthError)
  await assert.rejects(handleMarketDepth('/tmp', 'GET', crypto, params({ ...range, bookSource: 'recorded', end: '2026-10-16T16:00:00Z' }), run), MarketDepthError)
  await handleMarketDepth('/tmp', 'GET', '/api/market-depth/history/heatmap',
    params({ contract: 'CME:ESZ6', numeric: '1', lowPrice: '50', highPrice: '100' }), run)
  assert.deepEqual(calls[1].slice(-5), ['--numeric', '--low-price', '50', '--high-price', '100'])
  await handleMarketDepth('/tmp', 'GET', crypto, params({ ...range, method: 'average', end: '2026-10-23T14:00:00Z' }), run)
  assert.equal(calls[2][calls[2].indexOf('--method') + 1], 'average')
})

test('the core history dispatcher only accepts shared archive reads', async () => {
  const { calls, run } = recorder({ history: '{}' })
  await assert.rejects(handleMarketDepth('/r', 'GET', '/api/market-depth/history/unknown', params({}), run),
    (error: MarketDepthError) => error.status === 404)
  const query = params({ contract: 'CME:ESZ6', date: '2026-10-19' })
  await handleMarketDepth('/r', 'GET', '/api/market-depth/history/best-quotes', query, run)
  assert.deepEqual(calls, [['history', 'best-quotes', '--source', 'depth_archive', '--contract', 'CME:ESZ6', '--date', '2026-10-19']])
})
