import { useState } from 'react'
import type { NaturalGasFundamentals, OilIndicator } from '../types/oilFundamentals'
import { nextPeriod } from '../lib/energy'
import { compactNumber } from '../../shared/lib/format'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { RangeControl } from './Controls'
import { TimeSeriesChart, type ChartSeries } from './TimeSeriesChart'

const GFS_CYCLE_MS = 6 * 60 * 60 * 1000
const utc = (stamp: string) => stamp.slice(0, 16).replace('T', ' ') + ' UTC'
const numeric = (value: number | null) => value === null ? '—' : compactNumber(value, 1)
const signed = (value: number | null) => value === null ? '—' : `${value > 0 ? '+' : ''}${numeric(value)}`

export function FundamentalsIndicators({ data, gas = false }: { data: Pick<NaturalGasFundamentals, 'as_of' | 'methodology' | 'indicators'>; gas?: boolean }) {
  const [selected, setSelected] = useState(gas ? 'storage' : 'balance')
  const [view, setView] = useState<'score' | 'contribution' | 'value'>('score')
  const [range, setRange] = useState<RangeKey>('3Y')
  const indicator = data.indicators.find(row => row.key === selected)
  const groups = [...new Set(data.indicators.map(row => row.group))]

  function reading(row: OilIndicator) {
    const point = row.current
    if (!point) return row.reason || 'No eligible observations'
    const age = (Date.parse(data.as_of) - Date.parse(point.date)) / 86_400_000
    if (row.forecast_cycle) return [
      `Cycle ${utc(point.date)}`,
      point.edition && `Available on NODD ${utc(point.edition)}`,
      point.retrieved_at && `Retrieved ${utc(point.retrieved_at)}`,
      row.latest_retained_cycle && row.latest_retained_cycle !== point.date && `Newer retained cycle ${utc(row.latest_retained_cycle)} excluded at cutoff`,
      point.targets?.join(' · '),
      row.stale && 'Stale',
      point.reason,
    ].filter(Boolean).join(' · ')
    return [
      row.frequency === 'monthly' && !point.edition ? point.date.slice(0, 7) : point.date,
      point.edition ? (gas ? `edition ${point.edition.slice(0, 10)}` : `available ${point.edition.slice(0, 10)}`) : point.basis,
      row.basis,
      point.targets?.length ? point.targets.join(' · ') : point.legs?.join(' / '),
      row.release_state === 'overdue' ? 'Newer observation overdue' :
        row.release_state === 'awaiting' ? 'Awaiting release' :
          row.release_state === 'current' && row.frequency === 'monthly' ? 'Within expected release lag' :
            !row.release_state && age > row.stale_days ? 'Stale' : null,
      point.reason,
    ].filter(Boolean).join(' · ')
  }

  const key = indicator?.context ? 'value' : gas ? view : 'contribution'
  const chartName = key === 'value' ? 'Measured value' : key === 'score' ? 'Score' : 'Impact from 50'
  const history = indicator?.history ?? []
  const chart = history.flatMap((point, index) => {
    const current = { date: point.date, [key]: point[key], baseline: point.baseline ?? null }
    const before = history[index - 1]
    if (before && indicator?.forecast_cycle) {
      const next = Date.parse(before.date) + GFS_CYCLE_MS
      return next < Date.parse(point.date)
        ? [{ date: new Date(next).toISOString(), [key]: null, baseline: null }, current]
        : [current]
    }
    if (!before || !indicator?.frequency || point.edition) return [current]
    const next = nextPeriod(before.date, indicator.frequency)
    return next < point.date ? [{ date: next, [key]: null, baseline: null }, current] : [current]
  })
  const chartSeries: ChartSeries[] = [{ key, name: chartName, color: '#4cc9f0' }]
  if (key === 'value' && history.some(point => point.baseline != null)) {
    chartSeries.push({ key: 'baseline', name: indicator?.baseline_label ?? 'Five-year seasonal average', color: '#f59e0b' })
  }
  const scored = (row: OilIndicator) => row.current?.score != null && !row.context
  return <div className="space-y-4 border-t border-edge pt-4">
    {!gas && <div>
      <h3 className="text-sm font-semibold text-foreground">Independent oil indicators</h3>
      <p className="text-xs text-muted">Each reading has its own 0–100 scale. Impact is the signed distance from 50. Readings are shown individually.</p>
    </div>}
    <div className={gas ? 'max-h-[28rem] overflow-auto' : 'overflow-x-auto'}>
      <table className="w-full whitespace-nowrap text-left text-xs tabular-nums">
        <thead className={`border-b border-edge text-muted ${gas ? 'sticky top-0 bg-panel' : ''}`}>
          <tr>
            <th scope="col" className="py-2 pr-4">Indicator</th>
            <th scope="col" className="px-2 text-right">Measured value</th>
            <th scope="col" className="px-2 text-right">Score / 100</th>
            <th scope="col" className="px-2 text-right">Impact (pts)</th>
            <th scope="col" className="pl-4">Observation and evidence</th>
          </tr>
        </thead>
        {groups.map(group => <tbody key={group}>
          <tr className="border-b border-edge text-muted">
            <th scope="rowgroup" colSpan={5} className="pb-1 pt-3 font-semibold">{group}{gas && group !== 'Physical context' && <span className="ml-2 font-normal">
              {data.indicators.filter(row => row.group === group && scored(row)).length} of {data.indicators.filter(row => row.group === group && !row.context).length} scores available
            </span>}</th>
          </tr>
          {data.indicators.filter(row => row.group === group).map(row => <tr key={row.key} className="border-b border-edge text-foreground">
            <th scope="row" className="py-2 pr-4 font-medium">
              <button type="button" aria-pressed={selected === row.key} onClick={() => setSelected(row.key)}
                className="text-left hover:underline aria-pressed:underline">{row.label}</button>
            </th>
            <td className="px-2 py-2 text-right">
              {row.current?.value == null ? '—' : `${compactNumber(row.current.value, 2)} ${row.unit}`}
              {row.current?.baseline != null && <span className="block text-muted">
                {row.baseline_label ?? 'Seasonal avg'} {numeric(row.current.baseline)} · Δ {signed(row.current.deviation ?? null)}
              </span>}
              {row.current?.level != null && <span className="block text-muted">Level {numeric(row.current.level)} {row.unit}</span>}
            </td>
            <td className="px-2 text-right">{numeric(row.current?.score ?? null)}</td>
            <td className="px-2 text-right">{signed(row.current?.contribution ?? null)}</td>
            <td className="pl-4 text-muted">
              {reading(row)}
              {row.current?.sample != null && <span className="block">{row.current.sample} {
                row.key === 'generation' ? 'hours' : row.context ? 'matched years' : 'reference observations'
              }</span>}
            </td>
          </tr>)}
        </tbody>)}
      </table>
    </div>
    {indicator && <div>
      <div className="mb-1 flex flex-wrap items-start justify-between gap-2">
        <div className="max-w-3xl">
          <h4 className="text-sm font-semibold text-foreground">{indicator.label} history</h4>
          <p className="mt-1 text-xs text-muted">{indicator.method}</p>
          {gas && chart.length > 0 && <p className="mt-1 text-xs text-muted">
            {history[0].date.slice(0, 10)} to {history.at(-1)?.date.slice(0, 10)} · {indicator.forecast_cycle
              ? `${history.filter(point => (indicator.context ? point.value : point.score) != null).length} of ${history.length} eligible cycles with readings`
              : indicator.context
                ? `${history.filter(point => point.value != null).length} observations`
                : `${history.filter(point => point.score != null).length} of ${history.length} periods scored`}
          </p>}
        </div>
        {chart.length > 0 && <div className="flex flex-wrap items-center gap-2">
          {gas && !indicator.context && <select aria-label="History measure" value={view} onChange={event => setView(event.target.value as typeof view)}
            className="rounded border border-edge bg-panel px-2 py-1 text-xs text-foreground">
            <option value="score">Score</option>
            <option value="contribution">Impact</option>
            <option value="value">Measured value</option>
          </select>}
          <RangeControl value={range} onChange={setRange} />
        </div>}
      </div>
      {chart.some(point => point[key] != null) ? <TimeSeriesChart
        data={filterRange(chart, range)}
        series={chartSeries}
        unit={key === 'value' ? indicator.unit : 'points'}
        yDomain={key === 'score' ? [0, 100] : undefined}
        height={250}
        numericTimeAxis
        lineType="linear"
        zeroLine={key === 'contribution' || (indicator.forecast_cycle && indicator.key.endsWith('_revision'))}
        showDots={history.length < 60}
      /> : <p className="mt-3 text-xs text-muted">{gas ? 'No historical values for this measure.' : 'No historical scores with verified availability.'}</p>}
    </div>}
  </div>
}
