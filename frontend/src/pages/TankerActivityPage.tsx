import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { useApi } from '../hooks/useApi'
import { RussianSeaborne } from '../components/RussianSeaborne'
import { DataFreshness } from '../components/DataFreshness'
import { type Reading, share } from '../lib/numbers.ts'

type Region = {
  id: string;
  name: string;
  note: string;
  terminal_zone: string;
  anchorage_zone: string;
  bounding_box: number[][];
  observation_count: number;
  observed_vessels: number;
  tanker_vessels: number;
  classification_fraction: number | null;
  tanker_classification_fraction: number | null;
  tanker_presence: number | null;
  terminal_arrivals: number | null;
  terminal_departures: number | null;
  reception_gaps: number;
  open_reception_gap_vessels: number;
  latest_observation: string | null;
  freshness: string
}
type Position = { id: string; region_id: string; mmsi: string; imo: string | null; classification: string; zone: string;
  latitude: number; longitude: number; timestamp: string; speed: number | null; heading: number | null;
  navigation_status: string | number | null; draught_m: number | null; terminal_distance_km: number; anchorage_distance_km: number }
type ActivityEvent = {
  event_id: string;
  region_id: string;
  type: string;
  mmsi: string;
  timestamp: string;
  zone?: string;
  seconds?: number;
  change_m?: number;
  evidence: string[]
}
type Visit = {
  region_id: string;
  mmsi: string;
  zone: string;
  first_observed: string;
  last_observed: string;
  observed_dwell_hours: number;
  left_censored: boolean;
  right_censored: boolean
}
type Data = {
  as_of?: string;
  revision_id?: string;
  history_path?: string;
  collection_status: string;
  regions: Region[];
  positions: Position[];
  events: ActivityEvent[];
  visits: Visit[];
  limitations: string[];
  rejected_count?: number;
  event_count?: number;
  position_count?: number;
  route_deviations_status?: string;
  validation?: { status: string; reference_count: number; matched: number };
  rule_parameters?: { zone_snapshots: Record<string, { geometry: { coordinates: number[][][] } }> };
  sanctions?: {
    coverage: Record<string, {
      status: string;
      fetched_at?: string;
      vessel_identifier_count?: number
    }>;
    matches: {
      authority: string;
      mmsi: string;
      imo: string;
      reference_id: string;
      source_url: string;
      stale: boolean
    }[]
  };
  source_status?: Record<string, { enabled: boolean; reason: string; rights_reference: string }>
}

const value = (v: number | string | null | undefined) => v == null ? 'Unknown' : String(v)
const percent = (value: Reading) => share(value, 1, 'Unknown')

