import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { alignSeries, applyTransform, downsampleRows, rebase, transformUnit } from '@savytskyi/charts/core/align'
import { toLineColumns } from '@savytskyi/charts/core/columns'
import { CHART_CONFIG_VERSION, decodeChartConfig, encodeChartConfig, parseChartConfig, type ChartConfig } from '@savytskyi/charts/core/config'
import { canonicalUnit, formatValue, readableText, scaleColor } from '@savytskyi/charts/core/format'
import { matrixExtent, yearMonthMatrix } from '@savytskyi/charts/core/matrix'
import { clampWindow, presetWindow, resolveHeatmap, resolveTimeseries } from '@savytskyi/charts/core/resolve'
import { monthlyReturns } from '@savytskyi/charts/core/returns'
import { histogram, paddedDomain } from '@savytskyi/charts/core/statistics'
import { loadSaved, removeChart, saveChart, STORE_KEY, type StorageLike } from '@savytskyi/charts/core/store'
import { formatTimeLabel, formatTimeTick, inferFrequency, timeTicks, offsetTransitions, parseTime, rangePresets, rangeStart, utcOffsetMinutes } from '@savytskyi/charts/core/time'
import type { ChartDataset, DatasetMeta, OhlcvDataset, SeriesDataset } from '@savytskyi/charts/core/types'
import { energyToDataset, futuresAdapter, futuresToDataset, type FuturesBarsPayload } from '../src/charts/data/sources.ts'
import { toOhlcvColumns } from '@savytskyi/charts/engine/core/columns'
import { Crosshair, Kind, LAYER_MAIN, LAYER_OVERLAY, PriceMode } from '@savytskyi/charts/engine/core/protocol'
import { loadEngineSync, newChartCore } from '@savytskyi/charts/engine/wasm'
import { ChartController } from '@savytskyi/charts/engine/controller/chart-controller'
import { LineComparisonHandle } from '@savytskyi/charts/engine/wasm/chart_wasm'
import type { LinkMember, VisibleTimeRange } from '@savytskyi/charts/engine/link'
import { ChartSyncGroup } from '@savytskyi/charts/sync'
import { rangePoints } from '../src/lib/energy.ts'
import { rollsOf } from '../server/charts/chartBars.ts'
import { rankSeries, searchChartDatasets } from '../server/charts/chartDatasets.ts'
import type { EnergyHistory, EnergySeries } from '../shared/types/energy.ts'

const D = (s: string) => Date.parse(`${s}T00:00:00Z`)

test('linked futures charts share a pending read and each can cancel independently', async t => {
  const payload: FuturesBarsPayload = {
    product: 'CL', name: 'WTI', unit: 'USD/barrel', interval: '1d', timezone: 'America/New_York',
    bars: [], rolls: [], coverageStart: null, source: 'IBKR', error: null,
  }
  const fetch = t.mock.method(globalThis, 'fetch', async (_url: string, init?: RequestInit) => {
    init?.signal?.throwIfAborted()
    return Response.json(payload)
  })
  const first = new AbortController()
  const series = futuresAdapter.load('CL:1d', first.signal)
  const candles = futuresAdapter.load('CL:1d')
  first.abort()
  await assert.rejects(series, { name: 'AbortError' })
  assert.equal((await candles).kind, 'ohlcv')
  assert.equal(fetch.mock.callCount(), 1)

  await futuresAdapter.load('CL:1d')
  assert.equal(fetch.mock.callCount(), 2)
})

function meta(patch: Partial<DatasetMeta> = {}): DatasetMeta {
  return { id: 'test:x', title: 'X', source: 'Test', unit: 'USD/barrel', frequency: 'daily', timeBasis: 'period', ...patch }
}
function series(dates: string[], value: Array<number | null>, patch: Partial<DatasetMeta> = {}): SeriesDataset {
  return { kind: 'series', meta: meta(patch), time: dates.map(D), value }
}

// ── time ─────────────────────────────────────────────────────────────────────────────────────────────────────────

test('parseTime reads source periods and rejects impossible dates', () => {
  assert.equal(parseTime('2024'), Date.UTC(2024, 0, 1))
  assert.equal(parseTime('2024-03'), Date.UTC(2024, 2, 1))
  assert.equal(parseTime('2024-Q3'), Date.UTC(2024, 6, 1))
  assert.equal(parseTime('2024-02-29'), Date.UTC(2024, 1, 29))
  assert.equal(parseTime('2023-02-29'), null)
  assert.equal(parseTime('2026-12-04T15:15:00+00:00'), Date.UTC(2026, 11, 4, 15, 15))
  assert.equal(parseTime('not a date'), null)
  assert.equal(parseTime(null), null)
})

test('inferFrequency from spacing', () => {
  assert.equal(inferFrequency(['2024-01-05', '2024-01-12', '2024-01-19', '2024-01-26'].map(D)), 'weekly')
  assert.equal(inferFrequency(['2024-01-01', '2024-02-01', '2024-03-01', '2024-04-01'].map(D)), 'monthly')
  assert.equal(inferFrequency([0, 900_000, 1_800_000, 2_700_000]), 'intraday')
  assert.equal(inferFrequency([1, 2]), 'irregular')
})

