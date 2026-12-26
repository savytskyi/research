import type { ReactNode } from 'react'
import { ContentPanel } from '../../../components/ContentPanel'
import { SegmentedControl } from '../../../components/Controls'
import { button, field } from '../../../components/ResearchControls'
import { horizonLabel, signalName, timeframes, validHorizon, words, type Catalog, type ResearchInstrument } from '../../../lib/quantlabResearch.ts'
import {
  describeStrategy, retargeted, signalMap, strategyProblem, type Distance, type Rules, type Side, type Sizing, type Strategy,
} from '../../../lib/quantlabStrategies.ts'
import { Choice, Group, Labelled, NumberField, ParameterFields, TimeframePicker } from '../research/Fields'
import { InstrumentPicker } from '../research/InstrumentPicker'
import { ConditionBuilder } from './ConditionBuilder'

const emptyRules = (): Rules => ({ entry: { all: [] } })
const sideOptions = [{ value: 'long', label: 'Long' }, { value: 'short', label: 'Short' }, { value: 'both', label: 'Long and short' }] as const
const sizings: Record<Sizing['type'], { label: string; value: string; initial: number }> = {
  equity: { label: 'Percent of equity', value: 'Percent', initial: 100 },
  units: { label: 'Fixed units or contracts', value: 'Units', initial: 1 },
  capital: { label: 'Fixed capital', value: 'Amount', initial: 10_000 },
  risk: { label: 'Percent of equity at risk', value: 'Percent', initial: 1 },
}

function DistanceFields({ label, value, onChange }: { label: string; value: Distance | null | undefined; onChange: (value: Distance | null) => void }) {
  const type = value?.type ?? 'none'
  return <div className="flex flex-wrap items-end gap-3">
    <Choice label={label} value={type} options={[['none', 'None'], ['percent', 'Percent of entry'], ['price', 'Price distance'], ['atr', 'ATR multiple']]}
      onChange={next => onChange(next === 'none' ? null : { type: next as Distance['type'], value: next === 'percent' ? 5 : 2, ...(next === 'atr' ? { period: 14 } : {}) })} />
    {value ? <NumberField label={type === 'percent' ? 'Percent' : type === 'atr' ? 'Multiple' : 'Distance'} value={value.value} minimum={0} onChange={next => onChange({ ...value, value: next })} /> : null}
    {value?.type === 'atr' ? <NumberField label="ATR period" value={value.period} integer minimum={2} onChange={period => onChange({ ...value, period })} /> : null}
  </div>
}

/** A number that may be left to the market's default. */
function OptionalNumber({ label, value, hint, placeholder, onChange }: {
  label: string; value: number | null | undefined; hint?: string; placeholder: string; onChange: (value: number | undefined) => void
}) {
  return <Labelled label={label} hint={hint}>
    <input key={value} type="number" className={`${field} w-28`} min={0} step="any" placeholder={placeholder} defaultValue={value ?? ''} onBlur={event => {
      if (!event.target.value) onChange(undefined)
      else if (event.target.validity.valid) onChange(event.target.valueAsNumber)
    }} />
  </Labelled>
}

function DateField({ label, value, hint, onChange }: { label: string; value: string | undefined; hint?: string; onChange: (value: string | undefined) => void }) {
  return <Labelled label={label} hint={hint}><input type="date" className={field} value={value?.slice(0, 10) ?? ''} onChange={event => onChange(event.target.value || undefined)} /></Labelled>
}

