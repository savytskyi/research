import { useEffect, useMemo, useRef, useState } from 'react'
import { button, field, link } from './ResearchControls.ts'
import { discoverableTicker, instrumentIndex, tickerKey, tickerList,
  type BrokerListing, type Discovery, type InstrumentChoice } from '../lib/instrumentSelection.ts'

type Pending = { symbol: string; choices: (InstrumentChoice | BrokerListing)[] }
type Props = {
  catalog: InstrumentChoice[]
  selected: string[]
  selectionLabels?: Map<string, string>
  watchlists?: { name: string; symbols: string[] }[]
  onAdd: (rows: InstrumentChoice[]) => void | Promise<void>
  onRemove: (keys: string[]) => void | Promise<void>
  discover?: (symbol: string, signal: AbortSignal, conId?: number) => Promise<Discovery>
  resolveExtra?: (symbol: string) => InstrumentChoice | null
  disabled?: boolean
  onBusyChange?: (busy: boolean) => void
}
const action = `${button} !px-2.5 !py-1 !text-xs`
const input = `${field} min-w-0 !px-2 !py-1 !text-xs`
const details = 'cursor-pointer text-xs font-medium text-accent-text'
const chipLimit = 12

function label(row: InstrumentChoice | BrokerListing) {
  const market = row.venue ?? ('kind' in row ? row.kind : null)
  return [row.symbol, row.name, market].filter(Boolean).join(' · ')
}

