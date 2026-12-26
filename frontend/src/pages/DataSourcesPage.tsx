import { fetchJson, postJson } from '../lib/http.ts'
import { Link, useSearchParams } from 'react-router-dom'
import { ManualSources, manualSourcesPath } from './ManualSources'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { IbkrCollection } from '../components/IbkrCollection'
import { PageHeader } from '../components/PageHeader'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { LabelBadge } from '../components/SignalBadge'
import { collectedDetail, coverageDetail, groupByCategory, healthCounts, healthMeta, instant, nextAction, observation, relative, sortSources } from '../lib/dataSources'
import { compactNumber } from '../../shared/lib/format'
import { gfsCycleLabel, gfsCycleStatus } from '../lib/weather'
import type { AnalysisStep, DataSource, DataSourcesResponse, ProviderDataset, SourceDetails, SourceHealth } from '../../shared/types/dataSources'

// The scheduler rewrites the report every 30 s; poll at the same pace.
const REFRESH_MS = 30_000
const panel = 'rounded-xl border border-edge bg-panel p-5'
const ALL = '__all__'
const sectionLink = 'text-accent-text underline-offset-2 hover:underline'

function useDataSources(enabled: boolean) {
  const [data, setData] = useState<DataSourcesResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pending = useRef<AbortController | null>(null)
  const load = useCallback(async () => {
    if (pending.current) return
    const controller = new AbortController()
    pending.current = controller
    try {
      const body = await fetchJson<DataSourcesResponse>('/api/data-sources', { cache: 'no-store', signal: controller.signal })
      if (controller.signal.aborted) return
      setData(body)
      setError(null)
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not load data sources')
    } finally {
      if (pending.current === controller) pending.current = null
    }
  }, [])
  useEffect(() => {
    if (!enabled) return
    const refresh = () => {
      if (!document.hidden) void load()
    }
    refresh()
    const timer = setInterval(refresh, REFRESH_MS)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
      pending.current?.abort()
      pending.current = null
    }
  }, [enabled, load])
  return { data, error, reload: load }
}

function HealthBadge({ health }: { health: SourceHealth }) {
  const meta = healthMeta[health]
  return <span title={meta.help}><LabelBadge label={meta.label} tone={meta.tone} /></span>
}