export function TankerActivityPage() {
  const request = useApi(signal => fetchJson<Data>('/api/tanker-activity', { signal,
    failure: status => `AIS activity unavailable (${status})`
  }))
  const [selected, setSelected] = useState('yanbu')
  const data = request.data
  if (request.loading) return <><RussianSeaborne /><p className="p-6">Loading experimental AIS activity…</p></>
  if (request.error || !data) return <><RussianSeaborne /><p role="alert" className="p-6">{request.error || 'No generation available'}</p></>
  const region = data.regions.find(r => r.id === selected) || data.regions[0]
  const points = data.positions.filter(p => p.region_id === region?.id && p.zone !== 'outside')
  const latest = new Map<string, Position>()
  points.forEach(p => latest.set(p.mmsi, p))
  const events = data.events.filter(e => e.region_id === region?.id).slice().reverse()
  const project = (lon: number, lat: number) => {
    if (!region) return [0, 0]
    const [[south, west], [north, east]] = region.bounding_box
    return [20 + (lon - west) / (east - west) * 680, 280 - (lat - south) / (north - south) * 260]
  }
  return <main className="mx-auto max-w-[1600px] space-y-6 p-6">
    <RussianSeaborne />
    <div><p className="text-sm font-bold text-amber-300">EXPERIMENTAL · PHYSICAL-FLOW RESEARCH</p>
      <h1 className="text-page font-semibold">AIS tanker activity</h1><DataFreshness sources={['tanker_activity']} />
      <p className="text-subtle">Limited Yanbu pilot. Generic AIS-reported tankers; crude cargo and loaded/discharged barrels cannot be established.</p>
      <p className="text-sm text-muted">Processed as of {data.as_of || 'unavailable'}.</p></div>
    <div className="rounded border border-amber-700 bg-amber-950/30 p-4">
      <b>Collection: {data.collection_status.replaceAll('_', ' ')}</b>
      <p>Missing reception is not zero activity. Confirmed arrivals/departures below mean sampled geofence transitions,
        requiring repeated fixes; they are not independently verified terminal calls.</p>
    </div>
    <label className="block">Pilot region <select
      aria-label="Pilot region"
      value={region?.id || selected}
      onChange={e => setSelected(e.target.value)}
      className="ml-3 rounded bg-hover p-2"
    >
      {data.regions.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
    </select></label>
    {region && <>
      <p className="text-sm text-muted">{region.note}</p>
      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">{[
        ['Pilot fixes', region.observation_count], ['Observed vessels', region.observed_vessels],
        ['AIS tanker vessels', region.tanker_vessels], ['Recent tanker presence', region.tanker_presence],
        ['Terminal arrivals', region.terminal_arrivals], ['Terminal departures', region.terminal_departures]
      ].map(([label, metric]) => <div
        className="rounded border border-edge p-4"
        key={String(label)}
      >
        <p className="text-xs text-muted">
          {label}
        </p>
        <p className="text-2xl">
          {value(metric)}
        </p>
      </div>)}</div>
      <p>Classification coverage: {percent(region.classification_fraction)} · Tanker-labelled share: {percent(region.tanker_classification_fraction)} · Crude subtype coverage: unavailable</p>
      <p>Latest pilot fix: {value(region.latest_observation)} · {region.freshness.replaceAll(
        '_',
        ' '
      )} · Reception gaps: {region.reception_gaps} · Unresolved reception gaps: {region.open_reception_gap_vessels} vessels. Receiver completeness: unknown.</p>
    </>}
    {region && data.rule_parameters && <figure className="rounded border border-edge p-4">
      <svg
        viewBox="0 0 720 300"
        role="img"
        aria-label={`${region.name} monitoring polygons and last observed vessel fixes`}
        className="max-h-80 w-full bg-panel"
      >
        {[region.anchorage_zone, region.terminal_zone].map((zone, i) => <polygon key={zone}
          points={data.rule_parameters!.zone_snapshots[zone].geometry.coordinates[0].map(([lon, lat]) => project(lon, lat).join(',')).join(' ')}
          fill={i ? '#0e749044' : '#92400e44'} stroke={i ? '#22d3ee' : '#fbbf24'} strokeWidth="2" />)}
        {[...latest.values()].map(p => {
          const [cx, cy] = project(
            p.longitude,
            p.latitude
          )
          return <circle
            key={p.mmsi}
            cx={cx}
            cy={cy}
            r="4"
            fill={p.classification === 'tanker' ? '#22d3ee' : '#cbd5e1'}
          >
            <title>{p.mmsi} · {p.classification} · {p.timestamp}</title>
          </circle>
        })}
        <text
          x="20"
          y="24"
          fill="rgb(var(--color-subtle))"
          fontSize="12"
        >
          {latest.size ? `${latest.size} last observed vessels (may be stale)` : 'No observed vessel fixes'}
        </text>
      </svg>
      <figcaption className="mt-2 text-sm text-muted">Cyan: approximate north terminal · Amber: anchorage · Dots: last observed in-zone vessels. Local longitude/latitude
        schematic; no basemap or navigational use.</figcaption>
    </figure>}
    <section className="space-y-2">
      <h2 className="text-lg font-bold">Vessels last observed in pilot zones</h2>
      <DataFreshness sources={['tanker_activity']} />
      <p className="text-sm text-muted">Last in-zone observations, including stale vessels; not a live presence census. Latest 1,000 fixes in this view.</p>
      {!latest.size ? <p>No pilot AIS position observations collected.</p> : <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead>
            <tr>
              {[
                'MMSI / IMO',
                'Classification',
                'UTC / position',
                'Zone / proximity km',
                'Speed / heading / nav',
                'Draught m'
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
        {[...latest.values()].map(p => <tr
              className="border-t border-edge"
              key={p.mmsi}
            >
              <td className="p-2">
                {p.mmsi}
                <br/>
                {value(p.imo)}
              </td>
              <td>{p.classification} (AIS)</td>
              <td>{p.timestamp}<br/>{p.latitude.toFixed(4)}, {p.longitude.toFixed(4)}</td>
              <td>{p.zone}<br/>Terminal {p.terminal_distance_km} / anchorage {p.anchorage_distance_km}</td>
              <td>{value(p.speed)} kn / {value(p.heading)}° / {value(p.navigation_status)}</td>
              <td>
                {value(p.draught_m)}
              </td>
            </tr>)}
      </tbody>
        </table>
      </div>}
    </section>
    <section>
      <h2 className="text-lg font-bold">Event history</h2>
      <DataFreshness sources={['tanker_activity']} />
      <p className="text-sm text-muted">{data.event_count || 0} events retained; latest 1,000 shown. Route deviations: {data.route_deviations_status?.replaceAll(
        '_',
        ' '
      ) || 'unavailable'}.</p>
      {!events.length ? <p>No qualifying pilot events.</p> : <ul className="divide-y divide-edge">
        {events.map(e => <li
          className="py-2"
          key={e.event_id}
        >{e.timestamp} · {e.mmsi} · {e.type.replaceAll(
          '_',
          ' '
        )} {e.zone || ''} {e.change_m != null ? `· ${e.change_m} m (experimental)` : ''}{e.seconds ? ` · ${e.seconds / 3600} h reception gap` : ''}<details className="text-xs text-muted">
            <summary>Observation evidence IDs</summary>
            {e.evidence.join(', ')}
          </details></li>)}
      </ul>}
    </section>
    <section>
      <h2 className="text-lg font-bold">Anchorage dwell</h2>
      <DataFreshness sources={['tanker_activity']} />
      <p>Observed spans are lower bounds. Censored boundaries and reception gaps prevent complete dwell estimates.</p>
      {data.visits.filter(v => v.region_id === region?.id && v.zone === 'anchorage').map((v, i) => <p key={i}>{v.mmsi} · {v.first_observed} to {v.last_observed} · at least {v.observed_dwell_hours} h · {v.left_censored ? 'arrival unobserved' : 'arrival observed'} / {v.right_censored ? 'departure unobserved' : 'departure observed'}</p>)}
    </section>
    <section>
      <h2 className="text-lg font-bold">Official sanctions identifier matches</h2>
      <DataFreshness sources={['tanker_activity']} />
      <p>Exact valid IMO matches to retrieved official lists. AIS identity remains unverified; no match does not establish
        clearance. Current snapshots do not prove historical designation status.</p>
      {Object.entries(data.sanctions?.coverage || {}).map(([authority, info]) => <p key={authority}>{authority.toUpperCase()}: {info.status.replaceAll(
        '_',
        ' '
      )} {info.fetched_at || ''} {info.vessel_identifier_count != null ? `· ${info.vessel_identifier_count} valid vessel IMOs` : ''}</p>)}
      {data.sanctions?.matches.length ? data.sanctions.matches.map((m, i) => <p key={i}><a
        className="text-accent-text underline"
        href={m.source_url}
      >{m.authority.toUpperCase()} {m.reference_id}</a> · MMSI {m.mmsi}, IMO {m.imo}{m.stale ? ' · stale list snapshot' : ''}</p>) : <p>No identifier matches reported; screening coverage is incomplete.</p>}
    </section>
    <section>
      <h2 className="text-lg font-bold">Validation and source reliability</h2>
      <p>{data.validation?.status.replaceAll(
        '_',
        ' '
      )} · {data.validation?.matched || 0} / {data.validation?.reference_count || 0} confirmed reference movements matched. Rejected messages: {data.rejected_count || 0}.</p>
      {Object.entries(data.source_status || {}).map(([name, source]) => <p
        className="mt-2 text-sm"
        key={name}
      ><b>{name}: {source.enabled ? 'enabled for configured research use' : 'disabled'}</b> · {source.reason} {source.rights_reference && <a
        className="text-accent-text underline"
        href={source.rights_reference}
      >Source reference</a>}</p>)}
      <ul className="mt-3 list-disc pl-5 text-subtle">{data.limitations.map(text => <li key={text}>{text}</li>)}</ul>
      <p className="mt-3 text-xs text-muted">Revision {data.revision_id || 'none'} · Full local history: {data.history_path || 'unavailable'}</p>
    </section>
  </main>
}
