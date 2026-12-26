import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import type { GulfSnapshot } from '../../shared/types/gulf'
import { LoadingState, ErrorState } from './LoadingState'
import { GulfTrackPlot } from './GulfTrackPlot'
import { TimeSeriesChart } from './TimeSeriesChart'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers.ts'
const n = (value: Reading) => localNumber(value, 1, 'Unknown')
async function load(signal?: AbortSignal): Promise<GulfSnapshot | null> {
  return fetchJson('/api/energy/gulf-disruptions', { signal, failure: 'Gulf disruption data unavailable' })
}
export function GulfDisruptions() {
  const { data, error, loading } = useApi(load, [])
  const [selected, setSelected] = useState('')
  const [advisoryIndex, setAdvisoryIndex] = useState(0)
  if (loading) return <LoadingState label="Loading Gulf disruption history…" />
  if (error) return <ErrorState message={error} />
  if (!data) return <p className="rounded-xl border border-edge bg-panel p-4">Gulf disruption history has not been synchronized yet.</p>
  const event = data.events.find(e => e.id === selected) || data.events[0]
  const latest = data.latest_report
  const savedAdvisories = [...data.advisory_history].sort((a,b) => b.issuance.localeCompare(a.issuance))
  const saved = savedAdvisories[advisoryIndex] || savedAdvisories[0]
  const historicalPositions = event ? data.historical_gulf_positions.filter(p => p.time.startsWith(String(event.season)) && p.name?.toLowerCase() === event.name.toLowerCase()).sort((a,b) => a.time.localeCompare(b.time)) : []
  return <div className="space-y-5 break-words">
    <div>
      <h1 className="text-2xl font-semibold">Gulf Supply Disruptions</h1>
      <p className="text-sm text-muted">Official NOAA hurricane context and BSEE offshore shutdown reports · <Link
        className="text-accent-text"
        to="/energy/weather"
      >Weather monitoring</Link></p>
    </div>
    <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
      <h2 className="font-semibold">Current estimated oil shut-in · {n(data.current_estimated_oil_bpd)} bbl/day</h2>
      <DataFreshness sources={['gulf_disruptions']} />
      <p className="text-sm text-amber-300">
        {data.current_status === 'unknown' ? 'Current outages are unknown. Missing, stale or final reports do not establish zero production shut in.' : 'Operator-reported estimate of expected production shut in; not a metered production loss.'}
      </p>
      <p className="text-xs text-muted">Latest published report: {latest?.published_date || 'unavailable'} · survey: {latest?.survey_at || 'time unavailable'} · production freshness: {data.production_freshness}</p>
      {Object.entries(data.sources).map(([source, state]) => <p
        className="text-xs text-muted"
        key={source}
      >{source.toUpperCase()} · {state.status} · checked {state.checked_at} · {state.detail}</p>)}
      {latest ? <a className="text-accent-text text-sm" href={latest.source_url} target="_blank" rel="noreferrer">Latest report: {latest.title}</a> : null}
    </section>
    <section className="rounded-xl border border-edge bg-panel p-4 space-y-3">
      <h2 className="font-semibold">NOAA active Atlantic advisories and Gulf forecast context</h2>
      <DataFreshness sources={['gulf_disruptions']} />
      <p className="text-xs text-muted">Gulf relevance uses an approximate 18–31.5°N, 98–80°W box and forecast coordinates. Storm positions are advisory
        estimates; forecast tracks do not establish production shutdowns. Advisories remain visible after a refresh failure.</p>
      {!data.active_storms.length ? <p className="text-sm">No active Atlantic storms in the last successful NOAA feed. This does not establish zero offshore outages.</p> : null}
      {data.active_storms.map(s => <details
        key={s.id}
        className="border-t border-edge py-2"
      >
        <summary>{s.name} · {s.id} · {s.gulf_relevant ? 'Gulf position or forecast' : 'Atlantic context'} · issued {s.issuance}</summary>
        <p className="text-xs text-muted">Advisory position {s.latitude}°, {s.longitude}° · {Date.now() - Date.parse(s.issuance) > 12 * 3600000 ? 'stale advisory' : 'recent advisory'}</p>
        <div className="flex flex-wrap gap-3 text-xs">
          {Object.entries(s.products).map(([key, p]) => p?.url || p?.kmzFile ? <a
            key={key}
            className="text-accent-text"
            target="_blank"
            rel="noreferrer"
            href={p.url || p.kmzFile}
          >
            {key}
          </a> : null)}
        </div>
        {s.forecast_error ? <p className="text-xs text-amber-300">Forecast unavailable: {s.forecast_error}. Preserved earlier advisories are below.</p> : null}
        <GulfTrackPlot observed={[{ latitude:s.latitude, longitude:s.longitude, time:s.issuance, kind:'advisory_estimate' }]} forecast={s.forecast_points} />
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              <th>Forecast valid time</th>
              <th>Latitude</th>
              <th>Longitude</th>
            </tr>
          </thead>
          <tbody>
            {s.forecast_points.map(p => <tr key={p.valid_at}>
              <td>
                {p.valid_at}
              </td>
              <td>{p.latitude}°</td>
              <td>{p.longitude}°</td>
            </tr>)}
          </tbody>
        </table>
      </details>)}
      <p className="text-xs text-muted">Preserved advisories: {data.advisory_history.length} · reused NOAA Gulf best-track positions: {data.historical_gulf_positions.length.toLocaleString()} · archive snapshot {data.historical_positions_fetched_at || 'unavailable'}</p>
    <details>
        <summary className="text-sm">Preserved advisory history and forecasts</summary>
        {saved ? <div className="mt-3 space-y-3">
          <label className="text-xs">Saved advisory<select
            className="ml-2 max-w-full rounded border border-edge bg-ink p-2"
            value={advisoryIndex}
            onChange={e => setAdvisoryIndex(Number(e.target.value))}
          >
            {savedAdvisories.map((a,i) => <option
              key={`${a.id}-${a.issuance}-${i}`}
              value={i}
            >{a.name} · {a.issuance}</option>)}
          </select></label>
          <GulfTrackPlot
            observed={[{
              latitude:saved.latitude,
              longitude:saved.longitude,
              time:saved.issuance,
              kind:'advisory_estimate'
            }]}
            forecast={saved.forecast_points}
          />
          <p className="text-xs text-muted">Saved issue: {saved.issuance}; {saved.forecast_points.length} forecast positions. These are preserved estimates and forecasts, not a current advisory.</p>
        </div> : <p className="text-xs text-muted">No advisory history collected yet.</p>}
      </details>
    </section>
    {event ? <section className="rounded-xl border border-edge bg-panel p-4 space-y-4">
      <label className="text-sm">Historical disruption event<select
        className="ml-3 rounded border border-edge bg-ink p-2"
        value={event.id}
        onChange={e => setSelected(e.target.value)}
      >
        {data.events.map(e => <option
          key={e.id}
          value={e.id}
        >{e.season} · {e.name} · {e.reports.length} reports</option>)}
      </select></label>
      <div className="grid gap-3 md:grid-cols-3 text-sm">
        <p>Latest oil: {n(event.latest.oil_bpd)} bbl/day · {n(event.latest.oil_pct)}%</p>
        <p>Change since {event.previous_report_date || 'previous report unavailable'}: {n(event.change_oil_bpd)} bbl/day</p>
        <p>Recovery from reported peak: {n(event.recovery_from_peak_pct)}%</p>
        <p>Gas: {n(event.latest.gas_mmcf_d)} MMcf/day · {n(event.latest.gas_pct)}%</p>
        <p>Platforms evacuated: {n(event.latest.platforms_evacuated)} · {n(event.latest.platforms_pct)}%</p>
        <p>Estimated accumulated shut-in: {n(event.accumulated_barrel_days)} barrel-days over {n(event.documented_days)} documented days</p>
      </div>
      <p className="text-xs text-muted">Other changes since the previous report: gas {n(event.changes.gas_mmcf_d)} MMcf/day; platforms evacuated {n(event.changes.platforms_evacuated)}; oil {n(event.changes.oil_pct)} percentage points; gas {n(event.changes.gas_pct)} percentage points.</p>
      <p className="text-xs text-muted">{data.methodology} Recovery is the reduction from the highest collected oil rate, not confirmation of full restart. {event.gaps.length} reporting gaps excluded.</p>
      <TimeSeriesChart
        data={event.reports.flatMap((r, i, rows) => [
          ...(i && Date.parse((r.report_date || r.published_date)) - Date.parse(rows[i-1].report_date || rows[i-1].published_date) > 86400000 ? [{
            date: new Date(Date.parse(rows[i-1].report_date || rows[i-1].published_date) + 86400000).toISOString().slice(
              0,
              10
            ),
            value: null
          }] : []),
          {
            date: r.report_date || r.published_date,
            value: r.oil_bpd
          }
        ])}
        series={[{
          key: 'value',
          name: 'Reported oil shut-in estimate',
          color: '#f59e0b'
        }]}
        unit="bbl/day"
        numericTimeAxis
        lineType="linear"
        showDots
      />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Publication / survey',
                'Oil bbl/day',
                'Oil %',
                'Gas MMcf/day',
                'Gas %',
                'Platforms',
                'Report'
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {event.reports.map(r => <tr
              className="border-t border-edge"
              key={r.source_url}
            >
              <td className="p-2">
                {r.published_date}
                {r.report_date && r.report_date !== r.published_date ? <><br />Report date: {r.report_date}</> : null}
                <br />
                {r.survey_at || 'survey time unavailable'}
              </td>
              <td>
                {n(r.oil_bpd)}
              </td>
              <td>
                {n(r.oil_pct)}
              </td>
              <td>
                {n(r.gas_mmcf_d)}
              </td>
              <td>
                {n(r.gas_pct)}
              </td>
              <td>
                {n(r.platforms_evacuated)}
              </td>
              <td>
                <a
                  className="text-accent-text"
                  target="_blank"
                  rel="noreferrer"
                  href={r.source_url}
                >
                  {r.final_report ? 'Final report' : 'BSEE report'}
                </a>
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      <details>
        <summary className="text-sm">Restart and recovery reports; documented intervals</summary>
        {event.reports.filter(r => r.recovery_notes.length).map(r => <div
          className="mt-3"
          key={r.source_url}
        >
          <a
            className="text-accent-text text-xs"
            href={r.source_url}
            target="_blank"
            rel="noreferrer"
          >{r.published_date} · {r.final_report ? "Final report" : "Recovery / inspection narrative"}</a>
          {r.recovery_notes.map((note,i) => <p
            className="mt-2 text-xs text-muted"
            key={i}
          >
            {note}
          </p>)}
        </div>)}
        {event.intervals.map(i => <p
          key={i.start}
          className="mt-2 text-xs text-muted"
        >{i.start} → {i.end} · {n(i.barrel_days)} barrel-days · {i.time_basis}</p>)}
      </details>
      <details>
        <summary className="text-sm">NOAA historical positions for this event · {historicalPositions.length} Gulf records</summary>
        {historicalPositions.length ? <>
          <GulfTrackPlot observed={historicalPositions} />
          <div className="max-h-80 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr>
                  <th>Position time</th>
                  <th>Latitude</th>
                  <th>Longitude</th>
                  <th>Evidence</th>
                </tr>
              </thead>
              <tbody>
                {historicalPositions.map(p => <tr key={`${p.id}-${p.time}`}>
                  <td>
                    {p.time}
                  </td>
                  <td>{p.latitude}°</td>
                  <td>{p.longitude}°</td>
                  <td>
                    <a
                      className="text-accent-text"
                      href={p.source_url}
                    >
                      {p.kind.replaceAll(
                        '_',
                        ' '
                      )}
                    </a>
                  </td>
                </tr>)}
              </tbody>
            </table>
          </div>
        </> : <p className="text-xs text-muted">No matching named NOAA track in the reused Gulf-position archive. Combined storm reports and precursor names may not match a single track.</p>}
      </details>
    </section> : <p>No parsed BSEE reports available.</p>}
    <details className="rounded-xl border border-edge bg-panel p-4 text-xs">
      <summary>Coverage and source limitations · {data.reports.length}/{data.discovered.length} source pages parsed · {data.errors.length} issues</summary>
      <p className="mt-3 text-muted">BSEE regional totals can cover multiple storms. Reports linked under multiple events are collected once and must not
        be summed across storms. Historical coverage reflects the official archive, not a complete hurricane
        climatology. Percentage-only reports retain unknown volumes.</p>
      {data.seasons.map(s => <p key={s.year}>{s.year}: {s.statement.replaceAll(
        '_',
        ' '
      )}</p>)}
      {data.errors.map((e, i) => <p
        className="mt-2 text-amber-300"
        key={i}
      ><a
        href={e.url}
        className="underline"
      >Source</a>: {e.detail}</p>)}
    </details>
  </div>
}
