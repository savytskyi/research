import { useState } from 'react'
import { ChartRowTooltip, RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { NoData } from '../../../components/LoadingState'
import { StatsStrip } from '../../../components/StatsStrip'
import { horizonLabel, isShare, number, type Analysis, type MeasuredHorizon, type ResearchResult } from '../../../lib/quantlabResearch.ts'
import { DataTable, type Column } from './DataTable'
import { EffectValue, interval, measured, Missing, Notes, PValues, Sample, scaleOf, Warnings, type Scale } from './Statistics'
import { pValue } from '../../../lib/numbers.ts'

const signalColour = '#4cc9f0'
const baselineColour = '#94a3b8'

function EventStudy({ study, unit }: { study: NonNullable<Analysis['event_study']>; unit: string }) {
  const rows = study.points.map(point => ({ ...point, band: point.low === null || point.high === null ? null : [point.low, point.high] }))
  return <ContentPanel title="Average path around the signal"
    subtitle={`${unit} change from the entry price in ${horizonLabel(study.timeframe)} bars. ${study.windows.toLocaleString('en-US')} occurrences with a complete window, against ${study.baseline_windows.toLocaleString('en-US')} windows of the same length.`}>
    <RowsChart rows={rows} height={260} x={{ kind: 'numeric', value: 'offset', tick: value => String(value) }} units={{ left: unit }}
      ariaLabel="Average cumulative change before and after the signal with a 95% band and the baseline"
      vertical={[{ at: 0, label: 'Entry', dash: [3, 3] }]} references={[{ value: 0, label: '' }]}
      formatAxis={{ left: value => `${number(Number(value))}%` }}
      series={[
        { id: 'band', value: 'band', label: '95% interval', kind: 'area', fill: signalColour, fillOpacity: 0.15 },
        { id: 'mean', value: 'mean', label: 'After the signal', color: signalColour, width: 2 },
        { id: 'baseline', value: 'baseline', label: 'Baseline', color: baselineColour, dash: [4, 3], width: 1.5 },
      ]}
      tooltip={(row, label, entries) => <ChartRowTooltip row={row} label={`${label} bars`} entries={entries}
        format={(value, name) => [Array.isArray(value) ? `${number(value[0], 3)}% to ${number(value[1], 3)}%` : `${number(Number(value), 3)}%`, name]} />} />
    <p className="text-xs text-muted">A move before bar 0 already happened when the signal appeared. It cannot be traded. The band ends where fewer than 10 windows are independent.</p>
  </ContentPanel>
}

function Distribution({ row, scale }: { row: MeasuredHorizon; scale: Scale }) {
  const data = row.distribution
  if (!data) return null
  const rows = data.signal.map((share, i) => ({ at: scale.factor * (data.edges[i] + data.edges[i + 1]) / 2, signal: share, baseline: data.baseline[i] }))
  return <ContentPanel title={`Distribution after ${horizonLabel(row.horizon)}`} subtitle="Share of outcomes in each range. The outer ranges include everything beyond them.">
    <RowsChart rows={rows} height={220} x={{ kind: 'numeric', value: 'at', tick: value => number(value, 1) }} ariaLabel="Distribution of outcomes after the signal and in the baseline"
      units={{ left: '%' }} formatAxis={{ left: value => `${number(Number(value), 0)}%` }}
      series={[
        { id: 'signal', value: 'signal', label: 'After the signal', kind: 'bar', color: signalColour, opacity: 0.6 },
        { id: 'baseline', value: 'baseline', label: 'Baseline', color: baselineColour, width: 1.5 },
      ]}
      tooltip={(point, _label, entries) => <ChartRowTooltip row={point} label={`Around ${number(point.at)} ${scale.unit}`} entries={entries}
        format={(value, name) => [`${number(Number(value), 1)}%`, name]} />} />
  </ContentPanel>
}

const percentiles = ['5', '10', '25', '50', '75', '90', '95']

function Detail({ row, result, scale }: { row: MeasuredHorizon; result: ResearchResult; scale: Scale }) {
  const { signal, baseline, matched, excursions } = row
  const show = (value: number | null | undefined, digits = 3, signed = false) => value == null ? '—' : `${number(value * scale.factor, digits, signed)}${scale.unit === '%' ? '%' : ''}`
  const rate = (value: number | null | undefined) => value == null ? '—' : `${number(value, 1)}%`
  const directional = result.outcome.directional
  const comparison = [
    { key: 'signal', cells: ['After the signal', signal.n.toLocaleString('en-US'), show(signal.mean), show(signal.median), ...(directional ? [rate(signal.positive), rate(signal.negative)] : []), show(signal.std), '', ''] },
    { key: 'baseline', cells: ['Unconditional baseline', baseline.n.toLocaleString('en-US'), show(baseline.mean), show(baseline.median),
      ...(directional ? [rate(baseline.positive), rate(baseline.negative)] : []), show(baseline.std), <EffectValue effect={row.excess} scale={scale} />, <PValues effect={row.excess} />] },
    ...(matched ? [{ key: 'matched', cells: ['Matched baseline', matched.controls.toLocaleString('en-US'), show(matched.mean), '—', ...(directional ? [rate(matched.positive), '—'] : []), '—',
      <EffectValue effect={matched.excess} scale={scale} />, pValue(matched.excess.p)] }] : []),
  ]
  const publication = result.config.timeframes.length === 0
  return <ContentPanel title={`${horizonLabel(row.horizon)} after the signal`}
    subtitle={`Measured on ${horizonLabel(row.price_timeframe!)} prices. ${row.occurrences?.toLocaleString('en-US')} occurrences, ${signal.n.toLocaleString('en-US')} with a known outcome.`}>
    <Warnings codes={row.warnings} />
    <StatsStrip items={[
      ...(directional ? [{ label: 'Win rate', value: rate(signal.positive), detail: `Baseline ${rate(baseline.positive)}` }] : []),
      { label: isShare(result.outcome.id) ? 'Share' : 'Mean', value: show(signal.mean), detail: `95% ${interval(signal.ci95, scale)}` },
      { label: 'Excess over baseline', value: show(row.excess?.value, 3, true), detail: `95% ${interval(row.excess?.ci95, scale)}` },
      { label: 'Adjusted p-value', value: pValue(row.excess?.p_holm), detail: `Unadjusted ${pValue(row.excess?.p)}` },
      { label: 'Favorable excursion', value: excursions?.favorable ? `${number(excursions.favorable.mean)}%` : '—', detail: `Median ${number(excursions?.favorable?.median)}%` },
      { label: 'Adverse excursion', value: excursions?.adverse ? `${number(excursions.adverse.mean)}%` : '—', detail: `Median ${number(excursions?.adverse?.median)}%` },
    ]} />
    <DataTable label="Signal against its baselines" rows={comparison} columns={[
      { label: 'Sample', text: true }, { label: 'n' }, { label: 'Mean' }, { label: 'Median' }, ...(directional ? [{ label: 'Positive' }, { label: 'Negative' }] : []),
      { label: 'Std. dev.' }, { label: 'Signal minus this' }, { label: 'p-value' },
    ]} />
    <p className="text-xs text-muted">
      The unconditional baseline is {publication ? 'an entry at every price bar' : 'every bar where the signal could be evaluated, including the occurrences'}.
      {' '}{matched ? <>The matched baseline uses {publication ? 'the other reports' : 'bars without the signal in the same part of the day or week and the same third of recent volatility'}{matched.unmatched
        ? `. ${matched.unmatched} occurrences had too few comparable bars` : ''}.</> : 'No matched baseline: too few comparable observations.'}
    </p>
    {signal.percentiles && baseline.percentiles ? <DataTable label="Percentiles of outcomes" columns={[{ label: 'Percentile', text: true }, ...percentiles.map(p => ({ label: `${p}%` }))]}
      rows={[{ key: 'signal', cells: ['After the signal', ...percentiles.map(p => show(signal.percentiles![p], 2))] },
        { key: 'baseline', cells: ['Unconditional baseline', ...percentiles.map(p => show(baseline.percentiles![p], 2))] }]} /> : null}
    {row.holdout ? <Holdout row={row} scale={scale} cut={result.config.holdout_from} /> : null}
    <p className="text-xs text-muted">Missing outcomes: <Missing counts={row.missing} />.</p>
  </ContentPanel>
}

function Holdout({ row, scale, cut }: { row: MeasuredHorizon; scale: Scale; cut?: string }) {
  const parts = [['development', 'Development (in-sample)'], ['holdout', 'Holdout (out-of-sample)']] as const
  return <div className="space-y-1">
    <h3 className="text-xs font-semibold text-foreground">Split at {cut?.slice(0, 10)}</h3>
    <DataTable label="Development and holdout periods" columns={[{ label: 'Period', text: true }, { label: 'n / independent' }, { label: 'Mean' }, { label: 'Positive' },
      { label: 'Baseline mean' }, { label: 'Excess' }, { label: '95% interval' }, { label: 'p-value' }]}
      rows={parts.map(([key, label]) => {
        const part = row.holdout![key]
        return { key, cells: [label, <Sample row={part} />, number(part.signal.mean == null ? null : part.signal.mean * scale.factor, 3), `${number(part.signal.positive, 1)}%`,
          number(part.baseline.mean == null ? null : part.baseline.mean * scale.factor, 3), number(part.excess && part.excess.value * scale.factor, 3, true),
          interval(part.excess?.ci95, scale), pValue(part.excess?.p)] }
      })} />
  </div>
}

/** All horizons of one instrument, and the detail of the chosen one. */
export function HorizonResults({ analysis, result }: { analysis: Analysis; result: ResearchResult }) {
  const scale = scaleOf(result)
  const directional = result.outcome.directional
  const rows = analysis.horizons.filter(measured)
  const [horizon, setHorizon] = useState(() => rows[Math.floor(rows.length / 2)]?.horizon)
  const chosen = rows.find(row => row.horizon === horizon) ?? rows[0]
  const absent = analysis.horizons.filter(row => !measured(row))
  const columns: Column[] = [
    { label: 'Horizon', text: true }, { label: 'n / independent' }, ...(directional ? [{ label: 'Win rate' }, { label: 'Baseline rate' }] : []),
    { label: 'Mean' }, { label: 'Median' }, { label: 'Baseline mean' }, { label: 'Excess', title: 'Mean after the signal minus the unconditional baseline' },
    { label: 'Excess 95%' }, { label: 'p adjusted (raw)', title: 'Holm adjustment over every comparison in this run' }, { label: 'Notes', text: true },
  ]
  const show = (value: number | undefined) => number(value === undefined ? null : value * scale.factor, 3)
  return <div className="space-y-4">
    <ContentPanel title="Forward horizons" subtitle={`${result.outcome.description}${scale.unit ? `, in ${scale.unit}` : ''}. Choose a row for its detail.`}>
      {rows.length ? <DataTable label="Results by forward horizon" columns={columns} selected={chosen?.horizon} onRow={setHorizon} rows={rows.map(row => ({
        key: row.horizon, cells: [
          <button type="button" className="text-accent-text hover:underline" aria-pressed={row === chosen}>{horizonLabel(row.horizon)}</button>, <Sample row={row} />,
          ...(directional ? [`${number(row.signal.positive, 1)}%`, `${number(row.baseline.positive, 1)}%`] : []),
          show(row.signal.mean), show(row.signal.median), show(row.baseline.mean), <EffectValue effect={row.excess} scale={scale} />,
          interval(row.excess?.ci95, scale), <PValues effect={row.excess} />, <Notes codes={row.warnings} />,
        ],
      }))} /> : <NoData label="No horizon has outcomes for this instrument." />}
      {absent.length ? <p className="text-xs text-muted">Not measured: {absent.map(row => `${horizonLabel(row.horizon)} (${row.reason})`).join(', ')}.</p> : null}
    </ContentPanel>
    {chosen ? <>
      <Detail row={chosen} result={result} scale={scale} />
      <div className="grid gap-4 xl:grid-cols-2">
        {analysis.event_study ? <EventStudy study={analysis.event_study} unit="%" />
          : <ContentPanel title="Average path around the signal"><NoData label="Fewer than 10 occurrences have a complete window of prices around them." /></ContentPanel>}
        <Distribution row={chosen} scale={scale} />
      </div>
    </> : null}
  </div>
}