export function MultiInstrumentSelector({ catalog, selected, selectionLabels, watchlists, onAdd, onRemove, discover, resolveExtra, disabled, onBusyChange }: Props) {
  const [query, setQuery] = useState('')
  const [pending, setPending] = useState<Pending[]>([])
  const [issues, setIssues] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])
  const index = useMemo(() => instrumentIndex(catalog), [catalog])
  const byKey = useMemo(() => new Map(catalog.map(row => [row.key, row])), [catalog])
  const keys = new Set(selected)
  const terms = query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const shown = terms.length ? catalog.filter(row => !keys.has(row.key) && terms.every(term =>
    `${row.symbol} ${row.name} ${row.key} ${row.venue ?? ''}`.toLowerCase().includes(term))).slice(0, 40) : []
  const locked = busy || disabled

  async function run(task: (signal: AbortSignal) => Promise<void>) {
    if (running.current || disabled) return
    const controller = new AbortController()
    running.current = controller
    setBusy(true)
    onBusyChange?.(true)
    try {
      await task(controller.signal)
    } catch (reason) {
      if (!controller.signal.aborted) {
        setIssues(prev => [...prev, reason instanceof Error ? reason.message : String(reason)])
      }
    } finally {
      running.current = null
      if (!controller.signal.aborted) {
        setBusy(false)
        onBusyChange?.(false)
      }
    }
  }

  async function submit(text = query) {
    if (!text.trim()) return
    await run(async signal => {
      const exact = (symbol: string) => index.get(tickerKey(symbol)) ?? []
      const symbols = tickerList(text, symbol => exact(symbol).length > 0 || Boolean(resolveExtra?.(symbol)))
      const resolved = new Map<string, InstrumentChoice>()
      const unresolved: string[] = []
      const ambiguous: Pending[] = []
      for (const symbol of symbols) {
        if (signal.aborted) return
        try {
          const extra = resolveExtra?.(symbol)
          const local = exact(symbol)
          const result: Discovery = local.length ? { instruments: local } : extra ? { instruments: [extra] } :
            discover && discoverableTicker.test(symbol) ? await discover(symbol, signal) : {}
          const choices = result.choices ?? result.instruments ?? []
          if (result.choices?.length || choices.length > 1) ambiguous.push({ symbol, choices })
          else if (choices.length === 1 && 'key' in choices[0] && !choices[0].unavailable) {
            resolved.set(choices[0].key, choices[0])
          } else unresolved.push(`${symbol} · ${result.instruments?.[0]?.unavailable ?? 'Unsupported or unresolved ticker'}`)
        } catch (reason) {
          unresolved.push(`${symbol} · ${reason instanceof Error ? reason.message : 'Lookup failed'}`)
        }
      }
      if (signal.aborted) return
      setIssues(unresolved)
      setPending(previous => [
        ...previous.filter(item => !symbols.some(symbol => tickerKey(symbol) === tickerKey(item.symbol))),
        ...ambiguous
      ])
      const additions = [...resolved.values()].filter(row => !keys.has(row.key))
      if (additions.length) await onAdd(additions)
      setQuery('')
    })
  }

  function choose(symbol: string, choice: InstrumentChoice | BrokerListing) {
    void run(async signal => {
      let row: InstrumentChoice | undefined
      if ('key' in choice) row = choice
      else if (discover) {
        const result = await discover(symbol, signal, choice.conId)
        if (result.instruments?.length === 1) row = result.instruments[0]
      }
      if (signal.aborted) return
      if (!row || row.unavailable) throw new Error(`${symbol} · ${row?.unavailable ?? 'Could not verify the selected listing'}`)
      if (!keys.has(row.key)) await onAdd([row])
      setPending(previous => previous.filter(item => item.symbol !== symbol))
    })
  }

  const selection = <ul className="flex flex-wrap gap-1.5">
    {selected.map(key => {
      const row = byKey.get(key)
      const symbol = row?.symbol ?? selectionLabels?.get(key) ?? key
      return <li key={key} className="inline-flex max-w-full items-center gap-1 rounded border border-edge px-2 py-0.5 text-xs">
        <span className="break-all font-mono" title={row ? label(row) : key}>{symbol}</span>
        <button type="button" className={`${link} px-1 text-sm disabled:opacity-40`} aria-label={`Remove ${symbol}`}
          disabled={locked} onClick={() => void run(async () => onRemove([key]))}>×</button>
      </li>
    })}
  </ul>

  return <div className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid min-w-0 flex-1 basis-52 gap-1 text-xs text-muted">
        Find instruments
        <textarea className={`${input} w-full resize-y`} rows={1} value={query} disabled={locked} spellCheck={false}
          placeholder="Search or paste tickers" onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.shiftKey) return
            event.preventDefault()
            void submit()
          }} />
      </label>
      <button type="button" className={action} disabled={locked || !query.trim()} onClick={() => void submit()}>Add tickers</button>
    </div>
    {!!watchlists?.length && <label className="grid w-fit max-w-full gap-1 text-xs text-muted">
      Add equity watchlist
      <select className={input} value="" disabled={locked} onChange={event => {
        const list = watchlists.find(item => item.name === event.target.value)
        if (list) void submit(list.symbols.join('\n'))
      }}>
        <option value="">Select a watchlist</option>
        {watchlists.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
      </select>
    </label>}
    {busy && <p className="text-xs text-muted" role="status">Updating instruments…</p>}
    {!!shown.length && <ul aria-label="Matching instruments" className="grid max-h-40 gap-1 overflow-y-auto rounded border border-edge p-1 sm:grid-cols-2">
      {shown.map(row => <li key={row.key} className="min-w-0">
        <button type="button" className={`${link} block w-full break-words px-1 py-0.5 text-left text-xs`}
          disabled={locked || Boolean(row.unavailable)} onClick={() => void run(async () => {
            await onAdd([row])
            setQuery('')
          })}>
          {label(row)}
        </button>
      </li>)}
    </ul>}
    {!!pending.length && <div className="max-h-48 space-y-2 overflow-auto">
      {pending.map(item => <fieldset className="min-w-0 rounded border border-edge px-2 pb-1" key={item.symbol}>
        <legend className="break-all px-1 text-xs text-amber">Choose a listing for {item.symbol}</legend>
        {item.choices.map(choice => <button type="button" className={`${link} block py-1 text-left text-xs`}
          key={'key' in choice ? choice.key : choice.conId} disabled={locked || ('key' in choice && Boolean(choice.unavailable))}
          onClick={() => choose(item.symbol, choice)}>{label(choice)}{'key' in choice && choice.unavailable ? ` · ${choice.unavailable}` : ''}</button>)}
        <button type="button" className={`${link} py-1 text-xs`} disabled={locked}
          onClick={() => setPending(previous => previous.filter(row => row !== item))}>Dismiss</button>
      </fieldset>)}
    </div>}
    {!!issues.length && <div role="status" className="max-h-32 overflow-auto text-xs text-amber">
      <p>Unresolved or unsupported instruments</p>
      <ul className="list-disc break-words pl-4">{issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>
    </div>}
    {!!selected.length && <div className="flex flex-wrap items-start gap-2">
      {selected.length <= chipLimit ? selection : <details className="min-w-0 flex-1">
        <summary className={`${details} py-1`}>{selected.length} instruments selected</summary>
        <div className="mt-1 max-h-48 overflow-auto">{selection}</div>
      </details>}
      <button type="button" className={action} disabled={locked} onClick={() => void run(async () => onRemove(selected))}>Clear all</button>
    </div>}
  </div>
}
