import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { LabelBadge } from '../components/SignalBadge'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { UploadRow } from '../components/UploadRow'
import { instant } from '../lib/dataSources'
import { fetchJson } from '../lib/http'
import type { RecoveryUpload } from '../types/recovery'

export const manualSourcesPath = '/data-sources?tab=manual'
const manualApi = '/api/recovery/manual'
const link = 'font-semibold text-accent-text underline-offset-2 hover:underline'

type Publication = { at?: string; date?: string; window?: [string, string] }

type ManualSource = {
  source: string
  report?: string
  name: string
  mode: 'import' | 'review'
  status: keyof typeof statuses
  official_url: string
  file_types: string[]
  max_upload_bytes?: number
  latest: string | null
  last_import?: string | null
  next_publication: Publication | null
  missing: string[]
  last_upload?: RecoveryUpload | null
  maintained_year?: number | null
  review_year?: number
  review_date?: string
}

const statuses = {
  up_to_date: { label: 'Up to date', tone: 'positive' },
  update_due: { label: 'Update due', tone: 'warning' },
  overdue: { label: 'Overdue', tone: 'negative' },
  never_imported: { label: 'Never imported', tone: 'neutral' },
  disabled: { label: 'Disabled', tone: 'neutral' },
} as const

const reportInfo: Record<string, { download: string; charts: string; fallback?: string; terms?: string }> = {
  baker_hughes: {
    download: 'Download the latest North America Rig Count Report workbook. Upload it once to import all supported weeks and breakdowns in the file.',
    charts: '/rigs',
    fallback: 'For a pivot-only workbook, export the complete unfiltered NAM Weekly detail as values to an XLSX sheet. Keep the report date, country, drill-for, count and location columns.',
  },
  opec: {
    download: 'Download the complete Monthly Oil Market Report PDF. The report month is read from the cover.',
    charts: '/opec',
  },
  ice_cot: {
    download: 'Download a yearly Commitments of Traders history CSV. ICE restricts compiling its data into databases, so check its terms or ask for permission first. Each file must cover one year. Stored history is kept. Imports work while automatic ICE collection is off.',
    charts: '/cot',
    terms: 'https://www.ice.com/privacy-security-center/terms-of-use',
  },
}

function uploadActive(upload?: RecoveryUpload | null) {
  return upload?.status === 'queued' || upload?.status === 'processing'
}

function publication(value: Publication | null) {
  if (value?.at) return instant(value.at)
  if (value?.date) return value.date
  if (value?.window) return `${value.window.join(' to ')} (estimated)`
  return 'Schedule unavailable'
}

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return <div><dt className="text-xs text-muted">{label}</dt><dd className="mt-1 text-sm text-foreground">{value}</dd></div>
}

export function ManualSources() {
  const [data, setData] = useState<{ sources: ManualSource[]; attention: number } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pending = useRef<AbortController | null>(null)
  const reload = useCallback(async () => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    try {
      const result = await fetchJson<{ sources: ManualSource[]; attention: number }>(manualApi, {
        cache: 'no-store', signal: controller.signal,
      })
      if (controller.signal.aborted) return
      setData(result)
      setError(null)
      window.dispatchEvent(new CustomEvent('manual-source-attention', { detail: result.attention }))
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not load manual sources.')
    } finally {
      if (pending.current === controller) pending.current = null
    }
  }, [])

  const active = data?.sources.some(source => uploadActive(source.last_upload))
  const loaded = data !== null
  useEffect(() => {
    if (!loaded) return
    const timer = setInterval(() => {
      if (!pending.current && !document.hidden) void reload()
    }, active ? 2_500 : 30_000)
    return () => clearInterval(timer)
  }, [active, loaded, reload])
  useEffect(() => {
    void reload()
    return () => pending.current?.abort()
  }, [reload])

  return <section aria-label="Manual data sources" className="space-y-4">
    {error && <div>
      <ErrorState message={error} />
      <button type="button" className={link} onClick={() => void reload()}>Retry</button>
    </div>}
    {!data && !error && <LoadingState compact label="Checking manual sources…" />}
    {data?.sources.map(source => <ManualCard key={source.source} source={source} reload={reload} />)}
  </section>
}

