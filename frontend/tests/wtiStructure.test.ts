import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  preferredListedSource, rangeStart, rollTransitions, spreadCoverage, spreadGaps, structureLabel, structureRows, windowRows,
  type PricingPoint, type PricingSeriesPayload, type StructureInputs
} from '../src/lib/wtiStructure.ts'

// Fixtures mirror the published /api/pricing payloads: wti_spot and wti_m1_m2 (pricing/build.py calculate, no legs),
// contract_cl1 and contract_cl1_cl2 (pricing/build.py contract_series over pricing/contracts.py front_history and
// spread_values: actual legs per date, roll flag on a leg change, null value when a leg is unpriced).
function series(id: string, points: PricingPoint[], archival = false): PricingSeriesPayload {
  return { id, name: id, unit: 'USD/barrel', status: archival ? 'archival' : 'current', archival,
    latestDate: points.filter(p => p.value != null).at(-1)?.date ?? null, points }
}
const listedPoint = (date: string, value: number | null, legs: [string, string], roll = false) => ({ date, value, legs, roll })

function inputs(): StructureInputs {
  return {
    spot: series('wti_spot', [
      { date: '2024-04-04', value: 86.6 }, { date: '2024-04-05', value: 86.9 }, { date: '2024-04-08', value: 86.4 },
      { date: '2026-10-09', value: 92.1 }, { date: '2026-10-12', value: 93.9 }, { date: '2026-10-13', value: 94.0 },
      { date: '2026-10-14', value: 95.3 }, { date: '2026-10-15', value: 96.0 }, { date: '2026-10-21', value: 97.0 },
      { date: '2026-10-22', value: 99.2 }, { date: '2026-10-23', value: 101.0 }
    ]),
    archival: series('wti_m1_m2', [{ date: '2024-04-04', value: 0.78 }, { date: '2024-04-05', value: 0.81 }], true),
    cl1: series('contract_cl1', [
      { date: '2026-10-09', value: 91.85, legs: ['CLX26'], roll: false }, { date: '2026-10-12', value: 93.74, legs: ['CLX26'], roll: false },
      { date: '2026-10-13', value: 94.14, legs: ['CLX26'], roll: false }, { date: '2026-10-14', value: 95.09, legs: ['CLX26'], roll: false },
      { date: '2026-10-15', value: null, legs: ['CLX26'], roll: false },
      { date: '2026-10-21', value: 97.15, legs: ['CLZ26'], roll: true }, { date: '2026-10-22', value: 99.47, legs: ['CLZ26'], roll: false }
    ]),
    listed: series('contract_cl1_cl2', [
      listedPoint('2026-10-09', 0.84, ['CLX26', 'CLZ26']), listedPoint('2026-10-12', -0.25, ['CLX26', 'CLZ26']),
      listedPoint('2026-10-13', 0, ['CLX26', 'CLZ26']), listedPoint('2026-10-14', 1.19, ['CLX26', 'CLZ26']),
      listedPoint('2026-10-15', null, ['CLX26', 'CLZ26']),
      listedPoint('2026-10-21', 1.69, ['CLZ26', 'CLF27'], true), listedPoint('2026-10-22', 1.95, ['CLZ26', 'CLF27'])
    ])
  }
}

test('spread sign: positive is backwardation, negative contango, zero flat', () => {
  const rows = new Map(structureRows(inputs()).map(r => [r.date, r]))
  assert.equal(structureLabel(rows.get('2026-10-09')!.listedSpread), 'backwardation')
  assert.equal(structureLabel(rows.get('2026-10-12')!.listedSpread), 'contango')
  assert.equal(structureLabel(rows.get('2026-10-13')!.listedSpread), 'flat')
  assert.equal(structureLabel(rows.get('2024-04-05')!.archivalSpread), 'backwardation')
  assert.equal(structureLabel(null), null)
  // The published value is used as is (CL1 − CL2), never recomputed or re-signed.
  assert.equal(rows.get('2026-10-21')!.listedSpread, 1.69)
})

