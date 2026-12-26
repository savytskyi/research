import { useApi } from '../hooks/useApi'
import { delayInfo, delayStatus, findingLabels, normalizationPlan, type DelayStatus } from '../../shared/lib/dataQuality'
import { energyApi } from '../lib/energy'
import type { EnergySeries } from '../../shared/types/energy'
import { ErrorState, LoadingState } from './LoadingState'
import { LabelBadge } from './SignalBadge'

const qualityTone = { ok: 'positive', warning: 'warning', error: 'negative' } as const

function day(value: string | null | undefined) {
  return value ? value.slice(0, 10) : null
}

/** Freshness class, validation status and provenance for one normalized series. */
export function SeriesQualityStrip({ meta }: { meta: EnergySeries }) {
  const delay = delayStatus(meta)
  const info = delayInfo[delay.status]
  const quality = meta.quality
  const provenance = meta.provenance
  const plan = normalizationPlan(meta)
  const flagged = quality?.findings.filter(f => f.severity !== 'info') || []
  const notes = quality?.findings.filter(f => f.severity === 'info') || []
  return <div className="space-y-2 text-xs text-muted">
    <div className="flex flex-wrap items-center gap-2">
      <span title={`${info.detail}${delay.syncAgeDays != null ? ` Last successful ${delay.syncEvidence === 'upstream' ? 'collection' : 'normalization'} ${delay.syncAgeDays.toFixed(1)} days ago.` : ''}`}>
        <LabelBadge
          label={info.label}
          tone={info.tone}
        />
      </span>
      {quality ? <span title={`Validation ruleset ${quality.ruleset}`}><LabelBadge
        tone={qualityTone[quality.status]}
        label={quality.status === 'ok' ? 'Validation OK' : `${flagged.length} validation ${quality.status === 'error' ? 'error' : 'warning'}${flagged.length === 1 ? '' : 's'}`}
      /></span>
        : <LabelBadge label="Validation pending next sync" />}
      {provenance ? <LabelBadge label={`${provenance.aggregation_level.replace('_', ' ')} level`} /> : null}
      {plan.method !== 'identity' ? <span title={plan.note || `value × ${plan.factor}`}>
        <LabelBadge label={`Canonical unit ${plan.target_unit}`} />
      </span> : null}
    </div>
    {provenance ? <p>
      Source units: {provenance.original_units.join(', ') || 'not recorded'} · Source publication/update: {day(provenance.latest_source_updated_at) || 'not reported by source'} ·
      First ingested {day(provenance.first_ingested_at) || '—'}, latest {day(provenance.latest_ingested_at) || '—'} ·
      {' '}{provenance.revised_periods ? `${provenance.revised_periods} revised periods` : 'no revisions recorded'}
      {provenance.vintage_records ? ` · ${provenance.vintage_records} official vintage records` : ''}
      {plan.note ? ` · ${plan.note}` : ''}
    </p> : null}
    {flagged.length || notes.length ? <details>
      <summary className="cursor-pointer">{flagged.length ? `${flagged.length} validation findings` : `${notes.length} quality notes`} · originals are never altered</summary>
      <ul className="mt-2 space-y-1">
        {[
          ...flagged,
          ...notes
        ].map((f, i) => <li
          key={i}
          className={f.severity === 'error' ? 'text-negative' : f.severity === 'warning' ? 'text-amber-300' : ''}
        >
        {findingLabels[f.code] || f.code}{f.period ? ` · ${f.period.slice(0, 10)}` : ''}: {f.detail}</li>)}
      </ul>
    </details> : null}
  </div>
}

function Tile({ label, value, tone, title }: { label: string; value: number; tone?: string; title: string }) {
  return <div className="rounded border border-edge p-3" title={title}>
    <p className={`text-xl font-semibold tabular-nums ${value ? tone || '' : 'text-muted'}`}>{value.toLocaleString()}</p>
    <p className="text-xs text-muted">{label}</p>
  </div>
}

const broken: DelayStatus[] = ['sync_failed', 'sync_stale']

