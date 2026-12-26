import { ContentPanel } from '../../../components/ContentPanel'
import { SegmentedControl } from '../../../components/Controls'
import { button, field } from '../../../components/ResearchControls'
import {
  maxInstruments, outcomeName, researchProblem, suggestedHorizons, timeframes, type Catalog, type Mode, type ResearchConfig,
  type ResearchInstrument, type SignalDefinition,
} from '../../../lib/quantlabResearch.ts'
import { BinPicker, Choice, Group, HorizonPicker, Labelled, NumberField, ParameterFields, TimeframePicker } from './Fields'
import { InstrumentPicker } from './InstrumentPicker'
import { SignalPicker } from './SignalPicker'

const modes: { value: Mode; label: string; title: string }[] = [
  { value: 'signal', label: 'Signal', title: 'What happened after each occurrence of a signal' },
  { value: 'feature', label: 'Numeric feature', title: 'How the size of a number relates to what followed' },
  { value: 'matrix', label: 'Matrix', title: 'One signal across instruments and signal timeframes' },
]

const units: Record<string, number> = { m: 1, h: 60, d: 1440 }
/** Elapsed times by length, then bars, then sessions. */
function horizonRank(horizon: string) {
  const [kind, count] = horizon.split(':')
  if (count) return (kind === 'bars' ? 1e6 : 2e6) + Number(count)
  return Number.parseInt(horizon) * units[horizon.at(-1)!]
}

/** The configuration after another signal is chosen: its own parameters, and a condition of the right kind. */
export function withSignal(config: ResearchConfig, signal: SignalDefinition, mode = config.mode): ResearchConfig {
  const frames = config.timeframes.filter(item => signal.timeframes.includes(item))
  const unit = signal.output.unit
  return {
    ...config, mode, signal: signal.id, params: {}, bins: undefined,
    timeframes: signal.timeframes.length && !frames.length ? ['1d'] : frames,
    condition: signal.kind === 'state' ? { value: true } : signal.kind === 'feature' ? { op: '>=', value: unit === '0-100' ? 70 : 0 } : undefined,
  }
}

