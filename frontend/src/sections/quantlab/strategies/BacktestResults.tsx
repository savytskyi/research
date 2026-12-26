import type { ReactNode } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { StatsStrip } from '../../../components/StatsStrip'
import { horizonLabel, number, signalName, utc, words, type SignalDefinition } from '../../../lib/quantlabResearch.ts'
import { describeStrategy, skipReason, type BacktestResult, type Level, type PeriodName } from '../../../lib/quantlabStrategies.ts'
import { DataTable } from '../research/DataTable'
import { CalendarReturns, EquityCharts, TradeDistribution } from './BacktestCharts'
import { metricRows, metricText } from './metrics.ts'
import { TradeLedger } from './TradeLedger'

const periodNames: Record<PeriodName, string> = { all: 'Full range', in_sample: 'In sample', out_of_sample: 'Out of sample' }
const levelText: Record<Level, string> = { insufficient: 'text-negative', warning: 'text-amber', info: 'text-muted' }
const levelName: Record<Level, string> = { insufficient: 'Not sufficient', warning: 'Caution', info: 'Note' }

export function Limits({ limits }: { limits: [Level, string][] }) {
  return <ul className="space-y-1 text-xs" aria-label="Data limits">{limits.map(([level, text]) => <li key={text} className={levelText[level]}><span className="font-medium">{levelName[level]}:</span> {text}</li>)}</ul>
}

function PeriodTable({ result }: { result: BacktestResult }) {
  const names = (['all', 'in_sample', 'out_of_sample'] as const).filter(name => result.periods[name])
  const columns = names.flatMap(name => [`${periodNames[name]}: strategy`, 'Buy and hold'].map(label => ({ label })))
  const carried = names.flatMap(name => result.periods[name]!.carried_in ? [`${result.periods[name]!.carried_in} position was open when the ${periodNames[name].toLowerCase()} period began. It counts as a trade of the period it entered.`] : [])
  return <ContentPanel title="Performance" subtitle={`After costs, in ${result.terms.currency}. Ratios use ${result.calendar.per_year} ${result.calendar.basis} a year.`}>
    <DataTable label="Performance by period" columns={[{ label: 'Metric', text: true }, ...columns]} rows={metricRows.map(row => ({ key: row.label, cells: [
      <span title={row.title}>{row.label}</span>, ...names.flatMap(name => {
        const { strategy, benchmark } = result.periods[name]!
        return [metricText(row, strategy), row.benchmark ? metricText(row, benchmark) : '']
      }),
    ] }))} />
    {carried.map(text => <p key={text} className="text-xs text-muted">{text}</p>)}
  </ContentPanel>
}

function assumptions({ config, terms }: BacktestResult) {
  const costs = [config.costs?.per_unit ? `${config.costs.per_unit} ${terms.currency} per unit` : '', config.costs?.bps ? `${config.costs.bps} bps of value` : ''].filter(Boolean).join(' and ') || 'none'
  const { model = '', params = {}, roll, max_gap: gap } = config.execution ?? {}
  return [
    terms.position ? `Traded as a ${terms.position}.` : '',
    `Commission per fill: ${costs}. ${signalName(model)}: ${Object.entries(params).map(([name, value]) => `${words(name).toLowerCase()} ${value}`).join(', ') || 'no parameters'}.`,
    `One ${terms.unit} is worth ${number(terms.point_value, terms.point_value % 1 ? 4 : 0)} ${terms.currency} per point.${terms.tick ? ` Tick ${terms.tick}.` : ''} Smallest size ${terms.lot}.`,
    `Fills use ${horizonLabel(config.price_timeframe ?? config.timeframe)} bars. Exposure is limited to ${config.limits?.max_exposure_pct}% of equity.`,
    config.instrument.startsWith('futures:') ? `When the contract changes: ${roll === 'exit' ? 'the position is closed' : 'the position rolls at both contracts’ opens'}.` : '',
    gap ? `Missing prices longer than ${horizonLabel(gap)} close a position.` : '',
  ].filter(Boolean)
}