/** Compact health of the whole normalized catalog. */
export function DatasetHealthPanel() {
  const { data, loading, error } = useApi(energyApi.quality)
  if (loading) return <LoadingState label="Loading dataset health…" />
  if (error || !data) return <ErrorState message={error || 'Dataset health unavailable'} />
  const count = (...statuses: DelayStatus[]) => statuses.reduce((sum, s) => sum + (data.delay[s] || 0), 0)
  const failed = data.failed_syncs.filter(r => r.status === 'error').length
  const flaggedSources = data.sources.filter(s => s.broken || s.errors || s.warnings || s.delayed || s.missing)
  return <section className="space-y-4 rounded-xl border border-edge bg-panel p-4" aria-label="Dataset health">
    <div>
      <h2 className="text-lg font-semibold">Dataset health</h2>
      <p className="text-xs text-muted">{data.series.toLocaleString()} published series · catalog {data.published_at || 'not yet published'}. A source delay means our sync succeeded and the publisher has not released the next period; a broken sync means our job failed or stopped running.</p>
    </div>
    <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
      <Tile label="Current / within reporting lag" value={count('current', 'awaiting_release')} tone="text-positive" title={delayInfo.current.detail} />
      <Tile label="Source delayed" value={count('source_delayed')} tone="text-amber-300" title={delayInfo.source_delayed.detail} />
      <Tile label="Stale, sync unverified" value={count('unverified_delay')} tone="text-amber-300" title={delayInfo.unverified_delay.detail} />
      <Tile label="Broken sync" value={count(...broken)} tone="text-negative" title={`${delayInfo.sync_failed.detail} ${delayInfo.sync_stale.detail}`} />
      <Tile
        label="Validation errors"
        value={data.quality.error || 0}
        tone="text-negative"
        title="Impossible values, unit/metric mismatches, unit-scale breaks or future periods"
      />
      <Tile label="No numeric data" value={data.coverage.missing_series} tone="text-amber-300" title="Series without any numeric observation" />
    </div>
    <p className="text-xs text-muted">Coverage: {data.coverage.missing_period_series.toLocaleString()} series have missing periods and {data.coverage.missing_value_series.toLocaleString()} have explicit null values (left empty, never filled).
      {data.coverage.sources_without_data.length ? ` Sources without numeric data: ${data.coverage.sources_without_data.join(', ')}.` : ''}
      {data.quality.unchecked ? ` ${data.quality.unchecked.toLocaleString()} series await validation on the next sync.` : ''}</p>
    {data.failed_syncs.length ? <details className="text-xs">
      <summary className="cursor-pointer text-negative">{failed} failed and {data.failed_syncs.length - failed} partial dataset syncs</summary>
      <ul className="mt-2 space-y-1">
        {data.failed_syncs.map(r => <li
          key={`${r.source}/${r.dataset}`}
          className={r.status === 'error' ? 'text-negative' : 'text-amber-300'}
        >{r.source} / {r.dataset} ({r.status}): {r.detail || '—'}</li>)}
      </ul>
    </details> : null}
    {flaggedSources.length ? <div className="overflow-x-auto"><table className="w-full min-w-[640px] text-left text-xs">
      <thead>
        <tr className="text-muted">
          {[
            'Source',
            'Series',
            'Current',
            'Source delayed',
            'Broken sync',
            'No data',
            'Validation errors',
            'Warnings'
          ].map(h => <th
            key={h}
            className="py-1 pr-3 font-medium"
          >
            {h}
          </th>)}
        </tr>
      </thead>
      <tbody>{flaggedSources.map(s => <tr key={s.source} className="border-t border-edge tabular-nums">
        <td className="py-2 pr-3">{s.source}</td><td className="pr-3">{s.series}</td><td className="pr-3">{s.current}</td>
        <td className={`pr-3 ${s.delayed ? 'text-amber-300' : ''}`}>{s.delayed}</td><td className={`pr-3 ${s.broken ? 'text-negative' : ''}`}>{s.broken}</td>
        <td className="pr-3">{s.missing}</td><td className={`pr-3 ${s.errors ? 'text-negative' : ''}`}>{s.errors}</td><td>{s.warnings}</td></tr>)}</tbody>
    </table></div> : null}
    {data.issues.length ? <details className="text-xs">
      <summary className="cursor-pointer">Validation problems ({data.issues_total.toLocaleString()}; {Object.entries(data.findings).filter(([code]) => findingLabels[code]).map(([code, n]) => `${findingLabels[code]} ${n}`).join(' · ')})</summary>
      <ul className="mt-2 space-y-1">{data.issues.map((f, i) => <li key={i} className={f.severity === 'error' ? 'text-negative' : 'text-amber-300'}>
        {f.source} · {f.geography || '—'} · {f.title}{f.period ? ` · ${f.period.slice(0, 10)}` : ''}: {f.detail}</li>)}</ul>
      {data.issues_total > data.issues.length ? (
        <p className="mt-2 text-muted">
          Showing the {data.issues.length} most severe issues. Run <code>python -m backend.markets.energy.quality_report</code> to
          write up to 300 issues to <code>reports/data_quality.json</code>. Add <code>--source EIA</code> to limit the report to EIA.
        </p>
      ) : null}
    </details> : null}
  </section>
}
