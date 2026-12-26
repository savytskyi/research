import { useState, type ReactNode } from 'react'
import { button, field } from '../../../components/ResearchControls'
import { horizonLabel, parseBins, validHorizon, words, type Bins, type Parameter, type Params } from '../../../lib/quantlabResearch.ts'

export function Labelled({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <label className="grid min-w-0 content-start gap-1 text-xs text-muted" title={hint}>{label}{children}</label>
}

export function Group({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <fieldset className="min-w-0 space-y-1">
    <legend className="text-xs font-medium text-foreground">{label}</legend>
    {hint ? <p className="text-xs text-muted">{hint}</p> : null}
    {children}
  </fieldset>
}

export function Choice({ label, value, options, onChange }: {
  label: string; value: string; options: [string, string][]; onChange: (value: string) => void
}) {
  return <Labelled label={label}><select className={`${field} max-w-full`} value={value} onChange={event => onChange(event.target.value)}>
    {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
  </select></Labelled>
}

/** Keeps what was typed until it is a number, so "-" and "0." can be entered. */
export function NumberField({ label, value, onChange, hint, minimum, maximum, integer }: {
  label: string; value: number | undefined; onChange: (value: number) => void; hint?: string
  minimum?: number | null; maximum?: number | null; integer?: boolean
}) {
  return <Labelled label={label} hint={hint}>
    <input key={value} type="number" className={`${field} w-28`} defaultValue={value} required step={integer ? 1 : 'any'}
      min={minimum ?? undefined} max={maximum ?? undefined}
      onBlur={event => { if (event.target.value && event.target.validity.valid) onChange(event.target.valueAsNumber) }}
      onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur() }} />
  </Labelled>
}

export function ParameterFields({ parameters, values, onChange }: { parameters: Parameter[]; values: Params; onChange: (values: Params) => void }) {
  return <div className="flex flex-wrap gap-3">
    {parameters.map(item => {
      const value = values[item.name] ?? item.default
      const set = (next: string | number) => onChange({ ...values, [item.name]: next })
      const label = words(item.name)
      if (item.choices.length) return <Choice key={item.name} label={label} value={String(value)}
        options={item.choices.map(choice => [choice, words(choice)])} onChange={set} />
      if (item.type === 'string') return <Labelled key={item.name} label={label} hint={item.description}>
        <input className={`${field} w-56`} value={String(value)} placeholder={item.description} onChange={event => set(event.target.value.trim())} />
      </Labelled>
      return <NumberField key={item.name} label={label} hint={item.description} value={Number(value)} integer={item.type === 'integer'}
        minimum={item.minimum} maximum={item.maximum} onChange={set} />
    })}
  </div>
}

function Chip({ active, disabled, title, onClick, children }: {
  active: boolean; disabled?: boolean; title?: string; onClick: () => void; children: ReactNode
}) {
  return <button type="button" aria-pressed={active} disabled={disabled} title={title} onClick={onClick}
    className={`research-segment rounded-panel border px-2 text-xs disabled:cursor-not-allowed disabled:opacity-40 ${active
      ? 'border-accent/50 bg-accent/15 text-accent-text' : 'border-edge text-muted hover:text-foreground'}`}>{children}</button>
}

export function TimeframePicker({ options, supported, value, multiple, onChange }: {
  options: string[]; supported: Set<string>; value: string[]; multiple: boolean; onChange: (value: string[]) => void
}) {
  return <div className="flex flex-wrap gap-1">
    {options.map(option => {
      const active = value.includes(option)
      const available = supported.has(option)
      return <Chip key={option} active={active} disabled={!available && !active} title={available ? undefined : 'No stored bars for the chosen instruments'}
        onClick={() => onChange(!multiple ? [option] : active ? value.filter(item => item !== option) : options.filter(item => item === option || value.includes(item)))}>
        {horizonLabel(option)}
      </Chip>
    })}
  </div>
}

/** Suggested horizons and typed ones. Several, or exactly one for a matrix. */
export function HorizonPicker({ value, suggestions, single, onChange }: {
  value: string[] | undefined; suggestions: string[]; single: boolean; onChange: (value: string[] | undefined) => void
}) {
  const [text, setText] = useState('')
  const chosen = value ?? []
  const options = [...suggestions, ...chosen.filter(item => !suggestions.includes(item))]
  const toggle = (horizon: string) => {
    if (single) return onChange([horizon])
    const next = chosen.includes(horizon) ? chosen.filter(item => item !== horizon) : [...chosen, horizon]
    onChange(next.length ? next : undefined)
  }
  const add = () => {
    const horizon = text.trim().toLowerCase()
    if (!validHorizon(horizon)) return
    if (!chosen.includes(horizon)) toggle(horizon)
    setText('')
  }
  return <div className="flex flex-wrap items-center gap-1">
    {single ? null : <Chip active={!value} onClick={() => onChange(undefined)}>Automatic</Chip>}
    {options.map(option => <Chip key={option} active={chosen.includes(option)} onClick={() => toggle(option)}>{horizonLabel(option)}</Chip>)}
    <input className={`${field} w-28`} value={text} aria-label="Other horizon" placeholder="Other: 12h" onChange={event => setText(event.target.value)}
      onKeyDown={event => {
        if (event.key !== 'Enter') return
        event.preventDefault()
        add()
      }} />
    <button type="button" className={button} disabled={!validHorizon(text.trim().toLowerCase())} onClick={add}>Add</button>
  </div>
}

export function BinPicker({ value, onChange }: { value: Bins | undefined; onChange: (value: Bins | undefined) => void }) {
  const [text, setText] = useState(value?.type === 'edges' ? value.edges.join(', ') : '')
  const type = value?.type ?? 'automatic'
  return <div className="flex flex-wrap items-end gap-3">
    <Choice label="Bins" value={type} options={[['automatic', 'Automatic'], ['quantile', 'Equal counts (quantiles)'], ['width', 'Equal widths'], ['edges', 'Own thresholds']]}
      onChange={next => onChange(next === 'automatic' ? undefined
        : next === 'edges' ? { type: 'edges', edges: value?.type === 'edges' ? value.edges : [0] } : { type: next as 'quantile' | 'width', count: 5 })} />
    {value && value.type !== 'edges' ? <NumberField label="Number of bins" value={value.count} integer minimum={2} maximum={20}
      onChange={count => onChange({ ...value, count })} /> : null}
    {value?.type === 'edges' ? <Labelled label="Thresholds, in ascending order">
      <input className={`${field} w-56`} value={text || value.edges.join(', ')} placeholder="-5, 0, 5" onChange={event => {
        setText(event.target.value)
        const bins = parseBins(event.target.value)
        if (bins?.type === 'edges') onChange(bins)
      }} />
    </Labelled> : null}
  </div>
}
