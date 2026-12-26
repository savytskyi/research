import { Fragment, useDeferredValue, useState } from 'react'
import { compareTableValues } from '../../lib/tableSort.ts'
import { Link, useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState } from '../../components/LoadingState.tsx'
import { RouteRedirect } from '../../components/RouteRedirect.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { field, link } from '../../components/ResearchControls.ts'
import { useApi } from '../../hooks/useApi.ts'
import { readEquityPreference, type EquityWatchlist } from '../../lib/equityPreferences.ts'
import { classes, methodName, numberText, optionsResearch, percent, providerName, rankingWindow, volPoints, type VolatilityRow } from '../../lib/optionsResearch.ts'

type Cell = string | number | null | undefined
type Sort = { id: string; ascending: boolean }
const label = (row: VolatilityRow) => classes[row.kind] ?? row.kind
const freshness = (row: VolatilityRow) => row.collection_status === 'retired' ? 'Retired'
  : row.collection_status === 'disabled' ? 'Disabled'
  : row.collection?.status === 'unavailable' ? 'Unavailable'
    : !row.summary?.last ? 'Missing' : row.summary.last === row.expected ? 'Current' : 'Stale'
const iv30 = (row: VolatilityRow) => row.summary?.series.tenor_days === 30 ? row.summary.iv : null
const otherIv = (row: VolatilityRow) => row.summary?.series.tenor_days == null ? row.summary?.iv : null
const alternateIndexIv = (row: VolatilityRow) =>
  row.summary?.series.kind === 'volatility_index' && row.summary.series.tenor_days !== 30 ? row.summary.iv : null
function ranking(row: VolatilityRow, key: 'rank' | 'percentile') {
  const full = row.summary?.[key]
  const short = row.summary?.shorter_ranking
  return full != null ? numberText(full, 1, '%') : short?.[key] != null
    ? `${numberText(short[key], 1, '%')} · ${rankingWindow(short)}` : '—'
}
const columns: { id: string; label: string; title?: string; text?: boolean; value: (row: VolatilityRow) => Cell;
  cell?: (row: VolatilityRow) => string }[] = [
  { id: 'asset', label: 'Asset class', text: true, value: label },
  { id: 'iv', label: 'IV30', title: '30-calendar-day IV or published volatility index', value: iv30, cell: row => percent(iv30(row)) },
  { id: 'broker', label: 'Broker IV', title: 'Broker underlying IV with unspecified tenor', value: otherIv, cell: row => percent(otherIv(row)) },
  { id: 'index-iv', label: 'Other index IV', title: 'Published volatility index at its stated tenor',
    value: alternateIndexIv, cell: row => alternateIndexIv(row) == null ? '—' :
      `${percent(alternateIndexIv(row))} · ${row.summary?.series.tenor_days}D` },
  { id: 'rank', label: 'IV rank', value: row => row.summary?.rank ?? row.summary?.shorter_ranking?.rank, cell: row => ranking(row, 'rank') },
  { id: 'percentile', label: 'IV %ile', value: row => row.summary?.percentile ?? row.summary?.shorter_ranking?.percentile, cell: row => ranking(row, 'percentile') },
  { id: 'rv', label: 'RV30', value: row => row.realized?.value, cell: row => percent(row.realized?.value) },
  { id: 'ratio', label: 'IV/RV', value: row => row.summary?.iv_rv_ratio, cell: row => numberText(row.summary?.iv_rv_ratio, 2, '×') },
  { id: 'spread', label: 'IV − RV', value: row => row.summary?.iv_minus_rv, cell: row => volPoints(row.summary?.iv_minus_rv) },
  { id: 'high', label: 'IV high', value: row => row.summary?.high, cell: row => percent(row.summary?.high) },
  { id: 'low', label: 'IV low', value: row => row.summary?.low, cell: row => percent(row.summary?.low) },
  { id: 'change', label: 'IV 1D', title: 'Change from the preceding eligible session', value: row => row.summary?.change, cell: row => volPoints(row.summary?.change) },
  { id: 'freshness', label: 'Freshness', text: true, value: freshness },
  { id: 'source', label: 'Provider / method', text: true, value: row => row.summary && `${providerName(row.summary.series.provider)} · ${methodName(row.summary.series.method)}` }
]

