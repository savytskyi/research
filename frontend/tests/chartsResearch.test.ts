import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import { toCategoryColumns, toLineColumns } from '@savytskyi/charts/core/columns'
import { parseChartConfig, type ChartConfig } from '@savytskyi/charts/core/config'
import { resolveCurve, resolveHistogram, resolveScatter, resolveSeasonality } from '@savytskyi/charts/core/resolve'
import { isoWeek, seasonalProfile, seasonalSlots, slotOf } from '@savytskyi/charts/core/seasonality'
import { histogram, leastSquares, pairSeries, paddedDomain, percentile } from '@savytskyi/charts/core/statistics'
import type { ChartDataset, CurveDataset, DatasetMeta, SeriesDataset } from '@savytskyi/charts/core/types'
import { barQuality } from '../src/charts/data/sources.ts'
import { histogramDataset, scatterDataset } from '@savytskyi/charts/views/datasets'
import { curveSnapshots } from '../server/charts/chartBars.ts'

// Research visualizations (seasonality, curves, scatter, histogram), engine columns and bar-quality metadata.

const D = (s: string) => Date.parse(`${s}T00:00:00Z`)
const DAY = 86_400_000
function meta(patch: Partial<DatasetMeta> = {}): DatasetMeta {
  return { id: 'test:x', title: 'X', source: 'Test', unit: 'USD/barrel', frequency: 'daily', timeBasis: 'period', ...patch }
}
function series(dates: string[], value: Array<number | null>, patch: Partial<DatasetMeta> = {}): SeriesDataset {
  return { kind: 'series', meta: meta(patch), time: dates.map(D), value }
}
const config = (patch: Partial<ChartConfig> & Record<string, unknown>) => {
  const parsed = parseChartConfig({ version: 1, id: 'c', title: 'T', range: 'MAX', ...patch })
  if (!parsed.ok) throw new Error(parsed.errors.join('; '))
  return parsed.config
}

test('line columns: masked break rows across missed periods, nulls kept as missing, duplicates dropped', () => {
  // Weekly series with a skipped report between Jan 8 and Jan 29.
  const s = series(['2024-01-01', '2024-01-08', '2024-01-29', '2024-01-29', '2024-02-05'], [1, null, 3, 9, 4], { frequency: 'weekly' })
  const c = toLineColumns(s)
  assert.deepEqual([...c.present], [1, 0, 1, 1])
  assert.deepEqual([...c.source], [0, 1, 2, 4], 'a missing value is masked in place; the repeated date is dropped')
  // No break row after a missing value: the line is already broken there.
  const gap = series(['2024-01-01', '2024-01-08', '2024-01-29', '2024-02-05'], [1, 2, 3, 4], { frequency: 'weekly' })
  const g = toLineColumns(gap)
  assert.deepEqual([...g.present], [1, 1, 0, 1, 1])
  assert.equal(g.source[2], -1)
  assert.ok(Number(g.time[2]) > D('2024-01-08') && Number(g.time[2]) < D('2024-01-29'))
  const cat = toCategoryColumns(['a', 'b', 'c'], [1, null, Number.NaN])
  assert.deepEqual([...cat.present], [1, 0, 0])
})

test('seasonal slots: ISO weeks belong to the year of their Thursday; leap day keeps its own slot', () => {
  assert.equal(isoWeek(D('2021-01-01')), 53) // Friday: week 53 of 2020
  assert.deepEqual(slotOf(D('2021-01-01'), 'week'), { year: 2020, slot: 52 })
  assert.equal(isoWeek(D('2024-12-30')), 1) // Monday: week 1 of 2025
  assert.deepEqual(slotOf(D('2024-12-30'), 'week'), { year: 2025, slot: 0 })
  assert.equal(isoWeek(D('2024-06-12')), 24)
  assert.equal(seasonalSlots('day').keys.length, 366)
  assert.equal(slotOf(D('2023-03-01'), 'day').slot, slotOf(D('2024-03-01'), 'day').slot)
  assert.equal(slotOf(D('2024-02-29'), 'day').slot, 59)
  assert.deepEqual(seasonalSlots('month').labels.slice(0, 2), ['Jan', 'Feb'])
})

