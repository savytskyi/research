import { EnergyPipeline } from './EnergyPipeline'
import { Methodology } from './EnergyExplorer'
import { useState } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { isGie } from '../lib/gie'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from './LoadingState'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { DataFreshness } from './DataFreshness'

function MetricHistory({ series }: { series: EnergySeries }) {
  const { data, loading, error } = useApi(signal => energyApi.history(series.id, signal), [series.id])
  if (loading) return <LoadingState label={`Loading ${series.title}…`} />
  if (error || !data) return <ErrorState message={error || 'History unavailable'} />
  return <EnergyHistoryChart history={data} />
}

function Metrics({ series }: { series: EnergySeries[] }) {
  return <div className="space-y-4">{series.map(s => <MetricHistory key={s.id} series={s} />)}
    {!series.length ? <p className="rounded border border-edge p-5 text-muted">No observations collected for this selection.</p> : null}</div>
}

export function EnergyGas({ catalog, country }: { catalog: EnergyCatalog; country?: string }) {
  const { facility, gasSection } = useParams()
  const navigate = useNavigate()
  const [localTab, setTab] = useState('European Gas Storage')
  const tab = gasSection === 'us-monthly' ? 'U.S. Monthly Gas' : gasSection === 'pipeline-flows' ? 'Pipeline Flows' : localTab
  const [search, setSearch] = useState('')
  const [monthlyId, setMonthlyId] = useState('')
  const monthly = catalog.series.filter(s => s.source === 'EIA' && s.frequency === 'monthly' && s.product === 'natural_gas')
  const monthlySeries = monthly.find(s => s.id === monthlyId) ?? monthly[0]
  const showGie = !['Pipeline Flows', 'U.S. Monthly Gas'].includes(tab)
  const series = catalog.series.filter(isGie)
  const local = country ? series.filter(s => s.country === country) : series
  const facilities = [...new Map(local.filter(s => s.facility).map(s => [s.facility!, s])).values()]
    .sort((a, b) => String(a.metadata.name).localeCompare(String(b.metadata.name)))
  const activeFacility = facility ? facilities.find(s => s.facility === facility) : null
  const health = catalog.source_health?.GIE
  const selected = facility ? local.filter(s => s.facility === facility) : local.filter(s => !s.facility &&
    (country ? s.metadata.level === 'country' : s.metadata.level === 'aggregate') &&
    s.source === (tab === 'LNG' ? 'GIE ALSI' : 'GIE AGSI'))
  const headlines = local.filter(s => !s.facility && (country ? s.metadata.level === 'country' : s.metadata.level === 'aggregate') &&
    ['full', 'gasInStorage', 'injection', 'withdrawal', 'inventory', 'sendOut'].includes(String(s.metadata.gie_field)))
  const countryCodes = new Set([
    ...series.map(s => s.country),
    ...catalog.series.filter(s => s.source === 'ENTSOG').flatMap(s => [
      s.origin_country,
      s.destination_country
    ])
  ])
  return <section className="space-y-5" aria-label="Gas and LNG">
    {showGie ? <>
      <p className="text-xs text-muted">Source: <a
        className="text-accent-text"
        href="https://agsi.gie.eu"
      >GIE AGSI</a> / <a
        className="text-accent-text"
        href="https://alsi.gie.eu"
      >GIE ALSI</a>. Daily gas-day observations. Missing days remain blank.</p>
    {health && health.status !== 'ok' ? <p
        role="status"
        className="rounded border border-amber-500/30 p-3 text-sm text-amber-300"
      >GIE {health.status}: {health.detail} Existing observations may be incomplete or stale.</p> : null}
    {!series.length ? <p className="rounded border border-edge p-4 text-muted">GIE history is not available yet. Configure GIE_API_KEY on the collector and run python sync_all.py to start the historical backfill.</p> : null}
    </> : null}
    {facility ? <>
      <Link
        className="text-accent-text"
        to="/energy/gas-lng"
      >← Gas &amp; LNG</Link>
      <h2 className="text-xl">
        {String(activeFacility?.metadata.name || 'Facility not found')}
      </h2>
      <DataFreshness sources={['gie']} />
      {activeFacility ? <p className="text-xs text-muted">{activeFacility.country} · {String(activeFacility.metadata.operator)} · EIC {String(activeFacility.metadata.code)} · {String(activeFacility.metadata.facility_type)}<br />Operator shares and virtual groups are separate source datasets; they are not summed.</p> : null}
      <Metrics series={selected} />
    </> : <>
      {showGie ? <div className="grid gap-3 md:grid-cols-3">
        {headlines.map(s => <a
          key={s.id}
          href={`#metric-${s.id}`}
          onClick={() => setTab(s.source === 'GIE ALSI' ? 'LNG' : 'European Gas Storage')}
          className="rounded border border-edge bg-panel p-4"
        >
        <span className="text-xs text-muted">{String(s.metadata.definition)}{country ? ` · ${String(s.metadata.name)}` : ' · EU'}</span>
        <strong className="block text-xl">{s.summary?.latest_value?.toLocaleString(undefined, { maximumFractionDigits: 2 }) ?? '—'} {s.unit}</strong>
        <span className="text-xs text-muted">{s.summary?.latest_date || 'No numeric data'} · {s.source}{s.freshness_status === 'stale' ? ' · Stale' : ''}</span>
      </a>)}
      </div> : null}
      <nav
        className="flex flex-wrap gap-2"
        aria-label="Gas and LNG sections"
      >
        {[
          'European Gas Storage',
          'LNG',
          'Pipeline Flows',
          ...(!country ? ['U.S. Monthly Gas'] : []),
          'Countries',
          'Facilities'
        ].map(label => <button
          key={label}
          type="button"
          aria-pressed={tab === label}
          onClick={() => {
            setTab(label)
            if (!country) navigate(label === 'Pipeline Flows' ? '/energy/gas-lng/pipeline-flows'
              : label === 'U.S. Monthly Gas' ? '/energy/gas-lng/us-monthly' : '/energy/gas-lng')
          }}
          className={`rounded px-3 py-2 text-sm ${tab === label ? 'bg-accent/10 text-accent-text' : 'bg-hover text-muted'}`}
        >
          {label}
        </button>)}
      </nav>
      {tab === 'Pipeline Flows' ? <EnergyPipeline
        catalog={catalog}
        country={country}
      /> : tab === 'U.S. Monthly Gas' ? <>
        <DataFreshness sources={['eia_gas_monthly']} />
        {monthlySeries ? <>
          <label className="block text-sm">Series
            <select className="ml-3 rounded border border-edge bg-ink p-2"
              value={monthlySeries.id} onChange={event => setMonthlyId(event.target.value)}>
              {monthly.map(s => <option key={s.id} value={s.id}>{s.title} ({s.source_series_id})</option>)}
            </select>
          </label>
          <MetricHistory key={monthlySeries.id} series={monthlySeries} />
        </> : <p className="text-sm text-muted">No monthly gas observations published yet.</p>}
      </> : tab === 'Countries' ? <div className="grid gap-3 sm:grid-cols-3">
        {catalog.countries.filter(c => countryCodes.has(c.iso2)).map(c => <Link
          className="rounded border border-edge p-3 text-accent-text"
          key={c.iso2}
          to={`/energy/countries/${c.iso2}/gas-lng`}
        >
          {c.display_name}
        </Link>)}
      </div> : tab === 'Facilities' ? <>
        <label className="block text-sm">Find a facility<input
          className="ml-3 rounded border border-edge bg-ink p-2"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="Name, country, operator or EIC"
        /></label>
        <div className="grid gap-3 sm:grid-cols-2">
          {facilities.filter(s => `${s.metadata.name} ${s.country} ${s.metadata.operator} ${s.metadata.code}`.toLowerCase().includes(search.toLowerCase())).map(s => <Link
            key={s.facility}
            to={`/energy/gas-lng/facilities/${s.facility}`}
            className="rounded border border-edge p-3 text-sm text-accent-text"
          >
            {String(s.metadata.name)}
            <span className="block text-xs text-muted">{s.country} · {String(s.metadata.operator)} · {s.source}</span>
          </Link>)}
        </div>
      </> : <>
        {tab === 'LNG' ? <Methodology>
          <p>Inventory and DTMI are shown separately in thousand m³ of liquid LNG and in source-reported GWh. No fixed
            volume-to-energy factor is assumed. Sendout is in GWh/day. Utilization is calculated from same-day
            inventory/DTMI and sendout/DTRS. The official ALSI field library does not provide inflow; it is not inferred from inventory changes.</p>
        </Methodology> : null}
        {selected.map(s => <div id={`metric-${s.id}`} key={s.id}><MetricHistory series={s} /></div>)}
        {!selected.length ? <p className="text-muted">No observations available for this section.</p> : null}
      </>}
    </>}
  </section>
}
