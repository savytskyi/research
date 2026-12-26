import { useState } from 'react'
import { instant } from '../../lib/dataSources'
import { button, panel } from '../ResearchControls'
import { failure, recoveryCall, size, uploadBackup } from './api'
import { PlanReport } from './PlanReport'
import type { AdoptPlan, JobKind, RestorePlan } from './types'

type Start = (kind: JobKind, params?: Record<string, unknown>) => void
const input = 'min-h-control w-full rounded-panel border border-edge bg-ink px-2 text-sm'
const field = 'grid gap-1 text-xs text-muted'

function Confirm({ needed, checked, change, label }: { needed: boolean; checked: boolean; change: (value: boolean) => void; label: string }) {
  return needed ? <label className="flex items-center gap-2 text-sm">
    <input type="checkbox" checked={checked} onChange={event => change(event.target.checked)} />{label}
  </label> : null
}

/** The path is owned by the page, so "Restore…" in the backup list can fill it. */
export function RestoreSection({ path, setPath, busy, start }: { path: string; setPath: (path: string) => void; busy: boolean; start: Start }) {
  const [passphrase, setPassphrase] = useState('')
  const [storage, setStorage] = useState('')
  const [data, setData] = useState('')
  const [reports, setReports] = useState('')
  const [plan, setPlan] = useState<RestorePlan>()
  const [planned, setPlanned] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const maps = Object.fromEntries(Object.entries({ data, reports }).filter(([, value]) => value))
  const params = { path, passphrase: passphrase || undefined, storage_dir: storage || undefined, maps }
  const current = plan && planned === JSON.stringify(params)

  async function preview() {
    setChecking(true)
    setError('')
    setConfirmed(false)
    try {
      setPlan(await recoveryCall<RestorePlan>('preview', params))
      setPlanned(JSON.stringify(params))
    } catch (reason) {
      setPlan(undefined)
      setError(failure(reason))
    } finally { setChecking(false) }
  }
  async function upload(file: File | undefined) {
    if (!file) return
    setError('')
    try {
      setPath((await uploadBackup(file)).path)
    } catch (reason) {
      setError(failure(reason))
    }
  }
  const changes = plan?.settings.filter(row => row.action !== 'same') ?? []
  return <section className={panel} aria-labelledby="restore">
    <h2 id="restore" className="text-section font-semibold">Restore a backup</h2>
    <p className="mt-1 max-w-3xl text-sm text-muted">Check a backup first. Nothing changes until you start the restore, and replaced files are kept.</p>
    <form className="mt-3 space-y-3" onSubmit={event => {
      event.preventDefault()
      void preview()
    }}>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className={field}>Backup file or folder on this computer
          <input className={input} value={path} onChange={event => setPath(event.target.value)} placeholder="/Volumes/Backup/oil-storage-…" /></label>
        <label className={field}>Or upload a settings backup
          <input className="text-sm" type="file" accept=".zip,application/zip" onChange={event => void upload(event.target.files?.[0])} /></label>
        <label className={field}>Recovery passphrase, to restore credentials
          <input className={input} type="password" autoComplete="off" value={passphrase} onChange={event => setPassphrase(event.target.value)} /></label>
      </div>
      <details className="text-sm">
        <summary className="cursor-pointer">Use other locations</summary>
        <div className="mt-2 grid gap-3 sm:grid-cols-3">
          <label className={field}>Databases (new, empty folder)
            <input className={input} value={storage} onChange={event => setStorage(event.target.value)} placeholder="Default" /></label>
          <label className={field}>Collected data
            <input className={input} value={data} onChange={event => setData(event.target.value)} placeholder="Default" /></label>
          <label className={field}>Reports
            <input className={input} value={reports} onChange={event => setReports(event.target.value)} placeholder="Default" /></label>
        </div>
      </details>
      <button className={button} disabled={!path || checking || busy}>{checking ? 'Checking…' : 'Check backup'}</button>
    </form>
    {error && <p role="alert" className="mt-3 text-sm text-negative">{error}</p>}
    {plan && current && <div className="mt-4 space-y-3 border-t border-edge pt-3">
      <h3 className="font-medium">{plan.kind === 'full' ? 'Full backup' : 'Settings backup'} from {instant(plan.created_at)}</h3>
      <p className="text-sm text-muted">Research {plan.app_version} on {plan.platform}. This installation: {plan.this_version}.
        Credentials: {plan.credentials === 'encrypted' ? 'encrypted' : 'not included'}.</p>
      <PlanReport {...plan} />
      {plan.space?.map(row => <p key={row.path} className="text-sm">{size(row.needed_bytes)} needed at {row.path}, {size(row.free_bytes)} free</p>)}
      {plan.locations && <details className="text-sm"><summary className="cursor-pointer">Locations</summary>
        <ul className="mt-1 space-y-1">{Object.entries(plan.locations).map(([name, target]) =>
          <li key={name} className="break-all"><strong>{name}</strong> {plan.original_locations?.[name] ?? ''} → {target}</li>)}</ul></details>}
      {plan.plugins && plan.plugins.length > 0 && <div className="text-sm"><h4 className="font-medium">Plugins (restored switched off)</h4>
        <ul>{plan.plugins.map(plugin => <li key={plugin.id}>{plugin.name} {plugin.version}{plugin.was_enabled ? ' · was on' : ''}
          {plugin.problems.map(problem => <span key={problem} className="text-negative"> · {problem}</span>)}</li>)}</ul></div>}
      <details className="text-sm"><summary className="cursor-pointer">{changes.length} settings will change</summary>
        <ul className="mt-1">{changes.map(row => <li key={`${row.kind}:${row.item}`}>{row.item} · {row.kind} · {row.action}</li>)}</ul></details>
      <Confirm needed={plan.conflicts.length > 0} checked={confirmed} change={setConfirmed} label="Replace the items listed above. Keep a copy of them." />
      <button type="button" className={button} disabled={busy || plan.problems.length > 0 || (plan.conflicts.length > 0 && !confirmed)}
        onClick={() => start('restore', { ...params, replace: confirmed })}>Start restore</button>
    </div>}
  </section>
}