test('range windows use the Energy explorer rule (anchored to the last observation, month-end clamped)', () => {
  const points = ['2023-02-28', '2023-03-31', '2024-02-29', '2024-03-31'].map(date => ({ date, value: 1 }))
  const last = D('2024-03-31')
  for (const range of ['1M', '1Y', '3Y']) {
    const start = rangeStart(range, last)!
    assert.deepEqual(points.filter(p => D(p.date) >= start).map(p => p.date), rangePoints(points, range).map(p => p.date), range)
  }
  assert.equal(rangeStart('1M', last), D('2024-02-29'))
  assert.equal(rangeStart('MAX', last), null)
  assert.equal(rangeStart('5D', last), last - 5 * 86_400_000)
  assert.deepEqual(rangePresets('monthly'), ['1Y', '3Y', '5Y', '10Y', 'MAX'])
  assert.deepEqual(rangePresets('intraday'), ['1D', '5D', '1M', 'MAX'])
  assert.deepEqual(presetWindow([D('2020-01-01'), D('2024-03-31')], '1Y'), [D('2023-03-31'), D('2024-03-31')])
  assert.deepEqual(presetWindow([D('2024-01-01'), D('2024-03-31')], '5Y'), [D('2024-01-01'), D('2024-03-31')])
  assert.equal(clampWindow([D('2010-01-01'), D('2011-01-01')], [D('2020-01-01'), D('2021-01-01')]), null)
})

test('New York offsets and daylight-saving transitions', () => {
  // US DST ended 2026-11-01 at 02:00 EDT = 06:00 UTC.
  assert.equal(utcOffsetMinutes(Date.UTC(2026, 9, 30), 'America/New_York'), -240)
  assert.equal(utcOffsetMinutes(Date.UTC(2026, 10, 2), 'America/New_York'), -300)
  const tz = offsetTransitions('America/New_York', Date.UTC(2026, 9, 25), Date.UTC(2026, 10, 10))
  assert.deepEqual(tz.offset, [-240, -300])
  assert.equal(tz.at[1], Date.UTC(2026, 10, 1, 6))
  assert.deepEqual(offsetTransitions('UTC', 0, 86_400_000 * 400), { at: [0], offset: [0] })
})

test('time labels carry the precision of the frequency', () => {
  assert.equal(formatTimeLabel(D('2024-03-01'), 'monthly', 'period'), 'Mar 2024')
  assert.equal(formatTimeLabel(D('2024-04-01'), 'quarterly', 'period'), 'Q2 2024')
  assert.equal(formatTimeLabel(D('2024-03-08'), 'weekly', 'period'), '08 Mar 2024')
  assert.equal(formatTimeLabel(Date.UTC(2026, 11, 3, 18, 30), 'intraday', 'instant', 'America/New_York'), '03 Dec 2026 13:30 EST')
})

test('axis ticks sit on calendar boundaries and never repeat a label', () => {
  const iso = (ts: number[]) => ts.map(t => new Date(t).toISOString().slice(0, 10))
  // ~6 months: month starts, one label per month.
  const half = timeTicks(D('2025-11-20'), D('2026-05-28'), 'period')
  assert.equal(half.unit, 'month')
  assert.deepEqual(iso(half.ticks), ['2025-12-01', '2026-01-01', '2026-02-01', '2026-03-01', '2026-04-01', '2026-05-01'])
  const labels = half.ticks.map(t => formatTimeTick(t, half.unit, 'period'))
  assert.deepEqual(labels, ['Dec 25', '2026', 'Feb 26', 'Mar 26', 'Apr 26', 'May 26'])
  assert.equal(new Set(labels).size, labels.length)
  // 22 years: evenly spaced years (no 2016, 2017, 2019).
  const all = timeTicks(D('2004-04-01'), D('2026-12-04'), 'period')
  assert.deepEqual(iso(all.ticks), ['2005-01-01', '2010-01-01', '2015-01-01', '2020-01-01', '2025-01-01'])
  // Two weeks: Mondays.
  const weeks = timeTicks(D('2026-11-01'), D('2026-12-04'), 'period')
  assert.ok(weeks.ticks.every(t => new Date(t).getUTCDay() === 1), iso(weeks.ticks).join())
  // Intraday New York session: whole local hours.
  const day = timeTicks(Date.UTC(2026, 11, 3, 14, 7), Date.UTC(2026, 11, 3, 21, 0), 'instant', 'America/New_York')
  assert.equal(day.unit, 'minute')
  assert.deepEqual(
    day.ticks.map(t => formatTimeTick(
      t,
      day.unit,
      'instant',
      'America/New_York'
    )),
    [
      '10:00',
      '11:00',
      '12:00',
      '13:00',
      '14:00',
      '15:00',
      '16:00'
    ]
  )
  assert.deepEqual(timeTicks(5, 5, 'period').ticks, [])
})

test('unit labels compare by meaning', () => {
  assert.equal(canonicalUnit('USD/barrel'), canonicalUnit('USD/bbl'))
  assert.equal(canonicalUnit('$/bbl'), canonicalUnit('usd/bbl'))
  assert.equal(canonicalUnit('Thousand Barrels'), canonicalUnit('kb'))
  assert.notEqual(canonicalUnit('USD/gallon'), canonicalUnit('USD/bbl'))
  assert.equal(formatValue(93.684, 'USD/bbl'), formatValue(93.684, 'USD/barrel'))
  assert.equal(formatValue(93.684, 'USD/bbl'), '$93.68')
})

// ── alignment, transforms, downsampling ──────────────────────────────────────────────────────────────────────────

