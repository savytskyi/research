import { useState } from 'react'
import { COMPARISON_KEY, type PhysicalResponse, type PhysicalRow } from '../../shared/types/physical'
import { useApi } from '../hooks/useApi'
import { fetchJson } from '../lib/http'
import { PhysicalPanel, SourceHealth, SourceLink, ObservationDates } from './PhysicalEvidence'
import { freshness } from '../lib/physical'
import { satelliteAgeReference, satelliteHealth } from '../lib/satelliteEvidence'

function ComparisonRecord({ row }: { row: PhysicalRow }) {
  const query = new URLSearchParams(COMPARISON_KEY.map(column => [column, row[column]])).toString()
  const { data, error } = useApi(signal => fetchJson<PhysicalRow>(`/api/physical/satellite-comparison?${query}`, { signal }), [query])
  if (error) return <p>{error}</p>
  return data ? <pre className="whitespace-pre-wrap break-all">{JSON.stringify(data, null, 2)}</pre> : <p>Loading…</p>
}

function ComparisonDetails({ row }: { row: PhysicalRow }) {
  const [open, setOpen] = useState(false)
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Method and evidence references</summary>
    {open ? <ComparisonRecord row={row} /> : null}
  </details>
}

export function SatelliteEvidence({ data, now }: { data: PhysicalResponse; now: number }) {
  const [region, setRegion] = useState('')
  const [source, setSource] = useState<'firms' | 'gdacs' | 'flare_context'>('firms')
  const inputs = data.satelliteEvidence
  const all = Object.values(inputs ?? {}).flatMap(s => s.rows)
  const roiNames = new Map<string, string>()
  for (const r of data.satelliteRegions?.rois ?? []) roiNames.set(r.id, r.name)
  for (const r of all) {
    try {
      roiNames.set(r.roi_id, JSON.parse(r.roi_json).name || r.roi_id)
    } catch {
      roiNames.set(r.roi_id, r.roi_id)
    }
  }
  for (const r of data.satelliteIndicators ?? []) if (!roiNames.has(r.roi_id)) roiNames.set(r.roi_id, r.roi_id)
  const input = inputs?.[source]
  const selected = (r: PhysicalRow) => r.source === source && (!region || r.roi_id === region)
  const rows = all.filter(selected).sort((a, b) => b.observed_at.localeCompare(a.observed_at))
  const changes = (data.satelliteIndicators ?? []).filter(selected)
  const coverage = (data.satelliteCoverage ?? []).filter(r => r.source === source && (!region || r.roi_id === region || r.roi_id === 'configured_rois'))
  const annual = source === 'flare_context'
  const health = input ? satelliteHealth(input.health, source, now) : null
  return <PhysicalPanel
    sources={[
      'firms',
      'gdacs',
      'copernicus',
      'flare_context'
    ]}
    id="thermal-disaster"
    title="Satellite & disaster evidence · separate from official claims"
  >
    <p className="text-sm text-muted">A thermal anomaly is not proof of an explosion. Flaring is not a direct measure of oil production. Absence of
      detection does not establish normal operation. News mentions are not independent physical confirmation.</p>
    <div className="flex flex-wrap gap-3 text-sm">
      <label>Source <select
        className="bg-ink border border-edge p-2"
        value={source}
        onChange={e => setSource(e.target.value as typeof source)}
      >
        <option value="firms">NASA FIRMS · thermal detections</option>
        <option value="gdacs">GDACS · disaster alerts</option>
        <option value="flare_context">World Bank / NOAA · annual flaring context</option>
      </select></label>
      <label>Monitoring area <select
        className="bg-ink border border-edge p-2"
        value={region}
        onChange={e => setRegion(e.target.value)}
      >
        <option value="">All configured areas</option>
        {[...roiNames].sort().map(([id, name]) => <option
          key={id}
          value={id}
        >
          {name}
        </option>)}
      </select></label>
    </div>
    {input ? <SourceHealth source={input} /> : <p>Satellite evidence has not been prepared. Run python sync_all.py.</p>}
    {input && health ? <p className="text-xs text-muted">Observation freshness now: {health.observation} · {source === 'gdacs' ? 'Feed' : 'Successful collection'} freshness now: {health.poll} · Feed published: {input.health.feed_published_at || 'Not supplied'}</p> : null}
    <details>
      <summary className="text-sm text-accent-text">Geographic coverage and gaps</summary>
      {(data.satelliteRegions?.coverage_gaps ?? ['Prepared geography unavailable until sync.']).map(gap => <p
        className="text-xs text-muted"
        key={gap}
      >
        {gap}
      </p>)}
      {(data.satelliteRegions?.rois ?? []).filter(r => !region || r.id === region).map(r => <p
        className="text-xs text-muted"
        key={r.roi_sha256}
      >{r.name} · Geometry {r.roi_sha256.slice(
        0,
        12
      )} · {r.geometry_method}</p>)}
    </details>
    <p className="text-xs text-muted">{annual ? 'Annual historical estimates; observation dates cover a year. They do not describe current operations.' : source === 'gdacs' ? 'Global Disaster Awareness and Coordination System, GDACS. Event points and bounding boxes identify proximity, not infrastructure damage. RSS and bounded historical SEARCH records can describe the same event or episode; they are not independent confirmations or complete disaster history.' : 'VIIRS nominal 375 m pixels; actual scan/track size varies. Confidence describes the detection, not its cause. Low confidence rows are retained but excluded from count indicators.'} Overlapping areas repeat observations and must not be summed.</p>
    <p className="text-xs text-muted">Prepared collection records: {coverage.length}. Successful queries do not establish cloud-free views or complete satellite overpasses. Changed polygons and sensor
      products have separate histories. Nightfire access requires a license; GDELT is deferred and supplies no physical confirmation.</p>
    <details>
      <summary className="cursor-pointer text-accent-text text-sm">Historical comparisons ({changes.length})</summary>
      <p className="text-xs text-muted my-2">FIRMS compares seven settled query days with the previous 28 using the same product and geometry. All 35 query days
        are required; missing days suppress numeric comparisons. FRP sums are sampled MW, not energy. Annual
        comparisons use the same flare site in consecutive years.</p>
      <p className="text-xs text-muted">Showing up to 100 comparisons for the selected area. Browser samples are bounded per area/product during sync; full
        observations and comparisons remain in local source datasets.</p>
      <div className="max-h-80 overflow-auto space-y-3">
        {changes.slice(
          0,
          100
        ).map((r, i) => <div
          className="text-xs border-b border-edge pb-2"
          key={`${r.roi_sha256}-${r.source_record_id}-${i}`}
        >
        <p>{roiNames.get(r.roi_id) || r.roi_id} {r.source_record_id} · {r.status.replaceAll(
            '_',
            ' '
          )} · {freshness(
            r.as_of_at,
            3,
            now
          ) === 'stale' ? 'Comparison preparation is stale' : 'Prepared'} {r.as_of_at}</p>
        <p>Current: {r.current_start} – {r.current_end} · Baseline: {r.baseline_start || 'Unknown'} – {r.baseline_end || 'Unknown'}</p>
        <p>{annual ? `Annual flare estimate: ${r.current_value} · Prior: ${r.baseline_value || 'Unknown'} ${r.unit}` : `Queried days: ${r.current_days}/7 and ${r.baseline_days}/28 · Mean detections/day: ${r.current_daily_mean || 'Unknown'} · Prior: ${r.baseline_daily_mean || 'Unknown'}`} · Difference: {r.difference || 'Unknown'} · Ratio: {r.ratio || 'Undefined'}</p>
        <ComparisonDetails row={r} />
      </div>)}
      </div>
    </details>
    <p className="text-xs text-muted">{rows.length} prepared evidence rows · showing latest 100. Full history remains in local source datasets. Cause and asset impact
      require manual review. Regional windows include neighboring land; field centroids and terminal polygons are not surveyed infrastructure boundaries.</p>
    <div className="max-h-[600px] overflow-auto space-y-4">
      {rows.slice(
        0,
        100
      ).map(r => <article
        key={r.revision_id}
        className="rounded-lg border border-edge p-3 space-y-2 text-xs"
      >
      <p className="font-semibold">{r.title || r.event_type} · {roiNames.get(r.roi_id) || r.roi_id}</p>
      <p>{r.latitude}, {r.longitude} · {r.spatial_match} · {r.location_precision}</p>
      <p>Collection membership: {r.collection_membership?.replaceAll('_', ' ') || 'Unknown'} · Presence in a feed does not confirm ongoing activity.</p>
      {source === 'firms' ? <p>Confidence: {r.confidence} · FRP: {r.frp_mw || 'Unknown'} MW · Scan/track: {r.scan_km}/{r.track_km} km · {r.daynight} · {r.product} {r.processing_version}</p> : annual ? <p>Source-estimated flared gas: {r.value} {r.unit} · Historical context</p> : <p>Alert: {r.alert_level} · Score: {r.alert_score} · Severity: {r.severity} {r.severity_unit} · Event: {r.source_record_id} · Published: {r.published_at}</p>}
      <p>Geometry version: {r.roi_sha256?.slice(0,12)} · Product: {r.product}</p>
      <ObservationDates row={{...r, age_reference_at: satelliteAgeReference(r)}} threshold={annual ? 730 : 3} now={now} />
        <SourceLink url={r.source_url} />
      <details><summary>Provenance and source metadata</summary><pre className="whitespace-pre-wrap break-all">{JSON.stringify(r, null, 2)}</pre></details>
    </article>)}
      {!rows.length ? <p>No matched observations available. Missing data do not establish normal operation.</p> : null}
    </div>
  </PhysicalPanel>
}
