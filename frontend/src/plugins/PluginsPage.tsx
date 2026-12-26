import { useEffect, useState } from 'react'
import { pluginApiVersion, type CopyReport, type PluginManifest } from '../../shared/plugins'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { adminPost } from '../lib/adminAccess'
import { fetchJson } from '../lib/http'
import { pluginApi, usePlugins } from './context'

type Installed = {
  source: string
  ref: string
  revision: string
  manifest: PluginManifest
  enabled: boolean
  previous?: string
  backend: string
  frontend: string
  configured: string[]
  update?: string
  jobs: Record<string, { status: string; due: number; scheduled: number }>
  errors: string[]
  recovery?: CopyReport
}

const input = 'rounded-md border border-edge bg-ink px-3 py-2 text-sm text-foreground'
const button = 'rounded-md border border-edge px-3 py-2 text-sm font-medium hover:border-accent disabled:opacity-50'
const panel = 'space-y-4 rounded-xl border border-edge bg-panel p-4'
type Act = (payload: Record<string, unknown>) => Promise<void>

function RecoveryCopies({ report, busy, action }: { report: CopyReport; busy: boolean; action: (name: string) => Promise<void> }) {
  const { copies, bytes, recorded, unrecognised, removed, freedBytes, notes } = report
  const gigabytes = (value: number) => `${(value / 1e9).toFixed(2)} GB`
  return <div className="space-y-2 text-sm">
    <h3 className="font-semibold">Recovery copies</h3>
    <p className="text-muted">{copies} from earlier upgrades · {gigabytes(bytes)} · {copies - recorded} not verified
      {unrecognised.length > 0 && ` · ${unrecognised.length} unrecognised entries left alone`}
      {removed.length > 0 && ` · last cleanup removed ${removed.length}, ${gigabytes(freedBytes)}`}</p>
    {notes.length > 0 && <ul className="break-words text-muted">{notes.map(note => <li key={note}>{note}</li>)}</ul>}
    {copies > 0 && <div className="flex flex-wrap gap-2">
      {copies > recorded && <button className={button} disabled={busy} onClick={() => {
        if (window.confirm('Verify all recovery copies? Verified copies beyond the configured number are then removed.')) void action('verify-copies').catch(() => {})
      }}>Verify and clean up</button>}
      <button className={button} disabled={busy} onClick={() => void action('clean-copies').catch(() => {})}>Clean up verified copies</button>
    </div>}
  </div>
}