export function StrategyForm({ catalog, instruments, strategy, running, actions, onChange, onRun }: {
  catalog: Catalog; instruments: ResearchInstrument[]; strategy: Strategy; running: boolean; actions?: ReactNode
  onChange: (strategy: Strategy) => void; onRun: () => void
}) {
  const signals = signalMap(catalog)
  const instrument = instruments.find(item => item.id === strategy.instrument)
  const stored = new Set(instrument?.timeframes ?? timeframes)
  const problem = strategyProblem(strategy, signals)
  const sides = strategy.long && strategy.short ? 'both' : strategy.short ? 'short' : 'long'
  const { risk = {}, limits = {}, costs = {}, execution = {} } = strategy
  const set = (change: Partial<Strategy>) => onChange({ ...strategy, ...change })
  const setExecution = (change: Partial<typeof execution>) => set({ execution: { ...execution, ...change } })
  const models = catalog.executions ?? []
  const model = models.find(item => item.id === execution.model) ?? models[0]
  const finer = timeframes.filter(item => stored.has(item) && item !== '1w' && timeframes.indexOf(item) <= timeframes.indexOf(strategy.timeframe))
  const futures = strategy.instrument.startsWith('futures:') || strategy.instrument.startsWith('depth:')
  const chooseSides = (next: string) => set({
    long: next === 'short' ? undefined : strategy.long ?? emptyRules(), short: next === 'long' ? undefined : strategy.short ?? emptyRules(),
  })
  const editRules = (side: Side, change: Partial<Rules>) => set({ [side]: { ...(strategy[side] ?? emptyRules()), ...change } })

  return <ContentPanel title="Strategy" actions={<SegmentedControl label="Position sides" value={sides} options={[...sideOptions]} onChange={chooseSides} />}>
    <form className="space-y-4" onSubmit={event => {
      event.preventDefault()
      if (!problem) onRun()
    }}>
      <div className="grid gap-4 xl:grid-cols-2">
        <Group label="Instrument">
          <InstrumentPicker instruments={instruments} selected={strategy.instrument ? [strategy.instrument] : []}
            onAdd={ids => onChange(retargeted(strategy, { instrument: ids.at(-1) ?? strategy.instrument }))} onRemove={() => set({ instrument: '' })} />
        </Group>
        <Group label="Strategy timeframe" hint="The bars of every condition that has no timeframe of its own.">
          <TimeframePicker options={timeframes} supported={stored} multiple={false} value={[strategy.timeframe]}
            onChange={([timeframe]) => onChange(retargeted(strategy, { timeframe }))} />
        </Group>
      </div>
      {(['long', 'short'] as const).map(side => {
        const rules = strategy[side]
        return rules ? <div key={side} className="grid gap-4 xl:grid-cols-2">
          <ConditionBuilder label={`Enter ${side} when`} value={rules.entry} signals={catalog.signals} timeframe={strategy.timeframe} onChange={entry => editRules(side, { entry })} />
          <ConditionBuilder label={`Exit ${side} when`} value={rules.exit ?? { any: [] }} signals={catalog.signals} timeframe={strategy.timeframe} onChange={exit => editRules(side, { exit })} />
        </div> : null
      })}
      <div className="grid gap-4 xl:grid-cols-2">
        <Group label="Risk">
          <DistanceFields label="Stop loss" value={risk.stop_loss} onChange={stop_loss => set({ risk: { ...risk, stop_loss } })} />
          <DistanceFields label="Take profit" value={risk.take_profit} onChange={take_profit => set({ risk: { ...risk, take_profit } })} />
          <Labelled label="Longest holding period" hint="For example 5d, bars:10 or sessions:5. Empty: no limit.">
            <input key={risk.max_holding} className={`${field} w-40`} defaultValue={risk.max_holding ?? ''} placeholder="sessions:5" onBlur={event => {
              const text = event.target.value.trim().toLowerCase()
              if (!text || validHorizon(text)) set({ risk: { ...risk, max_holding: text || null } })
              else event.target.value = risk.max_holding ?? ''
            }} />
          </Labelled>
        </Group>
        <Group label="Position size">
          <div className="flex flex-wrap items-end gap-3">
            <NumberField label="Starting capital" value={strategy.capital} minimum={1} onChange={capital => set({ capital })} />
            <Choice label="Size each trade by" value={strategy.sizing.type} options={Object.entries(sizings).map(([id, item]) => [id, item.label])}
              onChange={type => set({ sizing: { type: type as Sizing['type'], value: sizings[type as Sizing['type']].initial } })} />
            <NumberField label={sizings[strategy.sizing.type].value} value={strategy.sizing.value} minimum={0} onChange={value => set({ sizing: { ...strategy.sizing, value } })} />
            <OptionalNumber label="Largest exposure (%)" hint="Contract value as a percentage of equity." value={limits.max_exposure_pct} placeholder="100" onChange={max_exposure_pct => set({ limits: { ...limits, max_exposure_pct } })} />
            <OptionalNumber label="Largest size (units)" value={limits.max_units} placeholder="No limit" onChange={max_units => set({ limits: { ...limits, max_units } })} />
          </div>
        </Group>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <DateField label="From" value={strategy.from} onChange={from => set({ from })} />
        <DateField label="Until" value={strategy.to} onChange={to => set({ to })} />
        <DateField label="Out-of-sample from" hint="Choose it before you look at results. Results are shown separately for both periods." value={strategy.out_of_sample_from} onChange={out_of_sample_from => set({ out_of_sample_from })} />
      </div>
      <details className="rounded-panel border border-edge px-3 py-2 text-xs">
        <summary className="cursor-pointer text-muted">Costs, execution and data availability</summary>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <OptionalNumber label="Commission per unit" value={costs.per_unit} placeholder="Default" onChange={per_unit => set({ costs: { ...costs, per_unit } })} />
          <OptionalNumber label="Commission (bps)" value={costs.bps} placeholder="Default" onChange={bps => set({ costs: { ...costs, bps } })} />
          {models.length > 1 ? <Choice label="Execution model" value={model?.id ?? ''} options={models.map(item => [item.id, signalName(item.id)])}
            onChange={id => setExecution({ model: id, params: undefined })} /> : null}
          {model?.owner === 'core' ? model.parameters.map(item => <OptionalNumber key={item.name} label={words(item.name)} hint={item.description} placeholder="Default"
            value={execution.params?.[item.name] === undefined ? undefined : Number(execution.params[item.name])} onChange={next => {
              const { [item.name]: _, ...rest } = execution.params ?? {}
              setExecution({ params: next === undefined ? rest : { ...rest, [item.name]: next } })
            }} />)
            : model ? <ParameterFields parameters={model.parameters} values={execution.params ?? {}} onChange={params => setExecution({ params })} /> : null}
          <Choice label="Execution prices" value={strategy.price_timeframe ?? ''} options={[['', 'Strategy timeframe'], ...finer.map(item => [item, horizonLabel(item)] as [string, string])]}
            onChange={next => set({ price_timeframe: next || undefined })} />
          {futures ? <Choice label="When the contract changes" value={execution.roll ?? 'roll'} options={[['roll', 'Roll into the next contract'], ['exit', 'Close the position']]}
            onChange={roll => setExecution({ roll: roll as 'roll' | 'exit' })} /> : null}
          <Choice label="Enter" value={strategy.trigger ?? 'change'} options={[['change', 'When the conditions begin to hold'], ['always', 'Whenever the conditions hold']]}
            onChange={trigger => set({ trigger: trigger as Strategy['trigger'] })} />
          <Choice label="Data availability" value={strategy.availability} options={[['reconstructed', 'Reconstructed'], ['strict', 'Strict: recorded receipts only']]}
            onChange={availability => set({ availability: availability as Strategy['availability'] })} />
        </div>
        <p className="mt-2 text-muted">Empty costs use a conventional default for the market, which the results state. Orders fill at the open after the signal, never at the close that produced it.</p>
      </details>
      <section aria-label="Summary" className="space-y-1 rounded-panel border border-edge bg-ink/40 p-3 text-sm text-foreground">
        {describeStrategy(strategy, signals, instrument?.alias ?? instrument?.symbol ?? strategy.instrument).map(line => <p key={line}>{line}</p>)}
      </section>
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" className={button} disabled={Boolean(problem) || running}>Run backtest</button>
        {actions}
        {problem ? <span className="text-xs text-amber">{problem}</span> : null}
      </div>
    </form>
  </ContentPanel>
}
