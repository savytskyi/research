import { useState } from 'react'
import type { PhysicalRow, PhysicalSource, PhysicalResponse } from '../../shared/types/physical'
import { ngaRegions, ngaStatus, ngaDatasetUrl } from '../lib/nga'
import { ngaGeometry, ngaProximity, ngaWindows } from '../lib/ngaGeo'
import { NgaMap } from './NgaMap'
import { NgaSecurity } from './NgaSecurity'
import { PhysicalPanel, SourceHealth, SourceLink } from './PhysicalEvidence'

export function NgaWarnings({ source, history, now, coverage }: {
  coverage?: PhysicalResponse['ngaCoverage'];
  source?: PhysicalSource;
  history: PhysicalRow[];
  now: number
}) {
  const [mapSelected, setMapSelected] = useState('')
  const [showSecurity, setShowSecurity] = useState(false)
  const [region, setRegion] = useState('all')
  const [status, setStatus] = useState('active')
  const rows = source?.rows ?? []
  const matches = (row: PhysicalRow) => region === 'all' || ngaRegions(row).some(r => r.id === region)
  const visible = rows.filter(row => matches(row) && (status === 'all' || ngaStatus(
    row,
    now
  ) === status)).sort((a, b) => b.published_at.localeCompare(a.published_at))
  const regions = coverage?.regions.map(r => [
    r.id,
    r.name
  ] as const) ?? [...new Map(rows.flatMap(row => ngaRegions(row).map(r => [
    r.id,
    r.name
  ] as const))).entries()].sort((a,b) => a[1].localeCompare(b[1]))
  const stale = !source || source.health.poll_status !== 'ok' || !source.health.last_success_at || !Number.isFinite(Date.parse(source.health.last_success_at)) || now - Date.parse(source.health.last_success_at) > 24 * 3600_000
  const byRevision = new Map(history.map(row => [row.revision_id, row]))
  const current = new Set(rows.map(row => row.revision_id))
  const revisions = history.filter(row => matches(row) && ngaRegions(row).length && !current.has(row.revision_id))
  const card = (row: PhysicalRow, historical = false) => <article key={row.revision_id} className="space-y-2 rounded border border-edge p-3">
    <div className="flex flex-wrap justify-between gap-2">
      <h3 className="font-semibold">
        {row.warning_identifier}
      </h3>
      <span className="text-xs text-muted">{historical ? 'Superseded revision' : ngaStatus(
        row,
        now
      ).replaceAll(
        '_',
        ' '
      )} · {row.severity} review priority</span>
    </div>
    <p className="text-xs text-muted">Published {row.published_at} · NGA category: {row.warning_category} · NGA status: {row.source_status} · NAVAREA: {row.navarea || 'unknown'}</p>
    <p className="text-sm">{ngaRegions(row).map(r => r.name).join(' · ')}</p>
    <p className="text-xs text-muted">Relevant oil context: {[...new Set([
      ...ngaRegions(row).flatMap(r => r.oil_context),
      ...ngaProximity(row).map(asset=>asset.name)
    ])].join(' · ') || 'Unknown'}</p>
    <p className="text-xs text-muted">Geographic matching: {ngaRegions(row).map(r => `${r.name}: ${r.basis.join(', ').replaceAll(
      '_',
      ' '
    )}`).join(' · ') || (ngaProximity(row).length?'Infrastructure proximity; see distance rule':'Unknown')}</p>
    <p className="text-xs text-muted">Validity start: {row.valid_from || 'unknown'} · {ngaWindows(row).length?'Operation-window envelope end':'Source validity end'}: {row.valid_until || 'unknown'} · Warning expiry: {row.warning_expires_at || (row.validity_basis?.startsWith('explicit_self_cancellation_time') ? row.valid_until : '') || 'unknown'} · Cancelled at: {row.cancelled_at || 'unknown'} · Validity basis: {row.validity_basis}</p>
    {row.validity_text ? <pre className="whitespace-pre-wrap text-xs text-muted">Temporal wording: {row.validity_text}</pre> : null}
    <SourceLink url={ngaDatasetUrl(row)} label="NGA source dataset ↗" />
    <details>
      <summary className="cursor-pointer text-sm text-accent-text">Original NGA text and provenance</summary>
      <pre className="my-2 whitespace-pre-wrap break-words text-xs">
        {row.original_text}
      </pre>
      <p className="break-all text-xs text-muted">Raw response receipt: {row.raw_receipt_json} · Retrieved: {row.retrieved_at} · Revision: {row.revision_id} · Supersedes: {row.supersedes_revision_id || 'none'} · Cancellation reference: {row.cancellation_revision_id || 'none'} · Revision type: {row.revision_kind || 'historical'} · Rules: {row.rule_version} / {row.geography_version} · Priority rule: {row.severity_rule}</p>
    </details>
    {byRevision.get(row.cancellation_revision_id) ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Cancellation evidence</summary>
      <pre className="whitespace-pre-wrap text-xs">
        {byRevision.get(row.cancellation_revision_id)?.original_text}
      </pre>
      <SourceLink
        url={ngaDatasetUrl(byRevision.get(row.cancellation_revision_id)!)}
        label="NGA cancellation dataset ↗"
      />
    </details> : null}
    {ngaGeometry(row).features.some(feature=>feature.properties.distance_unit_basis==='maritime_mile_assumed_nautical')?<p className="text-xs text-muted">Geometry distance assumption: source wording “mile” is treated as a nautical mile in the local maritime screening
      calculation. Verify the original wording for navigation.</p>:null}
    {ngaWindows(row).length ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Operation windows and recurring schedule</summary>
      <ul className="space-y-2 text-xs text-muted">
        {ngaWindows(row).map((window,i)=><li key={i}>{window.from_at || 'Start unknown'} → {window.to_at || (window.open_end?'Until further notice / end unknown':'End unknown')} · Precision: {window.precision}{window.year_assumption?' · Publication-year calendar assumption':''}{window.recurrence.kind==='daily_utc'?` · Daily UTC ${window.recurrence.start_utc}–${window.recurrence.end_utc}${window.recurrence.overnight?' (overnight)':''}`:window.recurrence.kind==='daily_solar'?' · Sunrise–sunset; UTC times unknown':''}<p>
          {window.raw_text}
        </p></li>)}
      </ul>
    </details>:null}
    {ngaProximity(row).length ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Nearby oil infrastructure · local proximity rule</summary>
      <ul className="space-y-2 text-xs text-muted">
        {ngaProximity(row).map(asset=><li key={asset.id}><strong>
          {asset.name}
        </strong> · {asset.relation.replaceAll(
          '_',
          ' '
        )} · {asset.distance_nm.toFixed(3)} nautical miles from supplied geometry · Screening threshold {asset.threshold_nm} nautical miles<p>
            {asset.geometry_accuracy}
          </p><SourceLink url={asset.references[0]?.url}/></li>)}
      </ul>
      <p className="text-xs text-muted">Distance is a reproducible local calculation. Source position/area and asset geometry may be approximate; proximity is
        not confirmed asset exposure or supply loss.</p>
    </details>:null}
    {ngaGeometry(row).features.length ? <a
      href="#nga-warning-map"
      className="text-sm text-accent-text underline"
      onClick={()=>setMapSelected(row.record_id)}
    >Focus warning geometry on map</a>:<p className="text-xs text-muted">No parseable geometry; place-name context only.</p>}
    </article>
  return <PhysicalPanel sources={['nga']} id="nga" title="NGA maritime navigation warnings">
    <p className="text-sm text-muted">Official navigation warnings and reported vessel incidents, including HYDROPAC and HYDROLANT retransmissions.
      Oil-route relevance and severity are local review rules; market impact remains unestablished. A
      pipeline-operations notice, drill, light failure or vessel incident does not confirm lost oil supply.</p>
    <p className="text-xs text-muted">Priority: high for source mine/port-closure categories or security, piracy, attack and blockade keywords; medium for
      marine casualties, abandoned/derelict vessels, dangerous wrecks, GPS jamming, missile and gunnery operations;
      low otherwise; cancellation messages are informational. Keywords require review of the original wording.</p>
    <p className="text-xs text-muted">Geographic matches use explicit place names, source positions and explicitly described warning areas/tracks.
      Monitoring boundaries are approximate. Infrastructure distances use referenced port positions and terminal
      monitoring geometries; proximity does not confirm asset exposure.</p>
    {source ? <SourceHealth source={{
      ...source,
      health:{
        ...source.health,
        checked_at:source.health.checked_at || source.health.last_attempt_at
      }
    }} /> : <p className="text-sm text-muted">NGA has not been synchronized.</p>}
    {stale ? <p
      role="status"
      className="text-sm text-amber-200"
    >Current activity is unverified: the latest poll failed, is unavailable, or is older than 24 hours. Stored warning
      status refers to the last successful snapshot.</p> : null}
    <div className="flex flex-wrap gap-4">
      <label className="text-xs">Region <select
        className="rounded border border-edge bg-panel p-2"
        value={region}
        onChange={e => setRegion(e.target.value)}
      >
        <option value="all">All regions</option>
        {regions.map(([id,name]) => <option
          key={id}
          value={id}
        >
          {name}
        </option>)}
      </select></label>
      <label className="text-xs">Status <select
        className="rounded border border-edge bg-panel p-2"
        value={status}
        onChange={e => setStatus(e.target.value)}
      >
        {[
          [
            'active',
            'Active'
          ],
          [
            'all',
            'All statuses'
          ],
          [
            'cancelled',
            'Cancelled'
          ],
          [
            'expired_by_explicit_time',
            'Expired by explicit time'
          ],
          [
            'not_in_latest_active_snapshot',
            'Absent from latest snapshot'
          ]
        ].map(([id,name]) => <option
          key={id}
          value={id}
        >
          {name}
        </option>)}
      </select></label>
    </div>
    <p className="text-xs text-muted">{visible.length} warnings shown · Timeline ordered by source publication time, newest first · {rows.filter(r => ngaStatus(
      r,
      now
    ) === 'active').length} relevant active warnings in stored snapshot.</p>
    {coverage ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Collected regional coverage · {coverage.collected_at}</summary>
      <p className="text-xs text-muted">Counts overlap where monitoring areas overlap. Zero means no matched records in this snapshot.</p>
      <ul className="text-xs text-muted">
        {coverage.regions.map(r => <li key={r.id}>{r.name}: {rows.filter(row => ngaStatus(
          row,
          now
        ) === 'active' && ngaRegions(row).some(match => match.id === r.id)).length} active as of displayed time · {coverage.region_counts[r.id] ?? 0} retained current warnings</li>)}
      </ul>
    </details> : null}
    <div id="nga-warning-map">
      <NgaMap
        rows={visible}
        assets={coverage?.infrastructure?.assets ?? []}
        selected={visible.some(row=>row.record_id===mapSelected)?mapSelected:''}
        onSelect={setMapSelected}
      />
    </div>
    <div className="max-h-[800px] space-y-3 overflow-auto">
      {visible.length ? visible.map(row => card(row)) : <p className="text-sm text-muted">No collected warnings match. This does not establish absence of hazards or disruptions.</p>}
    </div>
    {revisions.length ? <details>
      <summary className="cursor-pointer text-sm text-accent-text">Superseded revisions ({revisions.length})</summary>
      <div className="max-h-[600px] space-y-3 overflow-auto">
        {revisions.map(row => card(
          row,
          true
        ))}
      </div>
    </details> : null}
    <button
      type="button"
      onClick={()=>setShowSecurity(value=>!value)}
      className="text-left text-sm text-accent-text underline"
    >{showSecurity?'Hide':'Show'} NGA historical security incidents and report catalog</button>
    {showSecurity?<NgaSecurity/>:null}
    {coverage?.security?.status==='failed'?<p className="text-xs text-amber-200">Security archive refresh failed; navigation warnings above have separate collection status. {coverage.security.detail}</p>:null}
    <p className="text-xs text-muted">Coverage: NGA’s public SMAPS feed; not every NAVAREA coordinator or coastal warning. NGA stopped ASAM updates on June
      30, 2024; its official archive is available separately as historical evidence. Source links open NGA datasets;
      number/year filters were ignored in live verification. Warning updates are event-driven; this system polls when
      sync_all.py runs. NGA text is attributed and retained; no API-specific reuse licence was found. <a
      className="text-accent-text underline"
      href="https://msi.nga.mil/NavWarnings"
      target="_blank"
      rel="noreferrer"
    >Official NGA warnings</a>.</p>
  </PhysicalPanel>
}
