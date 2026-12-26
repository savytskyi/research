import { fetchJson } from '../lib/http.ts'
import { useCallback, useEffect, useState } from 'react'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { failure, loadOverview, recoveryCall, size } from '../components/recovery/api'
import { BackupSection } from '../components/recovery/BackupSection'
import { InventorySection } from '../components/recovery/InventorySection'
import { ConnectSection, RestoreSection } from '../components/recovery/RestoreSection'
import type { Job, JobKind, Overview, Validation } from '../components/recovery/types'
import { button } from '../components/ResearchControls'
import { instant } from '../lib/dataSources'
import type { StorageLocations, StorageOverview } from '../../shared/types/dataSources'

const directoryLabels: Record<keyof StorageLocations['paths'], string> = {
  database_dir: 'Default database directory',
  archive_dir: 'Archive directory',
  backup_dir: 'Database backup directory',
  lock_dir: 'Locks',
  temp_dir: 'Temporary files',
}

const panel = 'rounded-xl border border-edge bg-panel p-5'
const pathStyle = 'break-all font-mono text-xs text-muted'

/** Paths, free space and database files, refreshed while the page is open. */
function DiskSpace() {
  const [status, setStatus] = useState<StorageOverview>()
  const [error, setError] = useState<string>()
  useEffect(() => {
    const controller = new AbortController()
    let pending = false
    async function refresh() {
      if (pending) return
      pending = true
      try {
        const next = await fetchJson<StorageOverview>('/api/storage', { cache: 'no-store', signal: controller.signal, failure: status => `Storage request failed (${status})` })
        if (controller.signal.aborted) return
        setStatus(next)
        setError(undefined)
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason))
      } finally {
        pending = false
      }
    }
    void refresh()
    const timer = setInterval(() => void refresh(), 30_000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [])

  const locations = status?.locations
  const backup = status?.database_backup
  const assessment = status?.backup_assessment
  return (
    <>
      {error && <ErrorState message={error} hint={null} />}
      {!locations && !error && <LoadingState />}
      {locations && <>
        <section className={panel} aria-labelledby="directories">
          <h2 id="directories" className="font-semibold">Directories</h2>
          <dl className="mt-3 grid gap-3 sm:grid-cols-2">
            {Object.entries(directoryLabels).map(([key, label]) => {
              const path = locations.paths[key as keyof StorageLocations['paths']]
              const free = locations.directories[path]?.free_bytes
              return <div key={key} className="rounded border border-edge p-3 text-sm">
                <dt>{label}</dt>
                <dd className={pathStyle}>{path}</dd>
                <dd className="mt-1 text-xs text-muted">{free == null ? 'Free space unavailable' : `${size(free)} free`}</dd>
              </div>
            })}
          </dl>
        </section>
        <section className={panel} aria-labelledby="databases">
          <h2 id="databases" className="font-semibold">Databases</h2>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-muted">
                <tr>{['Database', 'Resolved file', 'Size', 'WAL', 'Disk space available'].map(label =>
                  <th scope="col" key={label} className="px-2 py-2">{label}</th>)}</tr>
              </thead>
              <tbody>
                {Object.entries(locations.databases).map(([name, db]) => {
                  const directory = db.path.slice(0, db.path.lastIndexOf('/')) || '/'
                  return <tr key={name} className="border-t border-edge">
                    <th scope="row" className="whitespace-nowrap px-2 py-2 font-medium">{name}</th>
                    <td className={`px-2 py-2 ${pathStyle}`}>{db.path}</td>
                    <td className="whitespace-nowrap px-2 py-2">{db.exists ? size(db.bytes) : 'Unavailable'}</td>
                    <td className="whitespace-nowrap px-2 py-2">{db.exists ? size(db.wal_bytes) : '—'}</td>
                    <td className="whitespace-nowrap px-2 py-2">{size(locations.directories[directory]?.free_bytes)}</td>
                  </tr>
                })}
              </tbody>
            </table>
          </div>
          {status?.checked_at && <div className="mt-3 space-y-1 text-xs text-muted">
            <p>Last health check {instant(status.checked_at)}{status.stale ? ' (stale)' : ''}</p>
            {status.problems.map(problem => <p key={problem} className="text-amber">{problem}</p>)}
          </div>}
        </section>
        <section className={`space-y-2 text-sm ${panel}`} aria-labelledby="database-backups">
          <h2 id="database-backups" className="font-semibold">Database backup coverage</h2>
          <p>Last verified database backup {backup ? instant(backup.verified_at) : 'unreported'}</p>
          {backup && <p className={pathStyle}>{backup.path}</p>}
          <p>{assessment?.independent_coverage ?? 'Independent backup coverage is unverified.'}</p>
          {assessment && <>
            <p className="text-xs text-muted">Coverage assessed {instant(assessment.assessed_at)}</p>
            <ul className="space-y-2 text-xs">
              {(assessment.retained_copies ?? []).map(copy => <li key={copy.path}>
                <span className={`block ${pathStyle}`}>{copy.path}</span>{copy.coverage}
              </li>)}
            </ul>
          </>}
        </section>
      </>}
    </>
  )
}

