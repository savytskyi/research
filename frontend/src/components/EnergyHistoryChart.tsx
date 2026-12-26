import { flowCoverageBreaks } from '../lib/entsog'
import { gasSeasonal, isGie } from '../lib/gie'
import { useMemo, useState } from 'react'
import type { EnergyHistory } from '../../shared/types/energy'
import { availableRanges, rangePoints, withGaps } from '../lib/energy'
import { TimeSeriesChart } from './TimeSeriesChart'
import { EnergySourceComparison } from './EnergySourceComparison'
import type { EnergySeries } from '../../shared/types/energy'
import { SegmentedControl } from './Controls'
import { SeriesQualityStrip } from './DataQuality'
import { DataFreshness } from './DataFreshness'
import { Link } from 'react-router-dom'
import { defaultRange, periodLabel, windowChange } from '../lib/energyExplorer'
import { Methodology, changeTone, compareHref } from './EnergyExplorer'
import { localNumber } from '../lib/numbers'


export function EnergyHistoryChart({ history, catalog }: { history: EnergyHistory; catalog?: EnergySeries[] }) {
  const { meta, points } = history
  const options = useMemo(() => availableRanges(points, meta.frequency), [points, meta.frequency])
  // Open on a recent window; the full history stays one click away under "All".
  const [requestedRange, setRange] = useState(() => history.meta.source === 'UN Comtrade' ? '5Y' : defaultRange(
    history.meta.frequency,
    availableRanges(
      history.points,
      history.meta.frequency
    )
  ))
  const range = options.includes(requestedRange) ? requestedRange : 'MAX'
  const windowed = useMemo(() => rangePoints(points, range), [points, range])
  const change = useMemo(() => windowChange(windowed), [windowed])
  const chart = useMemo(
    () => withGaps(
      meta.source === 'ENTSOG' ? flowCoverageBreaks(windowed) : windowed,
      meta.frequency
    ),
    [
      windowed,
      meta.frequency,
      meta.source
    ]
  )
  const stats = meta.summary
  const dailySeasonal = isGie(meta) && meta.source === 'GIE AGSI' && [
    'gasInStorage',
    'full'
  ].includes(String(meta.metadata.gie_field)) ? gasSeasonal(points) : null
  const seasonal = meta.metric === 'stocks' && meta.frequency === 'monthly'
    ? seasonalData(points, stats?.latest_date) : null
  const unitLabel = meta.unit === '%' ? 'pp' : meta.unit
  return <section className="rounded-xl border border-edge bg-panel space-y-3 p-3 lg:p-4" aria-label={`${meta.title} history`}>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h2 className="text-sm font-semibold leading-5 text-white">{meta.title}</h2>
        <p className="text-[11px] text-muted">{meta.source} · <span className="font-mono">
          {meta.source_series_id}
        </span> · {meta.frequency} · {meta.unit}{meta.country ? ` · ${meta.country}` : meta.region ? ` · ${meta.region}` : ''}</p>
        <DataFreshness catalog={[meta.source]} />
      </div>
      <SegmentedControl
        label="Historical time range"
        value={range}
        onChange={setRange}
        options={options.map(value => ({
          value,
          label: value === 'MAX' ? 'All' : value
        }))}
      />
    </div>
    <SeriesQualityStrip meta={meta} />
    {meta.source === 'ENTSOG' ? <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
      <p>Current <strong>{localNumber(meta.pipeline_summary?.current)} {meta.unit}</strong><span className="block text-xs text-muted">
        {meta.pipeline_summary?.date}
      </span></p>
      <p>7D average <strong>{localNumber(meta.pipeline_summary?.average_7d)} {meta.unit}</strong></p>
      <p>30D average <strong>{localNumber(meta.pipeline_summary?.average_30d)} {meta.unit}</strong></p>
      <p>YoY <strong>{localNumber(meta.pipeline_summary?.yoy_pct)}{meta.pipeline_summary?.yoy_pct != null ? '%' : ''}</strong></p>
    </div> : <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
      <p>{meta.source === 'UN Comtrade' ? 'Latest numeric' : 'Latest'} <strong>{localNumber(stats?.latest_value)} {meta.unit}</strong><span className="block text-xs text-muted">Observation {stats?.latest_date ? periodLabel(
        stats.latest_date,
        meta.frequency
      ) : 'none numeric'}</span></p>
      <p>Change · {range === 'MAX' ? 'all' : range} <strong className={changeTone(change?.abs)}>
        {change ? `${change.abs > 0 ? '+' : ''}${localNumber(change.abs)} ${unitLabel}` : '—'}
      </strong>{change?.pct != null ? <strong className={`ml-1 ${changeTone(change.pct)}`}>({change.pct > 0 ? '+' : ''}{change.pct.toFixed(1)}%)</strong> : null}
        <span className="block text-xs text-muted">
          {change ? `${periodLabel(
            change.startDate,
            meta.frequency
          )} → ${periodLabel(
            change.endDate,
            meta.frequency
          )}` : 'Fewer than two observations'}
        </span></p>
      <p>Previous period <strong>{localNumber(stats?.previous_change)} {unitLabel}</strong></p>
      <p>YoY <strong>
        {localNumber(stats?.yoy_pct)}
        {stats?.yoy_pct != null ? '%' : ''}
      </strong><span className="block text-xs text-muted">
          {stats?.yoy_basis}
        </span></p>
      {stats?.seasonal_average != null && meta.frequency !== 'annual' && ['stocks', 'consumption', 'throughput', 'product_supplied'].includes(meta.metric) ?
        <p>Prior 5-year seasonal average <strong>{localNumber(stats.seasonal_average)} {meta.unit}</strong><span className="block text-xs text-muted">Deviation {localNumber(stats.seasonal_difference)} {meta.unit} · range {localNumber(stats.seasonal_min)}–{localNumber(stats.seasonal_max)} · same period, all 5 years required</span></p> : null}
    </div>}
    {meta.source === 'ENTSOG' ? <Methodology label="Pipeline averages & coverage">
      <p>Averages require all 7 or 30 calendar days with unchanged point membership. YoY uses the same calendar day and the
        same geographic scope, with no comparison against zero or missing values. Chart lines break at scope changes.
        Gaps remain blank; nominations never substitute for physical flow.</p>
    </Methodology> : null}
    {meta.source === 'ENTSOG' && meta.pipeline_summary?.history ? <details className="text-xs text-muted">
      <summary>Historical reporting: {meta.pipeline_summary.history.numeric_days}/{meta.pipeline_summary.history.calendar_days} calendar days ({localNumber(meta.pipeline_summary.history.completeness_pct)}%) · scope and partial-history periods</summary>
      <p className="mt-2">Completeness measures numeric reports within the displayed history span, including uncollected gaps. Complete refers
        to the configured scope for that period. Different geographic scopes are not directly comparable.</p>
      <ul className="mt-2 space-y-1">
        {meta.pipeline_summary.history.periods.map((period, index) => <li key={index}>{period.start}–{period.end} · {period.status.replaceAll(
          '_',
          ' '
        )} · {period.numeric_days}/{period.calendar_days} numeric days · {period.scope ? `configured scope: ${period.component_count ?? '—'} active components` : 'no collection'}</li>)}
      </ul>
    </details> : null}
    {meta.freshness_status === 'stale' ? <p className="text-xs text-amber-300">
      <strong>
        {meta.release_state === 'overdue' ? 'Overdue release · ' : 'Reporting delay · '}
      </strong>
      {meta.release_state === 'overdue' ? `Stale observation: the next scheduled release was due ${meta.next_release_expected_at ? new Date(meta.next_release_expected_at).toLocaleString() : ''} and has not been collected.` : `Stale observation: beyond the ${meta.stale_after_days}-day freshness threshold.`}
    </p> : null}
    {meta.release_state === 'awaiting' ? <p className="text-xs text-muted"><strong>Reporting delay · </strong>A newer scheduled release is due and has not been collected yet.</p> : null}
    {meta.freshness_status === 'missing' ? <p className="text-xs text-muted">No numeric observation is available to assess freshness.</p> : null}
    {meta.freshness_status === 'future' || meta.freshness_status === 'invalid' ? <p className="text-xs text-amber-300">Observation date is in the future or invalid; freshness cannot be confirmed.</p> : null}
    {meta.sync_status !== 'ok' ? <p className="text-xs text-negative"><strong>Sync failure · </strong>Latest refresh failed or was blocked by an upstream failure; showing the last successful snapshot.</p> : null}
    <TimeSeriesChart
      data={chart.map(({ date, value }) => ({
        date,
        value
      }))}
      series={[{
        key: 'value',
        name: meta.title,
        color: '#4cc9f0'
      }]}
      unit={meta.unit}
      height={320}
      lineType="linear"
      numericTimeAxis
      showDots={chart.length < 100 || chart.some(point => point.value == null)}
    />
    {dailySeasonal ? <div className="space-y-2">
      <h3 className="text-sm font-semibold">Seasonal storage · calendar year {new Date().getUTCFullYear()}</h3>
      <TimeSeriesChart data={dailySeasonal} series={[
        { key: 'current', name: 'Current year', color: '#4cc9f0' },
        { key: 'previous', name: 'Previous year', color: '#f59e0b' },
        { key: 'average', name: '5-year average', color: 'rgb(var(--color-foreground))', dashed: true },
        { key: 'minimum', name: '5-year minimum', color: '#64748b', dashed: true },
        { key: 'maximum', name: '5-year maximum', color: '#a78bfa', dashed: true },
      ]} unit={meta.unit} height={300} xLabelMode="category" lineType="linear" />
      <p className="text-xs text-muted">Same calendar day in each of the five previous years is required for average/minimum/maximum. Missing days and
        February 29 comparisons remain blank when coverage is insufficient.</p>
    </div> : null}
    {isGie(meta) ? <p className="text-xs text-muted"><a
      className="text-accent-text"
      href={String(meta.metadata.source_url)}
    >Source: {meta.source}</a> · Latest gas day: {meta.last_period}. Latest observation source updated: {meta.gie_status?.source_updated_at || 'Not reported'}. Timezone is unspecified unless GIE supplies an offset. This is a source update, not a verified original publication time.</p> : null}
    {isGie(meta) && meta.gie_status ? <Methodology label="GIE collection coverage"><div className="space-y-1">
      <p>Historical coverage: {localNumber(meta.gie_status.requested_history_pct)}% of the requested historical date range checked ({meta.gie_status.requested_days}/{meta.gie_status.historical_range_days} days). This measures collection coverage; operators may not report every date.</p>
      <p>Data gaps within collected windows: {meta.gie_status.missing_dates_in_collected_windows} missing dates · {meta.gie_status.null_observations} null observations. Freshness is assessed separately from historical coverage.</p>
      {meta.gie_status.platform_progress ? <p>Platform backfill: {meta.gie_status.platform_progress.completed_datasets}/{meta.gie_status.platform_progress.discovered_datasets} datasets checked across their full historical range · {meta.gie_status.platform_progress.remaining_windows} windows remaining. Historical revision pass: {meta.gie_status.platform_progress.revision_windows_remaining ?? 0} windows remaining.</p> : null}
    </div></Methodology> : null}
    {seasonal ? <div className="space-y-2">
      <h3 className="text-sm font-semibold">Seasonal inventory · current year vs prior years</h3>
      <TimeSeriesChart
        data={seasonal.data}
        series={seasonal.series}
        unit={meta.unit}
        height={300}
        xLabelMode="category"
        lineType="linear"
        showDots
      />
      <p className="text-xs text-muted">Five-year average requires all five observations for each calendar month. Missing values remain blank.</p>
    </div> : null}
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      {catalog ? <EnergySourceComparison active={meta} candidates={catalog} /> : null}
      {meta.country && [
        'production',
        'consumption',
        'product_supplied',
        'imports',
        'exports',
        'stocks'
      ].includes(meta.metric) && !meta.origin_country && !meta.destination_country ?
        <Link
          className="text-sm text-accent-text"
          to={compareHref(
            [meta.country],
            meta.metric === 'product_supplied' ? 'consumption' : meta.metric
          )}
        >Compare with other countries →</Link> : null}
    </div>
    <p className="text-[11px] text-muted">Data through {meta.last_period} · showing {chart.filter(p => p.value != null).length} of {points.filter(p => p.value != null).length} observations ({periodLabel(
      points[0]?.date,
      meta.frequency
    )}–{periodLabel(
      points.at(-1)?.date,
      meta.frequency
    )}) · last normalization {meta.last_success_at || 'unknown'} · last successful input sync {meta.last_upstream_success_at || 'unknown'}. Gaps are left empty.</p>
    <Methodology label="Provenance, coverage & methodology">
    {meta.source === 'UN Comtrade' ? <details className="text-xs text-muted">
        <summary className="cursor-pointer">Source definition and latest raw observation</summary>
      <p className="mt-2">{String(meta.metadata.definition || '')} {String(meta.metadata.reporter_note || '')}</p>
      <p>Latest source period status: {points.at(-1)?.metadata?.value_status || (points.at(-1)?.value == null ? 'missing inputs' : 'available')}.</p>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap">{JSON.stringify(points.at(-1), null, 2)}</pre>
    </details> : null}
    {meta.derived_inputs ? <div className="text-xs text-muted space-y-1">
        <p>Derived history requires both inputs. Missing counterparts remain gaps.</p>
        {meta.derived_inputs.map(input => <p key={input.id}>{input.metric}: latest numeric {input.latest_date || 'N/A'} · {input.freshness_status} · sync {input.sync_status} · last successful input sync {input.last_upstream_success_at || 'unknown'}</p>)}
      </div> : null}
    {meta.upstream_fetch_status ? <p className="text-xs text-muted">Upstream fetch: {meta.upstream_fetch_status} · normalization: {meta.normalization_status} · {meta.cached_fallback ? 'retained cached data' : 'fetched data'}</p> : null}
    {history.warnings.length ? <details className="text-xs text-muted">
        <summary className="cursor-pointer">{history.warnings.length} validation warnings</summary>
      <ul className="mt-2 space-y-1">{history.warnings.slice(0, 30).map((w, i) => <li key={i}>{w.period}: {w.detail}</li>)}</ul>
      {history.warnings.length > 30 ? <p>First 30 shown; all warnings are available in the history API.</p> : null}
      </details> : null}
    {!meta.derived_inputs && !meta.upstream_fetch_status && !history.warnings.length && meta.source !== 'UN Comtrade' ? <p>
        {String(meta.metadata.definition || meta.metadata.definition_note || 'No additional source notes recorded for this series.')}
      </p> : null}
    </Methodology>
  </section>
}


