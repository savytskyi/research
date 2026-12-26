import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import Papa from 'papaparse'
import { loadGenericCot, loadJodi } from '../server/catalog/catalogData.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'
import { jodiCoverage } from '../server/energy/jodiCoverage.ts'
import { magnitudePercentile, scoreFromZ } from '../server/research/whatChanged.ts'

const fixtures = JSON.parse(readFileSync(new URL('../../tests/calculation_vectors.json', import.meta.url), 'utf8'))
const DAY = 86_400_000

test('Node uses the same midpoint and normal-rarity conventions as Python', () => {
  for (const { value, sample, expected } of fixtures.midpoint) {
    assert.equal(magnitudePercentile(value, sample, 1), expected)
  }
  for (const { z, expected } of fixtures.rarity) {
    assert.ok(Math.abs(scoreFromZ(z) - expected) < 1.5e-5)
  }
})

test('JODI coverage agrees with Python across calendar gaps and signed or zero volumes', () => {
  const { periods, reports, expected } = fixtures.jodi
  const months = new Map<string, Map<string, number>>(
    periods.map((period: string, index: number) => [period, new Map(Object.entries(reports[index]))])
  )
  const actual = jodiCoverage(periods, months, 0.9, 0.97)
  assert.deepEqual(actual.map(row => Object.values(row)), expected)
})

test('JODI catalog uses the last finite report and compares adjacent calendar months', async () => {
  const rows = [
    ['2024-01', 'AA', 10, 1], ['2024-01', 'AA', 12, 3], ['2024-01', 'AA', '  ', 1],
    ['2024-01', 'BB', 0, ''], ['2024-02', 'AA', 15, 1], ['2024-02', 'CC', 100, 1],
    ['2024-04', 'AA', 16, 1]
  ].map(([TIME_PERIOD, REF_AREA, OBS_VALUE, ASSESSMENT_CODE]) => ({ TIME_PERIOD, REF_AREA, OBS_VALUE, ASSESSMENT_CODE, UNIT_MEASURE: 'KBD' }))
  setDatasetBackend({ ...fileDatasetBackend, read: async (_root, paths) => Object.fromEntries(paths.map(path => [path, Papa.unparse(rows)])) })
  try {
    const { points } = await loadJodi('production', null)
    assert.deepEqual(points.map(p => p.rawGlobalValue), [12, 115, 16])
    assert.deepEqual(points.map(p => p.commonCountryChange), [null, 3, null])
    assert.deepEqual(points.map(p => p.commonCountryCount), [0, 1, 0])
    assert.equal(points[0].assessmentCode1Share, 0)
    assert.equal(points[0].unassessedShare, 0.5)
  } finally { setDatasetBackend(null) }
})

test('generic COT catalog matches the Python normalizer for gaps, missing data and large levels', async () => {
  const { firstDate, baseline, baselineCount, missingIndex, last } = fixtures.cot
  let timestamp = Date.parse(firstDate) - 7 * DAY
  const row = (gap: number, managed: number | null, interest: number) => {
    timestamp += gap * DAY
    return {
      observation_date: new Date(timestamp).toISOString().slice(0, 10),
      Market_and_Exchange_Names: 'Test ICE Oil', FutOnly_or_Combined: 'FutOnly',
      M_Money_Positions_Long_All: managed, M_Money_Positions_Short_All: 0,
      Swap_Positions_Long_All: 5, Swap__Positions_Short_All: 'NaN', Swap_Positions_Short_All: 2,
      Open_Interest_All: interest,
    }
  }
  const rows = Array.from({ length: baselineCount }, (_, i) => row(7, i === missingIndex ? null : baseline, 2 * baseline))
  for (const entry of last) rows.push(row(entry.gapDays, baseline + entry.offset, entry.openInterest))
  setDatasetBackend({
    ...fileDatasetBackend,
    stamp: async () => 'cot-fixture',
    select: async () => [{ text: Papa.unparse(rows) }]
  })
  try {
    const result = await loadGenericCot({ id: 'ice-oil-fixture', source: 'ICE', key: 'Test ICE Oil', code: '', name: 'Test ICE Oil', latestDate: '' })
    assert.equal(result.points[missingIndex].managedNet, null)
    assert.equal(result.points[missingIndex + 1].managedNetChange, null)
    assert.equal(result.points[baselineCount - 1].managedNetZ3y, null)
    assert.equal(result.points[0].swapNet, 3)
    for (const [i, entry] of last.entries()) {
      const point = result.points[baselineCount + i]
      assert.equal(point.managedNetChange, entry.change)
      assert.equal(point.managedNetPctOi, entry.openInterest ? (baseline + entry.offset) / entry.openInterest * 100 : null)
      assert.ok(Math.abs(Number(point.managedNetZ3y) - entry.z) < 1e-6)
    }
  } finally { setDatasetBackend(null) }
})
