import { useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useSyncProgress } from '../hooks/useSyncProgress'
import { useSyncStatus } from '../hooks/useSyncStatus'
import { clock, duration, summarizeProgress } from '../../shared/lib/syncProgress'
import { syncSummary } from '../../shared/lib/syncStatus'
import { SyncProgress } from './SyncProgress'

const tones = {
  ok: 'text-positive',
  running: 'text-amber',
  warning: 'text-amber',
  error: 'text-negative',
  loading: 'text-muted'
}

const legend = 'A sync failure means a collection job failed or stopped. The last successful snapshot remains visible. Publisher reporting delays are flagged on each series.'

function StatusLine({ tone, label, children, details, manualAttention }: {
  tone: keyof typeof tones
  label: string
  children?: ReactNode
  details?: ReactNode
  manualAttention: number
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [pinned, setPinned] = useState(true)
  const toggleLabel = pinned ? 'Unpin sync banner' : 'Pin sync banner'
  return (
    // Sticky positioning reserves the bar's current height in the page footer.
    <footer className={`border-t border-edge bg-navigation ${pinned ? 'sticky bottom-0 z-20' : ''}`}>
      <div className="mx-auto flex min-h-8 max-w-[2200px] flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1 font-mono text-[11px] lg:px-5">
        <div role={tone === 'error' ? 'alert' : 'status'} className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
          <strong className={`inline-flex items-center gap-1.5 font-semibold ${tones[tone]}`}>
            <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />
            {label}
          </strong>
          {children}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-x-3">
          {manualAttention > 0 ? <Link to="/data-sources?tab=manual"
            className="text-amber underline-offset-2 hover:underline"
            aria-label={`Manual data sources requiring attention: ${manualAttention}`}>
            Manual data {manualAttention}
          </Link> : null}
          {details ? <button type="button" onClick={() => dialog.current?.showModal()}
            className="text-subtle underline-offset-2 hover:text-foreground hover:underline"
            aria-haspopup="dialog">
            Sync details
          </button> : null}
          <button type="button" aria-label={toggleLabel} title={toggleLabel}
            className="h-6 w-6 shrink-0 rounded text-base leading-none text-subtle hover:bg-hover hover:text-foreground focus-visible:outline focus-visible:outline-1"
            onClick={() => setPinned(value => !value)}>
            <span aria-hidden>{pinned ? '×' : '↑'}</span>
          </button>
        </div>
      </div>
      {details ? (
        <dialog ref={dialog} aria-labelledby="sync-details-title"
          className="m-auto max-h-[85dvh] w-[min(44rem,calc(100%-1.5rem))] overflow-auto rounded border border-edge bg-panel p-panel text-sm text-foreground shadow-panel backdrop:bg-black/60">
          <div className="mb-3 flex items-center justify-between gap-3">
            <h2 id="sync-details-title" className="text-section font-semibold">Synchronization details</h2>
            <form method="dialog"><button className="rounded border border-edge px-2 py-1 text-xs hover:bg-hover">Close</button></form>
          </div>
          {details}
        </dialog>
      ) : null}
    </footer>
  )
}

export function SyncStatusBar({ manualAttention }: { manualAttention: number }) {
  const response = useSyncStatus()
  const progress = summarizeProgress(useSyncProgress() ?? null)
  if (progress.active.length) {
    const failed = progress.active.reduce((sum, item) => sum + item.failed, 0)
    return <StatusLine tone={failed ? 'warning' : 'running'} label="Sync running" manualAttention={manualAttention}
      details={<SyncProgress summary={progress} />}>
      <span className="inline-flex items-center gap-2 text-subtle">
        <span className="h-1 w-12 overflow-hidden rounded-full bg-edge" aria-hidden>
          <span className="block h-full bg-amber" style={{ width: `${progress.percent}%` }} />
        </span>
        {Math.floor(progress.percent)}%
      </span>
      <span className="text-muted" title={progress.eta ? `Estimated finish ${clock(progress.eta)}` : undefined}>
        {progress.eta ? `${progress.active[0]?.overrun ? '≥' : '~'}${duration(progress.remainingSeconds)} left` : 'ETA pending'}
      </span>
      <span className={failed ? 'text-negative' : 'text-muted'}>{failed} failed</span>
    </StatusLine>
  }
  if (response === undefined) return <StatusLine tone="loading" label="Checking sync" manualAttention={manualAttention} />
  const summary = response === null
    ? { tone: 'error' as const, text: 'Sync status could not be loaded. Collector health is unknown.', details: [] }
    : syncSummary(response)
  if (response?.status?.in_progress && summary.tone === 'warning') {
    summary.details.push('Per-step progress is shown for syncs started after progress reporting was added; this run predates it.')
  }
  for (const run of progress.interrupted) summary.details.push(`The ${run.tier} sync started ${run.started_at.slice(
    0,
    16
  ).replace(
    'T',
    ' '
  )} UTC stopped part-way (process ${run.pid} is gone).`)

  const interrupted = progress.interrupted.length > 0 && response && !response.status
  const awaiting = response && !response.status && !summary.details.length
  const tone = interrupted ? 'error' : summary.tone
  const label = interrupted ? 'Sync interrupted' : awaiting ? 'Awaiting collection' : tone === 'ok' ? 'Synced' : tone === 'error' ? 'Sync failure' : 'Sync warning'
  const details = <div className="space-y-2 break-words text-xs">
    <p>{interrupted ? 'Collection stopped before the first run finished.' : summary.text}</p>
    {awaiting ? <Link to="/desk/admin/collection#data-sources" className="font-semibold underline underline-offset-2">
      Set up providers and collect data
    </Link> : null}
    {summary.details.length ? <ul className="list-disc space-y-0.5 pl-5">{summary.details.map((item) => <li key={item}>{item}</li>)}</ul> : null}
    <p className="text-muted">{legend}</p>
  </div>
  const failed = response?.status?.failed?.length
  return <StatusLine tone={tone} label={label} details={details} manualAttention={manualAttention}>
    {failed ? <span className="text-negative">{failed} failed</span> : null}
    <span className="text-muted">{awaiting ? null : interrupted ? 'First run incomplete' : summary.text}</span>
  </StatusLine>
}