test('seasonal profile: per-year values, range over prior years only, a slot needs two prior years', () => {
  const dates: string[] = [], values: number[] = []
  for (const [year, base] of [[2021, 10], [2022, 20], [2023, 30], [2024, 100]] as const) {
    for (let m = 1; m <= 12; m++) {
      if (year === 2022 && m === 3) continue // a missed month
      dates.push(`${year}-${String(m).padStart(2, '0')}-15`)
      values.push(base + m)
    }
  }
  const p = seasonalProfile(series(dates, values, { frequency: 'monthly' }), 'month', 5)
  assert.deepEqual(p.years, [2024, 2023, 2022, 2021])
  assert.deepEqual(p.range.years, [2023, 2022, 2021])
  assert.equal(p.values.get(2024)![0], 101)
  assert.equal(p.values.get(2022)![2], null, 'missing, never filled')
  assert.deepEqual([p.range.min[0], p.range.max[0]], [11, 31], 'the current year is excluded from the range')
  assert.equal(p.range.mean[0], 21)
  assert.equal(p.range.count[2], 2)
  const short = seasonalProfile(series(dates.slice(0, 23), values.slice(0, 23), { frequency: 'monthly' }), 'month')
  assert.equal(short.range.min[0], null, 'one prior year is not a range')
})

test('statistics: date-matched pairs never use a stale x, least squares, percentiles, bins', () => {
  const x = series(['2024-01-01', '2024-01-02', '2024-01-10'], [1, 2, 3])
  const y = series(['2024-01-02', '2024-01-03', '2024-01-09', '2024-01-10'], [10, 20, 30, 40])
  const pairs = pairSeries(x, y)
  assert.deepEqual(pairs.map(p => [p.x, p.y]), [[2, 10], [2, 20], [3, 40]], 'Jan 9 has no recent x observation')
  assert.equal(pairs[1].xTime, D('2024-01-02'))
  const fit = leastSquares([{ x: 0, y: 1 }, { x: 1, y: 3 }, { x: 2, y: 5 }])!
  assert.deepEqual([fit.intercept, fit.slope, fit.r2], [1, 2, 1])
  assert.equal(leastSquares([{ x: 1, y: 1 }, { x: 1, y: 2 }, { x: 1, y: 3 }]), null)
  assert.equal(percentile([1, 2, 3, 4], 50), 2.5)
  assert.equal(percentile([], 50), null)
  const h = histogram([0, 1, 2, 3, 4, 10], 5)
  assert.deepEqual(h.edges, [0, 2, 4, 6, 8, 10])
  assert.deepEqual(h.counts, [2, 2, 1, 0, 1], 'the maximum lands in the last bin')
  assert.deepEqual(paddedDomain([5, 5]), [4, 6])
})

test('config: research kinds validate their dataset counts and options; version-1 configs keep their meaning', () => {
  assert.equal(config({ kind: 'seasonality', series: [{ dataset: 'energy:a' }] }).seasonality?.alignment, 'month')
  const bad = parseChartConfig({ version: 1, id: 'c', title: 'T', kind: 'scatter', series: [{ dataset: 'energy:a' }] })
  assert.ok(!bad.ok && bad.errors.some(e => /two series/.test(e)))
  const bins = parseChartConfig({ version: 1, id: 'c', title: 'T', kind: 'histogram', series: [{ dataset: 'energy:a' }], histogram: { bins: 1 } })
  assert.ok(!bins.ok)
  assert.equal(config({ kind: 'timeseries', series: [{ dataset: 'energy:a', style: 'bar', stack: 'flows' }], brush: true }).series[0].stack, 'flows')
  assert.equal(config({ kind: 'heatmap', series: [{ dataset: 'energy:a' }] }).matrix?.scale, undefined)
})

test('seasonality and curve resolvers: range band, average, latest year; curve snapshots and changes', () => {
  const dates: string[] = [], values: number[] = []
  for (let y = 2020; y <= 2024; y++) for (let m = 1; m <= 12; m++) {
    dates.push(`${y}-${String(m).padStart(2, '0')}-01`)
    values.push(y * 10 + m)
  }
  const datasets = new Map<string, ChartDataset>([['energy:s', series(dates, values, { frequency: 'monthly', unit: 'kb' })]])
  const r = resolveSeasonality(config({ kind: 'seasonality', series: [{ dataset: 'energy:s' }], seasonality: { alignment: 'month', years: 3 } }), datasets)
  assert.deepEqual(r.lines.map(l => l.id), ['range', 'average', 'y2023', 'y2022', 'y2021', 'y2024'])
  assert.equal(r.categories.length, 12)
  const band = r.lines[0]
  assert.deepEqual([band.lower![0], band.value[0]], [20211, 20231])

  const curve: CurveDataset = {
    kind: 'curve', meta: meta({ id: 'curve:CL', unit: 'USD/barrel' }),
    axis: { kind: 'category', label: 'Delivery month', categories: [{ key: '2027-01', label: 'Jan 27' }, { key: '2027-02', label: 'Feb 27' }] },
    snapshots: [
      { id: 'latest', label: '2026-12-03', asOf: D('2026-12-03'), points: [{ x: '2027-01', value: 70 }, { x: '2027-02', value: 69.5 }] },
      { id: 'week', label: '2026-11-26', asOf: D('2026-11-26'), points: [{ x: '2027-01', value: 68 }] },
    ],
  }
  const c = resolveCurve(config({ kind: 'curve', series: [{ dataset: 'curve:CL' }], curve: { changes: true } }), new Map([['curve:CL', curve]]))
  assert.equal(c.lines[0].id, 'change')
  assert.deepEqual(c.lines[0].value, [2, null], 'no change where a snapshot lacks the month')
  assert.deepEqual(c.lines[2].value, [68, null])
})

