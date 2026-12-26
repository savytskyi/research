import test from 'node:test'
import assert from 'node:assert/strict'
import { monthLabel, utcMinute } from '../shared/lib/format.ts'
import { fixed, grouped, level, localNumber, percent, pValue, share, signed, signedGrouped } from '../src/lib/numbers.ts'

test('a missing or non-finite value reads as missing in every format', () => {
  for (const format of [localNumber, grouped, fixed, level, percent, share, signed, signedGrouped, pValue]) {
    for (const value of [null, undefined, Number.NaN, Infinity]) assert.equal(format(value), '—')
  }
  assert.equal(localNumber(null, 2, 'N/A'), 'N/A')
  assert.equal(fixed(null, 2, 'Unavailable'), 'Unavailable')
  assert.equal(share(null, 0, '–'), '–')
})

test('changes carry a plus or a true minus and zero carries neither', () => {
  assert.deepEqual([1.5, -1.5, 0].map(value => signed(value, 1, ' pp')), ['+1.5 pp', '−1.5 pp', '0.0 pp'])
  assert.deepEqual([12345, -12345, 0].map(value => signedGrouped(value)), ['+12,345', '−12,345', '0'])
})

test('levels keep their decimals and percentages distinguish values from fractions', () => {
  assert.equal(grouped(1234.5, 2, ' kb/d'), '1,234.50 kb/d')
  assert.equal(fixed(1234.5), '1234.50')
  assert.deepEqual([1.25, -1.5, 0].map(value => level(value)), ['1.3', '−1.5', '0.0'])
  assert.equal(localNumber(0.12345, 3), (0.12345).toLocaleString(undefined, { maximumFractionDigits: 3 }))
  assert.equal(percent(12.34), '12.3%')
  assert.equal(share(0.1234), '12.3%')
  assert.deepEqual([0.0009, 0.001].map(value => pValue(value)), ['<0.001', '0.001'])
})

test('months and instants read the same in every time zone', () => {
  assert.equal(monthLabel('2026-01'), 'Jan 2026')
  assert.equal(monthLabel('2026-12-31'), 'Dec 2026')
  assert.equal(monthLabel(null), '—')
  assert.equal(utcMinute('2026-07-15T10:30:59+02:00'), '2026-07-15 08:30 UTC')
  assert.equal(utcMinute(0), '1970-01-01 00:00 UTC')
})
