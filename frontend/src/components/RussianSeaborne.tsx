import { fetchJson } from '../lib/http.ts'
import { useMemo, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { PhysicalChart } from './PhysicalEvidence'
import { russianCalendarHistory } from '../lib/russianSeaborne'
import { DataFreshness } from './DataFreshness'

type Region = {
  id: string;
  name: string;
  note: string;
  observation_count: number;
  observed_vessels: number | null;
  freshness: string;
  unclassified_vessels: number | null;
  confirmed_tanker_departures: number | null;
  terminal_departures: number | null;
  latest_observation: string | null;
  freshness_age_hours: number | null;
  coverage_start: string | null;
  scope_confidence: string
}
type Point = {
  [key: string]: string | number | boolean | null | undefined;
  region_id: string;
  date: string;
  observed_vessels?: number;
  unclassified_vessels?: number;
  ais_tanker_identities?: number | null;
  tanker_port_calls?: number | null;
  estimated_tanker_payload_tonnes?: number | null;
  calls_7d?: number | null;
  activity_z1y?: number | null;
  retrieved_at?: string;
  source_age_days?: number;
  freshness?: string;
  quality_flag?: string;
  provisional?: boolean
}
type Data = {
  status: string;
  detail?: string;
  computed_at: string;
  revision: string;
  limitations: string[];
  gfw?: {
    status: string;
    note: string;
    regions: {
      region_id: string;
      latest_observation: string | null;
      observed_vessel_count: number | null;
      known_tanker_count: number | null;
      unknown_vessel_count: number | null;
      freshness: string;
      products: {
        product: string;
        status: string;
        covered_days: number;
        target_days: number
      }[]
    }[]
  };
  norwegian_transit?: {
    status: string;
    note: string;
    last_success_at?: string;
    latest_observation?: string;
    freshness?: string;
    positions: {
      id: string;
      mmsi: string;
      timestamp: string;
      latitude: number;
      longitude: number;
      classification: string;
      stream: string | null;
      source_url: string
    }[]
  };
  metrics: { metric: string; basis: string; status: string }[];
  feed: { poll_status: string; last_success_at?: string; latest_source_update?: string };
  source_review: Record<string, { status: string; coverage: string; history: string; automation: string; license: string; url: string }>;
  ais: {
    raw_count: number;
    rejected_count: number;
    methodology_id: string;
    regions: Region[];
    daily: Point[];
    vessels: {
      region_id: string;
      mmsi: string;
      imo: string | null;
      name: string;
      classification: string;
      source: string;
      timestamp: string;
      destination: string | null;
      destination_timestamp: string | null;
      destination_basis: string;
      source_url: string | null;
      id: string
    }[];
    events: { event_id: string; region_id: string; timestamp: string; type: string; independently_confirmed: boolean; evidence: string[] }[];
    sanctions: {
      coverage: Record<string, {
        status: string;
        fetched_at?: string
      }>;
      matches: {
        imo: string;
        mmsi: string;
        authority: string;
        reference_id: string;
        source_url: string;
        stale: boolean
      }[]
    }
  };
  portwatch: {
    status: string;
    daily: Point[];
    computed_at?: string;
    note?: string;
    disruptions: {
      event_id: string;
      title: string;
      source_url: string;
      region_ids: string[]
    }[]
  };
  customs: {
    status: string;
    note?: string;
    series: {
      source: string;
      reporter: string;
      product: string;
      unit: string;
      flow: string;
      measure: string;
      confidence: string;
      rows: {
        period: string;
        value: number | null;
        partner: string;
        partner_basis: string;
        source_url: string;
        fetched_at: string
      }[]
    }[]
  }
}

const show = (v: number | string | null | undefined) => v == null ? 'Unavailable' : String(v)

export function RussianSeaborne() {
  const [regionId, setRegionId] = useState('ru_primorsk')
  const request = useApi(signal => fetchJson<Data>('/api/russian-seaborne', { signal,
    failure: status => `Russian seaborne monitor unavailable (${status})`
  }))
  const data = request.data
  const observed = useMemo(() => (data?.ais?.daily || []).filter(p => p.region_id === regionId), [data, regionId])
  const modelled = useMemo(() => (data?.portwatch?.daily || []).filter(p => p.region_id === regionId), [data, regionId])
  const region = data?.ais?.regions.find(r => r.id === regionId)
  const last = modelled.at(-1)
  const gfw = data?.gfw?.regions.find(r => r.region_id === regionId)
  return <section id="russia" aria-label="Russian seaborne oil monitoring" className="space-y-4 rounded border border-edge p-4">
    <h2 className="text-xl font-bold">Russian seaborne crude and petroleum products</h2>
    <DataFreshness sources={['portwatch', 'tanker_activity']} />
    <p className="text-sm text-amber-200">Partial coverage. Baltic AIS does not represent complete Russian exports. Tanker classification does not establish cargo, loading or volume.</p>
    {request.loading ? <p>Loading retained evidence…</p> : request.error ? <p role="alert">
      {request.error}
    </p> : !data || data.status !== 'available' ? <p>
      {data?.detail || 'No retained evidence available.'}
    </p> : <>
      <label className="block text-sm">Port area <select
        className="ml-3 rounded border border-edge bg-ink p-2"
        value={regionId}
        onChange={e => setRegionId(e.target.value)}
      >
        {data.ais.regions.map(r => <option
          key={r.id}
          value={r.id}
        >
          {r.name}
        </option>)}
      </select></label>
      <p className="text-xs text-muted">{region?.note}</p>
      <div className="grid gap-3 sm:grid-cols-4">
        {[
          [
            'Observed identities',
            region?.observed_vessels
          ],
          [
            'Unclassified identities',
            region?.unclassified_vessels
          ],
          [
            'Apparent tanker area exits',
            region?.terminal_departures
          ],
          [
            'Confirmed tanker departures',
            region?.confirmed_tanker_departures
          ]
        ].map(([label, v]) => <div
          key={String(label)}
          className="rounded border border-edge p-3"
        >
          <p className="text-xs text-muted">
            {label}
          </p>
          <p className="text-xl">
            {show(v)}
          </p>
        </div>)}
      </div>
      <p className="text-xs text-muted">Retained AIS observations: {show(region?.coverage_start)} to {show(region?.latest_observation)} · Age: {show(region?.freshness_age_hours)} hours · {region?.freshness} · Finnish poll: {data.feed.poll_status}, last success {show(data.feed.last_success_at)}. {region?.scope_confidence}</p>
      <div className="grid gap-4 xl:grid-cols-2">
        <div>
          <h3 className="font-medium">Observed AIS identities · sampled UTC days</h3>
          {observed.length ? <PhysicalChart
            data={russianCalendarHistory(
              observed,
              [
                'observed_vessels',
                'ais_tanker_identities',
                'unclassified_vessels'
              ],
              365
            )}
            unit="vessel identities"
            series={[
              {
                key: 'observed_vessels',
                name: 'All observed',
                color: '#4cc9f0'
              },
              {
                key: 'ais_tanker_identities',
                name: 'AIS tanker labels',
                color: '#f5b942'
              },
              {
                key: 'unclassified_vessels',
                name: 'Unclassified',
                color: '#94a3b8'
              }
            ]}
          /> : <p className="text-sm text-muted">No received AIS observations for this area.</p>}
          <p className="text-xs text-muted">Latest 365 calendar days ending at the latest observation. Missing days remain blank; reception is incomplete.</p>
        </div>
      <div>
          <h3 className="font-medium">PortWatch modelled tanker payload · tonnes</h3>
          {modelled.length ? <PhysicalChart
            data={russianCalendarHistory(
              modelled,
              ['estimated_tanker_payload_tonnes'],
              730
            )}
            unit="modelled tonnes"
            series={[{
              key: 'estimated_tanker_payload_tonnes',
              name: 'Estimated tanker payload',
              color: '#b48aff'
            }]}
          /> : <p className="text-sm text-muted">No matching collected PortWatch series available.</p>}
          <p className="text-xs text-muted">Latest 730 calendar days ending at the latest report; missing days remain blank. Latest date {show(last?.date)}, fetched {show(last?.retrieved_at)} · {show(last?.source_age_days)} days old · {show(last?.freshness)} · Quality {show(last?.quality_flag)} · {last?.provisional ? 'provisional' : 'non-provisional'}. Apparent tanker calls {show(last?.tanker_port_calls)}; 7D calls {show(last?.calls_7d)}; statistical activity z-score {show(last?.activity_z1y)}. An anomaly is not a confirmed disruption.</p>
        </div>
      </div>
      <p className="text-xs text-muted">PortWatch collection: {data.portwatch.status}. {data.portwatch.note} <a
        href="https://portwatch.imf.org/"
        className="text-accent-text underline"
      >Sources: UN Global Platform; IMF PortWatch</a></p>
      {data.gfw && <details>
        <summary className="cursor-pointer">GFW activity · separate delayed AIS sample</summary>
        <p className="text-xs text-muted">{data.gfw.status} · {data.gfw.note}</p>
        <p className="text-xs">Observed identities {show(gfw?.observed_vessel_count)} · AIS-classified tanker identities {show(gfw?.known_tanker_count)} · Unclassified identities {show(gfw?.unknown_vessel_count)} · latest date {show(gfw?.latest_observation)} · {gfw?.freshness}. Classified tanker count does not establish absence of tankers among unknown types.</p>
        {gfw?.products.map(p => <p
          className="text-xs"
          key={p.product}
        >{p.product}: {p.status} · query coverage {p.covered_days}/{p.target_days} target days</p>)}
        <a
          href="https://globalfishingwatch.org/our-apis/"
          className="text-xs text-accent-text underline"
        >Global Fishing Watch · CC BY-NC 4.0</a>
      </details>}
      <details>
        <summary className="cursor-pointer">Observed vessels and self-reported intended destinations</summary>
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr>
                {[
                  'Vessel / identifier',
                  'Class / source',
                  'Latest observation',
                  'Intended destination / report time'
                ].map(h => <th
                  className="p-2"
                  key={h}
                >
                  {h}
                </th>)}
              </tr>
            </thead>
            <tbody>
              {data.ais.vessels.filter(v => v.region_id === regionId).map(v => <tr
                key={v.mmsi}
                className="border-t border-edge"
              >
                <td className="p-2">{v.name || v.mmsi}<br/>MMSI {v.mmsi} · IMO {show(v.imo)}</td>
                <td>{v.classification} · {v.source}</td>
                <td>{v.timestamp}<br/>{v.source_url && <a
                  href={v.source_url}
                  className="text-accent-text underline"
                >Source</a>} · Evidence {v.id.slice(
                  0,
                  12
                )}</td>
                <td>
                  {show(v.destination)}
                  <br/>
                  {show(v.destination_timestamp)}
                  <br/>
                  {v.destination_basis}
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
      </details>
      <details>
        <summary className="cursor-pointer">Movement and abnormal-reception evidence</summary>
        <p className="text-xs text-muted">Latest 100 events per area. Reception gaps do not establish deliberate AIS disabling.</p>
        {data.ais.events.filter(e => e.region_id === regionId).map(e => <p
          className="text-xs"
          key={e.event_id}
        >{e.timestamp} · {e.type} · {e.independently_confirmed ? 'matched independent confirmation' : 'AIS evidence only'} · Evidence {e.evidence.map(id => id.slice(
          0,
          12
        )).join(', ')}</p>)}
        {data.portwatch.disruptions.filter(e => e.region_ids?.includes(regionId)).map(e => <p key={e.event_id}><a
          href={e.source_url}
          className="text-accent-text underline"
        >
          {e.title}
        </a> · Source disruption notice; terminal operation impact unverified.</p>)}
      </details>
      <details>
        <summary className="cursor-pointer">Sanctioned-vessel indicators · exact valid IMO matches</summary>
        <p className="text-xs text-muted">Official list snapshots where available; AIS identity unverified. No match does not establish clearance.</p>
        {Object.entries(data.ais.sanctions.coverage).map(([authority, s]) => <p
          className="text-xs"
          key={authority}
        >{authority}: {s.status} · retrieved {show(s.fetched_at)}</p>)}
        {data.ais.sanctions.matches.filter(m => data.ais.vessels.some(v => v.region_id === regionId && v.mmsi === m.mmsi && v.imo === m.imo)).map((m, i) => <p
          className="text-xs"
          key={i}
        ><a
          href={m.source_url}
          className="text-accent-text underline"
        >{m.authority} {m.reference_id}</a> · IMO {m.imo}{m.stale ? ' · stale snapshot' : ''}</p>)}
      </details>
      <details>
        <summary className="cursor-pointer">Confirmed customs-reported quantities · latest month per series</summary>
        <p className="text-xs text-muted">{data.customs.status} · {data.customs.note}</p>
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr>
                {[
                  'Source / reporter',
                  'Product / flow',
                  'Month / partner',
                  'Reported quantity',
                  'Partner basis / retrieval'
                ].map(h => <th
                  key={h}
                  className="p-2"
                >
                  {h}
                </th>)}
              </tr>
            </thead>
            <tbody>
              {data.customs.series.flatMap((s, i) => s.rows.map((r, j) => <tr
                key={`${i}-${j}`}
                className="border-t border-edge"
              >
                <td className="p-2"><a
                  href={r.source_url}
                  className="text-accent-text underline"
                >
                  {s.source}
                </a> · {s.reporter}</td>
                <td>{s.product} · {s.flow}<br/>{s.measure}</td>
                <td>{r.period} · {r.partner}</td>
                <td>{show(r.value)} {s.unit}</td>
                <td>
                  {r.partner_basis}
                  <br/>
                  {r.fetched_at}
                </td>
              </tr>))}
            </tbody>
          </table>
        </div>
      </details>
      {data.norwegian_transit && <details>
        <summary className="cursor-pointer">Norwegian AIS transit context</summary>
        <p className="text-xs text-muted">{data.norwegian_transit.status} · {data.norwegian_transit.freshness} · latest observation {show(data.norwegian_transit.latest_observation)} · retrieved {show(data.norwegian_transit.last_success_at)}. {data.norwegian_transit.note}</p>
        {data.norwegian_transit.positions.map(p => <p
          className="text-xs"
          key={p.id}
        ><a
          href={p.source_url}
          className="text-accent-text underline"
        >MMSI {p.mmsi}</a> · {p.timestamp} · {p.latitude}, {p.longitude} · {p.classification} · {p.stream || 'receiver origin unavailable'}</p>)}
      </details>}
      <details>
        <summary className="cursor-pointer">Metric availability and verified source access</summary>
        <table className="w-full text-left text-xs">
          <tbody>
            {data.metrics.map(m => <tr key={m.metric}>
              <td className="p-2">
                {m.metric}
              </td>
              <td>
                {m.status}
              </td>
              <td>
                {m.basis}
              </td>
            </tr>)}
          </tbody>
        </table>
        {Object.entries(data.source_review).map(([name, s]) => <div
          className="mt-3 text-xs"
          key={name}
        ><a
          href={s.url}
          className="text-accent-text underline"
        >
            {name}
          </a> · {s.status} · {s.license}<p>{s.coverage} {s.history}</p><p>
            {s.automation}
          </p></div>)}
        <p className="mt-3 text-xs"><a
          href="https://www.digitraffic.fi/en/marine-traffic/"
          className="text-accent-text underline"
        >Fintraffic / Digitraffic</a> · <a
          href="https://creativecommons.org/licenses/by/4.0/"
          className="text-accent-text underline"
        >CC BY 4.0</a> · Modified: geographically selected, normalized and classified AIS data; accuracy and continuity not guaranteed.</p>
        <ul className="mt-3 list-disc pl-5 text-xs text-muted">
          {data.limitations.map(n => <li key={n}>
            {n}
          </li>)}
        </ul>
        <p className="mt-3 text-xs text-muted">Prepared {data.computed_at} · AIS methodology {data.ais.methodology_id} · Raw messages {data.ais.raw_count} · Rejected messages {data.ais.rejected_count} · Revision {data.revision}. Preparation does not imply upstream freshness.</p>
      </details>
    </>}
  </section>
}
