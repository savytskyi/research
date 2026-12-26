import type { ReactNode } from 'react'
import { button, field } from '../../../components/ResearchControls'
import { horizonLabel, signalName, timeframes, validHorizon, type SignalDefinition } from '../../../lib/quantlabResearch.ts'
import {
  childrenOf, comparisons, conditionFor, crossing, groupOf, isGroup, kindOf, moved, type Condition, type Group, type Node, type Operand,
} from '../../../lib/quantlabStrategies.ts'
import { Choice, Labelled, NumberField, ParameterFields } from '../research/Fields'
import { SignalPicker } from '../research/SignalPicker'

const maxDepth = 3
const compact = `${button} !px-2 !text-xs`

function OtherOperand({ value, signals, onChange }: { value: Operand; signals: SignalDefinition[]; onChange: (value: Operand) => void }) {
  const signal = signals.find(item => item.id === value.signal)
  return <div className="space-y-2 rounded-panel border border-edge/60 p-2">
    <p className="text-xs text-muted">Compared with</p>
    <SignalPicker key={value.signal} signals={signals} value={value.signal} mode="feature" onChange={next => onChange({ signal: next.id, params: {} })} />
    {signal?.parameters.length ? <ParameterFields parameters={signal.parameters} values={value.params ?? {}} onChange={params => onChange({ ...value, params })} /> : null}
  </div>
}

function Validity({ value, required, onChange }: { value: string; required: boolean; onChange: (value: string | undefined) => void }) {
  return <Labelled label="Stays valid for" hint="How long the event counts after it happened, for example 3d or bars:5. Empty: only until the next decision.">
    <input key={value} className={`${field} w-32`} defaultValue={value} placeholder={required ? '3d' : 'bars:5 or 3d'} onBlur={event => {
      const text = event.target.value.trim().toLowerCase()
      if (!text && !required) onChange(undefined)
      else if (validHorizon(text) && !text.startsWith('sessions')) onChange(text)
      else event.target.value = value
    }} />
  </Labelled>
}

function ConditionFields({ value, signals, timeframe, onChange }: {
  value: Condition; signals: SignalDefinition[]; timeframe: string; onChange: (value: Condition) => void
}) {
  const signal = signals.find(item => item.id === value.signal)
  const set = (change: Partial<Condition>) => onChange({ ...value, ...change })
  const { other, value: constant, within, ...base } = value
  const compare = (op: string) => {
    const next = { ...value, op }
    if (!crossing(op)) delete next.within
    onChange(next)
  }
  return <div className="min-w-0 flex-1 space-y-2">
    <SignalPicker key={value.signal} signals={signals} value={value.signal} mode="signal" onChange={next => onChange(conditionFor(next, value.timeframe ?? undefined))} />
    {signal ? <div className="flex flex-wrap items-end gap-3">
      {signal.parameters.length ? <ParameterFields parameters={signal.parameters} values={value.params ?? {}} onChange={params => set({ params })} /> : null}
      {signal.timeframes.length ? <Choice label="Timeframe" value={value.timeframe ?? ''} onChange={next => set({ timeframe: next || undefined })}
        options={[['', `Strategy (${horizonLabel(timeframe)})`], ...timeframes.filter(item => signal.timeframes.includes(item)).map(item => [item, horizonLabel(item)] as [string, string])]} /> : null}
      {signal.kind === 'state' ? <Choice label="Holds when" value={String(value.value ?? true)} options={[['true', 'The state is true'], ['false', 'The state is false']]}
        onChange={next => set({ value: next === 'true' })} /> : null}
      {signal.kind === 'feature' ? <>
        <Choice label="Comparison" value={value.op ?? '<'} options={comparisons} onChange={compare} />
        <Choice label="Against" value={other ? 'signal' : 'value'} options={[['value', 'A number'], ['signal', 'Another signal']]}
          onChange={next => onChange(next === 'signal' ? { ...base, ...(within ? { within } : {}), other: { signal: signal.id, params: {} } }
            : { ...base, ...(within ? { within } : {}), value: signal.output.unit === '0-100' ? 50 : 0 })} />
        {other ? null : <NumberField label={signal.output.unit ? `Value (${signal.output.unit})` : 'Value'} value={Number(constant ?? 0)} onChange={next => set({ value: next })} />}
      </> : null}
      {signal.kind === 'event' || crossing(value.op) ? <Validity value={within ?? ''} required={!signal.timeframes.length} onChange={next => set({ within: next })} /> : null}
    </div> : null}
    {signal && other ? <OtherOperand value={other} signals={signals} onChange={next => set({ other: next })} /> : null}
  </div>
}

