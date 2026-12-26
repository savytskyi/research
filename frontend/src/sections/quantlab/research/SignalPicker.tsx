import { useId, useState } from 'react'
import { button, field } from '../../../components/ResearchControls'
import { signalName, words, type Mode, type SignalDefinition } from '../../../lib/quantlabResearch.ts'

const kinds = { event: 'Event', state: 'State', feature: 'Number' }

export function matchesSignal(signal: SignalDefinition, query: string) {
  const text = `${signal.id} ${signalName(signal.id)} ${signal.category} ${signal.description}`.toLowerCase()
  return query.toLowerCase().split(/\s+/).every(term => text.includes(term))
}

/** A searchable list grouped by category. Numeric feature research offers numbers only. */
export function SignalPicker({ signals, value, mode, onChange }: {
  signals: SignalDefinition[]; value: string; mode: Mode; onChange: (signal: SignalDefinition) => void
}) {
  const [open, setOpen] = useState(!value)
  const [query, setQuery] = useState('')
  const listId = useId()
  const selected = signals.find(signal => signal.id === value)
  const shown = signals.filter(signal => (mode !== 'feature' || signal.kind === 'feature') && matchesSignal(signal, query))
  const categories = [...new Set(shown.map(signal => signal.category))]
  if (selected && !open) return <div className="flex flex-wrap items-center gap-2">
    <button type="button" className={button} aria-expanded={false} onClick={() => setOpen(true)}>
      {signalName(selected.id)} <span className="text-muted">· {kinds[selected.kind]} · change</span>
    </button>
    <span className="min-w-0 flex-1 basis-60 text-xs text-muted">{selected.description}</span>
  </div>
  return <div className="space-y-2">
    <div className="flex gap-2">
      <input type="search" className={`${field} min-w-0 flex-1`} value={query} placeholder="Search signals, for example MACD or inventory"
        aria-label="Search signals" aria-controls={listId} onChange={event => setQuery(event.target.value)} />
      {selected ? <button type="button" className={button} onClick={() => setOpen(false)}>Keep {signalName(selected.id)}</button> : null}
    </div>
    <div id={listId} className="max-h-64 space-y-2 overflow-y-auto rounded-panel border border-edge p-2">
      {categories.map(category => <div key={category}>
        <p className="px-1 text-label font-medium text-muted">{words(category)}</p>
        <ul className="grid sm:grid-cols-2">
          {shown.filter(signal => signal.category === category).map(signal => <li key={signal.id}>
            <button type="button" aria-pressed={signal.id === value} title={signal.description}
              className="w-full rounded px-1 py-1 text-left text-xs text-foreground hover:bg-hover aria-pressed:text-accent-text"
              onClick={() => {
                onChange(signal)
                setOpen(false)
                setQuery('')
              }}>
              {signalName(signal.id)} <span className="text-muted">· {kinds[signal.kind]}{signal.owner === 'core' ? '' : ` · ${signal.owner}`}</span>
            </button>
          </li>)}
        </ul>
      </div>)}
      {!shown.length ? <p className="text-xs text-muted">No {mode === 'feature' ? 'numeric feature' : 'signal'} matches this search.</p> : null}
    </div>
  </div>
}