test('contract identity comes from the published legs; archival rows carry none', () => {
  const rows = new Map(structureRows(inputs()).map(r => [r.date, r]))
  assert.deepEqual(rows.get('2026-10-14')!.legs, ['CLX26', 'CLZ26'])
  assert.equal(rows.get('2026-10-14')!.cl1Contract, 'CLX26')
  assert.deepEqual(rows.get('2026-10-22')!.legs, ['CLZ26', 'CLF27'])
  assert.equal(rows.get('2026-10-22')!.cl1Contract, 'CLZ26')
  assert.equal(rows.get('2024-04-05')!.legs, null)
  assert.equal(rows.get('2024-04-05')!.cl1Contract, null)
})

test('rolls follow the published flags with the contract before and after', () => {
  const rows = structureRows(inputs())
  assert.deepEqual(rows.filter(r => r.roll).map(r => r.date), ['2026-10-21'])
  assert.deepEqual(rollTransitions(rows), [{ date: '2026-10-21', from: 'CLX26', to: 'CLZ26', legs: ['CLZ26', 'CLF27'] }])
  // A window that starts on the roll still flags it; the previous contract is simply outside the window.
  assert.deepEqual(rollTransitions(rows.filter(r => r.date >= '2026-10-21')).map(r => [r.from, r.to]), [[null, 'CLZ26']])
})

test('null values stay null: an unpriced listed session keeps its legs and is never filled', () => {
  const rows = new Map(structureRows(inputs()).map(r => [r.date, r]))
  const unpriced = rows.get('2026-10-15')!
  assert.equal(unpriced.listedSpread, null)
  assert.equal(unpriced.cl1, null)
  assert.deepEqual(unpriced.legs, ['CLX26', 'CLZ26'])
  assert.equal(unpriced.missing, 'unpriced')
  assert.equal(unpriced.spot, 96.0)
  // A session only EIA spot published has no spread and no contract.
  assert.equal(rows.get('2026-10-23')!.missing, 'no_observation')
  assert.equal(rows.get('2026-10-23')!.listedSpread, null)
})

test('historical gaps: archival and listed spreads are separate series and the years between stay a gap', () => {
  const rows = structureRows(inputs())
  // No row ever carries both sources; the archival series never continues after its cutoff.
  assert.ok(rows.every(r => r.archivalSpread == null || r.listedSpread == null))
  assert.ok(rows.filter(r => r.date > '2024-04-05').every(r => r.archivalSpread == null))
  const gaps = spreadGaps(rows)
  assert.deepEqual(gaps.map(g => [g.from, g.to, g.sessions, g.kind]), [
    ['2024-04-08', '2024-04-08', 1, 'no_observation'],
    ['2026-10-15', '2026-10-15', 1, 'unpriced'],
    ['2026-10-23', '2026-10-23', 1, 'no_observation']
  ])
  // Shading spans from the last valid session to the next one, where the line breaks.
  assert.deepEqual([gaps[0].x1, gaps[0].x2], ['2024-04-05', '2026-10-09'])
  assert.deepEqual([gaps[2].x1, gaps[2].x2], ['2026-10-22', '2026-10-23'])
})

test('a gap run that mixes unpriced and absent sessions counts as unpriced', () => {
  const data = inputs()
  data.spot!.points.push({ date: '2026-10-16', value: 96.5 })
  data.spot!.points.sort((a, b) => a.date.localeCompare(b.date))
  const gap = spreadGaps(structureRows(data)).find(g => g.from === '2026-10-15')!
  assert.deepEqual([gap.to, gap.sessions, gap.kind], ['2026-10-16', 2, 'unpriced'])
})

test('range windows end at the latest date and count calendar months', () => {
  assert.equal(rangeStart('2026-10-28', 1), '2026-09-28')
  assert.equal(rangeStart('2026-03-31', 1), '2026-02-28')
  assert.equal(rangeStart('2026-10-28', 36), '2023-10-28')
  const rows = structureRows(inputs())
  assert.deepEqual(windowRows(rows, '1M').map(r => r.date)[0], '2026-10-09')
  assert.equal(windowRows(rows, '3Y').length, rows.length)
  assert.deepEqual(windowRows([], '1Y'), [])
})