test('alignment draws straight lines between contiguous observations and breaks across gaps', () => {
  const daily = series(['2024-01-01', '2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05', '2024-01-08', '2024-01-09'], [1, 2, 3, 4, 5, 8, 9])
  // Weekly: one observation missing (Jan 15) → the line between Jan 8 and Jan 22 must break.
  const weekly = series(['2024-01-01', '2024-01-08', '2024-01-22'], [10, 17, 31], { frequency: 'weekly' })
  const a = alignSeries([{ key: 'd', series: daily }, { key: 'w', series: weekly }])
  assert.deepEqual(a.time.map(t => new Date(t).toISOString().slice(0, 10)),
    ['2024-01-01', '2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05', '2024-01-08', '2024-01-09', '2024-01-22'])
  // Weekly observations stay exact; Jan 2–5 lie on the straight line 10 → 17 (one unit per day).
  assert.deepEqual(a.geometry.w, [10, 11, 12, 13, 14, 17, null, 31])
  // As-of: Jan 3 reads the Jan 1 observation (index 0), Jan 9 the Jan 8 observation (index 1).
  assert.equal(a.asOf.w[2], 0)
  assert.equal(a.asOf.w[6], 1)
  // Continuous daily calendar: the weekend Jan 6–7 is missing → no line between Jan 5 and Jan 8.
  assert.equal(a.geometry.d[7], null)
  assert.deepEqual(a.geometry.d.slice(0, 7), [1, 2, 3, 4, 5, 8, 9])
})

test('trading-calendar daily data connects over weekends; a null observation breaks the line', () => {
  const prices = series(['2024-01-05', '2024-01-08', '2024-01-09', '2024-01-10'], [70, 71, null, 73], { calendar: 'trading' })
  const monthly = series(['2024-01-01', '2024-02-01'], [1, 2], { frequency: 'monthly' })
  const a = alignSeries([{ key: 'p', series: prices }, { key: 'm', series: monthly }])
  const at = (key: string, date: string) => a.geometry[key][a.time.indexOf(D(date))]
  assert.equal(at('p', '2024-01-08'), 71)
  assert.equal(at('p', '2024-01-09'), null)
  // Monthly values between Jan 1 and Feb 1 follow the straight line (drawing only).
  assert.ok(Math.abs((at('m', '2024-01-08') as number) - (1 + 7 / 31)) < 1e-12)
})

test('transforms: no changes across gaps, YoY only against the same period, rebasing in the window', () => {
  const s = series(['2024-01-01', '2024-01-02', '2024-01-04'], [100, 110, 121])
  assert.deepEqual(applyTransform(s, 'change').value, [null, 10, null])
  assert.deepEqual(applyTransform(s, 'pct_change').value.map(v => v == null ? null : Math.round(v * 1e9) / 1e9), [null, 10, null])
  assert.equal(applyTransform(s, 'pct_change').meta.unit, '%')
  assert.equal(transformUnit('%', 'change'), 'pp')
  const monthly = series(['2023-01-01', '2023-03-01', '2024-01-01', '2024-02-01', '2024-03-01'], [50, 40, 60, 70, 30], { frequency: 'monthly' })
  // Feb 2024 has no Feb 2023 observation: null, not a comparison with January.
  assert.deepEqual(applyTransform(monthly, 'yoy_pct').value.map(v => v == null ? null : Math.round(v)), [null, null, 20, null, -25])
  // Weekly Friday reports: Jan 5 2024 compares with Jan 6 2023 (364 days earlier, one day after the calendar date).
  // Jan 12 2024 has no report within half a week of Jan 12 2023 (the nearest is 6 days away): no comparison.
  const weekly = series(['2023-01-06', '2024-01-05', '2024-01-12'], [10, 12, 13], { frequency: 'weekly' })
  assert.deepEqual(applyTransform(weekly, 'yoy_pct').value.map(v => v == null ? null : Math.round(v)), [null, 20, null])
  assert.deepEqual(rebase([null, 50, 75, null, 100]), [null, 100, 150, null, 200])
  assert.deepEqual(rebase([-1, 2]), [null, null])
})

test('downsampling keeps extremes and gap boundaries', () => {
  const n = 10_000
  const time = Array.from({ length: n }, (_, i) => i * 86_400_000)
  const value: Array<number | null> = time.map((_, i) => Math.sin(i / 50))
  value[5000] = 99
  value[7000] = -99
  for (let i = 8000; i < 8010; i++) value[i] = null
  const a = alignSeries([{ key: 'v', series: { kind: 'series', meta: meta({ calendar: 'trading' }), time, value } }])
  const rows = downsampleRows(a, 0, n, 300)
  assert.ok(rows.length < 2000, `rows ${rows.length}`)
  assert.ok(rows.includes(5000) && rows.includes(7000))
  assert.ok(rows.includes(8000), 'first null of the gap')
  assert.ok(rows.includes(8010), 'first value after the gap')
  assert.deepEqual(rows, [...rows].sort((x, y) => x - y))
  assert.deepEqual(downsampleRows(a, 10, 20, 300), [10, 11, 12, 13, 14, 15, 16, 17, 18, 19])
})

// ── configuration and storage ────────────────────────────────────────────────────────────────────────────────────

const CONFIG: ChartConfig = {
  version: CHART_CONFIG_VERSION, id: 'c1', title: 'WTI vs Cushing', kind: 'timeseries', range: '1Y',
  series: [{ dataset: 'futures:CL:1d', field: 'close' }, { dataset: 'energy:abc', axis: 'right', transform: 'yoy_pct', style: 'bar' }],
  references: [{ axis: 'left', value: 70, label: 'Budget' }],
}