test('scatter and histogram resolvers feed engine datasets with fit, latest highlight and percentile markers', () => {
  const dates = Array.from({ length: 30 }, (_, i) => new Date(D('2024-01-01') + i * DAY).toISOString().slice(0, 10))
  const datasets = new Map<string, ChartDataset>([
    ['energy:x', series(dates, dates.map((_, i) => i))],
    ['energy:y', series(dates, dates.map((_, i) => 2 * i + 1))],
  ])
  const s = resolveScatter(config({ kind: 'scatter', series: [{ dataset: 'energy:x' }, { dataset: 'energy:y' }], scatter: { recent: 3 } }), datasets)
  assert.equal(s.pairs.length, 30)
  assert.ok(Math.abs(s.fit!.slope - 2) < 1e-9)
  const sd = scatterDataset(s)
  assert.ok(sd.kind === 'scatter')
  assert.deepEqual(sd.series.map(x => x.points.length), [27, 3])
  assert.equal(sd.paths?.length, 1)
  const h = resolveHistogram(config({ kind: 'histogram', series: [{ dataset: 'energy:y' }], histogram: { bins: 10 } }), datasets)
  assert.equal(h.n, 30)
  assert.equal(h.counts.reduce((a, b) => a + b, 0), 30)
  const hd = histogramDataset(h)
  assert.ok(hd.kind === 'histogram')
  assert.deepEqual(hd.markers?.map(m => m.label), ['P5', 'P50', 'P95', `Latest (${dates[29]})`])
})

test('bar quality: exchange holidays, missing sessions, and the dataset statement', () => {
  const q = barQuality({
    basis: 'exchange-trades-bars', description: 'd', session: 's', priceClose: 'Close is the last trade, not the CME settlement price.', volume: 'v',
    frontRule: 'f', adjustment: 'unadjusted', frontVerified: false, completedSessionsOnly: false, lastBar: null,
    holidayGaps: ['2026-11-26'], missingSessions: ['2026-12-01'], missingFrontBars: [], revisedBars: 2, duplicateBars: 0,
  })
  assert.match(q.basis, /not snapshots/)
  assert.ok(q.statements.some(s => /not the CME settlement/.test(s)))
  assert.ok(q.warnings.some(w => /2026-12-01/.test(w)))
  assert.ok(q.warnings.some(w => /2 bars were revised/.test(w)))
  assert.ok(q.warnings.some(w => /not verified/.test(w)))
})

test('futures curve: latest, week-earlier and month-earlier sessions; expired months leave the axis; partial sessions noted', () => {
  const row = (session_date: string, delivery_month: string, close: number | null) => ({
    session_date,
    delivery_month,
    contract_id: delivery_month,
    close,
    volume: 1
  })
  const r = curveSnapshots([
    row('2026-11-02', '2026-12', 60), row('2026-11-02', '2027-01', 61),
    row('2026-11-25', '2027-01', 62), row('2026-11-25', '2027-02', 63), row('2026-11-25', '2027-03', 64),
    row('2026-12-02', '2027-01', 65), row('2026-12-02', '2027-02', 66), row('2026-12-02', '2027-03', 67),
    row('2026-12-03', '2027-01', 70), row('2026-12-03', '2027-02', 71), row('2026-12-03', '2027-03', null),
  ])
  assert.deepEqual(
    r.snapshots.map(s => [
      s.id,
      s.session,
      s.points.length
    ]),
    [
      [
        'latest',
        '2026-12-03',
        2
      ],
      [
        'week',
        '2026-11-25',
        3
      ],
      [
        'month',
        '2026-11-02',
        2
      ]
    ]
  )
  assert.deepEqual(r.months, ['2027-01', '2027-02', '2027-03'])
  assert.ok(r.notes.some(n => /can be the exchange settlement/.test(n)))
  assert.ok(r.notes.some(n => /2 contracts \(previous session 3\)/.test(n)))
})

test('WASM artifact matches its build stamp and the engine sources it was built from', () => {
  const info = JSON.parse(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/BUILD_INFO.json')), 'utf8')) as { wasmSha256: string; sourceHash: string }
  const wasm = createHash('sha256').update(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm')))).digest('hex')
  assert.equal(wasm, info.wasmSha256, 'run chart-engine/build.sh after changing the Rust engine')
  assert.match(info.sourceHash, /^[0-9a-f]{64}$/)
})