export function DataSourcesPage() {
  const [params] = useSearchParams()
  const manual = params.get('tab') === 'manual'
  const { data, error, reload } = useDataSources(!manual)
  const automatic = useMemo(() => data?.sources.filter(source => !source.manual_only) ?? [], [data])
  const [filter, setFilter] = useState<SourceHealth | 'attention' | 'all'>('all')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const [queued, setQueued] = useState<Record<string, string>>({})
  const now = data ? Date.parse(data.generated_at) : Date.now()

  const visible = useMemo(() => {
    if (!data) return []
    const text = query.trim().toLowerCase()
    return sortSources(automatic).filter((source) =>
      (filter === 'all' || (filter === 'attention' ? healthMeta[source.health].order <= 5 : source.health === filter))
      && (!text || `${source.name} ${source.publisher} ${source.id} ${source.category}`.toLowerCase().includes(text)))
  }, [automatic, data, filter, query])

  /** Queues sources for the scheduler; `key` is where the outcome message is shown. */
  async function requestSync(body: { id: string } | { all: true }, key: string) {
    if (!canQueue) return
    setQueued((items) => ({ ...items, [key]: 'Queuing…' }))
    try {
      const result = await postJson<{ queued?: string[]; schedulerRunning?: boolean }>('/api/data-sources/sync', body)
      const what = key === ALL ? `${result.queued?.length ?? 0} sources queued` : 'Queued'
      setQueued((items) => ({
        ...items,
        [key]: result.schedulerRunning ? `${what}. The scheduler checks the queue on its next tick.` : `${what}, but the scheduler is not running`
      }))
      void reload()
    } catch (reason) {
      setQueued((items) => ({ ...items, [key]: reason instanceof Error ? reason.message : 'Could not queue' }))
    }
  }

  function syncAll() {
    const count = automatic.filter((source) => !source.frozen && !source.manual_entry && source.health !== 'disabled').length
    // Includes the slow tier (JODI, Eurostat, customs, …): hours of collection.
    if (window.confirm(`Queue all ${count} sources? This runs every tier, including the slow tier, which can take hours.`)) {
      void requestSync({ all: true }, ALL)
    }
  }

  const canQueue = Boolean(data?.scheduler.running && !data.scheduler.dry_run && data.status_freshness?.scheduler_alive !== false)
  const counts = healthCounts(automatic)
  const attention = automatic.filter((source) => healthMeta[source.health].order <= 5).length
  const busy = new Set(Object.keys(data?.scheduler.active ?? {}))

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="Data operations"
        title="Data sources"
        subtitle="Monitor automatic collection, import reports and review publisher schedules."
        actions={!manual && data && <SchedulerStatus data={data} now={now} />}
      />
      <nav aria-label="Data source views" className="flex gap-2 border-b border-edge pb-2">
        {([ [false, '/data-sources', 'Automatic'], [true, manualSourcesPath, 'Manual'] ] as const).map(([isManual, path, label]) => (
          <Link key={path} to={path} aria-current={manual === isManual ? 'page' : undefined}
            className={`rounded-md px-4 py-2 text-sm font-semibold ${manual === isManual ? 'bg-accent/15 text-accent-text' : 'text-subtle hover:bg-hover'}`}>
            {label}
          </Link>
        ))}
      </nav>
      {manual ? <>
        <Link to="/settings/data-sources" className={sectionLink}>Provider terms and settings</Link>
        <ManualSources />
      </> : <>
      <CollectionSetup openByDefault={!data?.sync.finished_at} />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <Link to="/settings/data-sources" className={sectionLink}>Provider settings</Link>
        <Link to="/storage" className={sectionLink}>Storage and backups</Link>
        {data && <a href="#recent-scheduler-runs" className={sectionLink}>Recent scheduler runs</a>}
        {data && <button type="button" onClick={syncAll} disabled={!canQueue || queued[ALL] === 'Queuing…'}
          className="rounded-md border border-edge px-3 py-1.5 text-xs font-semibold text-accent-text hover:bg-accent/10 disabled:opacity-40">
          Sync all
        </button>}
        {queued[ALL] && <span role="status" className="text-xs text-muted">{queued[ALL]}</span>}
      </div>
      {!data ? error ? (
        <div className="space-y-2">
          <ErrorState message={error} hint="Check that the web service can run the local Python environment and write to the reports directory." />
          <button type="button" onClick={() => void reload()} className={sectionLink}>Retry report</button>
        </div>
      ) : <LoadingState compact label="Checking data sources…" /> : <>
        {data.status_freshness?.stale ? (
          <p role="status" className="text-xs text-amber">
            Status report is {data.status_freshness.age_seconds != null ? `${Math.round(data.status_freshness.age_seconds / 60)} min` : ''} old: {data.status_freshness.reason}
            {data.status_freshness.last_rebuild_error ? ` (last rebuild: ${data.status_freshness.last_rebuild_error})` : ''}.
          </p>
        ) : null}
        {error ? <p role="alert" className="text-xs text-negative">Refresh failed: {error}. Showing the report from {instant(data.generated_at)}.</p> : null}

        <div className="flex flex-wrap items-center gap-2">
          <FilterChip active={filter === 'all'} onClick={() => setFilter('all')} label={`All ${automatic.length}`} />
          <FilterChip
            active={filter === 'attention'}
            onClick={() => setFilter('attention')}
            label={`Needs attention ${attention}`}
            tone={attention ? 'text-amber' : undefined}
          />
          {(Object.keys(healthMeta) as SourceHealth[]).filter((key) => counts[key]).sort((a, b) => healthMeta[a].order - healthMeta[b].order).map((key) => (
            <FilterChip key={key} active={filter === key} onClick={() => setFilter(key)} label={`${healthMeta[key].label} ${counts[key]}`} />
          ))}
          <input
            type="search" aria-label="Search sources" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search sources"
            className="ml-auto w-full rounded-md border border-edge bg-ink px-3 py-1.5 text-xs text-foreground placeholder:text-muted sm:w-56"
          />
        </div>

        <IbkrCollection now={now} />

        {groupByCategory(visible, automatic).map(([category, sources]) => (
          <section key={category} className={panel}>
            <h2 className="mb-3 text-xs font-bold uppercase tracking-[0.16em] text-muted">{category}</h2>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[1140px] text-left text-xs">
                <thead>
                  <tr className="text-muted">
                    <th className="py-1 pr-3 font-medium">Source</th>
                    <th className="pr-3 font-medium">Status</th>
                    <th className="pr-3 font-medium">Release schedule</th>
                    <th className="pr-3 font-medium">Latest data</th>
                    <th className="pr-3 font-medium">History</th>
                    <th
                      className="pr-3 font-medium"
                      title="Share of series our latest sync ingested and verified. Gaps the publisher leaves are not counted."
                    >Collected</th>
                    <th
                      className="pr-3 font-medium"
                      title="Share of periods with a value between each series' first and last observation. Holes here come from the publisher."
                    >Source coverage</th>
                    <th className="font-medium">Next</th>
                  </tr>
                </thead>
                <tbody>
                  {sources.map((source) => (
                    <Fragment key={source.id}>
                      <SourceRow
                        source={source}
                        canQueue={canQueue}
                        now={now}
                        busy={busy.has(source.tier)}
                        open={open === source.id}
                        onToggle={() => setOpen(open === source.id ? null : source.id)}
                        onSync={() => {
                          // A hold means the source itself reported an outage or block: a manual run contacts it anyway.
                          const hold = source.schedule.hold
                          if (hold && !window.confirm(`${source.name} is paused until ${hold.until.slice(0, 16).replace('T', ' ')} UTC `
                            + `(${hold.kind.replace('_', ' ')}: ${hold.reason}). A manual sync contacts the source anyway and will `
                            + 'most likely fail again. Sync now?')) return
                          void requestSync({ id: source.id }, source.id)
                        }}
                        queued={queued[source.id]}
                      />
                      {open === source.id ? <tr><td colSpan={8} className="pb-4"><SourceDetail source={source} now={now} /></td></tr> : null}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))}
        {!visible.length ? <p className="text-sm text-muted">No source matches this filter.</p> : null}

        <AnalysisSteps steps={data.analysis ?? []} now={now} />
        <RecentRuns data={data} now={now} />
      </>}
      </>}
    </div>
  )
}


function CollectionSetup({ openByDefault }: { openByDefault: boolean }) {
  const [open, setOpen] = useState<boolean>()
  return (
    <details id="collection-setup" open={open ?? openByDefault}
      onToggle={(event) => {
        if (event.currentTarget.open !== (open ?? openByDefault)) setOpen(event.currentTarget.open)
      }}
      className={`${panel} scroll-mt-[calc(var(--nav-height,61px)+1rem)]`}>
      <summary className="cursor-pointer text-sm font-semibold text-foreground">Provider setup and first download</summary>
      <ol className="mt-3 list-decimal space-y-3 pl-5 text-sm text-subtle">
        <li>
          <strong>Choose your providers.</strong> CFTC positioning and supported public crypto feeds need no key.
          For EIA, copy <code>.env.example</code> to <code>.env</code> in the installation directory and set
          {' '}<code>EIA_API_KEY</code>. See <code>docs/data-sources.md</code> in the installation
          for other sources and registration details. IBKR history and options need a configured TWS or Gateway and
          the relevant account and exchange entitlements. Historical Depth reads user-supplied recordings.
        </li>
        <li>
          <strong>Download one history first.</strong> Start with CFTC positioning from the installation directory.
          <div className="mt-1 grid gap-1 text-xs">
            <div>Native <code className="block break-words rounded bg-ink px-2 py-1">.venv/bin/python -m scripts.sync_fast --only cftc/40_sync_disaggregated.py --only cftc/41_cl_nymex.py --stage energy/sync.py --scope CFTC</code></div>
            <div>Docker Compose <code className="block break-words rounded bg-ink px-2 py-1">docker compose exec web .venv/bin/python -m scripts.sync_fast --only cftc/40_sync_disaggregated.py --only
              cftc/41_cl_nymex.py --stage energy/sync.py --scope CFTC</code></div>
          </div>
          Progress and errors appear in the terminal and the collection banner. Browse
          {' '}<Link className={sectionLink} to="/cot/wti/managed-money">NYMEX WTI positioning</Link> when history has been published.
        </li>
        <li>
          <strong>Turn scheduled collection on or off.</strong> Set <code>SR_SCHEDULER=1</code> in <code>.env</code> and
          restart the native web service or run <code>docker compose up -d --force-recreate web</code>.
          Use <code>SR_SCHEDULER=0</code> and repeat to turn it off. If you run a separate scheduler, stop that process
          to disable scheduling. Runs already in progress may finish. Enabling the scheduler can start several
          backfills. Live crypto discovery uses <code>SR_CRYPTO_LIVE=1</code> and a web restart.
        </li>
      </ol>
    </details>
  )
}

function FilterChip({ active, onClick, label, tone }: { active: boolean; onClick: () => void; label: string; tone?: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`rounded-md border px-2.5 py-1 text-xs font-semibold ${active ? 'border-accent/40 bg-accent/10 text-accent-text' : `border-edge text-muted hover:text-foreground ${tone ?? ''}`}`}
    >
      {label}
    </button>
  )
}

function SchedulerStatus({ data, now }: { data: DataSourcesResponse; now: number }) {
  const scheduler = data.scheduler
  const active = Object.entries(scheduler.active)
  const running = scheduler.running && data.status_freshness?.scheduler_alive !== false
  return (
    <div className="rounded-lg border border-edge bg-panel px-4 py-3 text-xs">
      <div className="flex items-center gap-2">
        <span className={`h-2 w-2 rounded-full ${running ? 'bg-positive' : 'bg-negative'}`} aria-hidden="true" />
        <strong className="text-foreground">{running ? `Scheduler running${scheduler.dry_run ? ' (dry run)' : ''}` : 'Scheduler not running'}</strong>
      </div>
      <p className="mt-1 text-muted">
        {running
          ? `Last check ${relative(
            scheduler.heartbeat_at,
            now
          )}; ${active.length ? `syncing ${active.map(([tier, run]) => `${tier} (${run.sources.length})`).join(', ')}` : 'idle'}`
          : 'Use the setup steps to enable scheduled collection and the Sync buttons.'}
      </p>
      {scheduler.provider_settings_error && <p className="mt-1 text-negative">{scheduler.provider_settings_error}</p>}
    </div>
  )
}

function SourceRow({ source, canQueue, now, busy, open, onToggle, onSync, queued }: {
  source: DataSource; canQueue: boolean; now: number; busy: boolean; open: boolean; onToggle: () => void; onSync: () => void; queued?: string
}) {
  const published = source.details?.published_data
  const through = published?.frequency === 'monthly' ? source.latest_observation?.slice(0, 7) : source.latest_observation
  return (
    <tr className="border-t border-edge align-top">
      <td className="py-3 pr-3">
        <div className="flex items-start gap-2">
          <button type="button" onClick={onToggle} aria-expanded={open} className="min-w-0 text-left">
            <span className="font-semibold text-foreground hover:text-accent-text">{source.name}</span>
            <span className="ml-2 rounded border border-edge px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted">{source.tier}</span>
            <span className="mt-0.5 block text-muted">{source.publisher}</span>
          </button>
          {!source.frozen && !source.manual_entry && source.health !== 'disabled' ? (
            <button
              type="button"
              onClick={onSync}
              disabled={!canQueue || source.collection_paused || source.running || queued === 'Queuing…'}
              title={`Sync ${source.name} now`}
              className="ml-auto shrink-0 rounded border border-edge px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-subtle hover:border-accent/40 hover:text-accent-text disabled:opacity-40"
            >
              {source.running ? 'Syncing' : 'Sync'}
            </button>
          ) : null}
        </div>
        {queued ? <span role="status" className="mt-1 block text-label text-cyan">{queued}</span> : null}
        {source.collection_paused ? <span className="mt-1 block text-[11px] text-amber">Collection paused</span> : null}
        {source.schedule.hold ? <span className="mt-1 block text-[11px] text-amber" title={source.schedule.hold.reason}>
          paused until {source.schedule.hold.until.slice(0, 16).replace('T', ' ')} UTC · {source.schedule.hold.kind.replace('_', ' ')}</span> : null}
      </td>
      <td className="py-3 pr-3">
        <HealthBadge health={source.health} />
        {source.data.missing_credentials.length > 0 && (
          <span className="mt-1 block text-[11px] text-amber">{source.data.missing_credentials.join(', ')}</span>
        )}
      </td>
      <td className="max-w-[260px] py-3 pr-3">
        <span className="text-subtle">{source.release}</span>
        <span className="mt-0.5 block text-[11px] text-muted">{source.schedule.rule}</span>
      </td>
      <td className="py-3 pr-3 tabular-nums">
        <span className="text-foreground">{observation(through)}</span>
        {source.schedule.expected_from ? (
          <span className={`mt-0.5 block text-[11px] ${source.schedule.received ? 'text-muted' : 'text-amber'}`}>
            {source.schedule.received ? 'latest release received' : `expected ≥ ${observation(source.schedule.expected_from)}`}
          </span>
        ) : null}
        {source.schedule.observation_release?.state === 'current' && !published?.missing?.length ? <span className="mt-0.5 block text-[11px] text-muted">Within expected release lag</span> : null}
        {!!published?.missing?.length && <span className="mt-0.5 block text-[11px] text-amber">Missing {published.missing.join(', ')}</span>}
        <span className="mt-0.5 block text-[11px] text-muted">Last successful check {relative(source.last_success, now)}</span>
      </td>
      <td className="py-3 pr-3 tabular-nums">
        {source.data.records != null ? <span className="text-subtle">{compactNumber(source.data.records)} {source.details?.records_label ?? 'records'}</span> : <span className="text-muted">—</span>}
        {source.data.first ? <span className="mt-0.5 block text-[11px] text-muted">{observation(source.data.first)} → {observation(source.data.last)}</span> : null}
      </td>
      <td className="py-3 pr-3">
        <ShareBar share={source.data.collected_share} title={collectedDetail(source)} />
        {source.data.backfill_pending ? <span className="mt-0.5 block text-[11px] text-amber">backfill running</span> : null}
      </td>
      <td className="py-3 pr-3">
        <ShareBar share={source.data.coverage_share} title={coverageDetail(source)} />
      </td>
      <td className="py-3 text-subtle">
        {source.collection_paused ? 'Paused' : canQueue || source.health === 'disabled' || source.frozen || source.manual_entry || source.running ? nextAction(source, now, busy) : 'Scheduler inactive'}
        {source.scheduler.attempts && source.schedule.state !== 'current' && source.schedule.cycle && source.scheduler.cycle === source.schedule.cycle
          ? <span className="mt-0.5 block text-[11px] text-muted">attempt {source.scheduler.attempts} this cycle</span> : null}
      </td>
    </tr>
  )
}

const bytes = (value: number | null | undefined) => {
  if (value == null) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = value
  let unit = 0
  while (n >= 1024 && unit < units.length - 1) {
    n /= 1024
    unit += 1
  }
  return `${n.toFixed(unit ? 1 : 0)} ${units[unit]}`
}
const label = (key: string) => key.replace(/_/g, ' ')

/** A collector-written summary (recordings, storage, import progress and ETA, live state, errors). */
function SummaryDetail({ details, now }: { details: SourceDetails; now: number }) {
  if (details.status === 'not_collected') return <p className="text-[11px] text-muted">No summary yet: the collector has not run on this host.</p>
  if (details.status === 'unreadable') return <p className="text-[11px] text-negative">Summary unreadable: {details.error}</p>
  const progress = details.import
  const share = progress?.total ? (progress.done ?? 0) / progress.total : null
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 border-t border-edge/60 pt-2 text-[11px]" aria-label="Collector summary">
      {details.records != null ? <>
        <dt className="text-muted">
          {details.records_label ?? 'Records'}
        </dt>
        <dd className="tabular-nums">
          {details.records.toLocaleString()}
        </dd>
      </> : null}
      {details.first ? <>
        <dt className="text-muted">Historical coverage</dt>
        <dd>{observation(details.first)} → {observation(details.last ?? null)}</dd>
      </> : null}
      {details.forecast_cycles ? <>
        <dt className="text-muted">Latest model initialization</dt><dd>{instant(details.initialized_at ?? null)}</dd>
        <dt className="text-muted">{details.availability_quality === 'archive_copy_only' ? 'NODD archive copy timestamp' : 'Complete edition available on NOAA NODD'}</dt>
        <dd>{instant(details.last_success ?? null)}</dd>
        <dt className="text-muted">Edition retrieved</dt><dd>{instant(details.last_success_at ?? null)}</dd>
        <dt className="text-muted">Recent forecast cycles</dt><dd>
          <ul>{details.forecast_cycles.map(row => <li key={row.id} className={row.status === 'missing' ? 'text-amber' : undefined}>
            {gfsCycleLabel(row.id)} · {gfsCycleStatus[row.status]}
            {row.complete_leads != null && ` · ${row.complete_leads}/${row.required_leads} lead pairs on NODD`}
            {row.error && ` · ${row.error}`}
            {(!!row.missing_objects?.length || !!row.missing_indices?.length) && <details>
              <summary className="cursor-pointer">Missing lead files</summary>
              {!!row.missing_objects?.length && <div>GRIB2 {row.missing_objects.join(', ')}</div>}
              {!!row.missing_indices?.length && <div>Index {row.missing_indices.join(', ')}</div>}
            </details>}
          </li>)}</ul>
        </dd>
      </> : null}
      {Object.entries(details.counts ?? {}).map(([key, value]) => (
        <Fragment key={key}>
          <dt className="text-muted">
            {label(key)}
          </dt>
          <dd className="tabular-nums">
            {value == null ? '—' : value.toLocaleString()}
          </dd>
        </Fragment>
      ))}
      {Object.entries(details.storage_bytes ?? {}).map(([key, value]) => (
        <Fragment key={key}><dt className="text-muted">Storage: {key}</dt><dd className="tabular-nums">{bytes(value)}</dd></Fragment>
      ))}
      {progress ? <><dt className="text-muted">Import</dt><dd>
        {progress.state ?? (progress.pending ? 'running' : 'idle')}
        {share != null ? <> · {progress.done}/{progress.total} ({(share * 100).toFixed(1)}%)</> : null}
        {progress.rows_total ? <> · {(progress.rows_done ?? 0).toLocaleString()}/{progress.rows_total.toLocaleString()} rows</> : null}
        {progress.rate ? <> · {progress.rate}</> : null}
        {progress.eta ? <> · ETA {instant(progress.eta)} ({relative(progress.eta, now)})</> : null}
        {share != null ? <span className="mt-1 block h-1 w-40 overflow-hidden rounded bg-edge">
          <span
            className="block h-full bg-accent"
            style={{ width: `${Math.min(
                100,
                share * 100
              )}%` }}
          />
        </span> : null}
      </dd></> : null}
      {!!details.deferred?.length && <><dt className="text-muted">Backfill deferred</dt>
        <dd>{details.deferred.join(', ')} · waiting for a current collection window or provider cooldown</dd></>}
      {!!details.history?.length && <><dt className="text-muted">Crypto streams</dt><dd className="min-w-0 overflow-x-auto">
        <table className="w-full whitespace-nowrap text-left">
          <thead className="text-muted"><tr>
            {['Instrument', 'Feed', 'First UTC', 'Last UTC', 'Rows', 'Unobserved slots', 'Backfill cursor'].map(title =>
              <th key={title} scope="col" className="px-2 py-1">{title}</th>)}
          </tr></thead>
          <tbody>{details.history.map(row => <tr key={`${row.instrument}/${row.feed}`} className="border-t border-edge/60">
            <td className="px-2 py-1">{row.instrument}</td><td className="px-2 py-1">{row.feed}</td>
            <td className="px-2 py-1">{row.first.slice(0, 16).replace('T', ' ')}</td><td className="px-2 py-1">{row.last.slice(0, 16).replace('T', ' ')}</td>
            <td className="px-2 py-1">{row.records.toLocaleString()}</td>
            <td className="px-2 py-1">{row.unobserved?.toLocaleString() ?? '—'}</td>
            <td className="px-2 py-1">{row.next_before ? row.next_before.slice(0, 16).replace('T', ' ') : '—'}</td>
          </tr>)}</tbody>
        </table>
        <p className="mt-1 text-muted">Unobserved slots between the first and last rows can include minutes with no trades.</p>
      </dd></>}
      {details.live ? <>
        <dt className="text-muted">Live</dt>
        <dd>
          {details.live.state ?? '—'}
          {details.live.latest ? <> · latest {instant(details.live.latest)}</> : null}
          {details.live.lag_seconds != null ? <> · lag {Math.round(details.live.lag_seconds)} s</> : null}
          {details.live.detail ? <span className="block text-muted">
            {details.live.detail}
          </span> : null}
        </dd>
      </> : null}
      {details.generated_at ? <><dt className="text-muted">Summary written</dt><dd>{relative(details.generated_at, now)}</dd></> : null}
      {details.status === 'capacity_deferred' && details.reason ? <>
        <dt className="text-muted">Latest attempt</dt><dd className="text-amber">{details.reason}</dd>
      </> : null}
      {details.errors?.length ? <>
        <dt className="text-muted">Errors</dt>
        <dd className="text-negative">
          {details.errors.slice(
            0,
            10
          ).map(item => {
            const [label, error] = 'item' in item ? [item.item, item.error] : [item.partition, item.detail]
            return <span key={`${label}: ${error}`} className="block break-words">{label}: {error}</span>
          })}
          {details.errors.length > 10 ? <span className="block">… {details.errors.length - 10} more</span> : null}
        </dd>
      </> : null}
    </dl>
  )
}

