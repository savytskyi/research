import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { cryptoFeed, cryptoOptionsRequest, cryptoRequest } from '../server/markets/crypto.ts'
import { asOhlcv, closeSpread, shownTicker, withLiveBars, type Bar, type Listing, type Market } from '../src/sections/crypto/marketData.ts'

const bar = (bucket: number, close: number, lastMinute: number): Bar => [bucket, 1, 3, 1, close, 8, lastMinute, 1]

test('spread requires the same closing minute even when bars share a display bucket', () => {
  const spread = closeSpread([bar(0, 2, 60_000), bar(120_000, 2, 180_000)], [
    bar(0, 2, 0), bar(120_000, 2, 180_000),
  ])
  assert.deepEqual(spread, [[180_000, 0]])
})

test('chart adapter retains UTC bucket and native quote', () => {
  const listing: Market = {
    id: 'kraken:spot:XXBTZUSD', symbol: 'XXBTZUSD', base: 'BTC', market: 'spot', exchange: 'kraken', quote: 'USD',
    volumeUnit: 'BTC', oiUnit: '', bars: [bar(0, 2.5, 0)], funding: [], openInterest: [], context: null,
  }
  const dataset = asOhlcv(listing, 60_000)
  assert.equal(dataset.meta.unit, 'USD')
  assert.equal(dataset.meta.timezone, 'UTC')
  assert.deepEqual(dataset.time, [0])
  assert.deepEqual(dataset.close, [2.5])
})

test('API validates before calling the read-only Python entry point', async () => {
  const calls: unknown[] = []
  const run = async (args: string[], cwd: string) => {
    calls.push([args, cwd])
    return '{"intervalMs":60000,"markets":[]}'
  }
  assert.equal((await cryptoRequest('/tmp/test', 'POST', new URLSearchParams(), run)).status, 405)
  assert.equal((await cryptoRequest('/tmp/test', 'GET', new URLSearchParams('asset=any'), run)).status, 400)
  assert.equal((await cryptoRequest('/tmp/test', 'GET', new URLSearchParams('range=0'), run)).status, 400)
  assert.deepEqual(await cryptoRequest('/tmp/test', 'GET', new URLSearchParams('asset=ETH&range=7d'), run), {
    status: 200, data: { intervalMs: 60000, markets: [] },
  })
  assert.deepEqual(calls, [[['-m', 'backend.markets.crypto.api', 'ETH', '7d'], '/tmp/test']])
})

test('live OHLCV extends the current display bucket without counting stored minutes twice', () => {
  const market = { bars: [[0, 10, 12, 9, 11, 3, 0, 1]] as Bar[] } as Market
  assert.deepEqual(withLiveBars(market, 120_000, [
    [0, 10, 12, 9, 11, 3, 0, 1],
    [60_000, 11, 15, 11, 14, 8, 60_000, 1],
    [120_000, 14, 14, 13, 13, 4, 120_000, 1],
  ]).bars, [
    [0, 10, 15, 9, 14, 11, 60_000, 2],
    [120_000, 14, 14, 13, 13, 4, 120_000, 1],
  ])
})

test('options API validates asset, settlement and UTC selections', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return '{"chain":[]}'
  }
  assert.equal((await cryptoOptionsRequest('/tmp/test', 'POST', new URLSearchParams(), run)).status, 405)
  for (const invalid of ['asset=HYPE', 'style=USDT', 'hours=48', 'day=2026-02-31', 'snapshot=--help']) {
    assert.equal((await cryptoOptionsRequest('/tmp/test', 'GET', new URLSearchParams(invalid), run)).status, 400)
  }
  assert.equal((await cryptoOptionsRequest('/tmp/test', 'GET',
    new URLSearchParams('asset=ETH&style=linear&day=2026-12-10&snapshot=1796923510161'), run)).status, 200)
  assert.deepEqual(calls, [
    ['-m', 'backend.markets.crypto.options_api', 'ETH', 'linear', '--hours', '24', '--snapshot', '1796923510161', '--trade-day', '2026-12-10'],
  ])
})

test('ticker age and mark label follow the observation actually displayed', () => {
  const listing = { exchange: 'hyperliquid', ticker: { asOf: 150_000, price: 99 } } as Listing
  assert.deepEqual(
    [shownTicker(listing, 200_000, { priceAt: 190_000, price: null }).age,
      shownTicker(listing, 200_000, { priceAt: 190_000, price: null }).markPrice],
    ['Delayed', true],
  )
  const ticker = shownTicker(listing, 200_000, { priceAt: 170_000, price: 101 })
  assert.equal(ticker.price, 101)
  assert.equal(ticker.age, 'Stale')
  assert.equal(ticker.markPrice, false)
})

test('abandoned queries release their slot while shared requests keep running', async t => {
  const root = mkdtempSync(join(tmpdir(), 'oil-crypto-cancel-'))
  const interpreter = process.env.PYTHON
  delete process.env.PYTHON
  t.after(() => {
    if (interpreter !== undefined) process.env.PYTHON = interpreter
    rmSync(root, { force: true, recursive: true })
  })
  const bin = join(root, '.venv', 'bin')
  mkdirSync(bin, { recursive: true })
  writeFileSync(join(bin, 'python'),
    '#!/usr/bin/env node\nsetTimeout(() => console.log(JSON.stringify({markets: []})), 100)\n',
    { mode: 0o700 })
  const query = (asset: string, signal?: AbortSignal) =>
    cryptoRequest(root, 'GET', new URLSearchParams({ asset }), undefined, [], signal)
  const shared = new AbortController()
  const abandonedShared = query('ETH', shared.signal)
  const waiting = query('ETH')
  shared.abort()
  assert.equal((await waiting).status, 200)
  await abandonedShared

  const lone = new AbortController()
  const abandoned = query('BTC', lone.signal)
  lone.abort()
  assert.equal((await abandoned).status, 499)
  assert.equal((await query('BTC')).status, 200)
})

test('crypto feed requires an opt-in and accepts a quoted dotenv flag with a comment', t => {
  const root = mkdtempSync(join(tmpdir(), 'oil-crypto-opt-in-'))
  const inherited = process.env.SR_CRYPTO_LIVE
  t.after(() => {
    if (inherited === undefined) delete process.env.SR_CRYPTO_LIVE
    else process.env.SR_CRYPTO_LIVE = inherited
    rmSync(root, { force: true, recursive: true })
  })
  const enabled = () => {
    const { data } = cryptoFeed(root).request('catalog', 'GET', new URLSearchParams(), {})
    return 'enabled' in data ? data.enabled : undefined
  }

  delete process.env.SR_CRYPTO_LIVE
  assert.equal(enabled(), false)
  writeFileSync(join(root, '.env'), "SR_CRYPTO_LIVE='1' # enable\n")
  assert.equal(enabled(), true)
  process.env.SR_CRYPTO_LIVE = '0'
  assert.equal(enabled(), false)
})