export function BacktestResults({ result, signals, name, actions }: { result: BacktestResult; signals: Map<string, SignalDefinition>; name: string; actions?: ReactNode }) {
  const { config, periods: { all }, coverage } = result
  const { strategy, benchmark } = all
  const skipped = Object.entries(result.skipped)
  const { provenance, first, last, bars, contracts } = coverage.prices
  const unknown = Object.entries(coverage.rules).filter(([, rule]) => rule.unknown)
  return <div className="space-y-4">
    <ContentPanel title={`${result.name ?? 'Backtest'} · ${name} · ${horizonLabel(config.timeframe)}`} actions={actions}
      subtitle={`${strategy?.first.slice(0, 10) ?? '—'} to ${strategy?.last.slice(0, 10) ?? '—'} · ${config.availability === 'strict' ? 'strict availability' : 'reconstructed availability'} · data as of ${utc(config.as_of)} UTC`}>
      <StatsStrip items={[
        { label: 'Total return', value: `${number(strategy?.total_return, 2, true)}%`, detail: `Buy and hold ${number(benchmark?.total_return, 2, true)}%`, tone: !strategy ? 'neutral' : strategy.total_return > 0 ? 'positive' : 'negative' },
        { label: 'Maximum drawdown', value: `${number(strategy?.max_drawdown)}%`, detail: `Buy and hold ${number(benchmark?.max_drawdown)}%` },
        { label: 'Sharpe', value: number(strategy?.sharpe), detail: `Buy and hold ${number(benchmark?.sharpe)}` },
        { label: 'Trades', value: String(strategy?.trades ?? 0), detail: `${strategy?.long ?? 0} long` },
        { label: 'Win rate', value: strategy?.win_rate == null ? '—' : `${number(strategy.win_rate, 1)}%`, detail: `Profit factor ${number(strategy?.profit_factor)}` },
        { label: 'Costs', value: number(strategy ? strategy.commission + strategy.slippage + (strategy.funding ?? 0) : null, 0), detail: result.terms.currency },
      ]} />
      {result.depleted ? <p role="alert" className="text-xs text-negative">The capital was lost before the end of the range, so trading stopped.</p> : null}
      <Limits limits={result.limits} />
      <details className="text-xs text-muted">
        <summary className="cursor-pointer">Rules, assumptions and data</summary>
        <ul className="mt-1 list-disc space-y-1 pl-4">
          {describeStrategy(config, signals, name, terms(result)).map(line => <li key={line}>{line}</li>)}
          {assumptions(result).map(line => <li key={line}>{line}</li>)}
          {result.notes.map(note => <li key={note}>{note}</li>)}
          <li>Prices: {bars.toLocaleString('en-US')} bars from {first?.slice(0, 10)} to {last?.slice(0, 10)}{contracts ? ` over ${contracts} contracts` : ''}{provenance?.source ? `, ${provenance.source}` : ''}. {coverage.gaps
            ? `${coverage.gaps} gaps, the longest ${number(coverage.longest_gap_hours, 1)} hours.` : 'No gaps.'}</li>
          {unknown.map(([rule, counts]) => <li key={rule}>{words(rule)} conditions were unknown at {counts.unknown.toLocaleString('en-US')} of {coverage.decisions.toLocaleString('en-US')} decisions. Unknown never trades.</li>)}
          {skipped.map(([code, count]) => <li key={code}>{count} entries were skipped because {skipReason(code)}.</li>)}
          <li className="break-all">Result {result.result_sha256.slice(0, 16)}, code {result.code_revision?.slice(0, 12) ?? 'without a revision'}, created {utc(result.created_at)} UTC</li>
        </ul>
      </details>
    </ContentPanel>
    <EquityCharts result={result} />
    <PeriodTable result={result} />
    <CalendarReturns result={result} />
    <TradeDistribution result={result} />
    <TradeLedger run={result} signals={signals} name={name} />
  </div>
}

const terms = (result: BacktestResult) => result.terms.quote_unit
