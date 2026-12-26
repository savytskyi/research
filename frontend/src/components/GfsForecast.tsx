import { useState } from 'react'
import { useApi } from '../hooks/useApi.ts'
import {
  forecastChartPoints, forecastObservationRegions, forecastRegions, gfsCycleLabel, gfsCycleStatus, weatherApi
} from '../lib/weather.ts'
import type { ForecastMetric } from '../../shared/types/weather.ts'
import { DataFreshness } from './DataFreshness.tsx'
import { ErrorState, LoadingState } from './LoadingState.tsx'
import { TimeSeriesChart, type ChartSeries } from './TimeSeriesChart.tsx'
import { utcMinute } from '../../shared/lib/format.ts'

const metrics: Record<ForecastMetric, { label: string; unit: string }> = {
  temperature: { label: 'Temperature', unit: '°F' },
  hdd: { label: 'Heating degree days', unit: '°F-days' },
  cdd: { label: 'Cooling degree days', unit: '°F-days' }
}
const metricKeys = Object.keys(metrics) as ForecastMetric[]
const digit = (value: number | undefined, signed = false) => value === undefined ? '—' :
  value.toLocaleString(undefined, { maximumFractionDigits: 1, signDisplay: signed ? 'exceptZero' : 'auto' })
const selectClass = 'mt-1 block max-w-full rounded-lg border border-edge bg-panel px-2 py-1.5 text-sm text-strong'

