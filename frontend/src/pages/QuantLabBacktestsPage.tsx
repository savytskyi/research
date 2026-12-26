import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ContentPanel } from '../components/ContentPanel'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { button, link } from '../components/ResearchControls'
import { useApi } from '../hooks/useApi'
import { horizonLabel, instrumentNames, loadCatalog, loadInstruments, number, utc, type JobRunner } from '../lib/quantlabResearch.ts'
import { deleteRun, loadRun, loadRuns, loadStrategies, runBacktest, type BacktestRequest, type BacktestResult } from '../lib/quantlabStrategies.ts'
import { DataTable } from '../sections/quantlab/research/DataTable'
import { JobProgress } from '../sections/quantlab/research/JobProgress'
import { useJob } from '../sections/quantlab/research/useResearchJob.ts'
import { ComparisonForm, maxRuns } from '../sections/quantlab/strategies/ComparisonForm'
import { rangeOf, RunComparison } from '../sections/quantlab/strategies/RunComparison'

type Batch = { runs: BacktestResult[]; failed: string[] }
const pageSize = 50

/** One backtest after another. A market without data does not stop the others. */
const runAll: JobRunner<BacktestRequest[], Batch> = async (requests, signal, onState) => {
  const batch: Batch = { runs: [], failed: [] }
  for (const [i, request] of requests.entries()) {
    const label = `${request.name ?? 'Strategy'}, ${request.strategy.instrument} ${horizonLabel(request.strategy.timeframe)}`
    try {
      const run = await runBacktest(request, signal, state => onState({ id: state.id, status: state.status, ahead: state.ahead, progress: { done: i, total: requests.length, label } }))
      if (!run) return null
      batch.runs.push(run)
    } catch (reason) {
      signal.throwIfAborted()
      batch.failed.push(`${label}: ${reason instanceof Error ? reason.message : 'failed'}`)
    }
  }
  return batch
}

export default function QuantLabBacktestsPage() {
  const catalog = useApi(loadCatalog)
  const instruments = useApi(loadInstruments)
  const saved = useApi(loadStrategies)
  const { job, result, error, running, start, cancel } = useJob(runAll)
  const [revision, setRevision] = useState(0)
  const stored = useApi(loadRuns, undefined, { refreshKey: `${revision}:${result?.runs.map(run => run.id).join() ?? ''}`, retainOnError: true })
  const [chosen, setChosen] = useState<string[]>([])
  const [opened, setOpened] = useState<string[]>([])
  const [removing, setRemoving] = useState<string>()
  const [failure, setFailure] = useState<string>()
  const [asked, setPage] = useState(0)
  const [closed, setClosed] = useState<Batch>()
  const names = useMemo(() => instrumentNames(instruments.data), [instruments.data])
  const key = opened.join()
  const loaded = useApi(signal => Promise.all(opened.map(id => loadRun(id, signal))), [key])
  const remove = (id: string) => {
    setFailure(undefined)
    void deleteRun(id).then(() => {
      setChosen(chosen.filter(item => item !== id))
      setOpened(opened.filter(item => item !== id))
      setRemoving(undefined)
      setRevision(value => value + 1)
    }, (reason: unknown) => setFailure(reason instanceof Error ? reason.message : 'The backtest was not deleted'))
  }
  const failed = catalog.error ?? instruments.error ?? saved.error ?? stored.error ?? loaded.error ?? failure
  const runs = stored.data ?? []
  // Deleting the last row of a page leaves the page before it.
  const page = Math.min(asked, Math.max(0, Math.ceil(runs.length / pageSize) - 1))
  return <div className="space-y-4">
    <PageHeader eyebrow="QuantLab" title="Backtests" subtitle="Completed runs, and strategies side by side on the markets and timeframes you choose." />
    {failed ? <ErrorState message={failed} /> : null}
    {catalog.data && instruments.data && saved.data ? <ComparisonForm saved={saved.data} templates={catalog.data.templates ?? []} instruments={instruments.data} running={running} onRun={requests => {
      setOpened([])
      start(requests)
    }} />
      : failed ? null : <LoadingState label="Loading strategies and instruments…" />}
    {running ? <JobProgress job={job} onCancel={cancel} /> : null}
    {error ? <ErrorState title="The comparison did not finish" message={error} /> : null}
    {result?.failed.map(text => <ErrorState key={text} title="Not tested" message={text} />)}
    {opened.length ? loaded.data?.length ? <RunComparison key={key} runs={loaded.data} names={names} onClose={() => setOpened([])} /> : loaded.loading ? <LoadingState label="Loading the chosen runs…" /> : null
      : result?.runs.length && closed !== result ? <RunComparison runs={result.runs} names={names} onClose={() => setClosed(result)} /> : null}
    {stored.data ? <ContentPanel title="Completed runs" subtitle="Each keeps its configuration, data cutoff and trades."
      actions={<button type="button" className={button} disabled={!chosen.length} onClick={() => setOpened(chosen)}>Compare {chosen.length || ''} selected</button>}>
      {runs.length ? <DataTable label="Completed backtests" columns={[
        { label: '' , text: true }, { label: 'Strategy', text: true }, { label: 'Instrument', text: true }, { label: 'Timeframe', text: true }, { label: 'Range', text: true }, { label: 'Return' }, { label: 'Buy and hold' }, { label: 'Drawdown' }, { label: 'Trades' }, { label: 'Created', text: true }, { label: '', text: true },
      ]} rows={runs.slice(page * pageSize, (page + 1) * pageSize).map(run => {
        const { strategy, benchmark } = run.periods.all
        const title = `${run.name ?? 'Unnamed'}${run.strategy_version ? ` v${run.strategy_version}` : ''}`
        return { key: run.id, cells: [
          <input type="checkbox" aria-label={`Select ${title}, ${names(run.config.instrument)} ${horizonLabel(run.config.timeframe)}`} checked={chosen.includes(run.id)} disabled={!chosen.includes(run.id) && chosen.length >= maxRuns}
            onChange={event => setChosen(event.target.checked ? [...chosen, run.id] : chosen.filter(id => id !== run.id))} />,
          <Link className={link} to={`/quantlab/strategies?run=${run.id}`}>{title}</Link>, names(run.config.instrument), horizonLabel(run.config.timeframe),
          rangeOf(run), `${number(strategy?.total_return, 2, true)}%`, `${number(benchmark?.total_return, 2, true)}%`,
          `${number(strategy?.max_drawdown)}%`, strategy?.trades ?? 0, utc(run.created_at),
          removing === run.id ? <span className="flex gap-2"><button type="button" className={link} onClick={() => remove(run.id)}>Confirm delete</button><button type="button" className={link} onClick={() => setRemoving(undefined)}>Keep</button></span>
            : <button type="button" className={link} onClick={() => setRemoving(run.id)}>Delete</button>,
        ] }
      })} /> : <NoData label="No backtests yet. Run a strategy to keep its result here." />}
      {runs.length > pageSize ? <div className="flex items-center justify-end gap-3 text-xs text-muted">
        <button type="button" className={link} disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
        {page * pageSize + 1}–{Math.min(runs.length, (page + 1) * pageSize)} of {runs.length}
        <button type="button" className={link} disabled={(page + 1) * pageSize >= runs.length} onClick={() => setPage(page + 1)}>Next</button>
      </div> : null}
    </ContentPanel> : null}
  </div>
}
