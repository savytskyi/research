import { useEffect, useEffectEvent, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { panel } from '../components/ResearchControls'
import { useApi } from '../hooks/useApi'
import {
  instrumentNames, loadCatalog, loadInstruments, parseResearch, researchLink, researchProblem, researchRequest, type ResearchConfig, type ResearchResult,
} from '../lib/quantlabResearch.ts'
import { Configurator } from '../sections/quantlab/research/Configurator'
import { JobProgress } from '../sections/quantlab/research/JobProgress'
import { Results } from '../sections/quantlab/research/Results'
import { SaveForm } from '../sections/quantlab/research/SaveForm'
import { useResearchJob } from '../sections/quantlab/research/useResearchJob.ts'

const commodities = ['futures:CL', 'futures:NG', 'futures:GC', 'futures:SI']
const crypto = ['binance:spot:BTCUSDT', 'binance:spot:ETHUSDT']
const examples: { title: string; text: string; config: Parameters<typeof researchLink>[0] }[] = [
  { title: 'Bullish MACD crossovers', text: 'Futures and crypto by signal timeframe, to the next session close', config: {
    mode: 'matrix', signal: 'technical.macd_cross', params: { direction: 'up' }, instruments: [...commodities, 'depth:CME:ES', ...crypto],
    timeframes: ['5m', '15m', '30m', '1h', '2h', '4h', '1d', '1w'], horizons: ['sessions:1'],
  } },
  { title: 'RSI ranges', text: 'Bitcoin returns after each range of the hourly RSI', config: {
    mode: 'feature', signal: 'technical.rsi', instruments: [crypto[0]], timeframes: ['1h'],
  } },
  { title: 'Ichimoku cloud breaks', text: 'Daily closes above the cloud in WTI, gold and Bitcoin', config: {
    signal: 'technical.ichimoku_cloud_break', params: { direction: 'up' }, instruments: ['futures:CL', 'futures:GC', crypto[0]], timeframes: ['1d'],
  } },
  { title: 'EIA crude inventories', text: 'WTI after large draws, small changes and large builds', config: {
    mode: 'feature', signal: 'eia.inventory_change', params: { product: 'crude' }, instruments: ['futures:CL'], timeframes: [], bins: { type: 'edges', edges: [-5, 0, 5] },
  } },
]

export default function QuantLabSignalsPage() {
  const catalog = useApi(loadCatalog)
  const instruments = useApi(loadInstruments)
  const [query, setQuery] = useSearchParams()
  const navigate = useNavigate()
  const search = query.toString()
  const linked = useMemo(() => parseResearch(new URLSearchParams(search)), [search])
  const [draft, setDraft] = useState<{ search: string; config: ResearchConfig }>()
  const config = draft?.search === search ? draft.config : linked
  const [saving, setSaving] = useState<ResearchResult>()
  const { job, result, error, running, start, cancel } = useResearchJob()
  const names = useMemo(() => instrumentNames(instruments.data), [instruments.data])

  const submit = (value: ResearchConfig) => {
    const signal = catalog.data?.signals.find(item => item.id === value.signal)
    if (signal && !researchProblem(value, signal)) start(researchRequest(value, signal))
  }
  const follow = useEffectEvent(() => {
    if (query.get('run') === '1') submit(linked)
  })
  const ready = Boolean(catalog.data)
  // A link with run=1 is a request: a chart action, a matrix cell, a saved study or the form below.
  useEffect(() => {
    if (ready) follow()
  }, [search, ready])

  const run = () => {
    const next = researchLink(config).split('?')[1]
    if (next === search) submit(config)
    else setQuery(next)
  }
  const open = (instrument: string, timeframe: string | null) => {
    if (!result) return
    const { as_of: _, from, to, ...rest } = result.config
    const { from: asked, to: until } = linked
    void navigate(researchLink({ ...rest, ...(from && asked ? { from: asked } : {}), ...(to && until ? { to: until } : {}), mode: 'signal', instruments: [instrument],
      timeframes: timeframe ? [timeframe] : [], horizons: undefined }))
  }

  return <div className="space-y-4">
    <PageHeader eyebrow="QuantLab" title="Signal Research" subtitle="What prices did after a signal, compared with what the same market did anyway." />
    {catalog.error || instruments.error ? <ErrorState message={(catalog.error ?? instruments.error)!} /> : null}
    {catalog.data && instruments.data ? <Configurator catalog={catalog.data} instruments={instruments.data} config={config} running={running}
      onChange={next => setDraft({ search, config: next })} onRun={run} />
      : catalog.error || instruments.error ? null : <LoadingState label="Loading signals and instruments…" />}
    {running ? <JobProgress job={job} onCancel={cancel} /> : null}
    {error ? <ErrorState title="The study did not finish" message={error} retry={() => submit(linked)} /> : null}
    {saving && saving === result ? <SaveForm key={saving.key} result={saving} onClose={() => setSaving(undefined)} /> : null}
    {result ? <div className={running ? 'opacity-60' : ''}><Results key={result.key} result={result} definition={catalog.data?.signals.find(item => item.id === result.signal.id)} names={names} onOpen={open} onSave={() => setSaving(result)} /></div>
      : running ? null : <section className={panel} aria-label="Examples">
        <h2 className="text-section font-semibold text-foreground">Examples</h2>
        <ul className="mt-2 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {examples.map(item => <li key={item.title}>
            <Link className="text-sm text-accent-text hover:underline" to={researchLink(item.config)}>{item.title}</Link>
            <p className="text-xs text-muted">{item.text}</p>
          </li>)}
        </ul>
      </section>}
  </div>
}