test('chart configurations validate, round-trip through links and reject bad input', () => {
  const ok = parseChartConfig(CONFIG)
  assert.ok(ok.ok)
  assert.deepEqual(ok.ok && ok.config, CONFIG)
  const decoded = decodeChartConfig(encodeChartConfig(CONFIG))
  assert.ok(decoded.ok)
  assert.deepEqual(decoded.ok && decoded.config, CONFIG)
  assert.ok(!/[+/=]/.test(encodeChartConfig({ ...CONFIG, title: 'Ünïcode ✓ ?&=' })))
  assert.equal(decodeChartConfig('%%%').ok, false)
  const bad = parseChartConfig({ ...CONFIG, version: 2 })
  assert.ok(!bad.ok && bad.errors[0].includes('version 2'))
  const errs = parseChartConfig({ ...CONFIG, series: [{ dataset: 'no-namespace' }, { dataset: 'energy:x', transform: 'log' }] })
  assert.ok(!errs.ok && errs.errors.length === 2)
  const candles = parseChartConfig({ ...CONFIG, kind: 'ohlcv' })
  assert.ok(!candles.ok && candles.errors.some(e => e.includes('exactly one')))
  const stripped = parseChartConfig({ ...CONFIG, extra: 'dropped', series: [{ dataset: 'energy:x', color: 'red' }] })
  assert.ok(stripped.ok && !('extra' in stripped.config) && stripped.config.series[0].color === undefined)
})

test('saved charts: insert, replace by id, remove, keep invalid entries', () => {
  const data = new Map<string, string>()
  const storage: StorageLike = { getItem: k => data.get(k) ?? null, setItem: (k, v) => {
      data.set(k, v)
    } }
  assert.deepEqual(loadSaved(storage), { charts: [], invalid: [] })
  saveChart(storage, CONFIG)
  const renamed = saveChart(storage, { ...CONFIG, title: 'Renamed' })
  assert.deepEqual(renamed.charts.map(c => c.title), ['Renamed'])
  data.set(STORE_KEY, JSON.stringify([...JSON.parse(data.get(STORE_KEY)!), { version: 99, id: 'old' }]))
  const withInvalid = saveChart(storage, { ...CONFIG, id: 'c2' })
  assert.equal(withInvalid.charts.length, 2)
  assert.equal(withInvalid.invalid.length, 1)
  assert.deepEqual(removeChart(storage, 'c1').charts.map(c => c.id), ['c2'])
  data.set(STORE_KEY, '{broken')
  assert.deepEqual(loadSaved(storage), { charts: [], invalid: [] })
})

// ── resolution and matrices ──────────────────────────────────────────────────────────────────────────────────────

test('resolveTimeseries: transforms, finest frequency, mixed-unit warning, rebasing at the window start', () => {
  const bars: OhlcvDataset = {
    kind: 'ohlcv', meta: meta({ id: 'futures:CL:1d', calendar: 'trading' }), time: ['2024-01-02', '2024-01-03'].map(D),
    open: [70, 71], high: [72, 73], low: [69, 70], close: [71, 72], volume: [1000, null],
  }
  const stocks = series(['2023-12-29', '2024-01-05'], [30_000, 31_000], { id: 'energy:abc', unit: 'kb', frequency: 'weekly' })
  const datasets = new Map<string, ChartDataset>([['futures:CL:1d', bars], ['energy:abc', stocks]])
  const r = resolveTimeseries({ ...CONFIG, series: [{ dataset: 'futures:CL:1d' }, { dataset: 'energy:abc' }] }, datasets, null)
  assert.equal(r.frequency, 'daily')
  assert.deepEqual(r.series.map(s => s.unit), ['USD/barrel', 'kb'])
  assert.equal(r.warnings.length, 1)
  assert.match(r.warnings[0], /left axis mixes units/)
  const spot = series(['2024-01-02'], [70], { id: 'energy:spot', unit: 'USD/bbl' })
  const same = resolveTimeseries(
    {
      ...CONFIG,
      series: [
        { dataset: 'futures:CL:1d' },
        { dataset: 'energy:spot' }
      ]
    },
    new Map([
      ...datasets,
      [
        'energy:spot',
        spot
      ]
    ]),
    null
  )
  assert.deepEqual(same.warnings, [], 'USD/barrel and USD/bbl are one unit')
  const split = resolveTimeseries(CONFIG, datasets, null)
  assert.deepEqual(split.warnings, [])
  assert.equal(split.series[1].unit, '%')
  const vol = resolveTimeseries({ ...CONFIG, series: [{ dataset: 'futures:CL:1d', field: 'volume', style: 'bar' }] }, datasets, null)
  assert.deepEqual(vol.series[0].source.value, [1000, null])
  const rebased = resolveTimeseries({ ...CONFIG, series: [{ dataset: 'futures:CL:1d', transform: 'rebase_100' }] }, datasets, D('2024-01-03'))
  assert.deepEqual(rebased.series[0].source.value, [null, 100])
  assert.throws(() => resolveTimeseries({ ...CONFIG, series: [{ dataset: 'energy:missing' }] }, datasets, null), /not loaded/)
})