test('coverage reports insufficient spread data instead of hiding it', () => {
  const rows = structureRows(inputs())
  const full = spreadCoverage(rows)
  assert.deepEqual([full.sessions, full.archival, full.listed, full.valid], [11, 2, 6, 8])
  assert.equal(full.sufficient, false)
  assert.deepEqual([full.first, full.last], ['2024-04-04', '2026-10-22'])
  const listedOnly = spreadCoverage(rows.filter(r => r.date >= '2026-10-09' && r.date <= '2026-10-14'))
  assert.equal(listedOnly.sufficient, true)
  const empty = spreadCoverage(rows.filter(r => r.date === '2026-10-23'))
  assert.deepEqual([empty.valid, empty.sufficient, empty.first], [0, false, null])
})

test('a missing source leaves the others intact', () => {
  const rows = structureRows({ ...inputs(), listed: null, cl1: null })
  assert.ok(rows.every(r => r.listedSpread == null && r.legs == null && !r.roll))
  assert.equal(rows.find(r => r.date === '2026-10-09')!.missing, 'no_observation')
  assert.equal(rows.find(r => r.date === '2024-04-05')!.archivalSpread, 0.81)
})

// contract_cl1_cl2_bars (pricing/build.py over pricing/futures_history.py published_spread): IBKR historical daily bar
// closes; value = CL1 close − CL2 close, both legs, last trade days, roll flag with the contract it rolled from, and a
// null point with its reason when a proven-span session has no bar.
const barPoint = (date: string, m1: number | null, m2: number | null, legs: [string, string], expirations: [string, string],
  roll = false, rolledFrom: string | null = null, reason: string | null = null): PricingPoint =>
  ({ date, value: m1 == null || m2 == null ? null : Math.round((m1 - m2) * 1e6) / 1e6, m1, m2, legs, expirations, roll, rolledFrom, reason })
const XZ: [string, string] = ['CLX26', 'CLZ26'], ZF: [string, string] = ['CLZ26', 'CLF27']
const XZ_EXP: [string, string] = ['2026-10-20', '2026-11-20'], ZF_EXP: [string, string] = ['2026-11-20', '2026-12-18']

function withBars(): StructureInputs {
  return { ...inputs(), bars: series('contract_cl1_cl2_bars', [
    barPoint('2024-11-21', 70.1, 69.77, ['CLF25', 'CLG25'], ['2024-12-19', '2025-01-21'], true, 'CLZ24'),
    barPoint('2026-10-09', 91.8, 90.9, XZ, XZ_EXP), barPoint('2026-10-12', 93.7, 93.9, XZ, XZ_EXP),
    barPoint('2026-10-13', null, null, XZ, XZ_EXP, false, null, 'no bar for CLX6, CLZ6'),
    barPoint('2026-10-14', 95.1, 93.9, XZ, XZ_EXP), barPoint('2026-10-15', 95.9, 95.0, XZ, XZ_EXP),
    barPoint('2026-10-20', 96.4, 95.5, XZ, XZ_EXP),
    barPoint('2026-10-21', 97.2, 95.5, ZF, ZF_EXP, true, 'CLX26'), barPoint('2026-10-22', 99.5, 97.5, ZF, ZF_EXP)
  ]) }
}

test('bar close is preferred when published, settlement otherwise', () => {
  assert.equal(preferredListedSource(withBars()), 'bars')
  assert.equal(preferredListedSource(inputs()), 'settlement')
  assert.equal(preferredListedSource({ ...inputs(), bars: null }), 'settlement')
  assert.equal(preferredListedSource({ ...withBars(), bars: series('contract_cl1_cl2_bars', []) }), 'settlement')
})

