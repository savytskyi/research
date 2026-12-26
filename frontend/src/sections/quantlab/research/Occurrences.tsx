import { useMemo, useState } from 'react'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { ContentPanel } from '../../../components/ContentPanel'
import { ErrorState, LoadingState } from '../../../components/LoadingState'
import { button, link } from '../../../components/ResearchControls'
import { useApi } from '../../../hooks/useApi'
import { withBase } from '../../../lib/basePath.ts'
import { postJson } from '../../../lib/http.ts'
import { horizonLabel, number, reasonLabel, researchApi, utc, type Analysis, type ResearchResult } from '../../../lib/quantlabResearch.ts'
import { DataTable } from './DataTable'
import { barsDataset, type PriceBars } from './priceBars.ts'
import { scaleOf } from './Statistics'

const size = 25

function OccurrenceChart({ analysis, result, at, name, onClose }: { analysis: Analysis; result: ResearchResult; at: string; name: string; onClose: () => void }) {
  const timeframe = analysis.timeframe ?? '1d'
  const { data, error, loading } = useApi(signal => postJson<PriceBars>(`${researchApi}/bars`, {
    instrument: analysis.instrument, timeframe, at, bars: 60, availability: result.config.availability, as_of: result.config.as_of,
  }, { signal }), [analysis.instrument, timeframe, at, result.key])
  const chart = useMemo(() => data && barsDataset(data, `${name} around ${utc(at)} UTC`, [{ at, label: 'Entry', detail: `Signal evaluated ${utc(at)} UTC` }]), [data, at, name])
  return <div className="space-y-2 rounded-panel border border-edge p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-xs font-semibold text-foreground">{name} · {utc(at)} UTC{data ? ` · ${horizonLabel(data.timeframe)} bars` : ''}</h3>
      <button type="button" className={button} onClick={onClose}>Close chart</button>
    </div>
    {error ? <ErrorState message={error} /> : loading || !chart ? <LoadingState compact label="Loading prices…" />
      : chart.time.length ? <OhlcvChart data={chart} height={300} legend={name} /> : <p className="text-xs text-muted">No stored prices around this occurrence.</p>}
  </div>
}

/** The latest occurrences with their outcomes, each on its price chart. */
export function Occurrences({ analysis, result, name }: { analysis: Analysis; result: ResearchResult; name: string }) {
  const table = analysis.occurrences
  const [page, setPage] = useState(0)
  const [chosen, setChosen] = useState<string>()
  if (!table?.total) return null
  const scale = scaleOf(result)
  const { columns } = table
  const horizons = Object.keys(table.horizons)
  const shown = columns.evaluated.slice(page * size, (page + 1) * size).map((_, i) => page * size + i)
  const count = columns.evaluated.length
  const price = (value: number | null) => value === null ? '—' : value.toLocaleString('en-US', { maximumSignificantDigits: 7 })
  return <ContentPanel title={result.config.mode === 'feature' ? 'Observations' : 'Occurrences'}
    subtitle={`${table.total.toLocaleString('en-US')} in total${count < table.total ? `, the latest ${count} shown` : ''}. Times are UTC. Choose a time to see its price chart.`}
    actions={<a className={link} href={withBase(`${researchApi}/occurrences/${result.key}`)} download>Download all as CSV</a>}>
    {chosen ? <OccurrenceChart key={chosen} analysis={analysis} result={result} at={chosen} name={name} onClose={() => setChosen(undefined)} /> : null}
    <DataTable label="Historical occurrences" columns={[
      { label: 'Evaluated', text: true }, { label: 'Signal value' }, { label: 'Reference price', title: 'Last close known at the evaluation' },
      { label: 'Entry price', title: 'First price available afterwards' }, ...horizons.map(horizon => ({ label: horizonLabel(horizon) })),
    ]} rows={shown.map(i => ({ key: String(i), cells: [
      <button type="button" className="font-mono text-accent-text hover:underline" onClick={() => setChosen(columns.evaluated[i])}>{utc(columns.evaluated[i])}</button>,
      price(columns.value[i]), price(columns.reference_price[i]), price(columns.entry_price[i]),
      ...horizons.map(horizon => {
        const { outcome, reason } = table.horizons[horizon]
        const value = outcome[i]
        return value === null ? <span className="text-muted" title={reasonLabel(reason[i])}>—</span> : number(value * scale.factor, 2, result.outcome.directional)
      }),
    ] }))} />
    {count > size ? <div className="flex items-center justify-end gap-3 text-xs text-muted">
      <button type="button" className={link} disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
      {page * size + 1}–{Math.min(count, (page + 1) * size)} of {count}
      <button type="button" className={link} disabled={(page + 1) * size >= count} onClick={() => setPage(page + 1)}>Next</button>
    </div> : null}
  </ContentPanel>
}
