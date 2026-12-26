import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { columnById, columns, EquityTable, sortRows, type Sort } from './EquityTable.tsx'
import { button, field, panel } from './MarketCharts.tsx'
import { loadPositioningMetrics } from './ownershipData.ts'
import { loadMarket } from './marketData.ts'
import { useEquityPreferences } from '../../lib/equityPreferences.ts'

type Range = { id: string; metric: string; min: string; max: string }
type Screen = {
  query: string; sector: string; industry: string; universe: string; ranges: Range[]; visible: string[]; sort: Sort
}
type Preset = { name: string; screen: Screen }
const initial: Screen = { query: '', sector: '', industry: '', universe: '', ranges: [],
  visible: ['name', 'sector', 'upcoming_earnings', 'date', 'price', '1D', '1M', 'market_cap', 'iv', 'iv_rank', 'pe'], sort: { id: 'symbol', ascending: true } }
const numericColumns = columns.filter(column => column.type !== 'text')
const pageSize = 35

export default function Screener() {
  const [params] = useSearchParams()
  const preferences = useEquityPreferences('screens', { visible: initial.visible, presets: [] as Preset[] })
  const [screen, setScreen] = useState<Screen>(() => ({
    ...initial, visible: preferences.value.visible, sector: params.get('sector') ?? '', industry: params.get('industry') ?? ''
  }))
  const [page, setPage] = useState(1)
  const [name, setName] = useState('')
  const [preset, setPreset] = useState('')
  const { data, error, loading } = useApi(loadMarket)
  const needsPositioning = [screen.sort.id, ...screen.visible,
    ...screen.ranges.filter(range => range.min !== '' || range.max !== '').map(range => range.metric)]
    .some(id => columnById.get(id)?.needsPositioning)
  const positioning = useApi(signal => needsPositioning ? loadPositioningMetrics(signal) : Promise.resolve(null),
    [needsPositioning])
  const metrics = positioning.data?.metrics
  const stocks = useMemo(() => data?.instruments.filter(row => row.kind === 'stock')
    .map(row => ({ ...row, positioning: metrics?.[row.id] })) ?? [], [data, metrics])
  const sectors = useMemo(() => [...new Set(stocks.flatMap(row => row.sector ?? []))].sort(), [stocks])
  const industries = useMemo(() => [...new Set(stocks.flatMap(row => !screen.sector || row.sector === screen.sector ?
    row.industry ?? [] : []))].sort(), [stocks, screen.sector])
  const filtered = useMemo(() => {
    const terms = screen.query.trim().toLowerCase().split(/\s+/).filter(Boolean)
    const ranges = screen.ranges.filter(range => range.min !== '' || range.max !== '')
    const matches = stocks.filter(row => {
      if ((screen.universe && !row.sp500) || (screen.sector && row.sector !== screen.sector) ||
          (screen.industry && row.industry !== screen.industry)) return false
      const text = `${row.symbol} ${row.name} ${row.sector ?? ''} ${row.industry ?? ''}`.toLowerCase()
      return terms.every(term => text.includes(term)) && ranges.every(range => {
        const value = columnById.get(range.metric)?.value(row)
        return typeof value === 'number' && (range.min === '' || value >= Number(range.min)) &&
          (range.max === '' || value <= Number(range.max))
      })
    })
    return sortRows(matches, screen.sort)
  }, [screen, stocks])
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const currentPage = Math.min(page, pageCount)
  const rows = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)

  function change(patch: Partial<Screen>) {
    setScreen(current => ({ ...current, ...patch }))
    setPage(1)
    setPreset('')
  }
  function changeRange(id: string, patch: Partial<Range>) {
    change({ ranges: screen.ranges.map(range => range.id === id ? { ...range, ...patch } : range) })
  }
  function toggleColumn(id: string) {
    const visible = screen.visible.includes(id) ? screen.visible.filter(key => key !== id) : [...screen.visible, id]
    preferences.save({ ...preferences.value, visible })
    change({ visible })
  }
  function savePreset() {
    const label = name.trim()
    if (!label) return
    const presets = preferences.value.presets.filter(item => item.name !== label)
    preferences.save({ ...preferences.value, presets: [...presets, { name: label, screen }] })
    setPreset(label)
    setName('')
  }

  return <>
    <PageHeader
      eyebrow="Equities"
      title="Stock screener"
      subtitle="Screen the listed stock catalog using archived closes, SEC fundamentals, insider activity and FINRA short interest. Unavailable metrics appear as dashes and are excluded by numeric filters."
    />
    {needsPositioning && positioning.error && <p className="mb-3 text-xs text-muted">Ownership metrics are temporarily unavailable.</p>}
    <div className={`${panel} mb-4 grid gap-4`}>
      <div className="grid gap-3 md:grid-cols-4">
        <label className="grid gap-1 text-xs text-muted">Search
          <input
            className={field}
            type="search"
            value={screen.query}
            onChange={event => change({ query: event.target.value })}
            placeholder="Symbol or company"
          />
        </label>
        <label className="grid gap-1 text-xs text-muted">Universe
          <select className={field} value={screen.universe} onChange={event => change({ universe: event.target.value })}>
            <option value="">All catalog stocks</option><option value="sp500">S&amp;P 500 proxy (IVV holdings)</option>
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">Sector
          <select className={field} value={screen.sector} onChange={event => change({ sector: event.target.value, industry: '' })}>
            <option value="">All sectors</option>{sectors.map(value => <option key={value}>{value}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">Industry (SEC SIC)
          <select className={`${field} min-w-0 w-full`} value={screen.industry} onChange={event => change({ industry: event.target.value })}>
            <option value="">All industries</option>{industries.map(value => <option key={value}>{value}</option>)}
          </select>
        </label>
      </div>
      {screen.ranges.map((range, index) => <div key={range.id} className="flex flex-wrap items-end gap-2">
        <label className="grid gap-1 text-xs text-muted">Metric {index + 1}
          <select className={field} value={range.metric} onChange={event => changeRange(range.id, { metric: event.target.value })}>
            {numericColumns.map(column => <option key={column.id} value={column.id}>{column.label}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">Minimum
          <input
            className={`${field} w-36`}
            type="number"
            step="any"
            value={range.min}
            onChange={event => changeRange(
              range.id,
              { min: event.target.value }
            )}
          />
        </label>
        <label className="grid gap-1 text-xs text-muted">Maximum
          <input
            className={`${field} w-36`}
            type="number"
            step="any"
            value={range.max}
            onChange={event => changeRange(
              range.id,
              { max: event.target.value }
            )}
          />
        </label>
        <button type="button" className={button} aria-label={`Remove metric filter ${index + 1}`}
          onClick={() => change({ ranges: screen.ranges.filter(item => item.id !== range.id) })}>Remove</button>
      </div>)}
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={button} onClick={() => change({ ranges: [
            ...screen.ranges,
          {
              id: String(screen.ranges.length ? Math.max(...screen.ranges.map(range => Number(range.id))) + 1 : 0),
              metric: 'price',
              min: '',
              max: ''
            }
          ] })}>Add metric filter</button>
        <button type="button" className={button} onClick={() => change({ ...initial, visible: screen.visible })}>Clear filters</button>
      </div>
      <details className="text-sm text-accent-text">
        <summary className="cursor-pointer">Columns</summary>
        <div className="mt-2 grid gap-2 sm:grid-cols-2 md:grid-cols-4">
          {columns.map(column => <label key={column.id} className="flex items-center gap-2 text-xs text-muted">
            <input type="checkbox" checked={screen.visible.includes(column.id)} onChange={() => toggleColumn(column.id)} />{column.label}
          </label>)}
        </div>
      </details>
      <div className="flex flex-wrap items-end gap-3 border-t border-edge pt-3">
        <label className="grid gap-1 text-xs text-muted">Saved screens
          <select className={field} value={preset} onChange={event => {
            const selected = preferences.value.presets.find(item => item.name === event.target.value)
            if (selected) {
              change(selected.screen)
              preferences.save({ ...preferences.value, visible: selected.screen.visible })
            }
            setPreset(event.target.value)
          }}>
            <option value="">Select a saved screen</option>
            {preferences.value.presets.map(item => <option key={item.name}>{item.name}</option>)}
          </select>
        </label>
        <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
          event.preventDefault()
          savePreset()
        }}>
          <label className="grid gap-1 text-xs text-muted">Screen name
            <input className={field} value={name} onChange={event => setName(event.target.value)} maxLength={70} />
          </label>
          <button type="submit" className={button} disabled={!name.trim()}>Save screen</button>
        </form>
        {preset && <button type="button" className={button} onClick={() => {
          preferences.save({ ...preferences.value, presets: preferences.value.presets.filter(item => item.name !== preset) })
          setPreset('')
        }}>Delete saved screen</button>}
        <span className="text-xs text-muted">Saved in this browser</span>
      </div>
      {preferences.error && <p className="text-sm text-negative" role="alert">{preferences.error}</p>}
    </div>
    {loading && <LoadingState compact label="Loading stock screener…" />}
    {error && <p className="text-sm text-negative" role="alert">{error}</p>}
    {data && <>
      <div className="mb-3 flex flex-wrap items-center gap-3 text-xs text-muted">
        <span aria-live="polite">{filtered.length} of {stocks.length} stocks · Page {currentPage} of {pageCount}</span>
        {pageCount > 1 && <>
          <button type="button" className={button} disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}>Previous</button>
          <button type="button" className={button} disabled={currentPage >= pageCount} onClick={() => setPage(currentPage + 1)}>Next</button>
        </>}
      </div>
      {rows.length ? <EquityTable
        rows={rows}
        visible={screen.visible}
        sort={screen.sort}
        onSort={id => change({ sort: {
            id,
            ascending: screen.sort.id === id ? !screen.sort.ascending : id === 'symbol' || columnById.get(id)?.type === 'text'
          } })}
      /> :
        <p className="text-sm text-muted" role="status">No stocks match these filters.</p>}
    </>}
  </>
}
