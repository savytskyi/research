import { useMemo } from 'react'
import { ChartRowTooltip, RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { button } from '../../../components/ResearchControls'
import { horizonLabel, number } from '../../../lib/quantlabResearch.ts'
import { comparedCurves, type BacktestResult, type PeriodName } from '../../../lib/quantlabStrategies.ts'
import { DataTable } from '../research/DataTable'
import { metricRows, metricText, runColours } from './metrics.ts'

/** What makes returns hard to compare directly. */
function differences(runs: BacktestResult[]) {
  const varied = (read: (run: BacktestResult) => unknown) => new Set(runs.map(run => JSON.stringify(read(run)))).size > 1
  return [
    varied(run => run.periods.all.strategy && [run.periods.all.strategy.first.slice(0, 10), run.periods.all.strategy.last.slice(0, 10)]) ? 'date ranges' : '',
    varied(run => [run.config.sizing, run.config.limits]) ? 'position sizes' : '',
    varied(run => run.config.costs) || varied(run => run.config.execution?.params) ? 'cost assumptions' : '',
    varied(run => run.config.availability) ? 'data availability' : '', varied(run => run.terms.currency) ? 'currencies' : '',
    varied(run => run.config.as_of) ? 'data cutoffs' : '',
  ].filter(Boolean)
}

export function rangeOf(run: Pick<BacktestResult, 'periods'>) {
  const { strategy } = run.periods.all
  return strategy ? `${strategy.first.slice(0, 10)} – ${strategy.last.slice(0, 10)}` : '—'
}

/** Backtests next to each other, each against holding its own market. */
export function RunComparison({ runs, names, onClose }: { runs: BacktestResult[]; names: (instrument: string) => string; onClose: () => void }) {
  const labels = runs.map(run => `${run.name ?? 'Unnamed'}${run.strategy_version ? ` v${run.strategy_version}` : ''} · ${names(run.config.instrument)} · ${horizonLabel(run.config.timeframe)}`)
  const rows = useMemo(() => comparedCurves(runs), [runs])
  const varied = differences(runs)
  const split = runs.some(run => run.periods.out_of_sample)
  const periods: [PeriodName, string][] = split ? [['in_sample', 'In-sample return'], ['out_of_sample', 'Out-of-sample return']] : []
  return <ContentPanel title="Comparison" subtitle="Every column is a separate simulation. Choosing the best of many tests makes its result look better than it is."
    actions={<button type="button" className={button} onClick={onClose}>Close comparison</button>}>
    {varied.length ? <p className="text-xs text-amber">These runs have different {varied.join(', ')}. Compare each with its own buy and hold.</p> : null}
    <RowsChart rows={rows} x={{ kind: 'time', value: 'time' }} height={300} units={{ left: '%' }} ariaLabel="Return of each run" references={[{ value: 0, label: '' }]} formatAxis={{ left: value => `${number(Number(value), 0)}%` }}
      series={runs.map((run, i) => ({ id: `${i}:${run.id}`, label: labels[i], value: (row: (typeof rows)[number]) => row.values[i], color: runColours[i % runColours.length], width: 1.75, dash: i >= runColours.length ? [4, 3] : undefined }))}
      tooltip={(row, label, entries) => <ChartRowTooltip row={row} label={new Date(Number(label)).toISOString().slice(0, 10)} entries={entries} format={(value, name) => [`${number(Number(value), 2, true)}%`, name]} />} />
    <DataTable label="Compared backtests" columns={[{ label: 'Metric', text: true }, ...labels.map((label, i) => ({ label: <span className="inline-block max-w-56 whitespace-normal"><span aria-hidden="true" style={{ color: runColours[i % runColours.length] }}>● </span>{label}</span> }))]}
      rows={[
        { key: 'range', cells: ['Range', ...runs.map(rangeOf)] },
        ...metricRows.slice(0, 1).map(row => ({ key: row.label, cells: [row.label, ...runs.map(run => metricText(row, run.periods.all.strategy))] })),
        { key: 'held', cells: ['Buy and hold return', ...runs.map(run => metricText(metricRows[0], run.periods.all.benchmark))] },
        ...periods.map(([period, label]) => ({ key: period, cells: [label, ...runs.map(run => metricText(metricRows[0], run.periods[period]?.strategy))] })),
        ...metricRows.slice(1).map(row => ({ key: row.label, cells: [row.label, ...runs.map(run => metricText(row, run.periods.all.strategy))] })),
        { key: 'limits', cells: ['Data warnings', ...runs.map(({ limits }) => <span title={limits.map(([, text]) => text).join('\n')} className={limits.some(([level]) => level === 'insufficient') ? 'text-negative' : ''}>
          {limits.filter(([level]) => level !== 'info').length || 'None'}</span>)] },
      ]} />
  </ContentPanel>
}
