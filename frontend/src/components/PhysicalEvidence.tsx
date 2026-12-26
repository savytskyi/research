import { useState, type ReactNode } from 'react'
import { dataAge, freshness, safeSourceUrl, observationTime, observationAgeReference, hasNumericSeries } from '../lib/physical'
import { TimeSeriesChart, type ChartSeries } from './TimeSeriesChart'
import { NoData } from './LoadingState'
import type { TimePoint } from '../../shared/types/data'
import type { PhysicalRow, PhysicalSource } from '../../shared/types/physical'
import { DataFreshness } from './DataFreshness'
import { panel } from './ResearchControls'

export function PhysicalBadge({ children, kind = 'observed' }: { children: ReactNode; kind?: string }) {
  const color = [
    'stale',
    'conflicting'
  ].includes(kind) ? 'border-amber-500/40 bg-amber-500/10 text-amber-200' : kind === 'inferred' ? 'border-violet-400/40 bg-violet-400/10 text-violet-200' : kind === 'unavailable' ? 'border-edge bg-hover text-muted' : 'border-cyan/30 bg-cyan/10 text-cyan'
  return <span className={`inline-block rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wide ${color}`}>{children}</span>
}
export function PhysicalPanel({ title, children, id, sources }: { title: string; children: ReactNode; id?: string; sources?: string[] }) {
  return <section
    id={id}
    className={`${panel} scroll-mt-24 space-y-stack`}
  >
    <div>
      <h2 className="text-section font-semibold">
        {title}
      </h2>
      {sources?.length ? <DataFreshness
        sources={sources}
        className="mt-0.5"
      /> : null}
    </div>
    {children}
  </section>
}
export function SourceLink({ url, label = 'Source ↗' }: { url?: string; label?: string }) {
  const safe = safeSourceUrl(url)
  return safe ? <a
    className="text-accent-text underline"
    href={safe}
    target="_blank"
    rel="noreferrer"
  >
    {label}
  </a> : <span className="text-muted">Source link unavailable</span>
}
export function ObservationDates({ row, threshold, now, official = false }: { row?: PhysicalRow; threshold: number; now: number; official?: boolean }) {
  const observation = observationTime(row)
  const reference = observationAgeReference(row) || (official ? row?.published_at || row?.publication_date : '')
  const age = dataAge(reference, now)
  const state = freshness(reference, threshold, now)
  return <div className="space-y-1 break-words text-xs text-muted">
    <p>Observation: {observation || 'Unknown'}{official ? ` · Published: ${row?.published_at || (row?.publication_date ? `${row.publication_date} (date only)` : 'Unknown')}` : ''}</p>
    {row?.observation_end_at ? <p>Observation end: {row.observation_end_at} · Precision: {row.time_precision || 'Unknown'}</p> : null}
    <p>Retrieved: {row?.retrieved_at || row?.downloaded_at || 'Unknown'} · Available: {row?.available_at || 'Unknown'}</p>
    <p>{observation ? 'Data age' : official ? 'Publication age (effective observation unknown)' : 'Data age'}: {age == null ? 'Unknown' : `${age.toFixed(1)} days`} · <PhysicalBadge kind={state}>
      {state === 'observed' ? 'within freshness window' : state}
    </PhysicalBadge></p>
    {reference && Date.parse(reference) > now ? <p className="text-amber-200">Future timestamp; freshness unavailable.</p> : null}
    {row?.expected_delay_hours ? <p className="text-amber-200">Configured source delay: {row.expected_delay_hours} hours · Not real-time</p> : null}
    <p>Stale after {threshold} {reference && /^\d{4}-\d{2}-\d{2}$/.test(reference) ? 'UTC calendar days' : 'elapsed days'} · UTC dates{row?.availability_quality ? ` · Availability: ${row.availability_quality}` : ''}</p>
  </div>
}
export function SourceHealth({ source }: { source: PhysicalSource }) {
  const health = source.health
  return <div className="space-y-1 break-words text-xs text-muted">
    <p>Collector: <PhysicalBadge kind={health.poll_status === 'ok' ? 'observed' : 'unavailable'}>
      {health.poll_status || 'unavailable'}
    </PhysicalBadge> · Last check: {health.checked_at || 'Unknown'}</p>
    {source.error ? <p className="text-amber-200">{source.error}</p> : null}
    {health.detail ? <p className="break-words">{health.detail}</p> : null}
    {health.poll_status !== 'ok' && source.rows.length > 0 ? <p className="text-amber-200">
      {health.poll_status === 'partial' ? 'Partial refresh; some stored records may not have been refreshed.' : 'Showing previously stored observations; the latest collection did not succeed.'}
    </p> : null}
  </div>
}
export function EvidenceRows({ rows, threshold, now, kind, historical = false }: {
  rows: PhysicalRow[];
  threshold: number;
  now: number;
  kind: 'official' | 'observed';
  historical?: boolean
}) {
  const [page, setPage] = useState(0)
  const currentPage = Math.min(page, Math.max(0, Math.ceil(rows.length / 25) - 1))
  const visible = [...rows].reverse().slice(currentPage * 25, (currentPage + 1) * 25)
  if (!rows.length) return <p className="text-sm text-muted">
    {kind === 'official' ? 'No official announcement available for this asset or Yanbu.' : 'No observations available. Missing data do not mean zero activity.'}
  </p>
  return <div className="space-y-3">
    {rows.length > 25 ? <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
      <span>Records {currentPage * 25 + 1}–{Math.min(
        (currentPage + 1) * 25,
        rows.length
      )} of {rows.length}</span>
      <button
        className="rounded border border-edge px-3 py-2 disabled:opacity-40"
        disabled={currentPage === 0}
        onClick={() => setPage(currentPage - 1)}
      >Newer records</button>
      <button
        className="rounded border border-edge px-3 py-2 disabled:opacity-40"
        disabled={(currentPage + 1) * 25 >= rows.length}
        onClick={() => setPage(currentPage + 1)}
      >Older records</button>
    </div> : null}
    <div className="max-h-[600px] space-y-3 overflow-y-auto">
      {visible.map((row, index) => <article
        key={row.revision_id || `${row.date}-${index}`}
        className="space-y-2 rounded-lg border border-edge p-3 text-sm"
      >
      <div className="flex flex-wrap items-center gap-2">
          <PhysicalBadge kind={kind}>
            {kind}
          </PhysicalBadge>
          <span>
            {row.source}
          </span>
          {historical ? <PhysicalBadge kind="unavailable">Superseded revision · not current</PhysicalBadge> : null}
          <SourceLink url={row.source_url} />
        </div>
      <h3 className="break-words font-medium">{row.title || row.scene_id || row.metric || row.product || 'Observation'}</h3>
      {kind === 'official' ? <>
          <p>
            {row.claim_text}
          </p>
          <p className="text-xs text-muted">Evidence: {row.source_class} · Event / claim type: {row.claim_type}{row.value ? ` · Reported quantity: ${row.value} ${row.unit} (not inferred lost supply)` : ''}</p>
          <p className="text-xs text-muted">Collector claim label: {row.claimed_status || 'unknown'} · {row.asset_id || row.region_id || 'Attribution unknown'} · Effective from: {row.effective_from || 'Unknown'}</p>
        </> : <p className="text-xs text-muted">{row.roi_id || row.zone_id || row.port_name} · {row.processing_status || row.vessel_type || row.vessel_category}{row.value !== undefined && row.value !== '' ? ` · ${row.value} ${row.unit}` : ''}</p>}
      {row.source === 'gfw' ? <p className="text-xs text-muted">Vessel: {row.vessel_name || row.vessel_id || 'Unknown'} · Type: {row.vessel_type || 'Unknown'} · Visit confidence: {row.confidence || 'Unknown'}{row.hours !== undefined && row.hours !== '' ? ` · AIS presence: ${row.hours} hours` : ''}{row.detections !== undefined && row.detections !== '' ? ` · SAR detections: ${row.detections}` : ''}</p> : null}
      <ObservationDates row={row} threshold={threshold} now={now} official={kind === 'official'} />
      {row.catalogue_published_at ? <p className="text-xs text-muted">Catalogue publication: {row.catalogue_published_at}</p> : null}
      <p className="text-xs text-muted">{row.quality_notes}</p>
      <details className="text-xs text-muted">
          <summary className="cursor-pointer">Record provenance</summary>
          <dl className="mt-2 space-y-1 break-all">
            {[
              'record_id',
              'revision_id',
              'source_record_id',
              'raw_path',
              'raw_sha256',
              'classifier_version',
              'matched_rules_json',
              'matched_keywords_json',
              'dataset',
              'source_field',
              'methodology_id',
              'zone_sha256',
              'quality_flag'
            ].filter(key => row[key]).map(key => <div key={key}>
              <dt className="font-semibold">
                {key}
              </dt>
              <dd>
                {row[key]}
              </dd>
            </div>)}
          </dl>
        </details>
    </article>)}
    </div>
  </div>
}

