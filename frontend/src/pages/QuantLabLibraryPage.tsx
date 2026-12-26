import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ContentPanel } from '../components/ContentPanel'
import { ErrorState, LoadingState, NoData } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { field, link } from '../components/ResearchControls'
import { useApi } from '../hooks/useApi'
import { loadCatalog, outcomeName, researchLink, signalName, words, type OutcomeDefinition, type Parameter, type SignalDefinition } from '../lib/quantlabResearch.ts'
import { matchesSignal } from '../sections/quantlab/research/SignalPicker'

const kinds = { event: 'Event: happens at an instant', state: 'State: true or false at each bar', feature: 'Number: study its size, or add a threshold' }

function Parameters({ items }: { items: Parameter[] }) {
  if (!items.length) return null
  return <p className="text-xs text-muted">Parameters: {items.map(item =>
    `${words(item.name).toLowerCase()} (${item.choices.length ? item.choices.join(', ') : String(item.default) || item.type})`).join(' · ')}</p>
}

function Signal({ signal }: { signal: SignalDefinition }) {
  const usable = signal.parameters.every(item => item.type !== 'string' || item.default)
  return <li className="space-y-1 border-t border-edge/60 py-2 first:border-0">
    <div className="flex flex-wrap items-baseline justify-between gap-x-4">
      <h3 className="text-sm font-medium text-foreground">{signalName(signal.id)} <span className="font-mono text-xs font-normal text-muted">{signal.id}</span></h3>
      <Link className={`${link} text-xs`} to={researchLink({ signal: signal.id, mode: signal.kind === 'feature' ? 'feature' : 'signal',
        instruments: signal.instruments.slice(0, 1), ...(signal.timeframes.length ? {} : { timeframes: [] }) }, false)}>{usable ? 'Research this' : 'Configure'}</Link>
    </div>
    <p className="text-xs text-foreground">{signal.description}.</p>
    <Parameters items={signal.parameters} />
    <p className="text-xs text-muted">{kinds[signal.kind]}{signal.output.unit ? ` (${signal.output.unit})` : ''}. {signal.timeframes.length
      ? `Timeframes ${signal.timeframes[0]} to ${signal.timeframes.at(-1)}` : 'Own publication calendar'}. Known: {signal.availability}. {signal.history}.
      {signal.instruments.length ? ` Instruments: ${signal.instruments.join(', ')}.` : ''}{signal.owner === 'core' ? '' : ` Added by ${signal.owner}.`}</p>
  </li>
}

function Outcome({ outcome }: { outcome: OutcomeDefinition }) {
  return <li className="space-y-1 border-t border-edge/60 py-2 first:border-0">
    <h3 className="text-sm font-medium text-foreground">{outcomeName(outcome.id)} <span className="font-mono text-xs font-normal text-muted">{outcome.id}</span></h3>
    <p className="text-xs text-foreground">{outcome.description}.</p>
    <Parameters items={outcome.parameters} />
  </li>
}

export default function QuantLabLibraryPage() {
  const { data, error, loading } = useApi(loadCatalog)
  const [query, setQuery] = useState('')
  const signals = data?.signals.filter(signal => matchesSignal(signal, query)) ?? []
  const outcomes = data?.outcomes.filter(item => `${item.id} ${item.description}`.toLowerCase().includes(query.toLowerCase())) ?? []
  return <div className="space-y-4">
    <PageHeader eyebrow="QuantLab" title="Signal Library" subtitle="The signals, features and outcomes that research can use, with what each needs and when it is known." />
    {error ? <ErrorState message={error} /> : null}
    {loading ? <LoadingState label="Loading the catalog…" /> : null}
    {data ? <>
      <input type="search" className={`${field} w-full max-w-md`} aria-label="Search the library" placeholder="Search signals and outcomes" value={query} onChange={event => setQuery(event.target.value)} />
      {data.extensions.filter(item => item.status !== 'loaded').map(item => <ErrorState key={item.id} message={`The research extension ${item.id} did not load, so its signals are missing.`} />)}
      {[...new Set(signals.map(signal => signal.category))].map(category => <ContentPanel key={category} title={words(category)}>
        <ul>{signals.filter(signal => signal.category === category).map(signal => <Signal key={signal.id} signal={signal} />)}</ul>
      </ContentPanel>)}
      {outcomes.length ? <ContentPanel title="Forward outcomes"><ul>{outcomes.map(item => <Outcome key={item.id} outcome={item} />)}</ul></ContentPanel> : null}
      {!signals.length && !outcomes.length ? <NoData label="Nothing in the library matches this search." /> : null}
    </> : null}
  </div>
}
