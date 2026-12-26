import { useMemo, useState } from 'react'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import { ComparisonChart, type ComparisonSpec } from '@savytskyi/charts/views/ComparisonChart'
import { seriesColor } from '@savytskyi/charts/core/theme'
import type { MatrixDataset } from '@savytskyi/charts/core/types'
import { formatTimeLabel } from '@savytskyi/charts/core/time'
import { periods, valueText, type MarketData, type MarketRow } from './marketData.ts'

import { field, panel } from '../../components/ResearchControls.ts'
export { button, field, link, panel } from '../../components/ResearchControls.ts'

export function ReturnHeatmap({ title, labels, rows }: {
  title: string; labels: Record<string, string>; rows: ReadonlyMap<string, MarketRow>
}) {
  const data = useMemo<MatrixDataset>(() => ({
    kind: 'matrix',
    meta: { id: title, title, source: 'Archived daily prices', unit: '%', frequency: 'daily', timeBasis: 'period' },
    rowLabel: 'Instrument', columnLabel: 'Return period',
    rows: Object.keys(labels),
    columns: [...periods],
    values: Object.keys(labels).map(symbol => periods.map(period => rows.get(symbol)?.returns?.[period] ?? null))
  }), [title, labels, rows])
  return <section className={panel} aria-label={title}>
    <h2 className="mb-1 font-semibold text-white">{title}</h2>
    <p className="mb-3 text-xs text-muted">Daily close returns by instrument. Empty cells indicate missing history.</p>
    {data.values.some(row => row.some(value => value !== null)) ?
      <MatrixChart data={data} title={title} height={Object.keys(labels).length > 5 ? 325 : 210}
        scale={{ kind: 'diverging', center: 0 }} /> :
      <p className="text-sm text-muted">Return history is pending.</p>}
  </section>
}

type Mode = 'price' | 'relative' | 'rotation'

function comparison(history: MarketData['history'], symbols: string[], mode: Mode, days: number): ComparisonSpec {
  const reference = new Map(history.SPY ?? [])
  const valid = symbols.flatMap(symbol => (history[symbol] ?? []).at(-1)?.[0] ?? [])
  const through = valid.map(day => Date.parse(day)).reduce((latest, time) => Math.max(latest, time), 0)
  const from = through - days * 86_400_000
  const datasets = symbols.map(symbol => ({
    symbol,
    points: (history[symbol] ?? []).flatMap(([day, close]) => {
      const spy = reference.get(day)
      return mode === 'price' ? [{ day, value: close }] : spy ? [{ day, value: close / spy }] : []
    })
  }))
  const available = datasets.filter(({ points }) => points.length >= 2 && Date.parse(points[points.length - 2].day) >= from)
  const commonStart = available.reduce((latest, { points }) => {
    const first = points.find(point => Date.parse(point.day) >= from)
    return Math.max(latest, first ? Date.parse(first.day) : 0)
  }, from)
  return {
    axis: 'time',
    formatTime: ms => formatTimeLabel(ms, 'daily', 'period'),
    annotations: { horizontal: [{ side: 'left', value: 0, label: '0%' }] },
    series: datasets.flatMap(({ symbol, points }, index) => {
      const first = points.findIndex(point => Date.parse(point.day) >= (mode === 'rotation' ? from : commonStart))
      if (first < 0) return []
      const start = mode === 'rotation' ? Math.max(first, 20) : first
      const returns = points.slice(start).map((point, i) => ({
        time: Date.parse(point.day),
        value: 100 * (point.value / points[mode === 'rotation' ? start + i - 20 : start].value - 1)
      }))
      if (returns.length < 2) return []
      return [{
        id: symbol, label: symbol, axis: 'left', kind: 'line', unit: '%', width: 1.75,
        color: seriesColor(index),
        data: { time: BigInt64Array.from(returns.map(row => BigInt(row.time))),
          value: Float64Array.from(returns.map(row => row.value)), present: new Uint8Array(returns.length).fill(1) },
        formatValue: value => valueText(value, 'percent')
      }]
    })
  }
}

export function MarketHistory({ title, note, history, symbols, mode = 'price' }: {
  title: string; note: string; history: MarketData['history']; symbols: string[]; mode?: Mode
}) {
  const [days, setDays] = useState(90)
  const spec = useMemo(() => comparison(history, symbols, mode, days), [history, symbols, mode, days])
  return <section className={panel}>
    <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
      <div>
        <h2 className="font-semibold text-white">{title}</h2>
        <p className="mt-1 text-xs text-muted">{note}</p>
      </div>
      <label className="flex items-center gap-2 text-xs text-muted">Chart range
        <select className={field} value={days} onChange={event => setDays(Number(event.target.value))}>
          <option value={30}>1 month</option><option value={90}>3 months</option>
          <option value={180}>6 months</option><option value={365}>1 year</option>
        </select>
      </label>
    </div>
    {spec.series.length ? <ComparisonChart spec={spec} height={260} ariaLabel={title} /> :
      <p className="py-6 text-sm text-muted">Waiting for at least two comparable daily closes.</p>}
  </section>
}