export function PhysicalChart({ data, series, unit }: { data: TimePoint[]; series: ChartSeries[]; unit: string }) {
  return hasNumericSeries(data, series.map(item => item.key))
    ? <TimeSeriesChart data={data} series={series} unit={unit} height={300} />
    : <NoData label="No comparable numeric observations available for this chart." />
}

export function EvidenceReferences({ title, references, records }: { title: string; references: string[]; records: Record<string, PhysicalRow> }) {
  return <details className="text-sm"><summary className="cursor-pointer text-accent-text">{title} ({references.length})</summary>
    {references.length ? <ul className="mt-3 max-h-72 space-y-3 overflow-auto">{references.map(ref => {
      const row = records[ref]
      return <li className="space-y-1 rounded border border-edge p-3 text-xs" key={ref}>
        <p>{row?.source || ref.split(':')[0]} · {row ? observationTime(row) || row.published_at || 'Observation time unknown' : 'Referenced revision unavailable in current source generation'}</p>
        {row?.claim_text ? <p>{row.claim_text}</p> : null}
        {row?.source_url ? <SourceLink url={row.source_url} /> : null}
        <p className="break-all text-muted">{ref}</p>
      </li>
    })}</ul> : <p className="mt-2 text-xs text-muted">No decision references recorded.</p>}
  </details>
}