test('year × month matrix: averages or month-end values, missing months stay null', () => {
  const s = series(['2023-01-05', '2023-01-20', '2023-03-01', '2024-01-10'], [10, 20, 5, -4], { unit: 'kb' })
  const mean = yearMonthMatrix(s, 'mean')
  assert.deepEqual(mean.rows, ['2024', '2023'])
  assert.equal(mean.values[1][0], 15)
  assert.equal(mean.values[1][1], null)
  assert.equal(yearMonthMatrix(s, 'last').values[1][0], 20)
  assert.deepEqual(matrixExtent(mean.values), [-4, 15])
  assert.equal(matrixExtent([[null]]), null)
  const heat = resolveHeatmap(
    {
      ...CONFIG,
      kind: 'heatmap',
      series: [{ dataset: 'energy:abc' }],
      matrix: {
        layout: 'year-month',
        aggregate: 'last'
      }
    },
    new Map([[
      'energy:abc',
      s
    ]])
  )
  assert.equal(heat.values[0][0], -4)
  assert.equal(scaleColor(['#000000', '#ffffff'], 0.5), '#808080')
  assert.equal(readableText('#bae6fd'), '#0b1220', 'dark text on the lightest cells')
  assert.equal(readableText('#0c4a6e'), '#f1f5f9')
})

// ── adapters and server loaders ──────────────────────────────────────────────────────────────────────────────────

test('front contract changes are reported at the new bar timestamp', () => {
  const values = { o: 70, h: 71, l: 69, c: 70, v: 10 }
  assert.deepEqual(rollsOf([
    { ...values, t: '2024-12-19T00:00:00.000Z', contract: 'CLF25' },
    { ...values, t: '2024-12-20T00:00:00.000Z', contract: 'CLG25' }
  ]), [{ t: '2024-12-20T00:00:00.000Z', from: 'CLF25', to: 'CLG25' }])
})

test('adapters convert API payloads without inventing rows', () => {
  const payload: FuturesBarsPayload = {
    product: 'CL',
    name: 'WTI',
    unit: 'USD/barrel',
    interval: '15m',
    timezone: 'America/New_York',
    coverageStart: '2026-11-22T23:00:00.000Z',
    source: 'IBKR',
    error: null,
    bars: [
      { t: '2026-11-23T14:00:00.000Z', o: 80, h: 81, l: 79, c: 80.5, v: 10, contract: 'CLF27' },
      { t: '2026-11-23T14:00:00.000Z', o: 80, h: 81, l: 79, c: 80.5, v: 10, contract: 'CLF27' },
      { t: '2026-11-23T14:15:00.000Z', o: null, h: 81, l: 79, c: 80.7, v: null, contract: 'CLF27' },
    ],
    rolls: [{ t: '2026-11-23T14:15:00.000Z', from: 'CLZ26', to: 'CLF27' }],
  }
  const d = futuresToDataset('futures:CL:15m', payload)
  assert.equal(d.time.length, 2)
  assert.equal(d.meta.timeBasis, 'instant')
  assert.equal(d.meta.timezone, 'America/New_York')
  assert.ok(d.meta.notes!.some(n => n.includes('1 bars with a repeated time')))
  assert.equal(d.events![0].label, 'Roll CLZ26 → CLF27')
  assert.throws(() => futuresToDataset('futures:XX:1d', { ...payload, error: 'Unknown product XX' }), /Unknown product/)
  const cols = toOhlcvColumns(d)
  assert.equal(cols.excluded, 1, 'a bar without an open is not drawn')
  assert.equal(cols.columns.time.length, 1)
  assert.equal(cols.columns.decimals, 2)
  const sameMs = { ...d, time: [1000, 1000.4], open: [1, 1], high: [1, 1], low: [1, 1], close: [1, 1] }
  assert.equal(toOhlcvColumns(sameMs).excluded, 1)
  const history = {
    meta: {
      id: 'abc',
      title: 'Cushing stocks',
      source: 'EIA',
      source_series_id: 'W_EPC0_SAX_YCUOK_MBBL',
      unit: 'kb',
      frequency: 'weekly',
      metric: 'stocks',
      freshness_status: 'fresh'
    },
    points: [{ date: '2024-01-05', value: 30 }, { date: 'bad', value: 1 }, { date: '2024-01-12', value: null }],
    warnings: [],
  } as unknown as EnergyHistory
  const e = energyToDataset(history)
  assert.deepEqual(e.value, [30, null])
  assert.equal(e.meta.id, 'energy:abc')
  assert.equal(e.meta.calendar, 'continuous')
})

test('dataset search ranks title matches and EIA first, requires every word', () => {
  const mk = (id: string, title: string, source: string): EnergySeries => ({
    id,
    title,
    source,
    metric: 'stocks',
    product: 'crude',
    commodity: 'oil',
    country: 'US',
    region: null,
    observations: 10
  } as unknown as EnergySeries)
  const found = rankSeries(
    [
      mk(
        '1',
        'Crude stocks Japan',
        'JODI'
      ),
      mk(
        '2',
        'Cushing, Oklahoma crude oil stocks',
        'EIA'
      ),
      mk(
        '3',
        'Gasoline stocks',
        'EIA'
      )
    ],
    'cushing stocks',
    10
  )
  assert.deepEqual(found.map(s => s.id), ['2'])
  assert.deepEqual(rankSeries([mk('1', 'Crude stocks Japan', 'JODI'), mk('2', 'Crude stocks US', 'EIA')], 'crude stocks', 10).map(s => s.id), ['2', '1'])
  assert.deepEqual(rankSeries([mk('1', 'x', 'EIA')], '  ', 10), [])
})