const jobNames: Record<JobKind, string> = {
  configuration: 'Settings backup', full: 'Full backup', verify: 'Verification', restore: 'Restore', adopt: 'Connecting storage',
}

function JobStatus({ job }: { job: Job }) {
  const result = job.result
  return <section className={panel} role="status" aria-label="Current operation">
    <h2 className="font-semibold">{jobNames[job.kind]}: {job.status === 'running' ? 'running' : job.status === 'ok' ? 'completed' : 'failed'}</h2>
    {job.status === 'running' && <p className="text-sm">{job.progress?.stage}
      {job.progress?.files ? ` · ${job.progress.files.toLocaleString()} files` : ''}
      {job.progress?.copied_bytes ? ` · ${size(job.progress.copied_bytes)} copied` : ''}. You can leave this page.</p>}
    {job.error && <p className="break-words text-sm text-negative">{job.error}</p>}
    {result?.path && <p className={pathStyle}>{result.path}</p>}
    {result?.next_step && <p className="text-sm">{result.next_step}.</p>}
    {result?.replaced_files && <p className="text-sm">Replaced files are kept in <span className={pathStyle}>{result.replaced_files}</span></p>}
    {result?.validation?.problems.map(problem => <p key={problem} className="text-sm text-amber">{problem}</p>)}
  </section>
}

export default function StoragePage() {
  const [overview, setOverview] = useState<Overview>()
  const [measured, setMeasured] = useState(false)
  const [job, setJob] = useState<Job>()
  const [error, setError] = useState('')
  const [restorePath, setRestorePath] = useState('')

  const refresh = useCallback(async (sizes = false, signal?: AbortSignal) => {
    try {
      const next = await loadOverview<Overview>(sizes, signal)
      setOverview(next)
      if (next.status.job) setJob(next.status.job)
      if (sizes) setMeasured(true)
      setError('')
    } catch (reason) {
      if (!signal?.aborted) setError(failure(reason))
    }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    void Promise.resolve().then(() => refresh(false, controller.signal))
    return () => controller.abort()
  }, [refresh])

  const running = job?.status === 'running'
  const jobId = job?.id
  useEffect(() => {
    if (!running || !jobId) return
    const timer = setInterval(() => {
      void recoveryCall<Job>('job', { id: jobId }).then(next => {
        setJob(next)
        if (next.status !== 'running') void refresh()
      }, reason => setError(failure(reason)))
    }, 2000)
    return () => clearInterval(timer)
  }, [running, jobId, refresh])

  async function start(kind: JobKind, params: Record<string, unknown> = {}) {
    setError('')
    try {
      const { id } = await recoveryCall<{ id: string }>('start', { ...params, kind })
      setJob({ id, kind, status: 'running', started_at: new Date().toISOString(), progress: { stage: 'Starting' } })
    } catch (reason) { setError(failure(reason)) }
  }
  async function resume() {
    try {
      await recoveryCall<Validation>('resume')
      await refresh()
    } catch (reason) { setError(failure(reason)) }
  }

  const hold = overview?.status.hold
  return (
    <div className="space-y-4">
      <PageHeader eyebrow="Administration / Settings" title="Storage & Recovery"
        subtitle="Where Research keeps its data, backups, and moving to another computer." />
      {error && <ErrorState message={error} hint={null} />}
      {overview?.status.settings_error && <ErrorState title="The saved settings cannot be read" message={overview.status.settings_error}
        hint="Restore a backup below. The damaged file is kept." />}
      {hold && <section className={`${panel} border-l-2 border-l-amber`} aria-label="Collection is off">
        <h2 className="font-semibold">Collection is off after a restore</h2>
        <p className="my-2 text-sm">{hold.reason}, {instant(hold.since)}. Check your data and settings, then resume. Plugins stay off until you turn them on.</p>
        <button type="button" className={button} disabled={running} onClick={() => void resume()}>Check storage and resume collection</button>
      </section>}
      {job && <JobStatus job={job} />}
      {!overview && !error && <LoadingState />}
      {overview && <>
        <BackupSection key={overview.status.destination.path} status={overview.status} busy={running} start={(kind, params) => void start(kind, params)}
          restore={path => {
            setRestorePath(path)
            document.getElementById('restore')?.scrollIntoView()
          }}
          changed={() => void refresh()} report={setError} />
        <RestoreSection path={restorePath} setPath={setRestorePath} busy={running} start={(kind, params) => void start(kind, params)} />
        <ConnectSection busy={running} start={(kind, params) => void start(kind, params)} />
        <InventorySection inventory={overview.inventory} measured={measured} measure={() => void refresh(true)} />
      </>}
      <DiskSpace />
    </div>
  )
}
