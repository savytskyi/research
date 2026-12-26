import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { shippingChart, shippingGroups, shippingHistory, shippingMetrics } from '../lib/shipping'
import type { ShippingPoint } from '../../shared/types/shipping'
import { LoadingState, ErrorState } from './LoadingState'
import { PhysicalPanel, PhysicalChart } from './PhysicalEvidence'
import { TimeSeriesChart } from './TimeSeriesChart'
import { RussianSeaborne } from './RussianSeaborne'

function TankerChart({ rows, title, unit, mode, range }: {
  rows: ShippingPoint[]; title: string; unit: string; mode: string; range: number
}) {
  const all = useMemo(() => shippingChart(rows), [rows])
  const last = all.at(-1)
  const cutoff = last && range ? Date.parse(last.date) - (range - 1) * 86_400_000 : -Infinity
  const visible = all.filter(point => Date.parse(point.date) >= cutoff)
  const numeric = visible.some(point => typeof point.yoy === 'number')
  return <div className="space-y-3">
    <h3 className="font-medium">{title}</h3>
    <p className="text-xs text-muted">{rows[0].dataset} · {rows[0].methodology_id} · Geography {rows[0].region_sha256.slice(
      0,
      12
    )} · Stored {all[0]?.date} to {last?.date} · Latest retrieval {rows.map(row => row.retrieved_at).sort().at(-1)}</p>
    {rows[0].metric === 'daily_tanker_count' && rows.every(row => row.value == null) ? <p className="text-sm text-amber-200">Tanker-specific counts unavailable: no usable classified tanker observations. Empty responses and unresolved types do
      not establish zero activity. The vessel activity table retains the observed records.</p> : null}
    {mode === 'yoy' ? numeric ? <TimeSeriesChart
      data={visible}
      unit="%"
      series={[{
        key: 'yoy',
        name: 'YoY · same calendar date',
        color: '#4cc9f0'
      }]}
      height={280}
      lineType="linear"
      zeroLine
    /> : <p className="text-sm text-muted">YoY unavailable: comparable observations in the previous year are required, with a positive prior count.</p> : <PhysicalChart
      data={visible}
      unit={unit}
      series={[
      { key: 'value', name: 'Daily', color: '#4cc9f0', type: 'bar' },
      { key: 'avg7', name: '7D average', color: '#f5b942' },
      { key: 'avg30', name: '30D average', color: '#b48aff' },
      ...(mode === 'prior' ? [{ key: 'prior', name: 'Previous year · same date', color: '#94a3b8', dashed: true }] : [])
    ]}
    />}
    {rows.some(row => row.is_lower_bound) && rows[0].metric === 'daily_tanker_count' ? <p className="text-xs text-amber-200">Confirmed tanker counts are lower bounds; unresolved identities are excluded.</p> : null}
    <p className="text-xs text-muted">Unknown vessel classifications on latest day: {last?.unknown ?? 'unavailable'} · Query completion does not establish complete AIS reception.</p>
  </div>
}