// ── link groups ──────────────────────────────────────────────────────────────────────────────────────────────────

class FakeMember implements LinkMember {
  current: VisibleTimeRange
  crosshair: number | null = null
  navigable: VisibleTimeRange | null = null
  domain: VisibleTimeRange
  constructor(domain: VisibleTimeRange) {
    this.domain = domain
    this.current = domain
  }
  range() { return this.current }
  applyRange(range: VisibleTimeRange) { this.current = range }
  applyDomain(range: VisibleTimeRange) { this.navigable = range }
  applyCrosshair(timeMs: number | null) { this.crosshair = timeMs }
}

test('link group: shared range both ways, one crosshair owner, union domain, no echo, store notifications', () => {
  const g = new ChartSyncGroup()
  let calls = 0
  g.subscribe(() => calls++)
  const a = new FakeMember([0, 100]), b = new FakeMember([50, 200])
  const ca = g.connect(a)
  const cb = g.connect(b)
  // The first member starts the range; the second adopts it; both may navigate the union of the domains.
  assert.deepEqual(b.current, [0, 100])
  assert.deepEqual(a.navigable, [0, 200])
  assert.equal(g.getSnapshot().navigated, false, 'joining is not navigation')
  // a → b and b → a.
  ca.range([10, 20])
  assert.deepEqual(b.current, [10, 20])
  cb.range([30, 40])
  assert.deepEqual(a.current, [30, 40])
  assert.deepEqual(g.getSnapshot().window, [30, 40])
  assert.equal(g.getSnapshot().navigated, true)
  // Crosshair: the owner's time reaches peers; a non-owner's clear does not clear it.
  ca.crosshair(15)
  assert.equal(b.crosshair, 15)
  assert.equal(g.getSnapshot().hover, 15)
  cb.crosshair(null)
  assert.equal(g.getSnapshot().hover, 15)
  ca.crosshair(null)
  assert.equal(g.getSnapshot().hover, null)
  // A preset applies to all and clears the navigated flag; repeating it notifies nobody.
  g.applyPreset([0, 50])
  assert.deepEqual([a.current, b.current], [[0, 50], [0, 50]])
  assert.equal(g.getSnapshot().navigated, false)
  const before = calls
  ca.range([0, 50])
  assert.equal(calls, before, 'no echo for an unchanged range')
  cb.disconnect()
  assert.deepEqual(a.navigable, [0, 100])
})

// ── the ported WASM engine, headless ─────────────────────────────────────────────────────────────────────────────

