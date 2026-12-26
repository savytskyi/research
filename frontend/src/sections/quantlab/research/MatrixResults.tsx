import { useMemo, useState } from 'react'
import { MatrixChart } from '@savytskyi/charts/views/MatrixChart'
import type { MatrixDataset } from '@savytskyi/charts/engine/controller/matrix-heatmap'
import { ContentPanel } from '../../../components/ContentPanel'
import { horizonLabel, matrixMetrics, number, warningLabel, type Analysis, type Metric, type ResearchResult } from '../../../lib/quantlabResearch.ts'
import { DataTable } from './DataTable'
import { measured, Notes, Sample } from './Statistics'
import { pValue } from '../../../lib/numbers.ts'

const cellId = (analysis: Analysis) => `${analysis.instrument}|${analysis.timeframe ?? ''}`

function priceHistory(analysis: Analysis) {
  const [entry] = Object.entries(analysis.coverage?.prices ?? {})
  if (!entry?.[1].first) return '—'
  const [frame, { bars, first, last }] = entry
  return `${bars.toLocaleString('en-US')} ${horizonLabel(frame)} bars, ${first.slice(0, 10)} to ${last?.slice(0, 10)}`
}

/** A few outcomes would set the colour scale for every other cell, so they stay in the table. */
function cellText(analysis: Analysis, metric: Metric) {
  const row = analysis.horizons.find(measured)
  if (!row) return { value: null, detail: analysis.reason ?? analysis.horizons[0]?.reason ?? 'No outcomes' }
  const few = !['n', 'independent'].includes(metric.id) && row.warnings?.some(code => code === 'insufficient_sample' || code === 'no_outcomes')
  return { value: few ? null : metric.value(row) ?? null, detail: [
    `n ${row.signal.n} (${row.signal.independent} independent)`, `adjusted p ${pValue(row.excess?.p_holm)}`,
    priceHistory(analysis), ...(row.warnings ?? []).map(warningLabel),
  ].join(' · ') }
}

/** Instruments by signal timeframe. A cell opens the full research of that pair. */
export function MatrixResults({ result, names, onOpen }: {
  result: ResearchResult; names: (instrument: string) => string; onOpen: (instrument: string, timeframe: string | null) => void
}) {
  const metrics = matrixMetrics(result.outcome)
  const [id, setId] = useState(metrics[0].id)
  const metric = metrics.find(item => item.id === id) ?? metrics[0]
  const { instruments, timeframes: frames } = result.config
  const columns = useMemo(() => frames.length ? frames : [''], [frames])
  const cells = useMemo(() => new Map(result.analyses.map(item => [cellId(item), item])), [result])
  const horizon = result.config.horizons?.[0] ?? ''
  const data = useMemo<MatrixDataset>(() => ({
    x: { kind: 'category', label: 'Signal timeframe', entries: columns.map(key => ({ key, label: key ? horizonLabel(key) : 'Publication' })) },
    y: { kind: 'category', label: 'Instrument', entries: instruments.map(key => ({ key, label: names(key) })) },
    cells: instruments.flatMap(instrument => columns.map(frame => {
      const key = `${instrument}|${frame}`
      const analysis = cells.get(key)
      const { value, detail } = analysis ? cellText(analysis, metric) : { value: null, detail: 'Not studied' }
      return value === null ? { id: key, status: 'missing' as const, value: null, detail } : { id: key, status: 'complete' as const, value, detail }
    })),
  }), [cells, columns, instruments, metric, names])
  const open = (key: string) => {
    const [instrument, frame] = key.split('|')
    onOpen(instrument, frame || null)
  }
  const kind = horizon.startsWith('bars:') ? 'The horizon counts signal bars, so it spans a different elapsed time in each column.'
    : horizon.startsWith('sessions:') ? 'The horizon ends at a session close, so the elapsed time depends on when the signal appears.'
      : 'The horizon is the same elapsed time in every cell.'
  return <ContentPanel title={`${metric.label} ${horizonLabel(horizon)} after the signal`} subtitle={`${kind} Hatched cells have fewer than 10 independent outcomes. Choose a cell for the detailed research.`}
    actions={<label className="flex items-center gap-2 text-xs text-muted">Metric
      <select className="research-control rounded-panel border border-line bg-elevated px-2 text-foreground" value={metric.id} onChange={event => setId(event.target.value)}>
        {metrics.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select></label>}>
    {data.cells.some(cell => cell.value !== null) ? <MatrixChart engineData={data} title={metric.label} unit={metric.unit} labels height={90 + 34 * instruments.length}
      scale={metric.center === undefined ? { kind: 'sequential' } : { kind: 'diverging', center: metric.center }}
      formatLegend={value => number(value, metric.digits)} onSelect={selection => open(selection.cell.id)}
      tooltip={selection => <div className="max-w-72 rounded border border-edge bg-panel p-2 text-xs">
        <p className="font-medium text-foreground">{names(String(selection.y))} · {selection.x ? horizonLabel(String(selection.x)) : 'Publication'} · {number(selection.cell.value, metric.digits)} {metric.unit}</p>
        <p className="text-muted">{selection.cell.detail}</p>
      </div>} /> : <p className="text-sm text-muted">No cell has this metric. The table lists why.</p>}
    <DataTable label="Matrix cells" onRow={open} columns={[
      { label: 'Instrument', text: true }, { label: 'Signal timeframe', text: true }, { label: metric.label }, { label: 'n / independent' }, { label: 'Adjusted p' },
      { label: 'Price history', text: true }, { label: 'Notes', text: true },
    ]} rows={result.analyses.map(analysis => {
      const row = analysis.horizons.find(measured)
      return { key: cellId(analysis), cells: [
        <button type="button" className="text-accent-text hover:underline">{names(analysis.instrument)}</button>, analysis.timeframe ? horizonLabel(analysis.timeframe) : 'Publication',
        row && metric.value(row) != null ? `${number(metric.value(row), metric.digits)} ${metric.unit}` : '—', row ? <Sample row={row} /> : '—', pValue(row?.excess?.p_holm),
        priceHistory(analysis), row ? <Notes codes={row.warnings} /> : <span className="text-amber">{analysis.reason ?? analysis.horizons[0]?.reason}</span>,
      ] }
    })} />
  </ContentPanel>
}
