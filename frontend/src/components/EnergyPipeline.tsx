import { useState } from 'react'
import type { EnergyCatalog, EnergySeries } from '../../shared/types/energy'
import { energyApi } from '../lib/energy'
import { useApi } from '../hooks/useApi'
import { EnergyHistoryChart } from './EnergyHistoryChart'
import { LoadingState, ErrorState } from './LoadingState'
import { pipelineSeries, pipelineRelation } from '../lib/entsog'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers'

const number = (value: Reading) => localNumber(value, 1)
type Component = {
  id: string;
  name: string;
  point_key: string;
  operator_id: string;
  direction: string;
  pipeline: string;
  origin_country: string | null;
  destination_country: string;
  operator: { name: string };
  note?: string
}

function History({ series }: { series: EnergySeries }) {
  const { data, loading, error } = useApi(signal => energyApi.history(series.id, signal), [series.id])
  if (loading) return <LoadingState label="Loading ENTSOG gas-day history…" />
  if (error || !data) return <ErrorState message={error || 'ENTSOG history unavailable'} />
  return <EnergyHistoryChart key={series.id} history={data} />
}

export function EnergyPipeline({ catalog, country }: { catalog: EnergyCatalog; country?: string }) {
  const [selected, setSelected] = useState('')
  const [indicator, setIndicator] = useState('Physical Flow')
  const [view, setView] = useState<'corridors' | 'points'>('corridors')
  const flows = pipelineSeries(catalog.series, country, view)
  const active = flows.find(s => s.id === selected) || flows[0]
  const variants = active ? catalog.series.filter(s => s.source === 'ENTSOG' && s.metadata.level === active.metadata.level && s.metadata.entity_id === active.metadata.entity_id) : []
  const history = variants.find(s => s.metadata.indicator === indicator) || active
  const utilization = new Map(catalog.series.filter(s => s.source === 'ENTSOG' && s.metadata.indicator === 'Capacity utilization').map(s => [
    `${s.metadata.level}/${s.metadata.entity_id}`,
    s
  ]))
  const health = catalog.source_health?.ENTSOG
  const components = (active?.metadata.components || []) as Component[]
  const capacity = active && utilization.get(`${active.metadata.level}/${active.metadata.entity_id}`)
  return <section className="space-y-5" aria-label="Pipeline Flows">
    <div>
      <h2 className="text-xl font-semibold">
        {country ? `${country} · Gas imports, exports & LNG grid entries` : 'European Pipeline Flows'}
      </h2>
      <DataFreshness sources={['entsog']} />
      <p className="mt-2 text-xs text-muted">Source: <a
        className="text-accent-text"
        href="https://transparency.entsog.eu/"
      >ENTSOG Transparency Platform</a> · Daily gas-day flows in GWh/d. Monitored points from the official inventory; geographic coverage remains partial.
        This overview is not a European gas balance.</p>
    </div>
    {health && health.status !== 'ok' ? <p
      role="status"
      className="rounded border border-amber-500/30 p-3 text-sm text-amber-300"
    >ENTSOG {health.status}: {health.detail}</p> : null}
    <p className="text-xs text-muted">{country ? 'Imports and exports reflect the configured border direction; LNG grid entries have no inferred origin country. Coverage is limited to the points listed below.' : 'Corridors sum only their explicitly listed reporting points. Missing active components leave the aggregate blank; point membership can change on documented infrastructure dates. Supply-route names do not prove the production origin of gas.'} LNG send-out is regasified gas entering the grid, not cargo arrivals. Border flows can include transit and are not
      domestic consumption. Nominations are schedules, not measured flows.</p>
    {!country ? <div
      className="flex gap-2"
      aria-label="Flow overview scope"
    >
      {([
        'corridors',
        'points'
      ] as const).map(value => <button
        type="button"
        key={value}
        aria-pressed={view === value}
        onClick={() => {
          setView(value)
          setSelected('')
        }}
        className={`rounded px-3 py-2 text-sm ${view === value ? 'bg-accent/10 text-accent-text' : 'bg-hover text-muted'}`}
      >
        {value === 'corridors' ? 'Logical corridors' : 'Individual entry / exit points'}
      </button>)}
    </div> : null}
    {!flows.length ? <p className="rounded border border-edge p-5 text-muted">No ENTSOG flow observations are available{country ? ' for this country' : ''} yet. Coverage appears after synchronization.</p> : <>
      <div className="overflow-x-auto rounded border border-edge"><table className="w-full text-left text-sm">
        <caption className="p-3 text-left text-xs text-muted">Latest source gas day · GWh/d. Select a row to inspect its history and component points.</caption>
        <thead className="bg-panel text-muted">
          <tr>
            {[
              'Corridor / point',
              'Gas day',
              'Current',
              '7D avg',
              '30D avg',
              'YoY',
              'Utilization',
              'Status'
            ].map(label => <th
              className="p-3 whitespace-nowrap"
              key={label}
              scope="col"
            >
              {label}
            </th>)}
          </tr>
        </thead>
        <tbody>{flows.map(s => <tr key={s.id} className={`border-t border-edge ${active?.id === s.id ? 'bg-accent/5' : ''}`}>
          <th
            scope="row"
            className="p-3 font-normal"
          >
            <button
              type="button"
              className="text-left text-accent-text underline-offset-4 hover:underline"
              aria-pressed={s.id === active?.id}
              onClick={() => {
                setSelected(s.id)
                setIndicator('Physical Flow')
              }}
            >
              {String(s.metadata.name)}
            </button>
            {s.metadata.level === 'point' ? <span className="block text-xs text-muted">{country ? `${pipelineRelation(
              s,
              country
            )} · ` : ''}{s.origin_country || 'LNG terminal'} → {s.destination_country} · {((s.metadata.components || []) as Component[])[0]?.direction}</span> : null}
          </th>
          <td className="p-3 whitespace-nowrap">{s.pipeline_summary?.date || '—'}</td>
          <td className="p-3">
            {number(s.pipeline_summary?.current)}
            {s.pipeline_summary?.current == null && s.pipeline_summary?.reported_subtotal != null ? <span className="block text-xs text-amber-300">Partial subtotal: {number(s.pipeline_summary.reported_subtotal)}<br />{s.pipeline_summary.reported_components}/{s.pipeline_summary.component_count} components</span> : null}
            {s.pipeline_summary?.current == null && s.pipeline_summary?.last_complete ? <span className="block min-w-32 text-xs text-muted">Last complete, same scope {number(s.pipeline_summary.last_complete.value)}<br />{s.pipeline_summary.last_complete.date}</span> : null}
          </td>
          <td className="p-3">
            {number(s.pipeline_summary?.average_7d)}
            <span className="block text-xs text-muted">{s.pipeline_summary?.window_7d?.sample_count ?? '—'}/7 days · {number(s.pipeline_summary?.window_7d?.completeness_pct)}%</span>
          </td>
          <td className="p-3">
            {number(s.pipeline_summary?.average_30d)}
            <span className="block text-xs text-muted">{s.pipeline_summary?.window_30d?.sample_count ?? '—'}/30 days · {number(s.pipeline_summary?.window_30d?.completeness_pct)}%</span>
          </td>
          <td className="p-3">{number(s.pipeline_summary?.yoy_pct)}{s.pipeline_summary?.yoy_pct != null ? '%' : ''}</td>
          <td className="p-3">
            {number(utilization.get(`${s.metadata.level}/${s.metadata.entity_id}`)?.pipeline_summary?.current)}
            {utilization.get(`${s.metadata.level}/${s.metadata.entity_id}`)?.pipeline_summary?.current != null ? '%' : ''}
          </td>
          <td className="p-3 text-xs text-muted">
            {s.sync_status !== 'ok' ? 'Refresh failed' : s.freshness_status === 'stale' ? 'Stale' : s.pipeline_summary?.value_status === 'outside_point_validity' ? 'Outside validity' : s.pipeline_summary?.collection_status === 'not_collected' ? 'Not yet collected' : s.pipeline_summary?.value_status === 'source_observation_absent' ? 'Source gap / delay' : s.pipeline_summary?.current == null ? 'Missing / incomplete' : 'Reported'}
          </td>
        </tr>)}</tbody>
      </table></div>
      {active ? <div className="space-y-3 rounded border border-edge bg-panel p-4">
        <h3 className="font-semibold">{String(active.metadata.name)}</h3>
        <p className="text-sm text-muted">
          {String(active.metadata.coverage_note)}
        </p>
        <p className="text-xs text-muted">Reporting coverage: {active.pipeline_summary?.reported_components ?? '—'}/{active.pipeline_summary?.component_count ?? '—'} active components · {number(active.pipeline_summary?.coverage_pct)}%. Averages require every calendar day with unchanged membership; YoY is unavailable across membership changes. Missing reports remain gaps.</p>
        {active.pipeline_summary?.current == null && active.pipeline_summary?.last_complete ? <p className="text-sm text-muted">Last complete physical-flow report with the same scope: {number(active.pipeline_summary.last_complete.value)} GWh/d on {active.pipeline_summary.last_complete.date}. No value is carried forward into the current day.</p> : null}
        <p className="text-sm">Capacity utilization: <strong>
          {number(capacity?.pipeline_summary?.current)}
          {capacity?.pipeline_summary?.current != null ? '%' : ''}
        </strong><span className="ml-2 text-xs text-muted">{capacity?.pipeline_summary?.date} · Uses ENTSOG Firm Technical capacity, a reported technical capacity product that may differ from engineering
          throughput. Requires positive capacity and matching flow/capacity intervals for every component. Unverified
          operator-share capacities are excluded from whole-flow utilization.</span></p>
        <details>
          <summary className="cursor-pointer text-sm text-accent-text">{components.length} explicitly configured component{components.length === 1 ? '' : 's'} · raw identifiers</summary>
          <ul className="mt-3 space-y-2 text-xs text-muted">
            {components.map(p => <li key={p.id}><strong>
              {p.name}
            </strong> · {p.origin_country || 'LNG terminal'} → {p.destination_country} · {p.pipeline}<br />{p.operator.name} · {p.operator_id} / {p.point_key} / {p.direction}{p.note ? <p>
              {p.note}
            </p> : null}</li>)}
          </ul>
        </details>
        <label className="block text-sm">Measurement<select
          className="ml-3 rounded border border-edge bg-ink p-2"
          value={history?.metadata.indicator as string}
          onChange={e => setIndicator(e.target.value)}
        >
          {variants.map(s => <option
            key={s.id}
            value={String(s.metadata.indicator)}
          >
            {String(s.metadata.indicator)}
          </option>)}
        </select></label>
      </div> : null}
      {history ? <History key={history.id} series={history} /> : null}
    </>}
  </section>
}