function ShareBar({ share, title }: { share: number | null; title: string | null }) {
  if (share == null) return <span className="text-muted">—</span>
  // Floor so 99.6% never reads as 100%.
  const percent = Math.floor(share * 1000) / 10
  const tone = share >= 1 ? 'bg-positive' : percent >= 50 ? 'bg-blue-500' : share > 0 ? 'bg-amber' : 'bg-negative'
  return (
    <span className="flex items-center gap-2 tabular-nums" title={title ?? undefined}>
      <span className="h-1.5 w-16 overflow-hidden rounded bg-edge">
        <span
          className={`block h-full ${tone}`}
          style={{ width: `${share > 0 ? Math.max(
              percent,
              4
            ) : 100}%` }}
        />
      </span>
      <span className="text-[11px] text-subtle">{percent === 100 ? '100' : percent.toFixed(1)}%</span>
    </span>
  )
}

function SourceDetail({ source, now }: { source: DataSource; now: number }) {
  const memory = source.scheduler
  return (
    <div className="grid gap-4 rounded-lg border border-edge bg-ink/60 p-4 lg:grid-cols-2">
      <div className="space-y-2">
        <p className="text-subtle">{source.description}</p>
        {source.id === 'historical_volatility' && <div className="space-y-1">
          <Link to="/settings/volatility-collection" className={sectionLink}>Volatility watchlist and provider attempts</Link>
          {source.details?.stale?.length ? <p className="text-xs text-amber">
            {source.details.stale.length} instruments behind their expected session
          </p> : null}
        </div>}
        {source.id === 'equity_options' && <Link
          to="/equities/collection"
          className="text-accent-text hover:underline"
        >Options coverage and collection controls</Link>}
        {source.id === 'equity_market' && <Link to="/equities/collection" className="text-accent-text hover:underline">Equity coverage and collection controls</Link>}
        {source.id === 'equity_company_research' && <Link
          to="/equities/companies"
          className="block text-accent-text hover:underline"
        >Browse company financials and corporate actions</Link>}
        {source.url ? <a href={source.url} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">{source.url}</a> : null}
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[11px]">
          <dt className="text-muted">Latest collection cycle</dt>
          <dd>{instant(source.schedule.cycle)}</dd>
          <dt className="text-muted">Next scheduled check</dt>
          <dd>{instant(source.schedule.next_release)}</dd>
          {source.schedule.overdue_at ? <><dt className="text-muted">Overdue after</dt><dd>{instant(source.schedule.overdue_at)}</dd></> : null}
          <dt className="text-muted">Latest observation</dt>
          <dd>{observation(source.latest_observation)} <span className="text-muted">({source.latest_basis})</span></dd>
          {source.schedule.observation_release ? <>
            <dt className="text-muted">Expected observation</dt>
            <dd>{observation(source.details?.published_data?.frequency === 'monthly'
              ? source.schedule.observation_release.next_observation.slice(0, 7)
              : source.schedule.observation_release.next_observation)} · {instant(source.schedule.observation_release.expected_at)}</dd>
          </> : null}
          {source.details?.published_data && <>
            {'complete_through' in source.details.published_data && <>
              <dt className="text-muted">{source.details.published_data.complete_label ?? 'Latest complete period'}</dt>
              <dd>{observation(source.details.published_data.frequency === 'monthly'
                ? source.details.published_data.complete_through?.slice(0, 7)
                : source.details.published_data.complete_through)}</dd>
            </>}
            {source.details.published_data.covered_period && <>
              <dt className="text-muted">Hourly coverage</dt>
              <dd>{source.details.published_data.covered_period} · {source.details.published_data.covered_intervals} of {source.details.published_data.expected_intervals} UTC hours</dd>
            </>}
            {source.details.published_data.edition_date && <>
              <dt className="text-muted">Original publication date</dt><dd>{observation(source.details.published_data.edition_date)}</dd>
            </>}
            {Object.entries(source.details.published_data.through ?? {}).map(([label, day]) => <Fragment key={label}>
              <dt className="text-muted">{label}</dt><dd>{observation(day)}</dd>
            </Fragment>)}
          </>}
          {source.details?.published_editions != null ? <>
            <dt className="text-muted">Published editions</dt><dd>{source.details.published_editions}</dd>
            <dt className="text-muted">Latest verified edition</dt>
            <dd>{source.details.latest_published_edition} · available {instant(source.details.latest_edition_available_at ?? null)}</dd>
          </> : null}
          <dt className="text-muted">Last scheduler attempt</dt>
          <dd>
            {memory.last_attempt_at ? `${instant(memory.last_attempt_at)} (${relative(
              memory.last_attempt_at,
              now
            )}): ${memory.last_result ?? '—'}` : 'none yet'}
          </dd>
          {memory.detail ? <><dt className="text-muted">Detail</dt><dd className="text-negative">{memory.detail}</dd></> : null}
          {memory.log ? <><dt className="text-muted">Run log</dt><dd className="font-mono">{memory.log}</dd></> : null}
          {collectedDetail(source) ? <><dt className="text-muted">Collected</dt><dd>{collectedDetail(source)}</dd></> : null}
          {coverageDetail(source) ? <><dt className="text-muted">Source coverage</dt><dd>{coverageDetail(source)}</dd></> : null}
          {source.data.missing_credentials.length ? <>
            <dt className="text-muted">Missing</dt>
            <dd className="text-amber">
              {source.data.missing_credentials.join(', ')}
            </dd>
          </> : null}
        </dl>
        {source.last_failure ? <p className="text-[11px] text-negative">Last failure ({instant(source.last_failure.at)}): {source.last_failure.step} {source.last_failure.reason}</p> : null}
        {source.details ? <SummaryDetail details={source.details} now={now} /> : null}
      </div>
      <div className="space-y-3 overflow-x-auto">
        {source.jobs.length ? (
          <table className="w-full text-left text-[11px]">
            <thead>
              <tr className="text-muted">
                <th className="pr-3 font-medium">Job</th>
                <th className="pr-3 font-medium">Last run</th>
                <th className="font-medium">Last success</th>
              </tr>
            </thead>
            <tbody>{source.jobs.map((job) => (
              <tr key={job.job} className="border-t border-edge/60 align-top">
                <td className="py-1 pr-3 font-mono">{job.job}</td>
                <td className={`pr-3 ${job.status === 'failed' || job.status === 'timeout' ? 'text-negative' : ''}`}>
                  {job.status ?? '—'}
                  {job.reason ? <span className="block text-muted">
                    {job.reason}
                  </span> : null}
                </td>
                <td>{relative(job.last_success, now)}</td>
              </tr>
            ))}</tbody>
          </table>
        ) : null}
        {source.data.providers.length ? (
          <table className="w-full text-left text-[11px]">
            <thead>
              <tr className="text-muted">
                <th className="pr-3 font-medium">Provider</th>
                <th className="pr-3 font-medium">Collection</th>
                <th className="pr-3 font-medium">Freshness</th>
                <th className="pr-3 font-medium">Coverage</th>
                <th className="font-medium">Series</th>
              </tr>
            </thead>
            <tbody>{source.data.providers.map((row) => (
              <Fragment key={row.provider}>
              <tr className="border-t border-edge/60 align-top">
                <td className="py-1 pr-3">{row.provider}</td>
                <td className="pr-3">
                    {(row.current_status ?? '—').replace(
                      /_/g,
                      ' '
                    )}
                    {row.error_reason ? <span className="block max-w-[280px] break-words text-negative">
                      {row.error_reason}
                    </span> : null}
                  </td>
                <td className="pr-3">{row.freshness_status ?? '—'}</td>
                <td className="pr-3 tabular-nums">
                    {row.first ? `${observation(row.first)} → ${observation(row.last)}` : '—'}
                    <span className="block text-muted">
                      {row.completeness}
                    </span>
                  </td>
                <td className="tabular-nums">
                    {row.normalized_series ? `${row.collected_series ?? 0}/${row.normalized_series} collected` : '—'}
                    {row.expected_periods ? <span className="block text-muted">{(Math.floor((row.numeric_periods ?? 0) / row.expected_periods * 1000) / 10).toFixed(1)}% source coverage</span> : null}
                  </td>
              </tr>
              {row.datasets?.length ? <tr><td colSpan={5}><ProviderDatasets datasets={row.datasets} /></td></tr> : null}
              </Fragment>
            ))}</tbody>
          </table>
        ) : null}
      </div>
    </div>
  )
}

function ProviderDatasets({ datasets }: { datasets: ProviderDataset[] }) {
  const vintages = datasets[0]?.vintage_records != null
  return (
    <details className="py-2">
      <summary className="cursor-pointer text-accent-text">{datasets.length} datasets</summary>
      <table className="mt-2 w-full text-left text-[11px]">
        <thead className="text-muted"><tr>
          <th scope="col" className="pr-3">Series</th><th scope="col" className="pr-3">Coverage</th>
          <th scope="col" className="pr-3">{vintages ? 'Vintage intervals' : 'Observations'}</th>
          {vintages ? null : <th scope="col" className="pr-3">Published</th>}
          <th scope="col" className="pr-3">{vintages ? 'Check freshness' : 'Freshness'}</th><th scope="col">Sync</th>
        </tr></thead>
        <tbody>{datasets.map(row => (
          <tr key={row.dataset} className="border-t border-edge/60 align-top">
            <th scope="row" className="py-1 pr-3 font-mono font-normal">{row.series_code}</th>
            <td className="pr-3 whitespace-nowrap">{row.first ? `${row.first} → ${row.last}` : '—'}</td>
            <td className="pr-3 tabular-nums">{(row.vintage_records ?? row.numeric_observations).toLocaleString()}</td>
            {vintages ? null : <td className="pr-3 tabular-nums">{row.published_series}/{row.series}</td>}
            <td className="pr-3">{row.freshness}</td>
            <td>{row.collection_status ? `Collection ${row.collection_status}` : row.status}
              {row.provider_status ? <span className="block text-muted">Provider {label(row.provider_status)}{row.provider_latest_observation ? ` through ${row.provider_latest_observation}` : ''}</span> : null}
              {row.normalization_status ? <span className="block text-muted">Normalization {row.normalization_status}</span> : null}
              {row.checked_at ? <span className="block text-muted">{instant(row.checked_at)}</span> : null}
              {row.error ? <span className="block max-w-[280px] break-words text-negative">{row.error}</span> : null}</td>
          </tr>
        ))}</tbody>
      </table>
    </details>
  )
}

const analysisStatus: Record<AnalysisStep['status'], [string, string]> = {
  ok: ['Completed', 'text-positive'],
  failed: ['Failed', 'text-negative'],
  timeout: ['Timed out', 'text-negative'],
  skipped: ['Waiting', 'text-amber'],
  not_run: ['Not run yet', 'text-muted'],
}

/** Preparation shared by several sources. A source's own status covers its collection only. */
function AnalysisSteps({ steps, now }: { steps: AnalysisStep[]; now: number }) {
  if (!steps.length) return null
  return (
    <section className={panel}>
      <h2 className="mb-3 text-xs font-bold uppercase tracking-[0.16em] text-muted">Shared analysis</h2>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px] text-left text-xs">
          <thead>
            <tr className="text-muted">
              {['Step', 'Latest run', 'Last completed', 'Detail'].map(title => <th key={title} scope="col" className="py-1 pr-3 font-medium">{title}</th>)}
            </tr>
          </thead>
          <tbody>
            {steps.map(row => {
              const [text, tone] = analysisStatus[row.status]
              return (
                <tr key={row.step} className="border-t border-edge align-top">
                  <td className="py-2 pr-3 font-semibold text-foreground">{row.step}</td>
                  <td className="py-2 pr-3"><span className={tone}>{text}</span> <span className="text-muted">{row.finished_at ? relative(row.finished_at, now) : ''}</span></td>
                  <td className="py-2 pr-3 text-subtle">{row.last_success ? relative(row.last_success, now) : '—'}</td>
                  <td className="py-2 break-words text-muted">{row.reason ?? '—'}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function RecentRuns({ data, now }: { data: DataSourcesResponse; now: number }) {
  const runs = [...data.scheduler.runs].reverse().slice(0, 12)
  const names = Object.fromEntries(data.sources.map((source) => [source.id, source.name]))
  return (
    <section id="recent-scheduler-runs" className={`${panel} scroll-mt-[calc(var(--nav-height,61px)+1rem)]`}>
      <h2 className="mb-3 text-xs font-bold uppercase tracking-[0.16em] text-muted">Recent scheduler runs</h2>
      {!runs.length && <p className="text-sm text-muted">No scheduler runs recorded yet.</p>}
      <ul className="space-y-1.5 text-xs">
        {runs.map((run) => (
          <li key={`${run.tier}-${run.started_at}`} className="flex flex-wrap gap-x-3">
            <span className="w-24 text-muted">{relative(run.finished_at ?? run.started_at, now)}</span>
            <span className="w-12 uppercase text-muted">{run.tier}</span>
            <span className={run.exit && run.exit !== 75 ? 'text-negative' : run.exit === 75 ? 'text-amber' : 'text-subtle'}>
              {run.dry_run ? 'dry run' : run.exit === 0 ? 'ok' : run.exit === 75 ? 'tier busy, retrying' : run.exit == null ? 'finished' : `exit ${run.exit}`}
            </span>
            <span className="min-w-0 flex-1 text-subtle">{run.sources.map((id) => names[id] ?? id).join(', ')}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}