function seasonalData(points: EnergyHistory['points'], latest?: string) {
  if (!latest) return null
  const latestYear = Number(latest.slice(0, 4))
  const years = Array.from({ length: 6 }, (_, i) => latestYear - 5 + i)
  const lookup = new Map(points.map(point => [point.date.slice(0, 7), point.value]))
  const months = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, '0'))
  const data: Array<{ date: string; [key: string]: string | number | null }> = months.map(month => {
    const row: { date: string; [key: string]: string | number | null } = { date: month }
    years.forEach(year => {
      row[`y${year}`] = lookup.get(`${year}-${month}`) ?? null
    })
    const historical = years.slice(0, 5).map(year => lookup.get(`${year}-${month}`)).filter((value): value is number => value != null)
    row.average = historical.length === 5 ? historical.reduce((sum, value) => sum + value, 0) / 5 : null
    return row
  })
  const colors = ['#64748b', '#8b5cf6', '#f59e0b', '#22c55e', '#f97316', '#4cc9f0']
  return {
    data,
    series: [
      ...years.map((year, i) => ({
        key: `y${year}`,
        name: String(year),
        color: colors[i],
        dashed: year !== latestYear
      })),
      {
        key: 'average',
        name: '5Y average',
        color: 'rgb(var(--color-foreground))',
        dashed: true
      }
    ]
  }
}
