// Platform research visualizations migrated onto the shared chart system: monthly return statistics, adjacent
// calendar spreads (same-pair changes) and archival futures rank curves (EIA M1–M4).

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { parseChartConfig, type ChartConfig } from '@savytskyi/charts/core/config'
import { resolveCurve, resolveReturns } from '@savytskyi/charts/core/resolve'
import { monthlyReturns } from '@savytskyi/charts/core/returns'
import type { ChartDataset, CurveDataset, SeriesDataset } from '@savytskyi/charts/core/types'
import { curveToDataset } from '../src/charts/data/sources.ts'
import { archivalSnapshots, parseEiaCsv } from '../server/charts/chartArchival.ts'

const D = (s: string) => Date.parse(`${s}T00:00:00Z`)
const config = (patch: Partial<ChartConfig> & Record<string, unknown>) => {
  const parsed = parseChartConfig({ version: 1, id: 'c', title: 'T', range: 'MAX', ...patch })
  if (!parsed.ok) throw new Error(parsed.errors.join('; '))
  return parsed.config
}

/** Month-end-ish daily observations: value v(y, m) on the 10th and 25th of each month. */
function monthly(from: number, to: number, value: (y: number, m: number) => number | null): SeriesDataset {
  const time: number[] = [], vals: Array<number | null> = []
  for (let y = from; y <= to; y++) for (let m = 0; m < 12; m++) for (const d of [10, 25]) {
    time.push(Date.UTC(y, m, d))
    vals.push(value(y, m))
  }
  return { kind: 'series', meta: { id: 'energy:x', title: 'X', source: 'T', unit: 'USD/barrel', frequency: 'daily', timeBasis: 'period' }, time, value: vals }
}

test('monthly returns: month-end to month-end, window statistics, exclusions, current year, rankings', () => {
  // Price doubles every March (+100%), halves every September (−50%), flat otherwise; 2020 March is −50% instead.
  const level = new Map<number, number>()
  let p = 100
  for (let y = 2015; y <= 2026; y++) for (let m = 0; m < 12; m++) {
    if (m === 2) p *= y === 2020 ? 0.5 : 2
    if (m === 8) p *= 0.5
    level.set(y * 12 + m, p)
  }
  // 2026 ends in June (latest observation 2026-06-25); July 2018 has no observation at all.
  const s = monthly(2015, 2026, (y, m) => (y * 12 + m > 2026 * 12 + 5 || (y === 2018 && m === 6) ? null : level.get(y * 12 + m)!))
  const r = monthlyReturns(s, 10, [2020])!
  assert.equal(r.currentYear, 2026)
  assert.deepEqual(r.windowYears, [2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025])
  const mar = r.months[2], sep = r.months[8], jul = r.months[6], aug = r.months[7]
  assert.equal(mar.historical.sampleSize, 9, '2020 excluded')
  assert.equal(mar.historical.mean, 100)
  assert.equal(mar.historical.positiveShare, 100)
  assert.equal(mar.withoutExclusions?.sampleSize, 10)
  assert.equal(mar.withoutExclusions?.worst?.year, 2020)
  assert.equal(sep.historical.mean, -50)
  // A month without an observation: that year's July and August returns are missing (never zero).
  assert.deepEqual(jul.historical.incompleteYears, [2018])
  assert.deepEqual(aug.historical.incompleteYears, [2018])
  assert.equal(jul.historical.sampleSize, 8)
  // Current year: Jan–May complete, June month to date (provisional), July onward not yet observed.
  assert.deepEqual(
    r.months.slice(
      0,
      7
    ).map(m => m.current.status),
    [
      'complete',
      'complete',
      'complete',
      'complete',
      'complete',
      'provisional',
      'not-yet-observed'
    ]
  )
  assert.equal(r.months[2].current.value, 100)
  assert.equal(r.annual.current.status, 'provisional')
  assert.equal(r.annual.current.value, 100, 'year to date: ×2')
  assert.deepEqual(r.rankings, { strongest: 3, weakest: 9, mostOftenPositive: 3, mostOftenNegative: 9 })
  assert.equal(monthlyReturns({ ...s, value: s.value.map(() => null) }, 10), null)
})

test('returns config and resolver: chart lines (mean, current, median), notes and validation', () => {
  assert.equal(
    parseChartConfig({
      version: 1,
      id: 'c',
      title: 'T',
      range: 'MAX',
      kind: 'returns',
      series: [{ dataset: 'energy:x' }],
      returns: { years: 99 }
    }).ok,
    false
  )
  assert.equal(
    parseChartConfig({
      version: 1,
      id: 'c',
      title: 'T',
      range: 'MAX',
      kind: 'returns',
      series: [
        { dataset: 'energy:x' },
        { dataset: 'energy:y' }
      ]
    }).ok,
    false
  )
  const c = config({ kind: 'returns', series: [{ dataset: 'energy:x' }], returns: { years: 5, exclude: [2022, 2022, 1800] } })
  assert.deepEqual(c.returns, { years: 5, exclude: [2022] })
  const s = monthly(2018, 2025, (y, m) => 50 + y - 2018 + m)
  const r = resolveReturns(c, new Map<string, ChartDataset>([['energy:x', s]]))
  assert.deepEqual(r.chart.lines.map(l => [l.id, l.kind]), [['mean', 'bar'], ['current', 'bar'], ['median', 'line']])
  assert.equal(r.chart.categories.length, 12)
  assert.ok(r.notes.some(n => n.includes('excluding 2022')))
})

