import { useState } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { ErrorState } from '../../../components/LoadingState'
import { Link } from 'react-router-dom'
import { button, link } from '../../../components/ResearchControls'
import { downloadCsv } from '../../../lib/download.ts'
import {
  conditionLabel, horizonLabel, outcomeName, reasonLabel, resultCsv, signalName, utc, type Analysis, type ResearchConfig, type ResearchResult, type SignalDefinition,
} from '../../../lib/quantlabResearch.ts'
import { strategyFromResearch, strategyLink } from '../../../lib/quantlabStrategies.ts'
import { FeatureResults } from './FeatureResults'
import { HorizonResults } from './HorizonResults'
import { MatrixResults } from './MatrixResults'
import { Occurrences } from './Occurrences'

function Coverage({ analysis }: { analysis: Analysis }) {
  const { coverage } = analysis
  if (!coverage) return null
  const unknown = Object.entries(coverage.unknown_reasons).map(([reason, count]) => `${count} ${reasonLabel(reason)}`).join(', ')
  return <p className="text-xs text-muted">
    Signal known at {coverage.observations.toLocaleString('en-US')} observations from {utc(coverage.first).slice(0, 10)} to {utc(coverage.last).slice(0, 10)}
    {coverage.unknown ? `, unknown at ${coverage.unknown.toLocaleString('en-US')} instants${unknown ? ` (${unknown})` : ''}` : ''}.
    {' '}Prices: {Object.entries(coverage.prices).map(([frame, prices]) =>
      `${prices.bars.toLocaleString('en-US')} ${horizonLabel(frame)} bars${prices.first ? ` from ${prices.first.slice(0, 10)} to ${prices.last?.slice(0, 10)}` : ''}${prices.runs && prices.runs > 1 ? ` in ${prices.runs.toLocaleString('en-US')} unbroken runs` : ''}`).join(', ')}.
  </p>
}

export function describeConfig(config: ResearchConfig) {
  return [signalName(config.signal), conditionLabel(config), config.timeframes.map(horizonLabel).join(', '), outcomeName(config.outcome.outcome),
    config.side === 'short' ? 'short side' : ''].filter(Boolean).join(' · ')
}

export function Results({ result, definition, names, onOpen, onSave }: {
  result: ResearchResult; definition?: SignalDefinition; names: (instrument: string) => string
  onOpen: (instrument: string, timeframe: string | null) => void; onSave: () => void
}) {
  const [instrument, setInstrument] = useState(() => result.analyses.find(item => item.status === 'ok')?.instrument ?? result.analyses[0]?.instrument)
  const { config } = result
  const analysis = result.analyses.find(item => item.instrument === instrument) ?? result.analyses[0]
  const reconstructed = config.availability === 'reconstructed'
  return <div className="space-y-4">
    <ContentPanel title={describeConfig(config)} subtitle={`${config.holdout_from ? `Development until ${config.holdout_from.slice(0, 10)}, holdout after it` : 'Exploratory, in-sample'} · ${
      reconstructed ? 'reconstructed availability, descriptive' : 'strict availability'} · as of ${utc(config.as_of)} UTC${result.cached ? ' · reused result' : ''}`}
      actions={<>
        <Link className={`${link} text-xs`} to={strategyLink(strategyFromResearch({ ...config, instruments: analysis ? [analysis.instrument] : config.instruments }, definition))}>Create strategy</Link>
        <button type="button" className={button} onClick={onSave}>Save</button>
        <button type="button" className={button} onClick={() => downloadCsv(`${result.signal.id}-${result.result_sha256.slice(0, 12)}`, resultCsv(result))}>Export results (CSV)</button>
      </>}>
      {result.comparability.length ? <ul className="list-disc space-y-1 pl-4 text-xs text-amber">{result.comparability.map(note => <li key={note}>{note}</li>)}</ul> : null}
      <details className="text-xs text-muted">
        <summary className="cursor-pointer">Method and limits</summary>
        <ul className="mt-1 list-disc space-y-1 pl-4">
          <li>{result.family.tests} comparisons in this run, adjusted with {result.family.methods}. Earlier runs are not counted, so repeated searching still finds false patterns.</li>
          <li>Intervals use Newey–West errors, which widen for overlapping windows and clustered signals.</li>
          {result.notes.map(note => <li key={note}>{note}</li>)}
          <li>Signal: {result.signal.description}. Available: {result.signal.availability}.</li>
          <li className="break-all">Result {result.result_sha256.slice(0, 16)}, code {result.code_revision?.slice(0, 12) ?? 'without a revision'}, created {utc(result.created_at)} UTC</li>
        </ul>
      </details>
    </ContentPanel>
    {config.mode === 'matrix' ? <MatrixResults key={result.key} result={result} names={names} onOpen={onOpen} /> : <>
      {result.analyses.length > 1 ? <div role="tablist" aria-label="Instruments" className="flex flex-wrap gap-1">
        {result.analyses.map(item => <button key={item.instrument} type="button" role="tab" aria-selected={item === analysis} onClick={() => setInstrument(item.instrument)}
          className={`research-segment rounded-panel border px-2.5 text-xs ${item === analysis ? 'border-accent/50 bg-accent/15 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}>
          {names(item.instrument)}{item.status === 'ok' ? '' : ' · no data'}
        </button>)}
      </div> : null}
      {analysis ? <div key={`${result.key}:${analysis.instrument}`} className="space-y-4">
        {analysis.status === 'ok' ? <>
          <Coverage analysis={analysis} />
          {config.mode === 'feature' ? <FeatureResults analysis={analysis} result={result} /> : <HorizonResults analysis={analysis} result={result} />}
          <Occurrences analysis={analysis} result={result} name={names(analysis.instrument)} />
        </> : <ErrorState title={`${names(analysis.instrument)} could not be studied`} message={analysis.reason ?? 'No stored history'} />}
      </div> : null}
    </>}
  </div>
}
