import { UploadRow } from '../components/UploadRow'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { PageHeader } from '../components/PageHeader'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { LabelBadge } from '../components/SignalBadge'
import { acceptList, canUpload, filterTasks, formatBytes, isOpen, periodLabel, sortTasks, stageLabel, statusMeta, type RecoveryFilters } from '../lib/recovery'
import { instant, relative } from '../lib/dataSources'
import type { RecoveryList, RecoverySources, RecoveryStatus, RecoveryTask, RecoveryTaskDetail, RecoveryUpload } from '../types/recovery'
import { fetchJson, postJson as httpPostJson } from '../lib/http.ts'

// docs/data-recovery.md. Reports the collectors could not download; upload the official file to run it through
// the same pipeline. Polls faster while an upload is being processed.
const panel = 'rounded-xl border border-edge bg-panel p-5'
const button = 'whitespace-nowrap rounded border px-2 py-1 text-[11px] font-semibold disabled:opacity-40'
const STEPS = ['validation', 'parsing', 'publication', 'completed']

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return fetchJson(path, { cache: 'no-store', ...init })
}

const postJson = <T,>(path: string, body: unknown) =>
  httpPostJson<T>(path, body, { cache: 'no-store' })

function useRecovery() {
  const [data, setData] = useState<RecoveryList | null>(null)
  const [error, setError] = useState<string | null>(null)
  const mountedRef = useRef(true)
  const inFlightRef = useRef(false)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])
  const load = useCallback(async () => {
    if (inFlightRef.current) return
    inFlightRef.current = true
    try {
      const next = await request<RecoveryList>('/api/recovery')
      if (!mountedRef.current) return
      setData(next)
      setError(null)
    } catch (reason) {
      if (mountedRef.current) setError(reason instanceof Error ? reason.message : 'Could not load recovery tasks')
    } finally {
      inFlightRef.current = false
    }
  }, [])
  const busy = data?.tasks.some((task) => task.status === 'processing') ?? false
  useEffect(() => {
    void load()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load()
    }, busy ? 3000 : 30_000)
    return () => clearInterval(timer)
  }, [load, busy])
  return { data, error, reload: load }
}