test('bar-close rows carry CL1, CL2, the spread, both contracts and last trade days from the bar series only', () => {
  const rows = new Map(structureRows(withBars()).map(r => [r.date, r]))
  const row = rows.get('2026-10-14')!
  assert.deepEqual([row.cl1, row.cl2, row.listedSpread, row.listedSource], [95.1, 93.9, 1.2, 'bars'])
  assert.deepEqual([row.legs, row.expirations, row.cl1Contract], [XZ, XZ_EXP, 'CLX26'])
  // 10-15: settlement was unpriced, the bar is not; the settlement value never enters a bar-close row and vice versa.
  assert.deepEqual([rows.get('2026-10-15')!.cl1, rows.get('2026-10-15')!.listedSpread], [95.9, 0.9])
  assert.ok([...rows.values()].every(r => r.listedSource !== 'settlement'))
  // A settlement-only date (none here) would add no row; a bar-only date (10-20) adds one with no spot.
  assert.deepEqual([rows.get('2026-10-20')!.spot, rows.get('2026-10-20')!.listedSpread], [null, 0.9])
  // EIA spot stays the price reference on every row it publishes.
  assert.equal(rows.get('2026-10-23')!.spot, 101.0)
})

test('the settlement source is unchanged when selected and never mixes in bar closes', () => {
  const settled = structureRows(withBars(), 'settlement')
  assert.deepEqual(settled, structureRows(inputs()))
  assert.ok(settled.every(r => r.cl2 == null && r.listedSource !== 'bars'))
})

test('a bar-series session without a bar stays a gap with its published reason', () => {
  const rows = structureRows(withBars())
  const missing = rows.find(r => r.date === '2026-10-13')!
  assert.deepEqual([missing.listedSpread, missing.cl1, missing.missing, missing.reason], [null, null, 'unpriced', 'no bar for CLX6, CLZ6'])
  assert.deepEqual(missing.legs, XZ)
  const gaps = spreadGaps(rows).map(g => [g.from, g.to, g.kind])
  assert.deepEqual(
    gaps,
    [
      [
        '2024-04-08',
        '2024-04-08',
        'no_observation'
      ],
      [
        '2026-10-13',
        '2026-10-13',
        'unpriced'
      ],
      [
        '2026-10-23',
        '2026-10-23',
        'no_observation'
      ]
    ]
  )
})

test('bar-close rolls name the contract before and after, also at a window edge', () => {
  const rows = structureRows(withBars())
  assert.deepEqual(rollTransitions(rows).map(r => [r.date, r.from, r.to, r.legs]), [
    ['2024-11-21', 'CLZ24', 'CLF25', ['CLF25', 'CLG25']], ['2026-10-21', 'CLX26', 'CLZ26', ZF]])
  assert.deepEqual(rollTransitions(rows.filter(r => r.date >= '2026-10-21')).map(r => [r.from, r.to]), [['CLX26', 'CLZ26']])
})

test('coverage and the April–November 2024 gap follow the selected source', () => {
  const bars = structureRows(withBars()), settled = structureRows(withBars(), 'settlement')
  const cover = (rows: typeof bars) => {
    const c = spreadCoverage(rows)
    return [c.sessions, c.archival, c.listed, c.valid]
  }
  assert.deepEqual(cover(bars), [13, 2, 8, 10])
  assert.deepEqual(cover(settled), [11, 2, 6, 8])
  // Between the EIA archive (ends 2024-04-05) and the first proven bar session (2024-11-21) nothing is bridged.
  const between = bars.filter(r => r.date > '2024-04-05' && r.date < '2024-11-21')
  assert.ok(between.every(r => r.missing === 'no_observation' && r.listedSpread == null && r.archivalSpread == null))
  assert.deepEqual(cover(windowRows(bars, '1M')), [9, 0, 7, 7])  // 10-13 (no bar) and 10-23 (spot only) are gaps
  assert.equal(spreadCoverage(windowRows(bars, '3Y')).first, '2024-04-04')
})
