import { useEffect, useState } from 'react'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { failure, recoveryCall } from '../components/recovery/api'
import { button, panel } from '../components/ResearchControls'

type Setting = {
  name: string
  label: string
  group: string
  secret: boolean
  restart: string | null
  choices: string[] | null
  source: 'saved' | 'environment' | 'default'
  configured: boolean
  cleared: boolean
  value: string | null
}

const sources = { saved: 'Saved here', environment: 'From the environment', default: 'Default' }

function state(setting: Setting) {
  if (setting.cleared) return 'Cleared here'
  if (setting.source === 'default' && !setting.configured) return 'Not set'
  return `${sources[setting.source]}${setting.configured ? '' : ' (empty)'}`
}

function Row({ setting, change, busy }: {
  setting: Setting; busy: boolean; change: (action: 'save' | 'clear' | 'reset', name: string, value?: string) => void
}) {
  const [value, setValue] = useState(setting.value ?? '')
  const field = 'min-h-control min-w-0 flex-1 rounded-panel border border-edge bg-ink px-2 text-sm'
  const id = `setting-${setting.name}`
  return <li className="grid gap-2 py-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
    <div>
      <label htmlFor={id} className="text-sm font-medium">{setting.label}</label>
      <p className="text-xs text-muted"><code>{setting.name}</code> · {state(setting)}
        {setting.restart && ' · applies after a restart'}</p>
    </div>
    <form className="flex flex-wrap items-center gap-2" onSubmit={event => {
      event.preventDefault()
      change('save', setting.name, value)
    }}>
      {setting.choices
        ? <select id={id} className={field} value={value} onChange={event => setValue(event.target.value)}>
          {setting.choices.map(choice => <option key={choice}>{choice}</option>)}</select>
        : <input id={id} className={field} type={setting.secret ? 'password' : 'text'} autoComplete="off" value={value}
          placeholder={setting.secret ? setting.configured ? '•••••••• (set)' : 'Not set' : ''} onChange={event => setValue(event.target.value)} />}
      <button className={button} disabled={busy || (setting.secret && !value)}>Save</button>
      {setting.secret && setting.configured && <button type="button" className={button} disabled={busy}
        onClick={() => change('clear', setting.name)}>Clear</button>}
      {setting.source === 'saved' && <button type="button" className="text-xs text-accent-text underline" disabled={busy}
        onClick={() => change('reset', setting.name)}>Use inherited value</button>}
    </form>
  </li>
}

export default function ApplicationSettingsPage() {
  const [settings, setSettings] = useState<Setting[]>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let active = true
    void recoveryCall<Setting[]>('settings').then(value => {
      if (active) setSettings(value)
    }, reason => {
      if (active) setError(failure(reason))
    })
    return () => {
      active = false
    }
  }, [])
  async function change(action: string, name: string, value?: string) {
    setBusy(true)
    setError('')
    try {
      setSettings(await recoveryCall<Setting[]>(action, { name, value }))
    } catch (reason) {
      setError(failure(reason))
    } finally {
      setBusy(false)
    }
  }
  const visible = settings?.filter(setting => setting.group !== 'Storage' && setting.group !== 'Backups')
  return <div className="space-y-4">
    <PageHeader eyebrow="Administration / Settings" title="Application"
      subtitle="Credentials, broker connections and collection options. A value saved here takes priority over the environment." />
    <p className="max-w-3xl text-sm text-muted">Credentials are encrypted and are never shown again. Clearing one switches it off, even if the
      environment has a value; “Use inherited value” returns to the environment or the default. The next collection run uses the change.</p>
    {error && <ErrorState message={error} hint={null} />}
    {!settings && !error && <LoadingState />}
    {[...new Set(visible?.map(setting => setting.group))].map(group => <section key={group} className={panel} aria-label={group}>
      <h2 className="text-section font-semibold">{group}</h2>
      <ul className="divide-y divide-edge">{visible!.filter(setting => setting.group === group).map(setting =>
        <Row key={`${setting.name}:${setting.source}:${setting.value}:${setting.configured}`} setting={setting} busy={busy} change={(...args) => void change(...args)} />)}</ul>
    </section>)}
  </div>
}