export function DataRecoveryPage() {
  const { data, error, reload } = useRecovery()
  const [filters, setFilters] = useState<RecoveryFilters>({ source: '', status: '', reason: '', showResolved: false })
  const [open, setOpen] = useState<number | null>(null)
  const [creating, setCreating] = useState(false)
  const [notice, setNotice] = useState<Record<number, string>>({})
  const now = data ? Date.parse(data.generated_at) : Date.now()

  // The open task stays listed while it is open, so its progress and result remain visible when it completes.
  const visible = useMemo(
    () => data ? sortTasks(data.tasks.filter((task) => task.id === open || filterTasks(
      [task],
      filters
    ).length)) : [],
    [
      data,
      filters,
      open
    ]
  )
  const options = useMemo(() => {
    const tasks = data?.tasks ?? []
    return {
      sources: [...new Map(tasks.map((task) => [task.source, task.source_name])).entries()].sort((a, b) => a[1].localeCompare(b[1])),
      reasons: [...new Set(tasks.map((task) => task.reason).filter((reason): reason is string => Boolean(reason)))].sort()
    }
  }, [data])

  async function retry(task: RecoveryTask) {
    setNotice((items) => ({ ...items, [task.id]: 'Queuing…' }))
    try {
      const result = await postJson<{ queued: string; scheduler_running: boolean }>('/api/recovery/retry', { id: task.id })
      setNotice((items) => ({
        ...items,
        [task.id]: result.scheduler_running ? `Automatic download of ${result.queued} starts within 30 s` : 'Queued, but the scheduler is not running'
      }))
      void reload()
    } catch (reason) {
      setNotice((items) => ({ ...items, [task.id]: reason instanceof Error ? reason.message : 'Could not queue' }))
    }
  }

  async function openedLink(task: RecoveryTask) {
    try {
      await postJson('/api/recovery/opened', { id: task.id })
      void reload()
    } catch { /* the link still opens */ }
  }

  if (error && !data) return <ErrorState message={error} />
  if (!data) return <LoadingState label="Loading recovery tasks…" />
  const { summary } = data

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="Data operations"
        title="Data recovery"
        subtitle="Reports the collectors could not download (CAPTCHA, HTTP 403, expired links, unreadable files). Download the report from the official site and upload it here: it goes through the collector's own validation, parsing and atomic publication."
        actions={<button
          type="button"
          onClick={() => setCreating(!creating)}
          className="rounded-md border border-accent/40 bg-accent/10 px-3 py-2 text-xs font-semibold text-accent-text hover:bg-accent/20"
        >
          {creating ? 'Close' : 'Add missing report'}
        </button>}
      />
      {error ? <p role="alert" className="text-xs text-negative">Refresh failed: {error}</p> : null}

      <div className="grid gap-3 md:grid-cols-4">
        <SummaryCard
          label="Manual actions"
          value={summary.actions}
          tone={summary.actions ? 'text-negative' : 'text-positive'}
          note={`${summary.outstanding} unresolved in total`}
        />
        <SummaryCard label="Processing" value={summary.processing} note="uploads being validated and published" />
        <div className={`${panel} !p-4`}>
          <p className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">Blocked sources</p>
          <p className="mt-2 text-sm text-foreground">{summary.blocked_sources.length ? summary.blocked_sources.join(', ') : 'None'}</p>
          <p className="mt-1 text-[11px] text-muted">CAPTCHA, HTTP 401/403/429, error pages</p>
        </div>
        <div className={`${panel} !p-4`}>
          <p className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">Recently recovered</p>
          {summary.recently_recovered.length ? (
            <ul className="mt-2 space-y-1 text-[11px] text-subtle">
              {summary.recently_recovered.slice(0, 4).map((item) => (
                <li key={item.id}>{item.source_name} {periodLabel(item.period)} · {item.resolution === 'manual_upload' ? 'upload' : 'automatic'} · {relative(
                  item.resolved_at,
                  now
                )}</li>
              ))}
            </ul>
          ) : <p className="mt-2 text-sm text-muted">None in the last 14 days</p>}
        </div>
      </div>

      {creating ? <CreateTask onCreated={(id) => {
        setCreating(false)
        setOpen(id)
        void reload()
      }} /> : null}

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Select label="Source" value={filters.source} onChange={(source) => setFilters({ ...filters, source })}
          options={options.sources.map(([id, name]) => [id, name])} />
        <Select label="Status" value={filters.status} onChange={(status) => setFilters({ ...filters, status })}
          options={[['open', 'Unresolved'], ...(Object.keys(statusMeta) as RecoveryStatus[]).map((key) => [key, statusMeta[key].label] as [string, string])]} />
        <Select label="Failure reason" value={filters.reason} onChange={(reason) => setFilters({ ...filters, reason })}
          options={options.reasons.map((reason) => [reason, data.reasons[reason] ?? reason])} />
        <label className="ml-1 flex items-center gap-1.5 text-muted">
          <input type="checkbox" checked={filters.showResolved} onChange={(event) => setFilters({ ...filters, showResolved: event.target.checked })} />
          Show completed
        </label>
      </div>

      <section className={panel}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[1180px] text-left text-xs">
            <thead>
              <tr className="text-muted">
                <th className="py-1 pr-3 font-medium">Source</th>
                <th className="pr-3 font-medium">Report</th>
                <th className="pr-3 font-medium">Expected period</th>
                <th className="pr-3 font-medium">Status</th>
                <th className="pr-3 font-medium">Failure reason</th>
                <th className="pr-3 font-medium">Last attempted</th>
                <th className="pr-3 font-medium">Official URL</th>
                <th className="font-medium">Action</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((task) => (
                <Fragment key={task.id}>
                  <tr className="border-t border-edge align-top">
                    <td className="py-3 pr-3 font-semibold text-foreground">{task.source_name}</td>
                    <td className="pr-3 py-3">
                      <span className="text-foreground">{task.report_name}</span>
                      {!task.upload_supported ? <span className="mt-0.5 block text-[10px] uppercase tracking-wide text-muted">Failure tracking only</span> : null}
                    </td>
                    <td className="pr-3 py-3 text-subtle">{periodLabel(task.period)}</td>
                    <td className="pr-3 py-3">
                      <span title={statusMeta[task.status].help}>
                        <LabelBadge
                          label={statusMeta[task.status].label}
                          tone={statusMeta[task.status].tone}
                        />
                      </span>
                    </td>
                    <td className="pr-3 py-3">
                      <span className="text-foreground">{task.reason ? (data.reasons[task.reason] ?? task.reason) : '—'}</span>
                      {task.stage ? <span className="mt-0.5 block text-[10px] uppercase tracking-wide text-muted">{stageLabel[task.stage] ?? task.stage} stage</span> : null}
                    </td>
                    <td className="pr-3 py-3 text-subtle" title={instant(task.last_attempted_at ?? task.updated_at)}>
                      {relative(task.last_attempted_at ?? task.updated_at, now)}
                      <span className="block text-[10px] text-muted">{task.attempts} attempt{task.attempts === 1 ? '' : 's'}</span>
                    </td>
                    <td className="pr-3 py-3">
                      {task.official_url
                        ? <a
                          href={task.official_url}
                          target="_blank"
                          rel="noreferrer noopener"
                          onClick={() => { void openedLink(task) }}
                          className="text-accent-text hover:underline"
                        >Open official page ↗</a>
                        : <span className="text-muted">—</span>}
                      {task.download_url ? <a
                        href={task.download_url}
                        target="_blank"
                        rel="noreferrer noopener"
                        onClick={() => { void openedLink(task) }}
                        className="mt-0.5 block text-[11px] text-accent-text hover:underline"
                      >Direct file ↗</a> : null}
                    </td>
                    <td className="py-3">
                      <div className="flex flex-wrap gap-1.5">
                        {canUpload(task) ? <button
                          type="button"
                          onClick={() => setOpen(task.id)}
                          className={`${button} border-accent/40 bg-accent/10 text-accent-text hover:bg-accent/20`}
                        >Upload file</button> : null}
                        {isOpen(task) && !task.manual_only ? <button
                          type="button"
                          onClick={() => { void retry(task) }}
                          disabled={task.status === 'processing'}
                          className={`${button} border-edge text-subtle hover:border-accent/40 hover:text-accent-text`}
                        >Retry download</button> : null}
                        <button
                          type="button"
                          onClick={() => setOpen(open === task.id ? null : task.id)}
                          aria-expanded={open === task.id}
                          className={`${button} border-edge text-subtle hover:text-accent-text`}
                        >
                          {open === task.id ? 'Close' : task.detail && isOpen(task) ? 'View error' : 'Details'}
                        </button>
                      </div>
                      {notice[task.id] ? <p className="mt-1 max-w-[260px] text-[11px] text-muted">{notice[task.id]}</p> : null}
                    </td>
                  </tr>
                  {open === task.id ? <tr><td colSpan={8} className="pb-4"><TaskDetail id={task.id} onChange={reload} /></td></tr> : null}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        {!visible.length ? <p className="py-4 text-sm text-muted">
          {data.tasks.length ? 'No recovery task matches these filters.' : 'No failed downloads are recorded. Failures appear here automatically.'}
        </p> : null}
      </section>
    </div>
  )
}

function SummaryCard({ label, value, note, tone }: { label: string; value: number; note: string; tone?: string }) {
  return (
    <div className={`${panel} !p-4`}>
      <p className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">{label}</p>
      <p className={`mt-1 text-2xl font-black ${tone ?? 'text-foreground'}`}>{value}</p>
      <p className="text-[11px] text-muted">{note}</p>
    </div>
  )
}

function Select({ label, value, onChange, options }: { label: string; value: string; onChange: (value: string) => void; options: Array<[string, string]> }) {
  return (
    <label className="flex items-center gap-1.5 text-muted">
      {label}
      <select
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="rounded-md border border-edge bg-ink px-2 py-1 text-xs text-foreground"
      >
        <option value="">All</option>
        {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select>
    </label>
  )
}

function TaskDetail({ id, onChange }: { id: number; onChange: () => void }) {
  const [detail, setDetail] = useState<RecoveryTaskDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const activeIdRef = useRef(id)
  const inFlightRef = useRef(false)
  activeIdRef.current = id
  const load = useCallback(async () => {
    if (inFlightRef.current) return
    inFlightRef.current = true
    const targetId = id
    try {
      const next = await request<RecoveryTaskDetail>(`/api/recovery/task?id=${targetId}`)
      if (activeIdRef.current !== targetId) return
      setDetail(next)
      setError(null)
    } catch (reason) {
      if (activeIdRef.current === targetId) setError(reason instanceof Error ? reason.message : 'Could not load the task')
    } finally {
      inFlightRef.current = false
    }
  }, [id])
  const processing = detail?.status === 'processing'
  useEffect(() => {
    void load()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      void load()
    }, processing ? 2000 : 30_000)
    return () => clearInterval(timer)
  }, [load, processing])
  const previous = useRef(detail?.status)
  useEffect(() => {
    if (previous.current && previous.current !== detail?.status) onChange()
    previous.current = detail?.status
  }, [detail?.status, onChange])

  async function reopen() {
    try {
      await postJson('/api/recovery/reopen', { id })
      void load()
      onChange()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not reopen') }
  }

  if (!detail) return error ? <p className="text-xs text-negative">{error}</p> : <p className="text-xs text-muted">Loading…</p>
  const latest = detail.upload_history[0]
  return (
    <div className="grid gap-4 rounded-lg border border-edge bg-ink/60 p-4 lg:grid-cols-2">
      <div className="space-y-3">
        {detail.detail ? (
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">Latest error</h3>
            <p className={`mt-1 whitespace-pre-wrap break-words text-xs ${isOpen(detail) ? 'text-amber' : 'text-subtle'}`}>{detail.detail}</p>
          </div>
        ) : null}
        {error ? <p role="alert" className="text-xs text-negative">{error}</p> : null}
        {latest && (latest.status === 'processing' || latest.status === 'queued' || processing) ? <Progress upload={latest} /> : null}
        {canUpload(detail) ? <UploadForm detail={detail} onUploaded={() => {
          void load()
          onChange()
        }} /> : null}
        {!detail.upload_supported ? (
          <p className="text-xs text-muted">This source supports failure tracking only. {detail.adapter_note} Use <em>Retry download</em> once the cause is fixed.</p>
        ) : null}
        {detail.status === 'completed' ? (
          <div className="text-xs text-subtle">
            Resolved {instant(detail.resolved_at)} ({detail.resolution === 'manual_upload' ? 'manual upload' : 'automatic sync'}).
            <button type="button" onClick={() => { void reopen() }} className={`${button} ml-2 border-edge text-subtle hover:text-accent-text`}>Reopen</button>
          </div>
        ) : null}
        <div>
          <h3 className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">Upload history</h3>
          {detail.upload_history.length ? (
            <ul className="mt-1 space-y-2">
              {detail.upload_history.map((upload) => <UploadRow key={upload.id} upload={upload} />)}
            </ul>
          ) : <p className="mt-1 text-xs text-muted">No uploads yet.</p>}
        </div>
      </div>
      <div>
        <h3 className="text-[10px] font-bold uppercase tracking-[0.16em] text-muted">Log</h3>
        <ol className="mt-1 max-h-[360px] space-y-1.5 overflow-y-auto pr-2 text-[11px]">
          {detail.events.map((event) => (
            <li key={event.id} className="border-l border-edge pl-2">
              <span className="text-muted">{instant(event.at)}</span>{' '}
              <span className="font-semibold uppercase tracking-wide text-subtle">{event.kind.replace('_', ' ')}</span>
              {event.stage ? <span className="text-muted"> · {stageLabel[event.stage] ?? event.stage}</span> : null}
              {event.message ? <p className="break-words text-muted">{event.message}</p> : null}
            </li>
          ))}
        </ol>
        <p className="mt-2 text-[10px] text-muted">First failure {instant(detail.first_failed_at)} · origin {detail.origin.replace(
          '_',
          ' '
        )} · accepts {detail.file_types.map((type) => type.toUpperCase()).join(', ') || '—'}</p>
      </div>
    </div>
  )
}

function Progress({ upload }: { upload: RecoveryUpload }) {
  const current = STEPS.indexOf(upload.stage ?? 'validation')
  return (
    <div aria-live="polite">
      <ol className="flex gap-1">
        {STEPS.map((step, index) => (
          <li
            key={step}
            className={`flex-1 rounded px-2 py-1 text-center text-[10px] font-semibold uppercase tracking-wide ${index < current ? 'bg-positive/15 text-positive' : index === current ? 'bg-accent/15 text-accent-text' : 'bg-hover text-muted'}`}
          >
            {stageLabel[step]}
          </li>
        ))}
      </ol>
      {upload.error ? <p className="mt-1 text-[11px] text-muted">{upload.error}</p> : null}
    </div>
  )
}

function UploadForm({ detail, onUploaded }: { detail: RecoveryTaskDetail; onUploaded: () => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [revision, setRevision] = useState(false)
  const [state, setState] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const tooBig = file ? file.size > detail.max_upload_bytes : false

  async function submit() {
    if (!file) return
    setBusy(true)
    setState('Uploading…')
    try {
      const params = new URLSearchParams({ id: String(detail.id), filename: file.name, revision: revision ? '1' : '0' })
      const result = await request<{ upload: RecoveryUpload }>(`/api/recovery/upload?${params}`, {
        method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file
      })
      setState(result.upload.status === 'rejected' ? `Rejected: ${result.upload.error}` : 'Uploaded; processing…')
      setFile(null)
      onUploaded()
    } catch (reason) {
      setState(reason instanceof Error ? reason.message : 'Upload failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded-lg border border-accent/30 bg-accent/5 p-3 text-xs">
      <p className="text-foreground">
        1. Open the official page{detail.download_url ? ' or direct file link' : ''} and download {detail.report_name}. 2. Upload the file
        ({detail.file_types.map((type) => type.toUpperCase()).join(', ')}, up to {formatBytes(detail.max_upload_bytes)}).
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input type="file" accept={acceptList(detail.file_types)} onChange={(event) => {
          setFile(event.target.files?.[0] ?? null)
          setState(null)
        }}
          className="text-[11px] text-subtle file:mr-2 file:rounded file:border file:border-edge file:bg-ink file:px-2 file:py-1 file:text-foreground" />
        <label className="flex items-center gap-1.5 text-muted" title="Only for a corrected official revision of a report that is already stored">
          <input type="checkbox" checked={revision} onChange={(event) => setRevision(event.target.checked)} />
          Replace as a newer revision
        </label>
        <button
          type="button"
          disabled={!file || busy || tooBig}
          onClick={() => { void submit() }}
          className={`${button} border-accent/40 bg-accent/10 text-accent-text hover:bg-accent/20`}
        >
          {busy ? 'Uploading…' : 'Upload and process'}
        </button>
      </div>
      {tooBig ? <p className="mt-1 text-negative">The file is larger than the {formatBytes(detail.max_upload_bytes)} limit.</p> : null}
      {state ? <p className="mt-1 text-subtle" role="status">{state}</p> : null}
    </div>
  )
}

function CreateTask({ onCreated }: { onCreated: (id: number) => void }) {
  const [sources, setSources] = useState<RecoverySources | null>(null)
  const [report, setReport] = useState('')
  const [period, setPeriod] = useState('')
  const [link, setLink] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let active = true
    request<RecoverySources>('/api/recovery/sources').then((data) => {
      if (!active) return
      setSources(data)
      setReport(data.reports[0] ? `${data.reports[0].source}|${data.reports[0].report}` : '')
    }).catch((reason: Error) => {
      if (active) setError(reason.message)
    })
    return () => {
      active = false
    }
  }, [])

  async function submit() {
    const [source, name] = report.split('|')
    try {
      const task = await postJson<RecoveryTask>(
        '/api/recovery/create',
        {
          source,
          report: name,
          period,
          download_url: link || undefined,
          note: note || undefined
        }
      )
      onCreated(task.id)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not create the entry') }
  }

  return (
    <section className={panel}>
      <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">Add a report for manual import</h2>
      <div className="mt-3 flex flex-wrap items-end gap-3 text-xs">
        <label className="flex flex-col gap-1 text-muted">Report
          <select value={report} onChange={(event) => setReport(event.target.value)} className="rounded-md border border-edge bg-ink px-2 py-1 text-foreground">
            {sources?.reports.map((item) => <option key={`${item.source}|${item.report}`} value={`${item.source}|${item.report}`}>{item.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-muted">Reporting period
          <input
            type="month"
            value={period}
            onChange={(event) => setPeriod(event.target.value)}
            className="rounded-md border border-edge bg-ink px-2 py-1 text-foreground"
          />
        </label>
        <label className="flex min-w-[280px] flex-1 flex-col gap-1 text-muted">Direct file link (optional, official site only)
          <input
            type="url"
            value={link}
            onChange={(event) => setLink(event.target.value)}
            placeholder="https://publisher.example/report"
            className="rounded-md border border-edge bg-ink px-2 py-1 text-foreground"
          />
        </label>
        <label className="flex min-w-[200px] flex-1 flex-col gap-1 text-muted">Note
          <input value={note} onChange={(event) => setNote(event.target.value)} className="rounded-md border border-edge bg-ink px-2 py-1 text-foreground" />
        </label>
        <button
          type="button"
          disabled={!report || !period}
          onClick={() => { void submit() }}
          className={`${button} border-accent/40 bg-accent/10 text-accent-text hover:bg-accent/20`}
        >Create entry</button>
      </div>
      {error ? <p role="alert" className="mt-2 text-xs text-negative">{error}</p> : null}
      {sources ? (
        <p className="mt-3 text-[11px] text-muted">
          Manual upload: {sources.reports.map((item) => item.name).join(', ')}. Failure tracking only (no upload adapter yet): {sources.tracking.map((item) => item.source_name).join(', ')}.
        </p>
      ) : null}
    </section>
  )
}
