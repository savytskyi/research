import { number } from '../../../lib/quantlabResearch.ts'
import type { Metrics } from '../../../lib/quantlabStrategies.ts'

export const strategyColour = '#4cc9f0'
export const benchmarkColour = '#94a3b8'
export const runColours = ['#4cc9f0', '#f59e0b', '#a78bfa', '#34d399', '#f472b6', '#fb7185', '#60a5fa', '#facc15', '#2dd4bf', '#c084fc', '#fdba74', '#a3e635']

const percent = (digits = 2, signed = false) => (value: number) => `${number(value, digits, signed)}%`
const money = (value: number) => number(value, 0, true)
const plain = (value: number) => number(value, 2)

export type MetricRow = { label: string; title?: string; read: (item: Metrics) => number | null; format: (value: number) => string; benchmark?: boolean }
/** Every metric of a period. `benchmark` marks the ones that also describe holding the market. */
export const metricRows: MetricRow[] = [
  { label: 'Total return', read: item => item.total_return, format: percent(2, true), benchmark: true },
  { label: 'Annualized return', title: 'Shown from 20 trading days', read: item => item.annualized_return, format: percent(2, true), benchmark: true },
  { label: 'Annualized volatility', read: item => item.annualized_volatility, format: percent(), benchmark: true },
  { label: 'Sharpe', title: 'Daily returns, zero risk-free rate', read: item => item.sharpe, format: plain, benchmark: true },
  { label: 'Sortino', title: 'Daily returns, zero risk-free rate', read: item => item.sortino, format: plain, benchmark: true },
  { label: 'Maximum drawdown', title: 'Between bar closes', read: item => item.max_drawdown, format: percent(), benchmark: true },
  { label: 'Trades', read: item => item.trades, format: value => number(value, 0) },
  { label: 'Win rate', title: 'After costs', read: item => item.win_rate, format: percent(1) },
  { label: 'Profit factor', title: 'Net gains divided by net losses', read: item => item.profit_factor, format: plain },
  { label: 'Expectancy per trade', read: item => item.expectancy, format: money },
  { label: 'Average win', read: item => item.average_win, format: money },
  { label: 'Average loss', read: item => item.average_loss, format: money },
  { label: 'Time in market', read: item => item.time_in_market, format: percent(1) },
  { label: 'Average exposure', title: 'Contract value as a percentage of equity', read: item => item.average_exposure, format: percent(1) },
  { label: 'Annual turnover', title: 'Traded value divided by average equity, per year', read: item => item.turnover, format: value => `${number(value, 1)}×` },
  { label: 'Commission', read: item => item.commission, format: value => number(value, 0), benchmark: true },
  { label: 'Slippage', read: item => item.slippage, format: value => number(value, 0), benchmark: true },
  { label: 'Funding paid', title: 'Perpetual futures only. Negative when received', read: item => item.funding ?? null, format: value => number(value, 0), benchmark: true },
  { label: 'Net profit', read: item => item.net, format: money },
]

export function metricText(row: MetricRow, item: Metrics | null | undefined) {
  const value = item ? row.read(item) : null
  return value === null ? '—' : row.format(value)
}
