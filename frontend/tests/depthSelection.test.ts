import assert from 'node:assert/strict'
import { test } from 'node:test'
import { contractRange, dateState, type CoverageDay } from '../src/sections/market-depth/depthSelection.ts'

const contract = { earliest_date: '2026-06-22', latest_date: '2026-07-20', from_date: '2026-07-14', through: '2026-07-20' }
const history = { from: '2026-06-22', through: '2026-07-20', all: true }
const week = { from: '2026-07-14', through: '2026-07-20', all: false }

test('a contract opens on all of its history and keeps an explicit latest week', () => {
  assert.deepEqual(contractRange(contract, undefined), history)
  assert.deepEqual(contractRange(contract, 'all'), history)
  assert.deepEqual(contractRange(contract, 'latest'), week)
  assert.deepEqual(contractRange(contract, undefined, false), week)
})

test('a saved range applies only to a contract with data in it', () => {
  assert.deepEqual(contractRange(contract, { from: '2026-07-01', through: '2026-07-03' }), { from: '2026-07-01', through: '2026-07-03', all: false })
  assert.deepEqual(contractRange(contract, { from: '2026-11-01', through: '2026-11-07' }), history)
  assert.deepEqual(contractRange({ ...contract, latest_date: null }, undefined), week)
})

test('dates separate missing data from closures, quarantine and expiration', () => {
  const day = (fields: Partial<CoverageDay>): CoverageDay =>
    ({ session_date: '', session_status: 'incomplete', coverage_pct: 50, first_recorded_ns: '1', ...fields })
  const closed = new Set(['2026-07-04', '2026-07-25'])
  const state = (date: string, item?: CoverageDay) => dateState(date, item, closed, '2026-07-21')
  assert.equal(state('2026-07-01', day({ coverage_pct: 100 })), 'complete')
  assert.equal(state('2026-07-01', day({})), 'partial')
  assert.equal(state('2026-07-01', day({ session_status: 'quarantined' })), 'quarantined')
  assert.equal(state('2026-07-01', day({ session_status: 'indexing', first_recorded_ns: null })), 'indexing')
  assert.equal(state('2026-07-04'), 'closed')
  assert.equal(state('2026-07-02'), 'missing')
  assert.equal(state('2026-07-22'), 'expired')
  assert.equal(state('2026-07-25'), 'expired')
})