function Select({ label, value, onChange, options }: {
  label: string; value: string; onChange: (value: string) => void; options: [string, string][]
}) {
  return <label className="grid gap-1 text-xs text-muted">{label}
    <select className={field} value={value} onChange={event => onChange(event.target.value)}>
      {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
  </label>
}

function VolatilityTable({ rows, grouped, filters, sort, setSort }: {
  rows: VolatilityRow[]; grouped: boolean; filters: URLSearchParams; sort: Sort; setSort: (sort: Sort) => void
}) {
  const reader = columns.find(column => column.id === sort.id)?.value ?? ((row: VolatilityRow) => row.symbol)
  const sorted = [...rows].sort((a, b) => {
    const group = grouped ? label(a).localeCompare(label(b)) : 0
    if (group) return group
    return compareTableValues(reader(a), reader(b), sort.ascending) || a.symbol.localeCompare(b.symbol)
  })
  const groups = grouped
    ? [...new Set(sorted.map(label))].map(name => ({ name, rows: sorted.filter(row => label(row) === name) }))
    : [{ name: '', rows: sorted }]
  const header = (id: string, text: string, name: string, title?: string) =>
    <th scope="col" key={id} className={name} title={title}
      aria-sort={sort.id === id ? sort.ascending ? 'ascending' : 'descending' : undefined}>
      <button type="button" className="hover:text-accent-text" onClick={() => setSort({
        id, ascending: sort.id === id ? !sort.ascending : id === 'symbol' || Boolean(columns.find(column => column.id === id)?.text)
      })}>{text}{sort.id === id && (sort.ascending ? ' ↑' : ' ↓')}</button>
    </th>

  return <div className="min-w-0 overflow-x-auto rounded-xl border border-edge bg-panel" role="region" aria-label="Volatility table" tabIndex={0}>
    <table className="w-full whitespace-nowrap text-left text-xs">
      <thead className="border-b border-edge text-muted"><tr>
        {header('symbol', 'Instrument', 'sticky left-0 z-10 bg-panel px-3 py-2')}
        {columns.map(column => header(column.id, column.label, `px-2 py-2 ${column.text ? '' : 'text-right'}`, column.title))}
      </tr></thead>
      {groups.map(group => <tbody key={group.name}>
        {group.name && <tr className="border-y border-edge bg-ink"><th scope="rowgroup" colSpan={columns.length + 1}
          className="px-3 py-1.5 text-left text-muted">{group.name} · {group.rows.length}</th></tr>}
        {group.rows.map(row => <tr key={row.key} className="border-b border-edge last:border-0 hover:bg-hover">
          <th scope="row" className="sticky left-0 z-10 min-w-36 max-w-48 bg-panel px-3 py-1.5 font-normal">
            <Link className={`font-mono font-semibold ${link}`} to={{
              pathname: `/options/volatility/${encodeURIComponent(row.key)}`, search: filters.toString()
            }}>{row.symbol}</Link>
            <span className="block truncate text-[11px] text-muted" title={row.name}>{row.name}</span>
          </th>
          {columns.map(column => {
            const value = column.value(row)
            const detail = column.id === 'freshness'
              ? row.collection_status ? row.summary?.last ?? undefined : `${row.summary?.last ?? 'No print'} · expected ${row.expected}`
              : column.id === 'rv' ? row.realized?.series ? `${methodName(row.realized.series.method)} · ${row.realized.end}` : row.realized?.end ?? undefined
              : undefined
            return <td key={column.id} title={detail} className={`px-2 py-1.5 ${column.text ? 'text-muted' : 'text-right font-mono'}`}>
              {column.id === 'freshness' ? <>
                <span className={value === 'Stale' ? 'text-amber' : 'text-muted'}>{value}</span>
                {row.summary?.last && <span className="block text-[10px]">{row.summary.last}</span>}
              </> : column.cell?.(row) ?? value ?? '—'}
            </td>
          })}
        </tr>)}
      </tbody>)}
    </table>
  </div>
}

export default function Volatility() {
  const [params, setParams] = useSearchParams()
  const [sort, setSort] = useState<Sort>({ id: 'symbol', ascending: true })
  const lookback = params.get('lookback') ?? '1Y'
  const asset = params.get('asset') ?? ''
  const watch = params.get('watch') ?? ''
  const provider = params.get('provider') ?? ''
  const status = params.get('status') ?? ''
  const query = params.get('q') ?? ''
  const search = useDeferredValue(query.trim().length >= 2 ? query : '')
  const grouped = params.get('group') === 'asset'
  const [lists] = useState(() => readEquityPreference('watchlists', { lists: [] as EquityWatchlist[] }).lists)
  const [attempt, setAttempt] = useState(0)
  const { data, error, loading } = useApi(signal => optionsResearch.monitor(lookback, signal, search), [lookback, search], { refreshKey: attempt })
  const rows = data?.rows ?? []
  const list = lists.find(item => item.name === watch)
  const filtered = rows.filter(row => (!asset || asset === row.kind) &&
    (!list || list.instruments.includes(row.id) && ['stock', 'etf', 'index'].includes(row.kind)) &&
    (!provider || provider === row.summary?.series.provider) && (!status || status === freshness(row)) &&
    query.trim().toLowerCase().split(/\s+/).every(term => `${row.symbol} ${row.name}`.toLowerCase().includes(term)))
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true, preventScrollReset: true })
  }
  const providers = [...new Set(rows.flatMap(row => row.summary?.series.provider ?? []))].sort()

  return <div className="space-y-4">
    <PageHeader eyebrow="Options" title="Volatility" sources={['historical_volatility']}
      subtitle="Daily implied and realized volatility across listed equities, indices, futures and crypto."
      actions={<div className="flex flex-wrap gap-4 text-sm">
        <Link className={link} to="/quantlab?study=cl_options">CL options studies</Link>
        <Link className={link} to="/settings/volatility-collection">Manage daily collection</Link>
      </div>} />
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid gap-1 text-xs text-muted">Instrument
        <input type="search" className={field} placeholder="Symbol or name" value={query} onChange={event => set('q', event.target.value)} />
      </label>
      <Select label="Lookback" value={lookback} onChange={value => set('lookback', value)}
        options={(data?.lookbacks ?? ['1M', '3M', '6M', '1Y', '3Y', '5Y']).map(period => [period, period])} />
      <Select label="Asset class" value={asset} onChange={value => set('asset', value)} options={[[ '', 'All classes' ], ...Object.entries(classes)]} />
      <Select label="Watchlist" value={list?.name ?? ''} onChange={value => set('watch', value)}
        options={[[ '', 'Daily collection' ], ...lists.map((item): [string, string] => [item.name, item.name])]} />
      {providers.length > 0 && <Select label="Provider" value={provider} onChange={value => set('provider', value)}
        options={[[ '', 'All providers' ], ...providers.map((item): [string, string] => [item, providerName(item)])]} />}
      <Select label="Freshness" value={status} onChange={value => set('status', value)}
        options={[[ '', 'All statuses' ], ...['Current', 'Stale', 'Missing', 'Unavailable', 'Disabled', 'Retired'].map((value): [string, string] => [value, value])]} />
      <label className="flex items-center gap-2 py-2 text-xs text-muted">
        <input type="checkbox" checked={grouped} onChange={event => set('group', event.target.checked ? 'asset' : '')} />
        Group by asset class
      </label>
    </div>
    {loading && <LoadingState compact label="Loading volatility…" />}
    {error && <ErrorState message={error} context="Volatility monitor" retry={() => setAttempt(n => n + 1)} />}
    {!loading && !error && data && <Fragment>
      <p className="text-xs text-muted">{filtered.length} of {rows.length} instruments · {data.lookback} lookback</p>
      {filtered.length
        ? <VolatilityTable rows={filtered} grouped={grouped} filters={params} sort={sort} setSort={setSort} />
        : <p className="text-sm text-muted">No instruments match these filters.</p>}
      <p className="text-xs text-muted">Rank and percentile use complete windows. Shorter windows are labeled next to the values. High and low use observed daily closes.
        RV30 uses annualized volatility over 30 sessions where comparable prices are available. Broker IV has an unspecified tenor.</p>
    </Fragment>}
  </div>
}

export function OptionsLanding() {
  return <RouteRedirect to="/options/volatility" />
}
