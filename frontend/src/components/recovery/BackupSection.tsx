import { useState } from 'react'
import { instant } from '../../lib/dataSources'
import { button, panel } from '../ResearchControls'
import { downloadBackup, failure, recoveryCall, size } from './api'
import type { BackupKind, JobKind, RecoveryStatus } from './types'

type Props = {
  status: RecoveryStatus
  busy: boolean
  start: (kind: JobKind, params?: Record<string, unknown>) => void
  restore: (path: string) => void
  changed: () => void
  report: (message: string) => void
}

const names = { configuration: 'Settings', full: 'Everything', databases: 'Databases only' }
const schedules = [
  ['SR_BACKUP_SCHEDULE', 'Settings', ['off', 'daily', 'weekly']],
  ['SR_BACKUP_FULL_SCHEDULE', 'Everything', ['off', 'weekly', 'monthly']],
] as const
const numbers = [
  ['SR_BACKUP_HOUR', 'Start hour (0–23)'], ['SR_BACKUP_KEEP', 'Settings backups to keep'], ['SR_BACKUP_FULL_KEEP', 'Full backups to keep'],
] as const
const input = 'min-h-control rounded-panel border border-edge bg-ink px-2 text-sm'

function Passphrase({ exists, report, changed }: { exists: boolean; report: Props['report']; changed: () => void }) {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const validLength = [...next].length >= 12

  async function save() {
    if (!validLength) return report('Use a recovery passphrase of at least 12 characters')
    if (next !== repeat) return report('The two passphrases are different')
    try {
      await recoveryCall('passphrase', { passphrase: next, current: current || undefined })
      setCurrent('')
      setNext('')
      setRepeat('')
      changed()
    } catch (reason) { report(failure(reason)) }
  }
  const field = (label: string, value: string, set: (value: string) => void) => <label className="grid gap-1 text-xs text-muted">
    {label}<input className={input} type="password" autoComplete="new-password" value={value} onChange={event => set(event.target.value)} />
  </label>
  return <details className="text-sm" open={!exists || undefined}>
    <summary className="cursor-pointer font-medium">{exists ? 'Change the recovery passphrase' : 'Set a recovery passphrase'}</summary>
    <p className="my-2 max-w-3xl text-muted">
      Credentials are backed up only after you set a recovery passphrase. It encrypts them, and a new computer needs it to read them.
      Keep it in a password manager: it is not stored here and cannot be recovered. Older backups keep the passphrase they were made with.
    </p>
    <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
      event.preventDefault()
      void save()
    }}>
      {exists && field('Current passphrase', current, setCurrent)}
      {field('New passphrase (12 characters or more)', next, setNext)}
      {field('Repeat new passphrase', repeat, setRepeat)}
      <button className={button} disabled={!validLength || !repeat}>Save passphrase</button>
    </form>
  </details>
}