function Item({ name, first, last, onMove, onRemove, children }: {
  name: string; first: boolean; last: boolean; onMove: (by: -1 | 1) => void; onRemove: () => void; children: ReactNode
}) {
  return <li className="flex flex-wrap items-start gap-2 rounded-panel border border-edge p-2">
    {children}
    <div className="flex gap-1">
      <button type="button" className={compact} aria-label={`Move ${name} up`} disabled={first} onClick={() => onMove(-1)}>↑</button>
      <button type="button" className={compact} aria-label={`Move ${name} down`} disabled={last} onClick={() => onMove(1)}>↓</button>
      <button type="button" className={compact} aria-label={`Remove ${name}`} onClick={onRemove}>×</button>
    </div>
  </li>
}

/** Conditions joined by AND or OR, with nested groups. Used for entries and exits, and reusable for any other rule. */
export function ConditionBuilder({ label, value, signals, timeframe, onChange, depth = 1 }: {
  label: string; value: Group; signals: SignalDefinition[]; timeframe: string; onChange: (value: Group) => void; depth?: number
}) {
  const kind = kindOf(value)
  const items = childrenOf(value)
  const set = (next: Node[]) => onChange(groupOf(kind, next))
  const replace = (index: number, node: Node) => set(items.map((item, i) => i === index ? node : item))
  const newGroup = () => groupOf(kind === 'all' ? 'any' : 'all', [])
  return <fieldset className="min-w-0 flex-1 space-y-2" aria-label={label}>
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="font-medium text-foreground">{label}</span>
      {items.length > 1 || depth > 1 ? <select className={`${field} !py-1 !text-xs`} aria-label={`${label}: how conditions combine`} value={kind} onChange={event => onChange(groupOf(event.target.value as 'all' | 'any', items))}>
        <option value="all">All must hold (AND)</option>
        <option value="any">Any may hold (OR)</option>
      </select> : null}
    </div>
    {/* Nodes have no identity of their own. Position and signal together remount an editor whose content moved. */}
    {items.length ? <ol className="space-y-2">{items.map((item, i) => {
      const name = isGroup(item) ? `group ${i + 1}` : item.signal ? signalName(item.signal) : `condition ${i + 1}`
      return <Item key={`${i}:${isGroup(item) ? 'group' : item.signal}`} name={name} first={!i} last={i === items.length - 1} onMove={by => set(moved(items, i, by))} onRemove={() => set(items.filter((_, j) => j !== i))}>
        {isGroup(item) ? <ConditionBuilder label={`Group ${i + 1}`} value={item} signals={signals} timeframe={timeframe} depth={depth + 1} onChange={next => replace(i, next)} />
          : <ConditionFields value={item} signals={signals} timeframe={timeframe} onChange={next => replace(i, next)} />}
      </Item>
    })}</ol> : null}
    <div className="flex flex-wrap gap-2">
      <button type="button" className={compact} onClick={() => set([...items, { signal: '' }])}>Add condition</button>
      {depth < maxDepth ? <button type="button" className={compact} onClick={() => set([...items, newGroup()])}>Add group</button> : null}
    </div>
  </fieldset>
}
