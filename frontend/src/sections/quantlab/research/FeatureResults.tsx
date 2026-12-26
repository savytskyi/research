import { useState } from 'react'
import { ChartRowTooltip, RowsChart } from '@savytskyi/charts/views/RowsChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { CompactSegmented } from '../../../components/Controls'
import { NoData } from '../../../components/LoadingState'
import { binLabel, edgeDigits, horizonLabel, number, signalName, type Analysis, type BinResult, type ResearchResult } from '../../../lib/quantlabResearch.ts'
import { DataTable } from './DataTable'
import { EffectValue, interval, Missing, Notes, PValues, Sample, scaleOf, type Scale } from './Statistics'
import { pValue } from '../../../lib/numbers.ts'

function BinTable({ bins, digits, directional, scale }: { bins: BinResult[]; digits: number; directional: boolean; scale: Scale }) {
  return <DataTable label="Outcomes by bin" columns={[
    { label: 'Value', text: true }, { label: 'n / independent' }, { label: 'Mean' }, { label: 'Mean 95%' }, { label: 'Median' }, ...(directional ? [{ label: 'Win rate' }] : []),
    { label: 'Excess', title: 'Mean in the bin minus the mean of all observations' }, { label: 'Excess 95%' }, { label: 'p adjusted (raw)' }, { label: 'Notes', text: true },
  ]} rows={bins.map(bin => {
    const { signal } = bin
    const show = (value: number | undefined) => number(value === undefined ? null : value * scale.factor, 3)
    return { key: binLabel(bin.low, bin.high, digits), cells: [
      binLabel(bin.low, bin.high, digits), <Sample row={bin} />, show(signal.mean), interval(signal.ci95, scale), show(signal.median),
      ...(directional ? [`${number(signal.positive, 1)}%`] : []), <EffectValue effect={bin.excess} scale={scale} />, interval(bin.excess?.ci95, scale),
      <PValues effect={bin.excess} />, <Notes codes={bin.warnings} />,
    ] }
  })} />
}

/** Outcomes by the size of the feature. */
export function FeatureResults({ analysis, result }: { analysis: Analysis; result: ResearchResult }) {
  const scale = scaleOf(result)
  const rows = analysis.horizons.filter(row => row.status === 'ok' && row.bins?.some(bin => bin.signal.n))
  const [horizon, setHorizon] = useState(() => rows[Math.floor(rows.length / 2)]?.horizon)
  const row = rows.find(item => item.horizon === horizon) ?? rows[0]
  if (!row?.bins) return <ContentPanel title="Outcomes by feature value"><NoData label="No horizon has outcomes for this instrument." /></ContentPanel>
  const digits = edgeDigits(row.edges ?? [])
  const baseline = row.bins[0].baseline
  const chart = row.bins.map(bin => ({
    label: binLabel(bin.low, bin.high, digits), mean: bin.signal.mean === undefined ? null : bin.signal.mean * scale.factor, n: bin.signal.n,
    ci: bin.signal.ci95?.map(value => value * scale.factor),
  }))
  const parts = [['development', 'Development (in-sample)'], ['holdout', 'Holdout (out-of-sample)']] as const
  const { association } = row
  return <ContentPanel title={`${signalName(result.signal.id)} and the following ${result.outcome.directional ? 'return' : 'outcome'}`}
    subtitle={`Mean outcome by the value of the feature${result.signal.unit ? ` (${result.signal.unit})` : ''}, with 95% intervals. Measured on ${horizonLabel(row.price_timeframe!)} prices.`}
    actions={<CompactSegmented label="Forward horizon" wrap value={row.horizon} onChange={setHorizon} options={rows.map(item => ({ value: item.horizon, label: horizonLabel(item.horizon) }))} />}>
    <RowsChart rows={chart} height={260} x={{ kind: 'category', value: 'label' }} units={{ left: scale.unit }} legend={false} ariaLabel="Mean outcome by feature value with 95% intervals"
      formatAxis={{ left: value => `${number(Number(value))}${scale.unit === '%' ? '%' : ''}` }}
      references={[{ value: (baseline.mean ?? 0) * scale.factor, label: 'All observations', dash: [4, 3] }]}
      series={[{ id: 'mean', value: 'mean', label: 'Mean outcome', kind: 'bar', color: '#4cc9f0', opacity: 0.7, maxBarWidth: 56,
        bars: bin => bin.ci && bin.mean !== null ? { error: { below: bin.mean - bin.ci[0], above: bin.ci[1] - bin.mean, cap: 4 } } : { opacity: 0.25 } }]}
      tooltip={(bin, label, entries) => <ChartRowTooltip row={bin} label={`${label} · n ${bin.n}`} entries={entries} format={value => `${number(Number(value), 3)} ${scale.unit}`} />} />
    <p className="text-xs text-muted">Pale bars have fewer than 10 independent outcomes and no interval.</p>
    <BinTable bins={row.bins} digits={digits} directional={result.outcome.directional} scale={scale} />
    <p className="text-xs text-muted">
      {association ? `Rank correlation between the feature and the outcome: ${number(association.rho, 3)} (p ${pValue(association.p)}, ${association.n.toLocaleString('en-US')} observations, not adjusted for the number of horizons). ` : ''}
      Missing outcomes: <Missing counts={row.missing} />.
    </p>
    {row.holdout ? parts.map(([key, label]) => {
      const part = (row.holdout as unknown as Record<typeof key, { bins: BinResult[] }>)[key]
      return <div key={key} className="space-y-1">
        <h3 className="text-xs font-semibold text-foreground">{label}</h3>
        <BinTable bins={part.bins} digits={digits} directional={result.outcome.directional} scale={scale} />
      </div>
    }) : null}
  </ContentPanel>
}
