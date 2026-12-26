import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { button, field, link, panel } from '../components/ResearchControls'
import { useApi } from '../hooks/useApi'
import { instrumentNames, loadCatalog, loadInstruments } from '../lib/quantlabResearch.ts'
import {
  cleaned, createStrategy, defaultStrategy, deleteStrategy, editable, fromTemplate, loadRun, loadStrategies, parseStrategy, runBacktest, signalMap, strategyProblem,
  updateStrategy, type SavedStrategy, type Strategy,
} from '../lib/quantlabStrategies.ts'
import { JobProgress } from '../sections/quantlab/research/JobProgress'
import { useJob } from '../sections/quantlab/research/useResearchJob.ts'
import { BacktestResults } from '../sections/quantlab/strategies/BacktestResults'
import { SavedStrategies } from '../sections/quantlab/strategies/SavedStrategies'
import { StrategyForm } from '../sections/quantlab/strategies/StrategyForm'

type Draft = { strategy: Strategy; name: string; saved?: { id: string; version: number } }
const same = (a: Strategy, b: Strategy) => JSON.stringify(cleaned(a)) === JSON.stringify(cleaned(b))

export default function QuantLabStrategiesPage() {
  const [query] = useSearchParams()
  const runId = query.get('run')
  const text = query.get('strategy')
  const catalog = useApi(loadCatalog)
  const instruments = useApi(loadInstruments)
  const [revision, setRevision] = useState(0)
  const saved = useApi(loadStrategies, undefined, { refreshKey: revision, retainOnError: true })
  const stored = useApi(async signal => runId ? loadRun(runId, signal) : null, [runId])
  const { job, result, error, running, start, cancel } = useJob(runBacktest)
  const [failure, setFailure] = useState<string>()
  // A link is the starting point. The first edit, template or saved strategy replaces it.
  const [edited, setEdited] = useState<{ source: string; draft: Draft }>()
  const source = `${runId ?? ''}|${text ?? ''}`
  const linked = useMemo<Draft>(() => stored.data
    ? { strategy: editable(stored.data.config), name: stored.data.name ?? '', ...(stored.data.strategy_id && stored.data.strategy_version ? { saved: { id: stored.data.strategy_id, version: stored.data.strategy_version } } : {}) }
    : { strategy: parseStrategy(text) ?? defaultStrategy, name: '' }, [stored.data, text])
  const draft = edited?.source === source ? edited.draft : linked
  const edit = (change: Partial<Draft>) => setEdited({ source, draft: { ...draft, ...change } })
  const signals = useMemo(() => signalMap(catalog.data), [catalog.data])
  const names = useMemo(() => instrumentNames(instruments.data), [instruments.data])
  // A new result belongs to the address it was started from. Another link shows its own run.
  const [origin, setOrigin] = useState<string>()
  const shown = (origin === source ? result : null) ?? stored.data
  const item = saved.data?.find(row => row.id === draft.saved?.id)
  const version = item?.versions.find(row => row.version === draft.saved?.version)
  // A stored definition has no defaults filled in, so a draft that came from a run can differ from its version in form only.
  const unchanged = version && same(version.strategy, draft.strategy)

  const act = (task: Promise<SavedStrategy | void>) => {
    setFailure(undefined)
    void task.then(next => {
      if (next) edit({ name: next.name, saved: { id: next.id, version: next.versions.at(-1)!.version } })
      setRevision(value => value + 1)
    }, (reason: unknown) => setFailure(reason instanceof Error ? reason.message : 'The strategy was not saved'))
  }
  const name = draft.name.trim()
  const open = (row: SavedStrategy, number: number) => {
    const chosen = row.versions.find(entry => entry.version === number)
    if (chosen) edit({ strategy: chosen.strategy, name: row.name, saved: { id: row.id, version: number } })
  }
  const run = () => {
    if (strategyProblem(draft.strategy, signals)) return
    setOrigin(source)
    start({ strategy: cleaned(draft.strategy), ...(name ? { name } : {}), ...(unchanged && draft.saved ? { strategy_id: draft.saved.id, strategy_version: draft.saved.version } : {}) })
  }

  const failed = catalog.error ?? instruments.error ?? stored.error ?? saved.error ?? failure
  const ready = catalog.data && instruments.data && (!runId || stored.data || stored.error)
  return <div className="space-y-4">
    <PageHeader eyebrow="QuantLab" title="Strategies" subtitle="Build trading rules from research signals and test them on stored prices." />
    {failed ? <ErrorState message={failed} /> : null}
    {text && !parseStrategy(text) ? <ErrorState message="This link does not hold a readable strategy. The form shows a new one." /> : null}
    {ready ? <>
      <section className={`${panel} space-y-2 text-xs`} aria-label="Start from">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span className="text-muted">Start from</span>
          <button type="button" className={link} onClick={() => { edit({ strategy: defaultStrategy, name: '', saved: undefined }) }}>New strategy</button>
          {catalog.data?.templates?.map(template => <button key={template.id} type="button" className={link} title={template.description}
            onClick={() => edit({ strategy: fromTemplate(template, draft.strategy), name: template.name, saved: undefined })}>{template.name}</button>)}
          <Link className={`${link} ml-auto`} to="/quantlab/backtests">Backtests and comparison</Link>
        </div>
      </section>
      <StrategyForm key={source} catalog={catalog.data!} instruments={instruments.data!} strategy={draft.strategy} running={running} onChange={strategy => edit({ strategy })} onRun={run}
        actions={<>
          <label className="flex items-center gap-2 text-xs text-muted">Name
            <input className={`${field} w-56`} value={draft.name} maxLength={120} placeholder="Strategy name" onChange={event => edit({ name: event.target.value })} /></label>
          {item ? <button type="button" className={button} disabled={!name || (unchanged && name === item.name)} onClick={() => act(updateStrategy(item.id, { name, strategy: cleaned(draft.strategy) }))}>
            {unchanged ? 'Rename' : 'Save new version'}</button> : null}
          <button type="button" className={button} disabled={!name || !draft.strategy.instrument || !(draft.strategy.long ?? draft.strategy.short)}
            onClick={() => act(createStrategy(item && name === item.name ? `${name.slice(0, 113)} (copy)` : name, cleaned(draft.strategy)))}>{item ? 'Save as new' : 'Save'}</button>
          {item ? <span className="text-xs text-muted">Version {draft.saved?.version}{unchanged ? '' : ', changed'}</span> : null}
        </>} />
    </> : failed ? null : <LoadingState label="Loading signals and instruments…" />}
    {running ? <JobProgress job={job} onCancel={cancel} /> : null}
    {error ? <ErrorState title="The backtest did not finish" message={error} retry={run} /> : null}
    {shown && ready ? <div className={running ? 'opacity-60' : ''}><BacktestResults key={shown.id} result={shown} signals={signals} name={names(shown.config.instrument)}
      actions={result ? <Link className={`${link} text-xs`} to={`/quantlab/strategies?run=${result.id}`}>Link to this run</Link> : null} /></div> : null}
    {saved.data && ready ? <SavedStrategies items={saved.data} open={draft.saved} names={names} onOpen={open}
      onDuplicate={row => act(createStrategy(`${row.name.slice(0, 113)} (copy)`, row.versions.at(-1)!.strategy))}
      onDelete={row => {
        if (draft.saved?.id === row.id) edit({ saved: undefined })
        act(deleteStrategy(row.id).then(() => undefined))
      }} /> : null}
  </div>
}