export function BackupSection({ status, busy, start, restore, changed, report }: Props) {
  const { destination, schedule } = status
  const [folder, setFolder] = useState(destination.path)
  const [credentials, setCredentials] = useState(status.recovery_passphrase)
  const [switching, setSwitching] = useState(false)
  const automatic = schedule.SR_BACKUP_AUTOMATIC !== 'off'
  async function save(name: string, value: string) {
    try {
      await recoveryCall('save', { name, value })
      changed()
    } catch (reason) { report(failure(reason)) }
  }
  async function setAutomatic(on: boolean) {
    setSwitching(true)
    await save('SR_BACKUP_AUTOMATIC', on ? 'on' : 'off')
    setSwitching(false)
  }
  function last(kind: BackupKind) {
    const { success, failure: failed } = status.last[kind]
    const newer = failed && (!success || failed.started_at > success.started_at) ? failed : null
    return <div className="rounded-panel border border-edge p-3 text-sm">
      <h3 className="font-medium">{names[kind]}</h3>
      <p>{success ? `Last backup ${instant(success.finished_at!)} · ${size(success.result?.bytes)} · verified` : 'No backup yet'}</p>
      {newer && <p className="text-negative">Failed {instant(newer.started_at)}: {newer.error}</p>}
    </div>
  }
  return <section className={panel} aria-labelledby="backups">
    <h2 id="backups" className="text-section font-semibold">Backups</h2>
    <div className="mt-3 space-y-4">
      <div className="text-sm">
        <label className="inline-flex items-center gap-2 font-medium">
          <input type="checkbox" role="switch" checked={automatic} disabled={switching} aria-describedby="automatic-backups"
            onChange={event => void setAutomatic(event.target.checked)} />
          Automatic backups
        </label>
        <p id="automatic-backups" className={automatic ? 'text-muted' : 'text-amber'}>{automatic
          ? 'Turn off to pause scheduled backups of Research, including a nightly job on this computer. A backup that is already running finishes.'
          : 'Off: no new scheduled backups of Research are made until you turn this on. Existing backups are kept, and you can still back up below.'}</p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">{last('configuration')}{last('full')}</div>
      {!destination.available && <p className="text-sm text-negative">The backup folder {destination.path} is not available. Connect the disk or choose another folder.</p>}
      {destination.available && destination.same_disk.length > 0 && <p className="text-sm text-amber">
        This backup folder is on the same disk as: {destination.same_disk.join(', ')}. If that disk fails, both copies are lost. Use a different disk.
      </p>}
      <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
        event.preventDefault()
        void save('SR_BACKUP_DIR', folder)
      }}>
        <label className="grid min-w-64 flex-1 gap-1 text-xs text-muted">Backup folder
          <input className={input} value={folder} onChange={event => setFolder(event.target.value)} />
        </label>
        <button className={button} disabled={folder === destination.path}>Save folder</button>
      </form>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={button} disabled={busy || !destination.available}
          onClick={() => start('configuration', { credentials })}>Back up settings</button>
        <button type="button" className={button} disabled={busy || !destination.available} onClick={() => start('full')}>Back up everything</button>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={credentials && status.recovery_passphrase} disabled={!status.recovery_passphrase}
            onChange={event => setCredentials(event.target.checked)} />
          Include encrypted credentials in the settings backup
        </label>
      </div>
      <p className="text-xs text-muted">
        “Settings” is one small file. “Everything” adds databases, collected files, checkpoints and plugins. It can take hours the first time;
        later backups copy only changed files, and databases again. {status.recovery_passphrase ? 'It includes encrypted credentials.' : 'Credentials are left out until you set a recovery passphrase.'}
      </p>
      <Passphrase exists={status.recovery_passphrase} report={report} changed={changed} />
      <fieldset className="flex flex-wrap gap-3">
        <legend className="mb-1 text-sm font-medium">Schedule</legend>
        {schedules.map(([name, label, choices]) => <label key={name} className="grid gap-1 text-xs text-muted">{label}
          <select className={input} value={schedule[name]} onChange={event => void save(name, event.target.value)}>
            {choices.map(choice => <option key={choice}>{choice}</option>)}
          </select>
        </label>)}
        {numbers.map(([name, label]) => <label key={name} className="grid gap-1 text-xs text-muted">{label}
          <input className={`${input} w-24`} type="number" min={name === 'SR_BACKUP_HOUR' ? 0 : 1} max={name === 'SR_BACKUP_HOUR' ? 23 : 365}
            defaultValue={schedule[name]} key={schedule[name]}
            onBlur={event => { if (event.target.value !== schedule[name]) void save(name, event.target.value) }} />
        </label>)}
      </fieldset>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <caption className="pb-1 text-left font-medium">Backups in this folder</caption>
          <thead className="text-xs text-muted"><tr>{['Made', 'Contains', 'Credentials', 'State', 'Actions'].map(label =>
            <th key={label} scope="col" className="px-2 py-1">{label}</th>)}</tr></thead>
          <tbody>
            {status.backups.slice(0, 20).map(backup => <tr key={backup.path} className="border-t border-edge">
              <td className="whitespace-nowrap px-2 py-2">{backup.created_at ? instant(backup.created_at) : backup.name}</td>
              <td className="px-2 py-2">{names[backup.kind]}</td>
              <td className="px-2 py-2">{backup.credentials === 'encrypted' ? 'Encrypted' : 'Not included'}</td>
              <td className="px-2 py-2">{backup.problem ? <span className="text-negative">{backup.problem}</span>
                : backup.verified_at ? `Verified ${instant(backup.verified_at)}` : 'Not verified here'}</td>
              <td className="px-2 py-2"><div className="flex flex-wrap gap-2">
                {backup.kind !== 'databases' && <>
                  <button type="button" className={button} disabled={busy} onClick={() => start('verify', { path: backup.path })}>Verify</button>
                  <button type="button" className={button} disabled={busy} onClick={() => restore(backup.path)}>Restore…</button>
                </>}
                {backup.kind === 'configuration' && <button type="button" className={button}
                  onClick={() => void downloadBackup(backup.name).catch(reason => report(failure(reason)))}>Download</button>}
              </div></td>
            </tr>)}
            {!status.backups.length && <tr><td colSpan={5} className="px-2 py-3 text-muted">No backups in this folder.</td></tr>}
          </tbody>
        </table>
      </div>
      {status.history.length > 0 && <details className="text-sm">
        <summary className="cursor-pointer font-medium">History</summary>
        <ul className="mt-2 space-y-1">{status.history.map(row => <li key={row.id} className={row.status === 'failed' ? 'text-negative' : ''}>
          {instant(row.started_at)} · {row.kind}{row.origin === 'schedule' ? ' (automatic)' : ''} · {row.status === 'ok' ? 'completed' : row.error}
          {row.seconds != null && ` · ${Math.round(row.seconds)} s`}
        </li>)}</ul>
      </details>}
    </div>
  </section>
}
