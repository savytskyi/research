import assert from 'node:assert/strict'
import { test } from 'node:test'
import { exactFuture, instrumentIndex, tickerKey, tickerList } from '../src/lib/instrumentSelection.ts'

const catalog = [
  { key: 'stock:apple', id: 'apple', symbol: 'AAPL', name: 'Apple', venue: 'XNAS' },
  { key: 'stock:berkshire', id: 'berkshire', symbol: 'BRK B', name: 'Berkshire', venue: 'XNYS' },
  { key: 'stock:ford', id: 'ford', symbol: 'F', name: 'Ford', venue: 'XNYS' },
  { key: 'stock:abc-us', id: 'abc-us', symbol: 'ABC', name: 'ABC USA', venue: 'XNYS' },
  { key: 'stock:abc-ca', id: 'abc-ca', symbol: 'ABC', name: 'ABC Canada', venue: 'XTSE' }
]
const index = instrumentIndex(catalog)
const parse = (input: string) => tickerList(input, symbol => index.has(tickerKey(symbol)) || !!exactFuture(symbol, ['CL']))

test('splits ordinary ticker lists and spreadsheet cells, preserving share classes and futures', () => {
  assert.deepEqual(parse(' aapl '), ['AAPL'])
  assert.deepEqual(parse('aapl, F; BRK B\r\nNYSE:BRK.B\tCL 202701'), ['AAPL', 'F', 'BRK B', 'NYSE:BRK.B', 'CL 202701'])
  assert.deepEqual(parse('AAPL F BRK B CLF27'), ['AAPL', 'F', 'BRK B', 'CLF27'])
  assert.deepEqual(parse('aapl, AAPL; BRK B BRK.B brk-b'), ['AAPL', 'BRK-B'])
  assert.equal(exactFuture('CLF27', ['CL'])?.key, exactFuture('future:CL:202701', ['CL'])?.key)
  assert.equal(exactFuture('CL:202713', ['CL']), null)
})

test('resolves equivalent spelling, distinguishes venues and retains ambiguous listings', () => {
  assert.deepEqual(index.get(tickerKey('BRK.B')), [catalog[1]])
  assert.deepEqual(index.get(tickerKey('NYSE:BRK B')), [catalog[1]])
  assert.deepEqual(index.get(tickerKey('NASDAQ:AAPL')), [catalog[0]])
  assert.deepEqual(index.get(tickerKey('ABC')), catalog.slice(3))
  assert.deepEqual(index.get(tickerKey('XTSE:ABC')), [catalog[4]])
  assert.equal(index.has(tickerKey('XNAS:ABC')), false)
})