function curve(keys: 'contract' | 'rank'): CurveDataset {
  const cats = keys === 'rank' ? ['M1', 'M2', 'M3'] : ['2027-01', '2027-02', '2027-03']
  return {
    kind: 'curve', keys,
    meta: { id: 'curve:x', title: 'C', source: 'T', unit: 'USD/barrel', frequency: 'daily', timeBasis: 'period' },
    axis: { kind: 'category', label: 'Delivery month', categories: cats.map(k => ({ key: k, label: k })) },
    snapshots: [
      { id: 'latest', label: 'Latest', asOf: D('2026-12-03'), points: [{ x: cats[0], value: 70 }, { x: cats[1], value: 69 }, { x: cats[2], value: 68.5 }] },
      // The week-earlier session lacks the middle contract: both spreads that use it are missing.
      { id: 'week', label: 'Week', asOf: D('2026-11-26'), points: [{ x: cats[0], value: 72 }, { x: cats[2], value: 70 }] },
    ],
  }
}

test('calendar spreads: adjacent pairs near minus far, both legs from the same session, same-pair changes', () => {
  const c = config({ kind: 'curve', series: [{ dataset: 'curve:x' }], curve: { measure: 'spread', changes: true } })
  const r = resolveCurve(c, new Map([['curve:x', curve('contract')]]))
  assert.deepEqual(r.categories.map(k => k.key), ['2027-01|2027-02', '2027-02|2027-03'])
  const latest = r.lines.find(l => l.id === 'latest')!
  assert.deepEqual(latest.value, [1, 0.5])
  assert.deepEqual(r.lines.find(l => l.id === 'week')!.value, [null, null], 'a missing leg is never replaced')
  assert.deepEqual(r.lines.find(l => l.id === 'change')!.value, [null, null])
  assert.ok(r.notes.some(n => n.includes('same pair of dated contracts')))
  // Rank curves say their changes compare ranks, not contracts.
  const ranks = resolveCurve(c, new Map([['curve:x', curve('rank')]]))
  assert.equal(ranks.axisLabel, 'rank pair')
  assert.ok(ranks.notes.some(n => n.includes('compare ranks, not dated contracts')))
  // Price measure unchanged (default), config keeps no measure field.
  assert.equal(config({ kind: 'curve', series: [{ dataset: 'curve:x' }] }).curve?.measure, undefined)
  assert.equal(
    parseChartConfig({
      version: 1,
      id: 'c',
      title: 'T',
      range: 'MAX',
      kind: 'curve',
      series: [{ dataset: 'curve:x' }],
      curve: { measure: 'basis' }
    }).ok,
    false
  )
})

test('archival rank curves: quoted EIA CSV, latest/week/month/year snapshots, rank gaps, rank dataset', () => {
  const csv = 'period,series,series-description,value,units,first_seen_at\n'
    + '2024-04-05,RCLC1,"Cushing, OK Crude Oil Future Contract 1 (Dollars per Barrel)",86.91,$/BBL,2026-10-18T04:39:26+00:00\n'
    + '2024-03-28,RCLC1,"Cushing, OK ""quoted"" text",83.17,$/BBL,x\n2024-03-27,RCLC1,"x",,$/BBL,x\nbad,RCLC1,"x",1,$/BBL,x\n'
  const m1 = parseEiaCsv(csv)
  assert.deepEqual([...m1], [['2024-04-05', 86.91], ['2024-03-28', 83.17]])
  const m2 = new Map([['2024-04-05', 86.1], ['2024-03-28', 82.42], ['2023-04-06', 80.68]])
  const m1b = new Map([...m1, ['2024-03-06', 79.13], ['2023-04-06', 80.7]])
  const r = archivalSnapshots([m1b, m2])
  assert.deepEqual(r.snapshots.map(s => [s.id, s.session, s.points.length]),
    [['latest', '2024-04-05', 2], ['week', '2024-03-28', 2], ['month', '2024-03-06', 1], ['year', '2023-04-06', 2]])
  assert.ok(r.notes.some(n => n.includes('2024-03-06 has 1 of 2')))
  const dataset = curveToDataset('curve:eia-rank:wti', { product: 'wti', name: 'WTI', unit: 'USD/barrel', basis: 'rank', error: null, ...r })
  assert.equal(dataset.keys, 'rank')
  assert.equal(dataset.meta.source, 'EIA')
  assert.deepEqual(dataset.axis.kind === 'category' && dataset.axis.categories.map(c => c.label), ['M1', 'M2', 'M3', 'M4'])
  assert.ok(dataset.meta.quality?.warnings.some(w => w.includes('Historical')))
})
