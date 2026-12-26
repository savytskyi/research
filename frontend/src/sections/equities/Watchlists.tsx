import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { MultiInstrumentSelector } from '../../components/MultiInstrumentSelector.tsx'
import { tickerKey, type InstrumentChoice } from '../../lib/instrumentSelection.ts'
import { optionsResearch } from '../../lib/optionsResearch.ts'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { columns, EquityTable } from './EquityTable.tsx'
import { button, field, link, panel } from './MarketCharts.tsx'
import { loadMarket } from './marketData.ts'
import { optionTicker } from '../../lib/optionTicker.ts'
import { useEquityPreferences, type EquityWatchlist } from '../../lib/equityPreferences.ts'

const defaultColumns = ['name', 'upcoming_earnings', 'date', 'price', '1D', '1W', '1M', 'market_cap', 'pe', 'dividend_yield', 'iv', 'iv_percentile', 'rv30']

export default function Watchlists() {
  const { data, error, loading } = useApi(loadMarket)
  const settings = useEquityPreferences('watchlists', { lists: [] as EquityWatchlist[], active: '', columns: defaultColumns })
  const { lists, active, columns: visible } = settings.value
  const list = lists.find(item => item.name === active)
  const [name, setName] = useState('')
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [notice, setNotice] = useState('')
  const [instrumentBusy, setInstrumentBusy] = useState(false)
  const [discovered, setDiscovered] = useState<InstrumentChoice[]>([])
  const byId = useMemo(() => new Map(data?.instruments.map(row => [row.id, row])), [data])
  const catalog = [
    ...(data?.instruments ?? []).map(row => ({ ...row, key: row.id })),
    ...discovered.filter(row => !byId.has(row.id))
  ]
  const instruments = list?.instruments ?? []
  const rows = instruments.flatMap(id => byId.get(id) ?? [])
  const selectionLabels = new Map(instruments.flatMap(id => {
    const row = optionTicker(id)
    return row ? [[id, row.symbol] as const] : []
  }))

  function select(next: string) {
    settings.save({ ...settings.value, active: next })
    setEditing(false)
    setDeleting(false)
    setNotice('')
    setName('')
  }
  function saveName() {
    const label = name.trim()
    if (!label) return
    if (lists.some(item => item.name.toLowerCase() === label.toLowerCase() && (!editing || item.name !== active))) {
      setNotice('A watchlist with this name already exists.')
      return
    }
    const next = editing && list ? lists.map(item => item === list ? { ...item, name: label } : item) :
      [...lists, { name: label, instruments: [] }]
    settings.save({ ...settings.value, lists: next, active: label })
    setName('')
    setEditing(false)
    setNotice('')
  }
  function updateInstruments(next: string[]) {
    settings.save({ ...settings.value, lists: lists.map(item => item === list ? { ...item, instruments: next } : item) })
  }

  return <>
    <PageHeader eyebrow="Equities" title="Watchlists"
      subtitle="Track instruments, archived daily closes and selected company metrics. Lists are saved in this browser."
      actions={list && <Link className={link} to={`/equities/earnings?${new URLSearchParams({ watchlist: list.name })}`}>Watchlist earnings</Link>} />
    <div className={`${panel} mb-4 grid gap-4`}>
      <fieldset disabled={instrumentBusy} className="flex flex-wrap items-end gap-3">
        {lists.length > 0 && <label className="grid gap-1 text-xs text-muted">Watchlist
          <select className={field} value={active} onChange={event => select(event.target.value)}>
            <option value="">Select a watchlist</option>
            {lists.map(item => <option key={item.name}>{item.name}</option>)}
          </select>
        </label>}
        <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
          event.preventDefault()
          saveName()
        }}>
          <label className="grid gap-1 text-xs text-muted">{editing ? 'New watchlist name' : 'Watchlist name'}
            <input className={field} value={name} onChange={event => setName(event.target.value)} maxLength={70} />
          </label>
          <button type="submit" className={button} disabled={!name.trim()}>{editing ? 'Save name' : 'Create watchlist'}</button>
          {editing && <button type="button" className={button} onClick={() => {
            setEditing(false)
            setName('')
          }}>Cancel rename</button>}
        </form>
        {list && !editing && <button
          type="button"
          className={button}
          onClick={() => {
            setEditing(true)
            setName(list.name)
            setDeleting(false)
          }}
        >Rename</button>}
        {list && !deleting && <button type="button" className={button} onClick={() => setDeleting(true)}>Delete watchlist</button>}
      </fieldset>
      {list && deleting && <div className="flex flex-wrap items-center gap-3 text-sm text-muted">
        <span>Delete {list.name} and its instruments?</span>
        <button type="button" className={button} disabled={instrumentBusy} onClick={() => {
          const next = lists.filter(item => item !== list)
          settings.save({ ...settings.value, lists: next, active: next[0]?.name ?? '' })
          setDeleting(false)
          setEditing(false)
          setName('')
        }}>Confirm deletion</button>
        <button type="button" className={button} onClick={() => setDeleting(false)}>Cancel</button>
      </div>}
      {notice && <p className="text-sm text-negative" role="alert">{notice}</p>}
      {settings.error && <p className="text-sm text-negative" role="alert">{settings.error}</p>}
      {list && <MultiInstrumentSelector key={active} catalog={catalog} selected={instruments} selectionLabels={selectionLabels}
        disabled={loading || Boolean(error)} onBusyChange={setInstrumentBusy}
        discover={async (symbol, signal, conId) => {
          const result = await optionsResearch.discoverInstrument('watchlist', symbol, signal, conId)
          return { ...result, instruments: result.instruments?.map(row => ({ ...row, key: row.id })) }
        }}
        onAdd={added => {
          setDiscovered(current => [...new Map([...current, ...added].map(row => [row.id, row])).values()])
          const retained = instruments.filter(id => {
            const legacy = optionTicker(id)
            return !legacy || !added.some(row => row.kind === legacy.kind && tickerKey(row.symbol) === tickerKey(legacy.symbol))
          })
          updateInstruments([...new Set([...retained, ...added.map(row => row.id)])])
        }}
        onRemove={ids => updateInstruments(instruments.filter(id => !ids.includes(id)))} />}
      {list && <details className="text-sm text-accent-text">
        <summary className="cursor-pointer">Columns</summary>
        <div className="mt-2 grid gap-2 sm:grid-cols-2 md:grid-cols-4">
          {columns.map(column => <label key={column.id} className="flex items-center gap-2 text-xs text-muted">
            <input type="checkbox" disabled={instrumentBusy} checked={visible.includes(column.id)} onChange={() => {
              settings.save({ ...settings.value, columns: visible.includes(column.id) ?
                visible.filter(id => id !== column.id) : [...visible, column.id] })
            }} />{column.label}
          </label>)}
        </div>
      </details>}
    </div>
    {loading && <LoadingState compact label="Loading instrument prices…" />}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    {data && list && (rows.length ? <EquityTable rows={rows} visible={visible}
      onRemove={instrumentBusy ? undefined : id => updateInstruments(instruments.filter(item => item !== id))} /> :
      instruments.length === 0 && <p className="text-sm text-muted">Add an instrument to start tracking this watchlist.</p>)}
    {data && list && rows.length < instruments.length && <ul className="mt-3 space-y-2 text-sm text-muted">
      {instruments.filter(id => !byId.has(id)).map(id => <li key={id}>{optionTicker(id) ? `${optionTicker(id)?.symbol} · Qualified during options scans` : `${discovered.find(row => row.id === id)?.symbol ?? id} · Market data pending`}
        <button type="button" className={`${button} ml-2`} disabled={instrumentBusy} onClick={() => updateInstruments(instruments.filter(item => item !== id))}>Remove</button>
      </li>)}
    </ul>}
  </>
}