test('candlestick engine renders caller bars, reports hover, falls back from log on non-positive prices', () => {
  loadEngineSync(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm'))))
  const n = 300
  const t0 = Date.UTC(2025, 0, 2)
  const close = Array.from({ length: n }, (_, i) => 70 + Math.sin(i / 10) * 5)
  const data: OhlcvDataset = {
    kind: 'ohlcv', meta: meta({ id: 'futures:CL:1d', calendar: 'trading' }),
    time: close.map((_, i) => t0 + i * 86_400_000), open: close.map(c => c - 0.5), high: close.map(c => c + 1), low: close.map(c => c - 1), close,
    volume: close.map((_, i) => (i === 10 ? null : i === 11 ? -1 : 1000 + i)),
  }
  const core = newChartCore()
  try {
    const { columns } = toOhlcvColumns(data)
    assert.ok(Number.isNaN(columns.volume![10]))
    assert.ok(Number.isNaN(columns.volume![11]), 'invalid volume does not invalidate the entire price dataset')
    assert.ok(core.loadOhlcv(columns) !== 0)
    assert.equal(core.barCount(), n)
    core.setTextMetrics({ advances: new Float32Array(95).fill(6.2), ascent: 8, descent: 2 })
    core.resize(800, 400, 2)
    const main = core.render(LAYER_MAIN)
    const drawn = main.count(Kind.PRICE_BARS)
    assert.ok(drawn > 20 && drawn <= n, `bars drawn ${drawn}`)
    assert.equal(main.count(Kind.VOLUME), drawn)
    assert.ok(main.labels().some(l => /^\d+\.\d{2}$/.test(l.text)), 'price ticks with 2 decimals')
    core.pointerMove(400, 200)
    const overlay = core.render(LAYER_OVERLAY)
    const w = overlay.rec(Kind.CROSSHAIR, 0)
    const hover = overlay.u32[w + 3]
    assert.ok(hover >= n - drawn && hover < n, `hover index ${hover}`)
    // Invalid batch (time not increasing): rejected, previous series kept.
    const broken = {
      ...columns,
      time: BigInt64Array.from([
        2n,
        1n
      ]),
      open: new Float64Array(2),
      high: new Float64Array(2),
      low: new Float64Array(2),
      close: new Float64Array(2),
      volume: undefined
    }
    assert.throws(() => core.loadOhlcv(broken))
    assert.equal(core.barCount(), n)
    // Log scale on data with a negative price (e.g. WTI in April 2020) falls back to linear.
    const negative = toOhlcvColumns({ ...data, low: data.low.map((v, i) => (i === n - 5 ? -37.63 : v)) }).columns
    assert.equal(negative.low[n - 5], -37.63)
    core.loadOhlcv(negative)
    core.setPriceMode(PriceMode.LOG)
    core.render(LAYER_MAIN)
    assert.equal(core.fallback(), 1)
    core.setPriceMode(PriceMode.LINEAR)
    // Time ↔ position, and fitting a requested time range (the link-group and range-preset path).
    const t = data.time[200]
    const x = core.timeToX(t)
    assert.ok(Number.isFinite(x))
    assert.equal(core.xToTime(x), t)
    assert.equal(core.eventTimeToX(t), x)
    assert.equal(core.eventTimeToX(t + 1), core.timeToX(data.time[201]))
    assert.ok(Number.isNaN(core.eventTimeToX(data.time[0] - 1)))
    assert.ok(Number.isNaN(core.eventTimeToX(data.time[n - 1] + 1)))
    core.setVisibleTime(data.time[100], data.time[150])
    core.render(LAYER_MAIN)
    assert.deepEqual(core.visibleBars(), [100, 150])
    assert.deepEqual(core.visibleTime(), [data.time[100], data.time[150]])
    // A linked chart's crosshair time draws a vertical line at that bar while the local pointer is away.
    core.pointerLeave()
    core.setLinkedTime(data.time[120] + 3_600_000)
    const linked = core.render(LAYER_OVERLAY)
    const r = linked.rec(Kind.CROSSHAIR, 0)
    assert.equal(linked.u32[r + 2] & Crosshair.V_LINE, Crosshair.V_LINE)
    assert.equal(linked.u32[r + 2] & Crosshair.H_LINE, 0, 'no horizontal line: the price belongs to the other chart')
    assert.equal(linked.u32[r + 3], 120)
    core.setLinkedTime(null)
    assert.equal(core.render(LAYER_OVERLAY).count(Kind.CROSSHAIR), 0)
  } finally {
    core.free()
  }
})

test('candlestick WASM keeps log ticks and price labels finite after repeated zoom', () => {
  loadEngineSync(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm'))))
  const core = newChartCore()
  try {
    core.resize(900, 600, 1)
    core.setTextMetrics({ advances: new Float32Array(95).fill(6), ascent: 8, descent: 2 })
    assert.ok(Number.isNaN(core.eventTimeToX(0)))
    assert.equal(core.render(LAYER_MAIN).count(Kind.PRICE_BARS), 0)
    const time = BigInt64Array.of(0n, 60_000n, 120_000n)
    const prices = Float64Array.of(1e-15, 1, 1e15)
    core.loadOhlcv({
      time, open: prices, high: prices, low: prices, close: prices,
      tzAt: BigInt64Array.of(0n), tzOffsetMinutes: Int32Array.of(0), tzUntil: 180_000n, decimals: 2
    })
    core.setPriceMode(PriceMode.LOG)
    for (let i = 0; i < 80; i++) {
      core.priceAxisZoom(250, 0.5)
      const main = core.render(LAYER_MAIN)
      assert.ok(main.count(Kind.GRID_H) > 0 && main.count(Kind.GRID_H) <= 128)
      assert.ok(main.labels().every(label => !/inf|nan/i.test(label.text) && Number.isFinite(label.y)))
    }
    core.priceAxisZoom(250, Number.NaN)
    assert.ok(core.render(LAYER_MAIN).count(Kind.GRID_H) > 0)
  } finally {
    core.free()
  }
})

test('chart search respects the limit even before typing', async () => {
  assert.equal((await searchChartDatasets('.', '  ', 1)).datasets.length, 1)
})

test('chart dates reject invalid months and days instead of rolling into another period', () => {
  for (const date of ['2025-00', '2025-13', '2025-13-01', '2025-02-29T12:15:00Z']) {
    assert.equal(parseTime(date), null, date)
  }
})

test('year-on-year comparisons match calendar periods across leap years', () => {
  const monthly = series(['2024-02-29', '2025-02-28'], [80, 100], { frequency: 'monthly' })
  assert.deepEqual(applyTransform(monthly, 'yoy_pct').value, [null, 25])
  const daily = series(['2023-02-28', '2023-03-01', '2024-02-29'], [80, 200, 100])
  assert.equal(applyTransform(daily, 'yoy_pct').value[2], 25)
})

test('signed WTI levels and dollar changes survive while percentage returns are inapplicable', () => {
  const prices = series(['2020-04-17', '2020-04-20', '2020-04-21', '2020-04-22'],
    [18.27, -37.63, 0, 10.01], { calendar: 'trading' })
  assert.deepEqual(applyTransform(prices, 'level').value, [18.27, -37.63, 0, 10.01])
  assert.deepEqual(applyTransform(prices, 'change').value.map(v => v?.toFixed(2) ?? null),
    [null, '-55.90', '37.63', '10.01'])
  assert.deepEqual(applyTransform(prices, 'pct_change').value, [null, null, null, null])

  const datasets = new Map([['wti', prices]])
  const percent = resolveTimeseries({ ...CONFIG, series: [{ dataset: 'wti', transform: 'pct_change' }] }, datasets, null)
  assert.ok(percent.notes.includes('Percentage returns require strictly positive prices.'))
  const rebased = resolveTimeseries({ ...CONFIG, series: [{ dataset: 'wti', transform: 'rebase_100' }] }, datasets, D('2020-04-20'))
  assert.deepEqual(rebased.series[0].source.value, [null, null, null, null])
  assert.equal(rebased.series[0].unit, 'index')
  assert.ok(rebased.notes.includes('Rebasing requires a strictly positive starting value.'))

  const monthly = series(['2019-12-31', '2020-03-31', '2020-04-20', '2020-04-30', '2020-05-31'],
    [60, 20, -37.63, 18, 35], { frequency: 'monthly' })
  const yearOverYear = series(['2019-04-30', '2020-04-20', '2020-04-30', '2021-04-30'],
    [65, -37.63, 18, 54], { frequency: 'monthly' })
  assert.deepEqual(applyTransform(yearOverYear, 'yoy_pct').value, [null, null, null, 200])

  const result = monthlyReturns(monthly, 1)
  assert.ok(result)
  assert.equal(result.months[3].current.status, 'non-positive-price')
  assert.equal(result.annual.current.status, 'non-positive-price')
  assert.equal(result.months[4].current.status, 'provisional')
})

test('toLineColumns deduplicates fractional timestamps that round to the same millisecond', () => {
  const ds: SeriesDataset = {
    kind: 'series', meta: meta({ frequency: 'daily' }),
    time: [1000.2, 1000.4, 2000.6],
    value: [10, 11, 12],
  }
  const cols = toLineColumns(ds)
  assert.deepEqual([...cols.time], [1000n, 2001n])
  assert.deepEqual([...cols.value], [10, 12])
})

test('histogram and paddedDomain handle large arrays without stack overflow', () => {
  const large = Array.from({ length: 200_000 }, (_, i) => i * 0.01)
  const hist = histogram(large, 10)
  assert.equal(hist.counts.reduce((a, b) => a + b, 0), 200_000)
  const [lo, hi] = paddedDomain(large)
  assert.ok(lo < 0 && hi > 1999)
})

test('offsetTransitions finds exact DST minute from non-minute-aligned start', () => {
  // 2025-03-09 07:00:00Z is the exact US spring-forward transition (EST -300 -> EDT -240).
  const dst = Date.UTC(2025, 2, 9, 7, 0, 0)
  const { at, offset } = offsetTransitions('America/New_York', Date.UTC(2025, 2, 1, 0, 0, 30), Date.UTC(2025, 2, 15, 0, 0, 30))
  assert.equal(at.length, 2)
  assert.equal(at[1], dst)
  assert.deepEqual(offset, [-300, -240])
})

test('WASM comparison decimation preserves each visible segment around a dense gap', () => {
  const memory = loadEngineSync(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm'))))
  const handle = new LineComparisonHandle()
  try {
    const rows = 256
    const times = BigInt64Array.from({ length: rows }, (_, i) => BigInt(i))
    const values = new Float64Array(rows)
    const present = new Uint8Array(rows).fill(1)
    values[40] = 30
    present[100] = 0
    values[230] = -20
    handle.add(times, values, present, false, true)
    handle.autoscale()
    const ptr = handle.vertices_v1(0, 1, 50)
    const words = new Float64Array(memory.buffer, ptr, handle.words())
    const segments = []
    for (let i = 0; i < words.length; i += 3) segments.push([words[i], words[i + 1], words[i + 2]])
    assert.deepEqual(segments, [
      [0, 30, 0],
      [40 / 255, 0, 1],
      [230 / 255, 50, 0],
      [254 / 255, 30, 1],
      [1, 30, 1],
    ])
  } finally {
    handle.free()
  }
})

test('chart input survives invalid zoom in the same frame and disposal during a range callback', () => {
  const memory = loadEngineSync(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm'))))
  const core = newChartCore()
  const t0 = D('2025-01-02')
  const prices = new Float64Array(300).fill(42)
  core.loadOhlcv({
    time: BigInt64Array.from(prices, (_, i) => BigInt(t0 + i * 60_000)),
    open: prices, high: prices, low: prices, close: prices,
    tzAt: BigInt64Array.of(BigInt(t0)), tzOffsetMinutes: Int32Array.of(0),
    tzUntil: BigInt(t0 + prices.length * 60_000), decimals: 2,
  })
  const frames = new Map<number, (t: number) => void>()
  let sequence = 0
  const chart = new ChartController(new EventTarget() as HTMLElement, core, {
    setBacking: (cssW, cssH) => ({ cssW, cssH }),
    drawMain() {}, drawOverlay() {}, setTheme() {},
  }, {
    raf(cb) {
      frames.set(++sequence, cb)
      return sequence
    },
    caf(id) { frames.delete(id) },
    now: () => 0,
    dpr: () => 1,
    matchMedia: () => ({ addEventListener() {} }),
    resizeObserver: cb => ({ observe: () => cb(800, 400), disconnect() {} }),
  })
  function draw() {
    const frame = frames.entries().next().value
    assert.ok(frame)
    frames.delete(frame[0])
    frame[1](frame[0])
  }
  try {
    chart.setTextMetrics({ advances: new Float32Array(95).fill(6), ascent: 8, descent: 2 }, 'loaded')
    draw()
    assert.equal(chart.view()?.barSpacing, 6)
    const oldBuffer = memory.buffer
    memory.grow(1)
    assert.equal(oldBuffer.byteLength, 0)
    chart.input.zoom(400, NaN)
    chart.input.zoom(400, 2)
    draw()
    assert.equal(chart.view()?.barSpacing, 12)
    chart.onRangeChange = () => chart.dispose()
    chart.reset()
    draw()
    assert.equal(chart.visibleTimeRange(), null)
    assert.equal(frames.size, 0)
  } finally {
    chart.dispose()
  }
})