export function Configurator({ catalog, instruments, config, running, onChange, onRun }: {
  catalog: Catalog; instruments: ResearchInstrument[]; config: ResearchConfig; running: boolean
  onChange: (config: ResearchConfig) => void; onRun: () => void
}) {
  const signal = catalog.signals.find(item => item.id === config.signal)
  const outcome = catalog.outcomes.find(item => item.id === config.outcome.outcome)
  const matrix = config.mode === 'matrix'
  const set = (change: Partial<ResearchConfig>) => onChange({ ...config, ...change })
  const supported = new Set(instruments.filter(item => config.instruments.includes(item.id)).flatMap(item => item.timeframes))
  const problem = researchProblem(config, signal)
  const classes = [...new Set(instruments.map(item => item.asset_class))]
  const add = (ids: string[]) => set({ instruments: [...new Set([...config.instruments, ...ids])].slice(0, maxInstruments) })
  const chooseMode = (mode: Mode) => {
    const next = { ...config, mode }
    if (mode === 'matrix') {
      next.horizons = config.horizons?.slice(0, 1) ?? ['sessions:1']
      if (config.timeframes.length < 2) next.timeframes = ['15m', '1h', '4h', '1d']
    } else if (config.mode === 'matrix') Object.assign(next, { horizons: undefined, timeframes: config.timeframes.slice(-1) })
    onChange(mode === 'feature' && signal && signal.kind !== 'feature' ? { ...next, signal: '', params: {}, condition: undefined } : next)
  }
  const [frame] = config.timeframes
  const suggestions = signal && !signal.timeframes.length ? suggestedHorizons(null)
    : [...new Set((matrix ? config.timeframes : [frame]).flatMap(item => suggestedHorizons(item ?? '1d')))].sort((a, b) => horizonRank(a) - horizonRank(b))

  return <ContentPanel title="Research" actions={<SegmentedControl label="Research mode" value={config.mode} options={modes} onChange={chooseMode} />}>
    <form className="grid gap-4 xl:grid-cols-2" onSubmit={event => {
      event.preventDefault()
      if (!problem) onRun()
    }}>
      <div className="min-w-0 space-y-4">
        <Group label={matrix ? 'Instruments (rows)' : 'Instruments'}>
          <InstrumentPicker instruments={instruments} selected={config.instruments} onAdd={add}
            onRemove={keys => set({ instruments: config.instruments.filter(item => !keys.includes(item)) })} />
          <label className="flex w-fit max-w-full items-center gap-2 text-xs text-muted">Add asset class
            <select className={`${field} !py-1 !text-xs`} value="" onChange={event => add(
              instruments.filter(item => item.asset_class === event.target.value).map(item => item.id))}>
              <option value="">Select a class</option>
              {classes.map(name => <option key={name} value={name}>{name} ({instruments.filter(item => item.asset_class === name).length})</option>)}
            </select>
          </label>
          {config.instruments.length >= maxInstruments ? <p className="text-xs text-amber">A study holds up to {maxInstruments} instruments. Further ones were left out.</p> : null}
        </Group>
        <Group label={config.mode === 'feature' ? 'Feature' : 'Signal'}>
          <SignalPicker key={`${config.mode}:${config.signal}`} signals={catalog.signals} value={config.signal} mode={config.mode}
            onChange={next => onChange(withSignal(config, next))} />
        </Group>
        {signal && (signal.parameters.length || (signal.kind !== 'event' && config.mode !== 'feature')) ? <Group label="Signal parameters">
          <div className="flex flex-wrap items-end gap-3">
            <ParameterFields parameters={signal.parameters} values={config.params} onChange={params => set({ params })} />
            {signal.kind === 'state' && config.mode !== 'feature' ? <Choice label="Occurs when" value={String(config.condition?.value ?? true)}
              options={[['true', 'The state holds'], ['false', 'The state does not hold']]} onChange={value => set({ condition: { value: value === 'true' } })} /> : null}
            {signal.kind === 'feature' && config.mode !== 'feature' ? <>
              <Choice label="Occurs when value is" value={config.condition?.op ?? '>='}
                options={['>', '>=', '<', '<=', '==', '!='].map(op => [op, op])}
                onChange={op => set({ condition: { op, value: Number(config.condition?.value ?? 0) } })} />
              <NumberField label={signal.output.unit ? `Threshold (${signal.output.unit})` : 'Threshold'} value={Number(config.condition?.value ?? 0)}
                onChange={value => set({ condition: { op: config.condition?.op ?? '>=', value } })} />
            </> : null}
          </div>
        </Group> : null}
      </div>
      <div className="min-w-0 space-y-4">
        {signal && !signal.timeframes.length ? <p className="text-xs text-muted">This signal follows its own publication calendar, so it has no bar timeframe.</p>
          : <Group label={matrix ? 'Signal timeframes (columns)' : 'Signal timeframe'} hint="The bars the indicator is computed on.">
            <TimeframePicker options={signal ? timeframes.filter(item => signal.timeframes.includes(item)) : timeframes} supported={supported} multiple={matrix}
              value={config.timeframes} onChange={value => set({ timeframes: value })} />
          </Group>}
        <Group label={matrix ? 'Forward horizon' : 'Forward horizons'}
          hint="How long after the signal the outcome is measured. This is separate from the signal timeframe. 1H is elapsed time, bars count signal bars, and sessions end at the market close.">
          <HorizonPicker value={config.horizons} suggestions={suggestions} single={matrix} onChange={horizons => set({ horizons })} />
        </Group>
        <div className="flex flex-wrap gap-3">
          <Choice label="Forward outcome" value={config.outcome.outcome}
            options={catalog.outcomes.filter(item => !item.requires_target).map(item => [item.id, outcomeName(item.id)])}
            onChange={id => set({ outcome: { outcome: id, params: {} } })} />
          {outcome ? <ParameterFields parameters={outcome.parameters} values={config.outcome.params}
            onChange={params => set({ outcome: { ...config.outcome, params } })} /> : null}
        </div>
        {config.mode === 'feature' ? <BinPicker key={config.signal} value={config.bins} onChange={bins => set({ bins })} /> : null}
        <div className="flex flex-wrap gap-3">
          <Labelled label="From"><input type="date" className={field} value={config.from?.slice(0, 10) ?? ''} onChange={event => set({ from: event.target.value || undefined })} /></Labelled>
          <Labelled label="Until" hint="Signals before this date, UTC"><input type="date" className={field} value={config.to?.slice(0, 10) ?? ''} onChange={event => set({ to: event.target.value || undefined })} /></Labelled>
        </div>
        <details className="rounded-panel border border-edge px-3 py-2 text-xs" open={Boolean(config.holdout_from) || config.side === 'short' || config.availability === 'strict'}>
          <summary className="cursor-pointer text-muted">Holdout, side and data availability</summary>
          <div className="mt-2 flex flex-wrap gap-3">
            <Labelled label="Holdout starts"><input type="date" className={field} value={config.holdout_from?.slice(0, 10) ?? ''}
              onChange={event => set({ holdout_from: event.target.value || undefined })} /></Labelled>
            <Choice label="Study side" value={config.side} options={[['long', 'Long: a rise is a gain'], ['short', 'Short: a fall is a gain']]}
              onChange={side => set({ side: side as ResearchConfig['side'] })} />
            <Choice label="Data availability" value={config.availability}
              options={[['reconstructed', 'Reconstructed'], ['strict', 'Strict: recorded receipts only']]}
              onChange={value => set({ availability: value as ResearchConfig['availability'] })} />
          </div>
          <p className="mt-2 text-muted">Set the holdout before looking at results. Reconstructed history assumes every bar was usable at its close and may contain later corrections. Strict history starts when this installation began recording receipts, so it is short.</p>
        </details>
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={`${button} border-accent/50 bg-accent/10`} disabled={Boolean(problem) || running}>{running ? 'Running…' : 'Run research'}</button>
          {problem ? <p className="text-xs text-muted" role="status">{problem}</p> : null}
        </div>
      </div>
    </form>
  </ContentPanel>
}
