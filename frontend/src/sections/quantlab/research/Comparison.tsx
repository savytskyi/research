import { useCallback, useState } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { ErrorState, LoadingState } from '../../../components/LoadingState'
import { button } from '../../../components/ResearchControls'
import { useApi } from '../../../hooks/useApi'
import {
  binLabel, edgeDigits, horizonLabel, number, outcomeScale, runResearch, type Comparison, type JobState, type ResearchResult, type SavedResearch
} from '../../../lib/quantlabResearch.ts'
import { DataTable } from './DataTable'
import { JobProgress } from './JobProgress'
import { EffectValue, interval, Sample } from './Statistics'
import { pValue } from '../../../lib/numbers.ts'

type Outcome = { item: SavedResearch; result?: ResearchResult; error?: string }

function rowsOf({ item, result }: Outcome) {
  if (!result) return []
  const scale = outcomeScale(result.outcome)
  return result.analyses.flatMap(analysis => analysis.horizons.flatMap(row => {
    const parts: (Partial<Comparison> & { low?: number | null; high?: number | null })[] = row.bins ?? [row]
    const digits = edgeDigits(row.edges ?? [])
    return parts.flatMap(part => part.signal && part.baseline ? [{
      key: [item.id, analysis.instrument, analysis.timeframe, row.horizon, part.low, part.high].join('|'), horizon: row.horizon, cells: [
        item.name, analysis.instrument, analysis.timeframe ? horizonLabel(analysis.timeframe) : 'Publication', horizonLabel(row.horizon),
        part.low === undefined ? '' : binLabel(part.low, part.high ?? null, digits), <Sample row={part as Comparison} />,
        `${number(part.signal.mean === undefined ? null : part.signal.mean * scale.factor, 3)} ${scale.unit}`,
        result.outcome.directional ? `${number(part.signal.positive, 1)}% / ${number(part.baseline.positive, 1)}%` : '—',
        <EffectValue effect={part.excess} scale={scale} />, interval(part.excess?.ci95, scale), pValue(part.excess?.p_holm),
      ],
    }] : [])
  }))
}

/** Runs the chosen configurations one after another and shows them side by side. */
export function ComparisonView({ items, pinned, onClose }: { items: SavedResearch[]; pinned: boolean; onClose: () => void }) {
  const [job, setJob] = useState<JobState | null>(null)
  const load = useCallback(async (signal: AbortSignal) => {
    const outcomes: Outcome[] = []
    for (const item of items) {
      try {
        const config = pinned && item.provenance.as_of ? { ...item.config, as_of: item.provenance.as_of } : item.config
        const result = await runResearch(config, signal, setJob)
        outcomes.push(result ? { item, result } : { item, error: 'Cancelled' })
      } catch (reason) {
        signal.throwIfAborted()
        outcomes.push({ item, error: reason instanceof Error ? reason.message : 'The study failed' })
      }
    }
    return outcomes
  }, [items, pinned])
  const { data, error } = useApi(load)
  const [horizon, setHorizon] = useState('')
  const rows = data?.flatMap(rowsOf) ?? []
  const horizons = [...new Set(rows.map(row => row.horizon))]
  const shown = rows.filter(row => !horizon || row.horizon === horizon)
  const kinds = new Set(data?.flatMap(({ result }) => result ? [`${result.outcome.id}|${result.config.side}|${result.config.availability}`] : []))
  return <ContentPanel title={pinned ? 'Reproduced with the saved cutoff' : 'Results with the latest data'}
    subtitle="Each p-value is adjusted within its own configuration, not across the configurations shown here."
    actions={<>
      {horizons.length > 1 ? <label className="flex items-center gap-2 text-xs text-muted">Horizon
        <select className="research-control rounded-panel border border-line bg-elevated px-2 text-foreground" value={horizon} onChange={event => setHorizon(event.target.value)}>
          <option value="">All</option>{horizons.map(item => <option key={item} value={item}>{horizonLabel(item)}</option>)}
        </select></label> : null}
      <button type="button" className={button} onClick={onClose}>Close</button>
    </>}>
    {error ? <ErrorState message={error} /> : null}
    {!data && !error ? job ? <JobProgress job={job} onCancel={onClose} /> : <LoadingState compact label="Starting…" /> : null}
    {kinds.size > 1 ? <p className="text-xs text-amber">These configurations measure different outcomes, sides or data availability. Do not compare their values directly.</p> : null}
    {data?.map(({ item, result, error: failed }) => failed ? <ErrorState key={item.id} title={item.name} message={failed} /> : pinned && result
      ? <p key={item.id} className="text-xs text-muted">{item.name}: {result.result_sha256 === item.provenance.result_sha256 ? 'identical to the saved result.'
        : 'differs from the saved result. Stored history was corrected or extended before the cutoff, or the method changed.'}</p> : null)}
    {data ? <DataTable label="Compared results" rows={shown} columns={[
      { label: 'Configuration', text: true }, { label: 'Instrument', text: true }, { label: 'Timeframe', text: true }, { label: 'Horizon', text: true }, { label: 'Value', text: true }, { label: 'n / independent' }, { label: 'Mean' },
      { label: 'Win rate / baseline' }, { label: 'Excess' }, { label: 'Excess 95%' }, { label: 'Adjusted p' },
    ]} /> : null}
  </ContentPanel>
}
