import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement as h, type ComponentProps } from 'react'
import { renderToStaticMarkup as render } from 'react-dom/server'
import { ChartFrame } from '@savytskyi/charts'
import { alignSeries } from '@savytskyi/charts/core/align'
import { yearMonthMatrix } from '@savytskyi/charts/core/matrix'
import { asOfLines, asOfReading, type AsOfSeries } from '@savytskyi/charts/core/asof'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { autoScale, toEngineMatrix } from '@savytskyi/charts/views/datasets'

const D = (s: string) => Date.parse(`${s}T00:00:00Z`)

test('ChartFrame renders loading, error, empty and ready states with provenance notes', () => {
  const frame = (props: Omit<ComponentProps<typeof ChartFrame>, 'title'>) => render(h(ChartFrame, { title: 'Cushing', ...props }))
  assert.match(frame({ status: 'loading' }), /data-chart-state="loading"[\s\S]*Loading chart data/)
  const error = frame({ status: 'error', error: 'Options database not found.' })
  assert.match(error, /role="alert"/)
  assert.match(error, /Options database not found\./)
  assert.match(
    frame({
      status: 'ready',
      empty: true,
      emptyLabel: 'No observations in this window.'
    }),
    /data-chart-state="empty"[\s\S]*No observations in this window\./
  )
  const ready = frame({
    status: 'ready',
    subtitle: 'EIA · weekly · kb',
    notes: ['Continuous front month, unadjusted.'],
    children: h(
      'svg',
      { 'data-testid': 'plot' }
    )
  })
  assert.match(ready, /data-chart-state="ready"/)
  assert.match(ready, /data-testid="plot"/)
  assert.match(ready, /EIA · weekly · kb/)
  assert.match(ready, /Continuous front month, unadjusted\./)
  const quality = {
    basis: 'Exchange trade bars (IBKR TRADES), not snapshots',
    statements: ['Close is the last trade, not the settlement.'],
    warnings: ['2 bars were revised.']
  }
  const withQuality = frame({ status: 'ready', quality, children: h('svg', null) })
  assert.match(withQuality, /data-quality-basis="Exchange trade bars \(IBKR TRADES\), not snapshots"/)
  assert.match(withQuality, /⚠ 2 bars were revised\./)
  assert.match(withQuality, /Close is the last trade, not the settlement\./)
})

test('matrix adapter: row-major cells with explicit missing months; diverging scale for signed data', () => {
  const s: SeriesDataset = {
    kind: 'series', meta: { id: 'energy:x', title: 'Stock change', source: 'EIA', unit: 'kb', frequency: 'monthly', timeBasis: 'period' },
    time: ['2023-01-01', '2023-02-01', '2024-01-01'].map(D), value: [-1200, 800, 300],
  }
  const m = yearMonthMatrix(s, 'last')
  const e = toEngineMatrix(m)
  assert.equal(e.cells.length, m.rows.length * m.columns.length)
  assert.equal(e.x.entries.length, 12)
  const jan23 = e.cells[m.rows.indexOf('2023') * 12]
  assert.deepEqual([jan23.status, jan23.value], ['complete', -1200])
  const feb24 = e.cells[m.rows.indexOf('2024') * 12 + 1]
  assert.deepEqual([feb24.status, feb24.value], ['missing', null])
  assert.deepEqual(autoScale(m), { kind: 'diverging', center: 0 })
  assert.deepEqual(autoScale({ ...m, values: m.values.map(r => r.map(v => (v == null ? v : Math.abs(v)))) }), { kind: 'sequential' })
})

test('as-of tooltip: exact values, the date of an older observation, and no value inside a gap', () => {
  const prices: SeriesDataset = {
    kind: 'series',
    meta: {
      id: 'futures:CL:1d#close',
      title: 'CL',
      source: 'IBKR',
      unit: 'USD/barrel',
      frequency: 'daily',
      calendar: 'trading',
      timeBasis: 'period'
    },
    time: ['2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05'].map(D),
    value: [70.1, 71.2, 72.3, 73.4],
  }
  const stocks: SeriesDataset = {
    kind: 'series', meta: { id: 'energy:c', title: 'Cushing', source: 'EIA', unit: 'kb', frequency: 'weekly', timeBasis: 'period' },
    time: ['2023-12-15', '2023-12-29', '2024-01-05'].map(D), value: [30000, 31000, 32000],
  }
  const aligned = alignSeries([{ key: 'p', series: prices }, { key: 's', series: stocks }])
  const series: AsOfSeries[] = [
    { key: 'p', label: 'CL close', unit: 'USD/barrel', source: prices },
    { key: 's', label: 'Cushing stocks', unit: 'kb', source: stocks },
  ]
  const at = (date: string) => asOfLines(asOfReading(D(date), aligned, series, 'daily', 'period')).join('\n')
  const jan3 = at('2024-01-03')
  assert.match(jan3, /03 Jan 2024/)
  assert.match(jan3, /\$71\.20/)
  assert.match(jan3, /31K kb[\s\S]*as of 29 Dec 2023/)
  // Before the first price: the price series has no observation yet.
  const dec29 = at('2023-12-29')
  assert.match(dec29, /CL close[\s\S]*No observation/)
  // A weekly series that skipped reports (Dec 22 → Jan 12): inside the gap it shows no value, not Dec 22's.
  const gappy: SeriesDataset = { ...stocks, meta: { ...stocks.meta, id: 'energy:g' }, time: ['2023-12-22', '2024-01-12'].map(D), value: [1, 2] }
  const withGap = alignSeries([{ key: 'p', series: prices }, { key: 'g', series: gappy }])
  const gapSeries: AsOfSeries[] = [series[0], { ...series[1], key: 'g', label: 'Gappy', source: gappy }]
  const inGap = asOfLines(asOfReading(D('2024-01-03'), withGap, gapSeries, 'daily', 'period')).join('\n')
  assert.match(inGap, /Gappy[\s\S]*No observation/)
  assert.doesNotMatch(inGap, /as of 22 Dec/)
  const jan5 = at('2024-01-05')
  assert.doesNotMatch(jan5, /as of/)
  assert.match(jan5, /\$73\.40[\s\S]*32K kb/)
})