export function EnergyShipping() {
  const [region, setRegion] = useState('persian_gulf')
  const [range, setRange] = useState(365)
  const [mode, setMode] = useState('daily')
  const [refresh, setRefresh] = useState(0)
  const { data, loading, error } = useApi(signal => shippingHistory(region, range, signal), [region, range], { refreshKey: refresh })
  const grouped = useMemo(() => shippingMetrics.map(metric => ({ ...metric, groups: shippingGroups(data?.points ?? [], metric.key) })), [data?.points])
  if (loading) return <><RussianSeaborne /><LoadingState label="Loading shipping activity…" /></>
  if (error || !data) return <><RussianSeaborne /><ErrorState message={error || 'Shipping history unavailable'} /></>
  const presence = (data.points ?? []).filter(point => point.product === 'ais_presence')
  const activity = shippingGroups(
    presence.map(point => ({
      ...point,
      metric: 'observed_activity',
      is_lower_bound: false,
      value: point.observed_vessel_count ?? null
    })),
    'observed_activity'
  )
  const unknown = shippingGroups(
    presence.map(point => ({
      ...point,
      metric: 'unknown_activity',
      is_lower_bound: false,
      value: point.observed_vessel_count == null ? null : point.unknown_vessel_count
    })),
    'unknown_activity'
  )
  const coverage = data.coverage
  const selected = data.regions.find(item => item.id === region)
  return <PhysicalPanel sources={['portwatch', 'gfw_shipping']} title="Regional Shipping Activity" id="tanker-activity">
    <RussianSeaborne />
    <nav
      aria-label="Shipping views"
      className="flex gap-4 text-sm"
    >
      <Link
        className="text-accent-text underline"
        to="/energy/shipping"
      >Ports &amp; chokepoints</Link>
      <span className="text-accent-text">GFW shipping activity</span>
      <Link
        className="text-accent-text underline"
        to="/physical"
      >Saudi terminal evidence</Link>
    </nav>
    <p className="text-sm text-amber-200">Experimental · Global Fishing Watch · Delayed AIS observations. Tanker classification and vessel presence do not establish cargo or oil volumes.</p>
    <div className="flex flex-wrap items-end gap-4 text-sm">
      <label>Region<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={region}
        onChange={event => setRegion(event.target.value)}
      >
        {data.regions.map(item => <option
          key={item.id}
          value={item.id}
        >
          {item.name}
        </option>)}
      </select></label>
      <label>History<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={range}
        onChange={event => setRange(Number(event.target.value))}
      >
        {[
          [
            30,
            '1M'
          ],
          [
            90,
            '3M'
          ],
          [
            180,
            '6M'
          ],
          [
            365,
            '1Y'
          ],
          [
            1095,
            '3Y'
          ],
          [
            1825,
            '5Y'
          ],
          [
            0,
            'MAX'
          ]
        ].map(([value, name]) => <option
          key={value}
          value={value}
        >
          {name}
        </option>)}
      </select></label>
      <label>Comparison<select
        className="mt-1 block rounded border border-edge bg-ink p-2"
        value={mode}
        onChange={event => setMode(event.target.value)}
      >
        <option value="daily">Daily + 7D / 30D averages</option>
        <option value="prior">Daily + previous year</option>
        <option value="yoy">YoY percentage</option>
      </select></label>
      <button className="rounded border border-edge px-3 py-2" onClick={() => setRefresh(value => value + 1)}>Reload stored history</button>
    </div>
    <details className="text-xs text-muted">
      <summary className="cursor-pointer">Regional scope and count definitions</summary>
      <p className="mt-2">{selected?.geometry_method}</p>
      <p>Counts cover explicitly classified tanker AIS identities and apparent events. Unresolved classifications are excluded
        and reported separately. Positive counts with unresolved types are lower bounds; no identified tankers with
        unresolved types is unavailable. Region windows overlap; their counts cannot be added together. Port visits
        require confidence 4 and events count on their UTC start date.</p>
      <p>Missing query days remain gaps. Averages require 7 or 30 consecutive collected days. YoY requires matching geography,
        dataset version, and methodology. Coastal AIS gaps and port congestion are not comprehensively covered by GFW offshore gap/loitering models.</p>
    </details>
    <p className="text-xs text-muted">Collector: {data.health.poll_status || 'not collected'} · Last success: {data.health.last_success_at || 'unavailable'} · History target: {data.history_target} · Snapshot: {data.computed_at || 'unavailable'}</p>
    {data.health.detail ? <p className="text-xs text-muted">{data.health.detail}</p> : null}
    {data.error ? <p className="rounded border border-edge p-3 text-sm text-amber-200">{data.error}</p> : null}
    {data.health.poll_status && data.health.poll_status !== 'ok' && data.points.length > 0 ? <p className="text-sm text-amber-200">Showing stored history; check the completed scope windows below for the latest coverage.</p> : null}
    {coverage ? <section className="space-y-3 rounded border border-edge p-3 text-sm" aria-label="Regional coverage">
      <h3 className="font-medium">Coverage and freshness</h3>
      <p>Stored observation start dates: {coverage.earliest_observation || 'unavailable'} to {coverage.latest_observation || 'unavailable'} · Last successful query: {coverage.last_success_at || 'unavailable'}</p>
      <p>Freshness: {coverage.freshness} · Observation age / source latency: {coverage.source_latency_days == null ? 'unavailable' : `${coverage.source_latency_days} days`}</p>
      <p>Observed identities: {coverage.observed_vessel_count ?? 'unavailable'} · Confirmed source-labelled tankers: {coverage.known_tanker_count ?? 'unavailable'} · Unknown types: {coverage.unknown_vessel_count ?? 'unavailable'} · Classification coverage: {coverage.classification_fraction == null ? 'unavailable' : `${(coverage.classification_fraction * 100).toFixed(1)}%`}</p>
      <p className="text-xs text-muted">Event starts can predate queried windows when an event overlaps the window. Use the product query periods below to
        assess historical coverage. Identity totals cover stored history, with each identity counted once; they are
        not daily fleet counts. Explicit type labels do not prove cargo. {coverage.limitations}</p>
      {coverage.products.map(product => <details key={product.product} className="text-xs text-muted">
        <summary className="cursor-pointer">{product.product}: {product.status} · {product.covered_days}/{product.target_days} target days ({product.progress_percent ?? 0}%) · Availability {product.availability.availability_status}</summary>
        <p>Target {product.target_start} to {product.target_end} (end exclusive). Last successful query {product.last_success_at || 'unavailable'}. {product.availability.availability_note} {product.detail}</p>
        <p>
          {product.missing_periods.length ? `Missing query periods: ${product.missing_periods.map(period => `${period.start} to ${period.end} (exclusive)`).join('; ')}` : 'No gaps within the configured query target. This does not establish complete AIS reception or classifications.'}
        </p>
      </details>)}
    </section> : null}
    <section className="space-y-4 rounded border border-edge p-3" aria-label="Observed AIS activity">
      <h3 className="font-medium">Observed AIS vessel activity</h3>
      <p className="text-xs text-muted">All observed vessel types. Unknown types may include commercial vessels; this is not a verified commercial fleet or a
        count of completed transits. Partial history remains partial.</p>
      {activity.size ? [...activity].map(([key, rows]) => <TankerChart
        key={key}
        rows={rows}
        title="Daily observed vessel identities"
        unit="observed vessel identities"
        mode={mode}
        range={range}
      />) : <p className="text-sm text-muted">No collected presence history.</p>}
      {[...unknown].map(([key, rows]) => <TankerChart
        key={key}
        rows={rows}
        title="Unknown / unclassified identities"
        unit="observed vessel identities"
        mode={mode}
        range={range}
      />)}
    </section>
    <div className="grid gap-5 xl:grid-cols-2">{grouped.map(metric => <section key={metric.key} className="min-w-0 space-y-3 rounded border border-edge p-3">
      {metric.groups.size ? [...metric.groups].map(([key, rows]) => <TankerChart
        key={key}
        rows={rows}
        title={metric.title}
        unit={metric.unit}
        mode={mode}
        range={range}
      />) : <>
        <h3 className="font-medium">
          {metric.title}
        </h3>
        <p className="text-sm text-muted">No completed query history available for this region and product.</p>
      </>}
      {data.scopes.filter(scope => scope.product === metric.product).map((scope, index) => <p
        key={index}
        className="text-xs text-muted"
      >{scope.status} · {scope.start || 'unknown'} to {scope.end || 'unknown'} (end exclusive){scope.detail ? ` · ${scope.detail}` : ''}</p>)}
    </section>)}</div>
    <details className="text-sm">
      <summary className="cursor-pointer">Latest normalized vessel activity ({data.observation_count}; showing up to 250, including unresolved types)</summary>
      <div className="mt-3 max-h-96 overflow-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'UTC start',
                'Event / activity',
                'Vessels · type · flag',
                'Port · country',
                'Location',
                'Dataset'
              ].map(label => <th
                key={label}
                className="p-2"
              >
                {label}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {data.observations.map(row => <tr
              key={row.revision_id}
              className="border-t border-edge"
            >
        <td className="p-2">{row.timestamp}<br />{row.end_timestamp || 'End unknown'}</td>
              <td className="p-2">{row.event_type}</td>
        <td className="p-2">
                {row.vessels.map(vessel => <div key={vessel.id}>{vessel.name || vessel.id} · {vessel.vessel_type} · {vessel.flag_country || 'flag unknown'}<br />IMO {vessel.imo || 'unknown'} · MMSI {vessel.mmsi || 'unknown'}</div>)}
              </td>
        <td className="p-2">{row.port_name || row.port_id || 'Unavailable'} · {row.port_country || 'country unknown'}</td>
              <td className="p-2">
                {row.latitude != null && row.longitude != null ? `${row.latitude}, ${row.longitude}` : 'Regional aggregate / unavailable'}
                <br />
                {row.location_method}
              </td>
        <td className="p-2">
                <a
                  className="text-accent-text underline"
                  href="https://globalfishingwatch.org/our-apis/"
                  target="_blank"
                  rel="noreferrer"
                >
                  {row.dataset}
                </a>
              </td>
      </tr>)}
          </tbody>
        </table>
      </div>
    </details>
    <p className="text-xs text-muted"><a
      className="text-accent-text underline"
      href="https://globalfishingwatch.org"
      target="_blank"
      rel="noreferrer"
    >Powered by Global Fishing Watch.</a> Non-commercial use · <a
      className="text-accent-text underline"
      href="https://creativecommons.org/licenses/by-nc/4.0/"
      target="_blank"
      rel="noreferrer"
    >CC BY-NC 4.0</a> · Apparent activity, provided as is.</p>
  </PhysicalPanel>
}
