import { useMemo } from 'react'
import { ChartRowTooltip, RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { number, utc } from '../../../lib/quantlabResearch.ts'
import type { BacktestResult } from '../../../lib/quantlabStrategies.ts'
import { DataTable } from '../research/DataTable'
import { benchmarkColour, strategyColour } from './metrics.ts'

const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const signed = (value: number | null | undefined) => value == null ? '—'
  : <span className={value > 0 ? 'text-positive' : value < 0 ? 'text-negative' : ''}>{number(value, 1, true)}%</span>

export function EquityCharts({ result }: { result: BacktestResult }) {
  const { curve, config } = result
  const rows = useMemo(() => [
    { time: Date.parse(curve.start), equity: config.capital, benchmark: config.capital, drawdown: 0, held: 0 },
    ...curve.time.map((time, i) => ({ time: Date.parse(time), equity: curve.equity[i], benchmark: curve.benchmark[i], drawdown: curve.drawdown[i], held: curve.benchmark_drawdown[i] })),
  ], [curve, config.capital])
  const split = config.out_of_sample_from ? [{ at: Date.parse(config.out_of_sample_from), label: 'Out of sample', dash: [4, 3] }] : []
  const x = { kind: 'time' as const, value: 'time' }
  const date = (label: string | number) => `${utc(new Date(Number(label)).toISOString())} UTC`
  return <ContentPanel title="Equity and drawdown" subtitle={`${result.terms.currency}, marked at bar closes and after costs. Buy and hold invests all capital at the first open.`}>
    <RowsChart rows={rows} x={x} height={280} vertical={split} ariaLabel="Equity of the strategy and of buy and hold" formatAxis={{ left: value => number(Number(value), 0) }}
      series={[
        { id: 'equity', value: 'equity', label: 'Strategy', color: strategyColour, width: 2 },
        { id: 'benchmark', value: 'benchmark', label: 'Buy and hold', color: benchmarkColour, dash: [4, 3], width: 1.5 },
      ]}
      tooltip={(row, label, entries) => <ChartRowTooltip row={row} label={date(label)} entries={entries} format={(value, name) => [number(Number(value), 0), name]} />} />
    <RowsChart rows={rows} x={x} height={160} vertical={split} units={{ left: '%' }} ariaLabel="Drawdown of the strategy and of buy and hold" formatAxis={{ left: value => `${number(Number(value), 0)}%` }}
      series={[
        { id: 'drawdown', value: 'drawdown', label: 'Strategy drawdown', kind: 'area', color: strategyColour, fillOpacity: 0.2 },
        { id: 'held', value: 'held', label: 'Buy and hold drawdown', color: benchmarkColour, dash: [4, 3], width: 1.5 },
      ]}
      tooltip={(row, label, entries) => <ChartRowTooltip row={row} label={date(label)} entries={entries} format={(value, name) => [`${number(Number(value))}%`, name]} />} />
  </ContentPanel>
}

export function CalendarReturns({ result }: { result: BacktestResult }) {
  const monthly = new Map(result.returns.monthly.map(item => [item.period, item.value]))
  const held = new Map(result.benchmark_returns.annual.map(item => [item.period, item.value]))
  return <ContentPanel title="Monthly and annual returns" subtitle="The first and last periods can be incomplete.">
    <DataTable label="Returns by month and year" columns={[{ label: 'Year', text: true }, ...months.map(label => ({ label })), { label: 'Year total' }, { label: 'Buy and hold' }]}
      rows={result.returns.annual.map(({ period, value }) => ({ key: period, cells: [period,
        ...months.map((_, i) => signed(monthly.get(`${period}-${String(i + 1).padStart(2, '0')}`))), signed(value), signed(held.get(period))] }))} />
  </ContentPanel>
}

export function TradeDistribution({ result }: { result: BacktestResult }) {
  const data = result.distribution
  if (!data) return null
  const rows = data.counts.map((count, i) => ({ at: (data.edges[i] + data.edges[i + 1]) / 2, count, low: data.edges[i], high: data.edges[i + 1] }))
  return <ContentPanel title="Trade returns" subtitle="Number of trades by net return on the entry value.">
    <RowsChart rows={rows} height={220} x={{ kind: 'numeric', value: 'at', tick: value => `${number(value, 1)}%` }} ariaLabel="Distribution of net trade returns"
      vertical={[{ at: 0, label: '', dash: [3, 3] }]} formatAxis={{ left: value => number(Number(value), 0) }}
      series={[{ id: 'count', value: 'count', label: 'Trades', kind: 'bar', color: strategyColour, opacity: 0.7 }]}
      tooltip={(row, _label, entries) => <ChartRowTooltip row={row} label={`${number(row.low)}% to ${number(row.high)}%`} entries={entries} format={value => [String(value), 'Trades']} />} />
  </ContentPanel>
}
