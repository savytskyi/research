import { useState } from 'react'
import { Methodology } from './EnergyExplorer'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { energyApi } from '../lib/energy'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import type { Inventories } from '../../shared/types/inventories'
import { DataFreshness } from './DataFreshness'
import { fetchJson } from '../lib/http.ts'
import { localNumber } from '../lib/numbers.ts'


function InventoryHistory({ id }: { id: string }) {
  const { data, loading, error } = useApi(signal => energyApi.history(id, signal), [id])
  if (loading) return <p className="text-xs text-muted">Loading inventory history…</p>
  if (error || !data) return <p className="text-xs text-amber-300">{error || 'History unavailable'}</p>
  return <EnergyHistoryChart key={id} history={data} />
}

export function RegionalInventories({ country }: { country?: string }) {
  const [region, setRegion] = useState('North America')
  const [product, setProduct] = useState('')
  const [source, setSource] = useState('')
  const [frequency, setFrequency] = useState('')
  const [measure, setMeasure] = useState('')
  const [holder, setHolder] = useState('')
  const [selected, setSelected] = useState('')
  const [page, setPage] = useState(0)
  const { data, loading, error } = useApi(async signal => {
    return fetchJson<Inventories>(
      `/api/energy/inventories?${country ? `country=${encodeURIComponent(country)}` : `region=${encodeURIComponent(region)}`}`,
      { signal, failure: 'Inventory views unavailable' }
    )
  }, [country, region])
  if (loading) return <p className="text-xs text-muted">Loading regional inventory coverage…</p>
  if (!data || error) return <p className="text-xs text-amber-300">{error || 'Inventory views unavailable'}</p>
  const membership = new Set(data.regions.find(r => r.name === region)?.series_ids || [])
  const regional = data.series.filter(s => s.metric === 'stocks' && (country || membership.has(s.id)))
  const rows = regional.filter(s => (!product || s.product === product) && (!source || s.source === source) && (!frequency || s.frequency === frequency) && (!measure || s.measure === measure) && (!holder || s.ownership === holder))
    .sort((a, b) => (a.country || '').localeCompare(b.country || '') || a.title.localeCompare(b.title) || a.source.localeCompare(b.source))
  const pages = Math.max(1, Math.ceil(rows.length / 40))
  const currentPage = Math.min(page, pages - 1)
  const active = rows.find(s => s.id === selected)
  const reset = () => {
    setPage(0)
    setSelected('')
  }
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4">
    <h2 className="font-semibold">{country ? 'Country inventory coverage' : 'Regional inventory coverage'}</h2>
    <DataFreshness catalog={[...new Set(rows.map(s => s.source))]} />
    <Methodology>
      <p>Reported stock levels and cover. Each row retains its own date, frequency, product, unit and stock definition. Changes
        compare consecutive levels within that series. Source-reported stock-change flows remain separate in the
        country historical selector. No regional or global inventory total is calculated.</p>
    </Methodology>
    <div className="flex flex-wrap gap-3 text-xs">
      {!country ? <label>Region <select
        className="rounded border border-edge bg-ink p-2"
        value={region}
        onChange={e => {
          setRegion(e.target.value)
          setProduct('')
          setSource('')
          setFrequency('')
          setMeasure('')
          setHolder('')
          reset()
        }}
      >
        {data.regions.map(r => <option key={r.name}>
          {r.name}
        </option>)}
      </select></label> : null}
      <label>Product <select
        className="rounded border border-edge bg-ink p-2"
        value={product}
        onChange={e => {
          setProduct(e.target.value)
          reset()
        }}
      >
        <option value="">All reported categories</option>
        {[...new Set(regional.map(s => s.product))].sort().map(p => <option
          key={p}
          value={p}
        >
          {p.replaceAll(
            '_',
            ' '
          )}
        </option>)}
      </select></label>
      <label>Source <select
        className="rounded border border-edge bg-ink p-2"
        value={source}
        onChange={e => {
          setSource(e.target.value)
          reset()
        }}
      >
        <option value="">All collecting sources</option>
        {[...new Set(regional.map(s => s.source))].sort().map(s => <option key={s}>
          {s}
        </option>)}
      </select></label>
      <label>Frequency <select
        className="rounded border border-edge bg-ink p-2"
        value={frequency}
        onChange={e => {
          setFrequency(e.target.value)
          reset()
        }}
      >
        <option value="">Separate weekly and monthly rows</option>
        {[...new Set(regional.map(s => s.frequency))].sort().map(f => <option key={f}>
          {f}
        </option>)}
      </select></label>
      <label>Measure <select
        className="rounded border border-edge bg-ink p-2"
        value={measure}
        onChange={e => {
          setMeasure(e.target.value)
          reset()
        }}
      >
        <option value="">All separately reported measures</option>
        {[...new Set(regional.map(s => s.measure))].sort().map(m => <option key={m}>
          {m}
        </option>)}
      </select></label>
      <label>Holder <select
        className="rounded border border-edge bg-ink p-2"
        value={holder}
        onChange={e => {
          setHolder(e.target.value)
          reset()
        }}
      >
        <option value="">All reported holder scopes</option>
        {[...new Set(regional.map(s => s.ownership))].sort().map(h => <option key={h}>
          {h}
        </option>)}
      </select></label>
    </div>
    <p className="text-xs text-muted">Countries with numeric history in this selection: {[...new Set(rows.map(s => s.country).filter(Boolean))].sort().join(', ') || 'None'}. This does not establish current reporting completeness.</p>
    {!country && region === 'Singapore' ? <p className="text-xs text-amber-300">Enterprise Singapore weekly terminal stocks are not collected. Any JODI rows below are separate country-reported monthly definitions.</p> : null}
    {!country && region === 'Fujairah / Middle East' ? <p className="text-xs text-amber-300">Fujairah weekly terminal stocks are not collected. Other country histories below do not represent Fujairah or complete Middle East inventories.</p> : null}
    {rows.length ? <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <caption className="text-left mb-2">{rows.length} separate series · click a stock definition for history</caption>
        <thead>
          <tr>
            {[
              'Country / source',
              'Stock definition / ownership',
              'Period / frequency',
              'Latest',
              'Consecutive-period change',
              '5Y seasonal deviation',
              'Prior 5Y percentile'
            ].map(h => <th
              key={h}
              className="p-2"
            >
              {h}
            </th>)}
          </tr>
        </thead>
        <tbody>
          {rows.slice(
            currentPage * 40,
            (currentPage + 1) * 40
          ).map(s => <tr
            key={s.id}
            className="border-t border-edge align-top"
          >
      <td className="p-2">
              <Link
                className="text-accent-text"
                to={`/energy/countries/${s.country}/inventories`}
              >
                {s.country}
              </Link>
              <span className="block">
                {s.source}
              </span>
              {s.acquisition === 'browser_download_import' ? <span className="block text-amber-300">Official workbook import · unattended refresh unverified</span> : null}
              <span className="block text-muted">Refresh: {s.sync_status} · last input sync {s.last_upstream_success_at?.slice(
                0,
                10
              ) || 'unknown'}</span>
            </td>
      <td className="p-2">
              <button
                className="text-accent-text text-left underline"
                onClick={() => setSelected(s.id)}
              >
                {s.title}
              </button>
              <span className="block text-muted">{s.scope} · {s.ownership} · {s.measure}</span>
            </td>
      <td className="p-2">
              {s.summary?.latest_date}
              <span className="block text-muted">{s.frequency} · {s.freshness_status}</span>
              <span className="block text-muted">History since {s.first_numeric_date || s.first_date} · {s.numeric_observations ?? s.observations} numeric reports</span>
            </td>
      <td className="p-2">{localNumber(s.summary?.latest_value)} {s.unit}</td>
      <td className="p-2">{localNumber(s.summary?.previous_change)} {s.unit}<span className="block text-muted">{s.frequency === 'weekly' ? 'WoW' : 'MoM'} · {localNumber(s.summary?.previous_pct)}%</span></td>
      <td className="p-2">{localNumber(s.summary?.seasonal_difference)} {s.unit}<span className="block text-muted">{s.summary?.seasonal_years || 0}/5 matching prior periods</span></td>
      <td className="p-2">{localNumber(s.summary?.percentile_5y)}{s.summary?.percentile_5y != null ? '%' : ''}</td>
    </tr>)}
        </tbody>
      </table>
      <div className="mt-3 flex gap-4">
        <button
          disabled={currentPage === 0}
          onClick={() => setPage(currentPage - 1)}
        >Previous</button>
        <span>Page {currentPage + 1}/{pages}</span>
        <button
          disabled={currentPage + 1 === pages}
          onClick={() => setPage(currentPage + 1)}
        >Next</button>
      </div>
    </div> : <p className="text-sm text-muted">No collected numeric inventory history for this selection.</p>}
    {active ? <><p className="text-xs text-muted">{active.definition}</p><InventoryHistory key={active.id} id={active.id} /></> : null}
    <details className="text-xs text-muted">
      <summary>Definitions, permissions and remaining source gaps</summary>
      <p className="mt-2">
        {data.methodology}
      </p>
      <p className="mt-2">Physical stocks use native published units. Product-equivalent volumes remain separate. Each reported cover series
        retains its source denominator; changes in days are changes in cover, not physical inventory movements. No
        unsupported stock/demand ratios are calculated.</p>
      <ul className="mt-2 space-y-3">
        {data.source_terms.map(a => <li key={a.source}>{a.source}: {a.reason} <a
          className="text-accent-text underline"
          href={a.terms}
        >Terms</a></li>)}
        {data.access.map(a => <li key={a.source}><a
          className="text-accent-text"
          href={a.url}
        >
          {a.source}
        </a> · {a.collecting ? 'collecting' : 'not collecting'} · reviewed {a.checked}. {a.reason} {a.history} <a
          className="text-accent-text underline"
          href={a.terms}
        >Terms</a></li>)}
      </ul>
    </details>
  </section>
}
