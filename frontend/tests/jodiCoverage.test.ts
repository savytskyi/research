import assert from 'node:assert/strict'
import test from 'node:test'
import { jodiCoverage } from '../server/energy/jodiCoverage.ts'

function build(rows: Array<Record<string, number>>) {
  const periods = rows.map((_, index) => new Date(Date.UTC(2025, index, 1)).toISOString().slice(0, 7))
  return { periods, months: new Map(periods.map((period, index) => [period, new Map(Object.entries(rows[index]))])) }
}

test('a missing large producer fails the gate even when the country count passes', () => {
  const base = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`C${i}`, 50]))
  const { periods, months } = build([...Array.from({ length: 12 }, () => ({ ...base, LY: 1400 })), base])
  const coverage = jodiCoverage(periods, months, 0.9, 0.97)
  const last = coverage.at(-1)!
  assert.ok(last.coverageRatio! >= 0.9)
  assert.ok(Math.abs(last.volumeCoverageRatio! - 1000 / 2400) < 1e-12)
  assert.equal(last.complete, false)
  assert.equal(coverage.at(-2)!.complete, true)
})

test('long-silent producers are listed with their last known volume (matches backend/common/jodi_coverage.py)', () => {
  const rows = [...[0, 1, 2].map((i) => ({ A: 100, RU: 9000 + i })), ...Array.from({ length: 13 }, () => ({ A: 100 }))]
  const { periods, months } = build(rows)
  const last = jodiCoverage(periods, months, 0.9, 0.97).at(-1)!
  assert.equal(last.complete, true)
  assert.equal(last.nonreportingCountries, 'RU')
  assert.equal(last.nonreportingVolume, 9001)
})