function ManualCard({ source, reload }: { source: ManualSource; reload: () => Promise<void> }) {
  const disabled = source.status === 'disabled'
  const review = source.mode === 'review'
  const info = reportInfo[source.source]
  const formats = source.file_types.map(value => value.toUpperCase()).join(' / ')
  const status = statuses[source.status]

  return <article className="space-y-4 rounded-xl border border-edge bg-panel p-5">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <p className="mb-1 text-xs text-muted">{review ? 'Occasional manual review' : 'Manual file import'}</p>
        <h2 className="text-lg font-semibold text-foreground">{source.name}</h2>
      </div>
      <LabelBadge label={status.label} tone={status.tone} />
    </div>
    <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Field label={review ? 'Latest maintained year' : source.source === 'opec' ? 'Latest report vintage' : 'Latest observation'} value={review ? source.maintained_year ?? 'None' : source.latest ?? 'None'} />
      <Field label={review ? 'Latest scheduled release' : 'Last successful import'} value={review ? source.latest ?? 'None' : source.last_import ? new Date(source.last_import).toLocaleString() : 'None recorded'} />
      <Field label="Expected next publication" value={publication(source.next_publication)} />
      <Field label={review ? 'Next schedule review' : 'Required file format'} value={review ? `${source.review_date} for ${source.review_year}` : formats} />
    </dl>
    {source.missing.length > 0 && <details className="text-sm text-amber">
      <summary>{source.missing.length} missing {review ? 'calendar year' : 'period'}{source.missing.length === 1 ? '' : 's'}</summary>
      <p className="mt-1 break-words">{source.missing.join(', ')}</p>
    </details>}
    <a className={link} href={source.official_url} target="_blank" rel="noreferrer">
      {review ? 'Open official ISM release schedule' : 'Open official download page'}
    </a>
    {review ? <details className="text-sm text-muted" open={!disabled && source.status !== 'up_to_date' || undefined}>
      <summary className="cursor-pointer">Update the ISM schedule</summary>
      <p className="mt-2">When ISM posts the annual schedule, add the year in <code>config/ism_calendar.json</code>.
        Enter the January–December publication days in two lists, Manufacturing first and Services second.
        Include holiday exceptions and save the update through the usual configuration workflow. The next macro calendar refresh loads the dates.</p>
      <p className="mt-2">To record a verified PMI first release, add its report type, New York publication date, index value and publisher wire slug to <code>releases</code>.
        Preserve the original value and timestamp.</p>
    </details> : <>
      <p className="text-sm text-subtle">{info?.download ?? 'Download the official report and upload it here.'}</p>
      {info?.terms && <a className={link} href={info.terms} target="_blank" rel="noreferrer">Provider terms</a>}
      {info?.fallback && <details className="text-sm text-muted">
        <summary className="cursor-pointer">Workbook layout help</summary>
        <p className="mt-2">{info.fallback}</p>
      </details>}
      <ManualUpload source={source} reload={reload} />
      {info && <Link className={link} to={info.charts}>View charts</Link>}
    </>}
  </article>
}

function ManualUpload({ source, reload }: { source: ManualSource; reload: () => Promise<void> }) {
  const input = useRef<HTMLInputElement | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [period, setPeriod] = useState('')
  const [localUpload, setLocalUpload] = useState<RecoveryUpload | null>(null)
  const last = source.last_upload
  const upload = localUpload && (!last || localUpload.id > last.id) ? localUpload : last
  const locked = sending || source.status === 'disabled' || uploadActive(upload)
  const formats = source.file_types.map(ext => ext.toUpperCase()).join(' / ')
  const showPeriod = upload?.reason === 'ambiguous_period' || (Boolean(period) && upload?.reason === 'wrong_period')

  async function submit(chosen: File, selectedPeriod = '', revision = false) {
    if (locked) return
    setFile(chosen)
    setError(null)
    if (source.max_upload_bytes && chosen.size > source.max_upload_bytes) {
      setError(`The file exceeds the ${Math.floor(source.max_upload_bytes / 1048576)} MB limit.`)
      return
    }
    const query = new URLSearchParams({ source: source.source, report: source.report ?? '', filename: chosen.name })
    if (selectedPeriod) query.set('period', selectedPeriod)
    if (revision) query.set('revision', '1')
    setSending(true)
    try {
      const result = await fetchJson<{ upload: RecoveryUpload }>(`/api/recovery/manual-upload?${query}`, {
        method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: chosen,
      })
      setLocalUpload(result.upload)
      await reload()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Upload failed.')
    } finally {
      setSending(false)
    }
  }

  function choose(chosen?: File) {
    if (!chosen) return
    if (showPeriod && period) {
      void submit(chosen, period)
    } else {
      setPeriod('')
      void submit(chosen)
    }
  }

  return <div className="space-y-3">
    <div
      className="flex flex-wrap items-center gap-3 rounded-lg border border-dashed border-edge bg-ink/40 p-3"
      onDragOver={event => {
        event.preventDefault()
        event.dataTransfer.dropEffect = locked ? 'none' : 'copy'
      }}
      onDrop={event => {
        event.preventDefault()
        if (locked) return
        if (event.dataTransfer.files.length > 1) setError('Upload one file at a time.')
        else choose(event.dataTransfer.files[0])
      }}
    >
      <input ref={input} type="file" hidden accept={source.file_types.map(ext => `.${ext}`).join(',')}
        onChange={event => {
          choose(event.currentTarget.files?.[0])
          event.currentTarget.value = ''
        }} />
      <button type="button" disabled={locked} onClick={() => input.current?.click()}
        className="rounded-md border border-accent/40 bg-accent/10 px-4 py-2 text-sm font-semibold text-accent-text hover:bg-accent/20 disabled:opacity-50">
        {sending ? 'Uploading…' : `Upload ${formats}`}
      </button>
      {source.status !== 'disabled' && <span className="text-sm text-muted">or drag and drop the file here</span>}
    </div>
    {error && <p role="alert" className="text-sm text-negative">{error}</p>}
    {upload && <ul aria-live="polite"><UploadRow upload={upload} /></ul>}
    {uploadActive(upload) && <p role="status" className="text-sm text-muted">{upload?.error ?? 'Validating and publishing the file…'}</p>}
    {!locked && showPeriod && <form className="flex flex-wrap items-end gap-3"
      onSubmit={event => {
        event.preventDefault()
        if (file) void submit(file, period)
        else input.current?.click()
      }}>
      <label className="text-sm text-foreground">Report month
        <input type="month" required value={period} onChange={event => setPeriod(event.target.value)}
          className="mt-1 block rounded border border-edge bg-ink p-2" />
      </label>
      <button type="submit" className={link}>{file ? 'Import selected month' : 'Choose PDF to import'}</button>
    </form>}
    {file && !locked && upload?.reason === 'revision_conflict' && <div className="text-sm">
      <p className="mb-1 text-muted">Confirm this file is an official correction before publishing it as a new revision.</p>
      <button type="button" className={link} onClick={() => void submit(file, period, true)}>Publish corrected revision</button>
    </div>}
  </div>
}