export function ConnectSection({ busy, start }: { busy: boolean; start: Start }) {
  const [path, setPath] = useState('')
  const [plan, setPlan] = useState<AdoptPlan & { path: string }>()
  const [confirmed, setConfirmed] = useState(false)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  async function preview() {
    setChecking(true)
    setError('')
    setConfirmed(false)
    try {
      setPlan({ ...await recoveryCall<AdoptPlan>('adopt-preview', { path }), path })
    } catch (reason) {
      setPlan(undefined)
      setError(failure(reason))
    } finally { setChecking(false) }
  }
  return <section className={panel} aria-labelledby="connect">
    <h2 id="connect" className="text-section font-semibold">Use existing storage</h2>
    <p className="mt-1 max-w-3xl text-sm text-muted">Connect a disk from another Research installation. Databases and archives are used where they are and are not copied.</p>
    <form className="mt-3 flex flex-wrap items-end gap-2" onSubmit={event => {
      event.preventDefault()
      void preview()
    }}>
      <label className={`${field} min-w-64 flex-1`}>Folder on the disk
        <input className={input} value={path} onChange={event => setPath(event.target.value)} placeholder="/Volumes/STORAGE" /></label>
      <button className={button} disabled={!path || checking || busy}>{checking ? 'Searching…' : 'Find storage'}</button>
    </form>
    {error && <p role="alert" className="mt-3 text-sm text-negative">{error}</p>}
    {plan && plan.path === path && <div className="mt-4 space-y-3 border-t border-edge pt-3">
      <ul className="text-sm">{Object.entries(plan.selected).map(([part, folder]) => <li key={part} className="break-all"><strong>{part}</strong> {folder}</li>)}</ul>
      <PlanReport {...plan} />
      <Confirm needed={plan.conflicts.length > 0} checked={confirmed} change={setConfirmed} label="Continue and use this storage instead." />
      <button type="button" className={button} disabled={busy || plan.problems.length > 0 || (plan.conflicts.length > 0 && !confirmed)}
        onClick={() => start('adopt', { path, choices: plan.selected, replace: confirmed })}>Connect storage</button>
    </div>}
  </section>
}