function InstalledPlugin({ plugin, busy, act }: { plugin: Installed; busy: boolean; act: Act }) {
  const { manifest, enabled, configured } = plugin
  const [revision, setRevision] = useState('')
  const [approved, setApproved] = useState(false)
  const [settings, setSettings] = useState<Record<string, string | null>>({})
  const action = (name: string, extra?: Record<string, unknown>) => act({ id: manifest.id, action: name, ...extra })
  return <article className={panel}>
    <div>
      <h2 className="text-lg font-semibold">{manifest.name}</h2>
      <p className="text-sm text-muted">{manifest.description}</p>
    </div>
    <dl className="grid gap-x-6 gap-y-2 break-all text-sm sm:grid-cols-2">
      <div><dt className="text-muted">Source</dt><dd>{plugin.source}</dd></div>
      <div><dt className="text-muted">Version and commit</dt><dd>{manifest.version} · <code>{plugin.revision}</code></dd></div>
      <div><dt className="text-muted">Core compatibility</dt><dd>Plugin API v{manifest.apiVersion} · {manifest.apiVersion === pluginApiVersion ? 'Compatible' : 'Incompatible'}</dd></div>
      <div><dt className="text-muted">Status</dt><dd>{enabled ? 'Enabled' : 'Disabled'}</dd></div>
      <div><dt className="text-muted">Frontend artifact</dt><dd>{plugin.frontend}</dd></div>
      <div><dt className="text-muted">Backend health</dt><dd>{plugin.backend}</dd></div>
      <div><dt className="text-muted">Requested capabilities</dt><dd>{manifest.capabilities.join(', ') || 'None'}</dd></div>
      <div><dt className="text-muted">Available update</dt><dd>{plugin.update ?? 'Unchecked'}</dd></div>
    </dl>
    {manifest.jobs.length > 0 && <div>
      <h3 className="text-sm font-semibold">Scheduled jobs</h3>
      <ul className="text-sm text-muted">{manifest.jobs.map(job => {
        const status = plugin.jobs[job.id]
        return <li key={job.id}>{job.id} · every {job.intervalSeconds} seconds · {status
          ? `${status.status} · last slot ${new Date(status.scheduled * 1000).toLocaleString()}` : 'Waiting for first run'}</li>
      })}</ul>
    </div>}
    {plugin.recovery && <RecoveryCopies report={plugin.recovery} busy={busy} action={action} />}
    {plugin.errors.length > 0 && <details className="text-sm"><summary>Recent errors</summary>
      <ul className="mt-1 break-words text-muted">{plugin.errors.map((error, index) => <li key={index}>{error}</li>)}</ul>
    </details>}
    {manifest.settings.length > 0 && <form className="space-y-2" onSubmit={event => {
      event.preventDefault()
      void action('configure', { settings }).then(() => setSettings({})).catch(() => {})
    }}>
      <h3 className="text-sm font-semibold">Configuration</h3>
      {manifest.settings.map(field => <div key={field.id} className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-sm">
          {field.label}{field.required ? ' (required)' : ''}
          <input className={input} type={field.secret ? 'password' : 'text'} autoComplete="off"
            value={settings[field.id] ?? ''} maxLength={2048}
            placeholder={settings[field.id] === null ? 'Will clear' : configured.includes(field.id) ? 'Configured' : field.default ?? ''}
            onChange={event => setSettings({ ...settings, [field.id]: event.target.value })} />
        </label>
        <button className={button} type="button" disabled={busy} onClick={() => setSettings({ ...settings, [field.id]: null })}>Clear</button>
      </div>)}
      <button className={button} disabled={busy || !Object.keys(settings).length}>Save settings</button>
    </form>}
    <div className="flex flex-wrap items-end gap-2">
      <label className="flex flex-col gap-1 text-sm">Pinned tag or commit SHA
        <input className={input} value={revision} onChange={event => setRevision(event.target.value)} />
      </label>
      <button className={button} disabled={busy} onClick={() => void action('check', { revision }).catch(() => {})}>Check for updates</button>
      <button className={button} disabled={busy || !revision || !approved}
        onClick={() => void action('upgrade', { revision, approved }).catch(() => {})}>Upgrade</button>
    </div>
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={approved}
      onChange={event => setApproved(event.target.checked)} />I reviewed and approve the pinned upgrade.</label>
    <div className="flex flex-wrap gap-2">
      <button className={button} disabled={busy} onClick={() => {
        void action(enabled ? 'disable' : 'enable').catch(() => {})
      }}>{enabled ? 'Disable' : 'Enable'}</button>
      <button className={button} disabled={busy || !plugin.previous} onClick={() => {
        if (window.confirm(`Roll back ${manifest.name} to its previous installed revision?`)) void action('rollback').catch(() => {})
      }}>Roll back</button>
      <button className={button} disabled={busy} onClick={() => {
        if (window.confirm(`Uninstall ${manifest.name}? Its data will be retained.`)) void action('uninstall').catch(() => {})
      }}>Uninstall</button>
    </div>
  </article>
}

export default function PluginsPage() {
  const { loaded, available, refresh } = usePlugins()
  const [installed, setInstalled] = useState<Installed[]>([])
  const [source, setSource] = useState('')
  const [revision, setRevision] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const adminPath = `${pluginApi}/admin`
  useEffect(() => {
    if (!available) return
    const controller = new AbortController()
    const load = () => fetchJson<Installed[]>(adminPath, { signal: controller.signal }).then(setInstalled).catch(() => {})
    void load()
    const timer = setInterval(() => {
      if (!document.hidden) void load()
    }, 5000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [adminPath, available])
  const act: Act = async payload => {
    setError('')
    setBusy(true)
    try {
      setInstalled(await adminPost<Installed[]>(adminPath, payload))
      await refresh()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Plugin operation failed')
      throw failure
    } finally { setBusy(false) }
  }
  return <div className="mx-auto max-w-5xl space-y-4">
    <h1 className="text-2xl font-bold">Plugins</h1>
    {error && <ErrorState message={error} hint="" />}
    {!loaded && <LoadingState compact />}
    {loaded && !available && <p className="text-sm text-muted">Plugins are disabled on this installation.</p>}
    {available && <>
      <form className={panel} onSubmit={event => {
        event.preventDefault()
        void act({ action: 'install', source: source.trim(), revision: revision.trim(), approved: true }).then(() => {
          setSource('')
          setRevision('')
        }).catch(() => {})
      }}>
        <h2 className="text-lg font-semibold">Install a plugin</h2>
        <div className="flex flex-wrap gap-2">
          <label className="flex min-w-56 flex-1 flex-col gap-1 text-sm">GitHub repository URL
            <input className={input} required value={source} onChange={event => setSource(event.target.value)} />
          </label>
          <label className="flex flex-col gap-1 text-sm">Tag or commit SHA (optional)
            <input className={input} placeholder="Default branch HEAD" value={revision} onChange={event => setRevision(event.target.value)} />
          </label>
        </div>
        <button className={button} disabled={busy}>Install</button>
      </form>
      {installed.length ? installed.map(plugin => <InstalledPlugin key={plugin.manifest.id} plugin={plugin} busy={busy} act={act} />)
        : <p className="text-sm text-muted">No plugins installed.</p>}
    </>}
  </div>
}