export function GfsForecastPanel() {
  const [region, setRegion] = useState('us')
  const [metric, setMetric] = useState<ForecastMetric>('temperature')
  const [edition, setEdition] = useState('')
  const { data, loading, error } = useApi(signal => weatherApi.forecast(edition, signal), [edition])
  const forecast = data?.regions[region]
  const observedRegion = forecastObservationRegions[region]
  const hasPastDates = forecast?.daily.some(row => Date.parse(row.valid_through) <= Date.now()) ?? false
  const { data: history, loading: historyLoading, error: historyError } = useApi(
    signal => observedRegion && hasPastDates ? weatherApi.history(observedRegion, signal) : Promise.resolve(null),
    [observedRegion, hasPastDates]
  )
  const points = forecastChartPoints(forecast?.daily ?? [], hasPastDates && history?.region.id === observedRegion ? history : null, metric)
  const observed = points.filter(point => point.observed != null)
  const stations = data?.stations[region]
  const series: ChartSeries[] = [
    { key: 'forecast', name: 'Selected GFS forecast', color: '#4cc9f0' },
    { key: 'normal', name: '1991–2020 station normal', color: '#a78bfa' }
  ]
  if (points.some(point => point.prior != null)) series.push({ key: 'prior', name: 'Preceding GFS forecast', color: '#f59e0b' })
  if (observed.length) series.push({ key: 'observed', name: 'Observed (GHCN regional sample)', color: '#34d399' })
  return <section id="gfs-forecast" aria-busy={loading} className="space-y-4 rounded-xl border border-edge bg-panel p-4">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <h2 className="font-semibold">Natural gas weather forecast</h2>
      {!edition && <DataFreshness sources={['noaa_gfs']} />}
    </div>
    {loading && !data ? <LoadingState label="Loading GFS forecasts…" /> : null}
    {error ? <ErrorState message={error} /> : null}
    {!loading && !error && !data ? <p className="text-sm text-muted">No operational GFS editions have been collected.</p> : null}
    {data ? <>
      <div className="flex flex-wrap items-end gap-4">
        <label className="text-xs text-muted">GFS edition
          <select className={selectClass} value={edition} onChange={event => setEdition(event.target.value)}>
            <option value="">Latest cycle</option>
            {data.editions.map(id => <option key={id} value={id}>{gfsCycleLabel(id)}</option>)}
          </select>
        </label>
        <label className="text-xs text-muted">Region
          <select className={selectClass} value={region} onChange={event => setRegion(event.target.value)}>
            {Object.keys(data.regions).map(id => <option key={id} value={id}>{forecastRegions[id] || id}</option>)}
          </select>
        </label>
        <label className="text-xs text-muted">Daily chart
          <select className={selectClass} value={metric} onChange={event => setMetric(event.target.value as ForecastMetric)}>
            {metricKeys.map(key => <option key={key} value={key}>{metrics[key].label}</option>)}
          </select>
        </label>
      </div>
      <div className="space-y-2 text-xs text-muted">
        <p>Initialized {utcMinute(data.initialized_at)} · {data.availability_quality === 'archive_copy_only' ? 'NODD archive copy timestamp' : 'Complete edition available on NOAA NODD'} {utcMinute(data.available_at)} · Retrieved {utcMinute(data.retrieved_at)}</p>
        <p>{data.archive_type === 'operational_archived' ? 'Collected from the operational archive' : 'Collected during regular operations'}. NODD records object timestamps. NOAA’s original dissemination time may be earlier.</p>
        <details>
          <summary className="cursor-pointer">Recent cycles and retained history</summary>
          <ul className="mt-1 grid gap-x-4 sm:grid-cols-2">
            {data.coverage.recent.map(row => <li key={row.id} className={row.status === 'missing' ? 'text-amber' : undefined}>
              {gfsCycleLabel(row.id)} · {gfsCycleStatus[row.status]}
            </li>)}
          </ul>
          <p className="mt-2">{data.coverage.records.toLocaleString()} retained editions from {gfsCycleLabel(data.coverage.first)} to {gfsCycleLabel(data.coverage.last)}. {data.coverage.historical_gaps.toLocaleString()} cycles absent within that span.</p>
          {data.coverage.gaps.length > 0 && <ul aria-label="Absent cycle ranges" className="mt-1 max-h-32 overflow-auto">
            {data.coverage.gaps.map(gap => <li key={gap.first}>
              {gfsCycleLabel(gap.first)}{gap.count > 1 ? ` to ${gfsCycleLabel(gap.last)} (${gap.count} cycles)` : ''}
            </li>)}
          </ul>}
        </details>
        {data.coverage.recent.some(row => row.status === 'missing') && <p className="text-amber">
          {data.coverage.recent.filter(row => row.status === 'missing').length} of the last eight initializations are missing after the collection grace period.
        </p>}
      </div>
      {forecast ? <>
      <details className="text-xs text-muted">
        <summary className="cursor-pointer">
          {forecastRegions[region] || region} coverage · {stations?.length ? `${stations.length} representative stations` : 'Station inventory unavailable'} · {forecast.daily.length} complete local dates
        </summary>
        <p className="mt-1">Nearest {data.grid_degrees}° GFS grid point at each station. Lower 48 coverage uses one location in each contiguous state and D.C.</p>
        <p>{data.lead_hours.length} temperature samples per site, every six hours from +{data.lead_hours[0]} to +{data.lead_hours.at(-1)} hours.</p>
        {stations?.length ? <ul className="mt-1 max-h-40 overflow-auto">
          {stations.map(site => <li key={site.station}>{site.state} · {site.name} ({site.station})</li>)}
        </ul> : null}
      </details>
      <p className="text-xs text-muted">
        {forecast.completeness.map(window => `${window.days}-day horizon ${window.complete_days}/${window.days} dates${data.previous_initialized_at ? `, ${window.matched_days}/${window.days} matched to prior` : ''}`).join(' · ')}
        {' '}Preceding cycle {utcMinute(data.previous_expected_at)}. {data.previous_reason ? `${data.previous_reason}.` : 'Revisions use matching valid dates.'}
      </p>
      <TimeSeriesChart data={points} series={series} unit={metrics[metric].unit} height={230} />
      {observedRegion ? <div className="text-xs text-muted">
        {!hasPastDates ? <p>Observed values can appear after the forecast dates have passed and stations have reported.</p> :
          historyLoading ? <p>Loading observed weather…</p> :
            historyError ? <p>Observed history is temporarily unavailable.</p> :
              !observed.length ? <p>No usable GHCN values match these forecast dates.</p> :
                <details>
                  <summary className="cursor-pointer">{observed.length} of {points.length} dates with observed weather · show differences</summary>
                  <p className="mt-1">Forecast minus observed values includes differences in station selection, daily sampling and weighting. GHCN uses a regional station sample. GFS uses gas exposure weights.</p>
                  <table className="mt-1 w-full text-left tabular-nums">
                    <thead><tr>{['Date', 'GFS', 'Observed', 'GFS − observed', 'Reporting stations'].map(label =>
                      <th key={label} scope="col" className="px-2 py-1">{label}</th>)}</tr></thead>
                    <tbody>{observed.map(point => <tr key={point.date} className="border-t border-edge">
                      {[point.date, digit(point.forecast), digit(point.observed ?? undefined), digit(point.difference ?? undefined, true), point.observationStations].map((value, i) =>
                        <td key={i} className="px-2 py-1">{value}</td>)}
                    </tr>)}</tbody>
                  </table>
                </details>}
      </div> : <p className="text-xs text-muted">The observed weather archive has no region with these boundaries.</p>}
      <div className="overflow-x-auto">
        <table className="min-w-full text-left text-sm">
          <thead className="text-xs text-muted"><tr>
            {['Valid dates', 'Measure', 'Forecast', 'Normal', 'Δ vs normal', 'Δ vs prior cycle'].map(label =>
              <th className="whitespace-nowrap px-2 py-2" key={label} scope="col">{label}</th>)}
          </tr></thead>
          <tbody>{forecast.horizons.map(window => metricKeys.map((key, index) =>
            <tr key={`${window.days}-${key}`} className="border-t border-edge">
              {index === 0 ? <th rowSpan={3} scope="rowgroup" className="whitespace-nowrap px-2 py-2 font-medium">
                {window.days} days <span className="block text-xs text-muted">{window.start_date} – {window.end_date}</span>
              </th> : null}
              <th scope="row" className="whitespace-nowrap px-2 py-2 font-normal">{metrics[key].label} <span className="text-muted">({metrics[key].unit})</span></th>
              {[digit(window.values[key]), digit(window.normal[key]), digit(window.anomaly[key], true), digit(window.revision?.[key], true)].map((value, i) =>
                <td key={i} className="whitespace-nowrap px-2 py-2 tabular-nums">{value}</td>)}
            </tr>))}</tbody>
        </table>
      </div>
      <p className="text-xs text-muted">
        7- and 14-day temperature averages and degree-day totals start with the first complete local date.
        {' '}The forecast and cycle revisions describe a single deterministic model. Heating and temperature use residential and commercial gas weights. Cooling uses gas consumed in power generation.
        {' '}<a className="text-accent-text" href={data.source_url}>NOAA/NCEP GFS</a> with NOAA/NCEI normals and EIA gas weights.
      </p>
      </> : <p className="text-sm text-muted">This edition has no forecast for the selected region.</p>}
    </> : null}
  </section>
}
