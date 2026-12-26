import { useState } from 'react'
import { clock, duration, type ProgressStep, type ProgressSummary, type RunEstimate } from '../../shared/lib/syncProgress'

const stepTone: Record<ProgressStep['status'], string> = {
  ok: 'text-positive',
  running: 'text-amber',
  pending: 'text-muted',
  failed: 'text-negative',
  timeout: 'text-negative',
  skipped: 'text-muted',
  not_run: 'text-muted'
}

const stepLabel: Record<ProgressStep['status'], string> = {
  ok: 'done', running: 'running', pending: 'to do', failed: 'failed', timeout: 'timed out', skipped: 'skipped', not_run: 'not run'
}

function Bar({ percent }: { percent: number }) {
  return (
    <div
      className="h-1.5 w-full overflow-hidden rounded-full bg-edge"
      role="progressbar"
      aria-valuenow={Math.round(percent)}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div className="h-full rounded-full bg-amber transition-[width] duration-700" style={{ width: `${percent}%` }} />
    </div>
  )
}

function eta(item: { remainingSeconds: number; eta: Date | null }, overrun = false) {
  if (!item.eta) return ''
  return `${overrun ? '≥' : '~'}${duration(item.remainingSeconds)} left (≈${clock(item.eta)})`
}

function stepTiming(step: ProgressStep, now: Date) {
  const expected = step.expected_seconds != null ? duration(step.expected_seconds) : null
  if (step.status === 'running') {
    const elapsed = step.started_at ? (now.getTime() - new Date(step.started_at).getTime()) / 1000 : 0
    return `${duration(elapsed)}${expected ? ` of ~${expected}` : ''}`
  }
  if (step.status === 'pending') return expected ? `~${expected}` : 'no history'
  return step.started_at ? duration(step.duration_seconds ?? 0) : ''
}

function stepRows(step: ProgressStep) {
  const rows = step.rows
  if (!rows) return step.reason ?? ''
  const parts = []
  if (rows.datasets) parts.push(`${rows.datasets} dataset${rows.datasets === 1 ? '' : 's'}, +${(rows.new_rows ?? 0).toLocaleString()} rows`)
  if (rows.revised_rows) parts.push(`${rows.revised_rows.toLocaleString()} revised`)
  if (rows.catalog_observations) parts.push(`+${rows.catalog_observations.toLocaleString()} catalog obs.`)
  if (rows.errors) parts.push(`${rows.errors} dataset errors`)
  return [parts.join(', '), step.reason].filter(Boolean).join(' · ')
}

function TierProgress({ item, now }: { item: RunEstimate; now: Date }) {
  const [open, setOpen] = useState(false)
  const { run, current } = item
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <span>
          <strong className="mr-2 uppercase tracking-wide text-foreground">{run.tier}{run.focused ? ' (scheduled)' : ''}</strong>
          {Math.floor(item.percent)}% · {item.done}/{item.total} steps · {eta(item, item.overrun)}
          {item.failed ? <span className="ml-2 text-negative">{item.failed} failed</span> : null}
        </span>
        <button type="button" className="underline" onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Show'} steps</button>
      </div>
      <Bar percent={item.percent} />
      <div className="text-muted">
        {current ? <>Now: <span className="font-mono text-foreground">
          {current.step}
        </span> {stepTiming(
          current,
          now
        )}{item.overrun ? ' (slower than last run)' : ''}</> : 'Between steps'}
        {item.datasets ? <> · so far {item.datasets} datasets, +{item.newRows.toLocaleString()} new rows</> : null}
        {item.unknown ? <> · {item.unknown} step{item.unknown === 1 ? '' : 's'} without timing history (estimated)</> : null}
      </div>
      {open ? (
        <table className="mt-1 w-full text-left">
          <tbody>
            {run.steps.map((step) => (
              <tr key={step.step} className="border-t border-edge/60 align-top">
                <td className={`w-20 py-0.5 pr-2 ${stepTone[step.status]}`}>{stepLabel[step.status]}</td>
                <td className="py-0.5 pr-2 font-mono text-subtle">{step.step}</td>
                <td className="w-28 whitespace-nowrap py-0.5 pr-2 text-right tabular-nums">{stepTiming(step, now)}</td>
                <td className="py-0.5 text-muted">{stepRows(step)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  )
}

export function SyncProgress({ summary }: { summary: ProgressSummary }) {
  const now = new Date()
  const slowestOverrun = summary.active[0]?.overrun ?? false
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span>
          <strong className="mr-2 uppercase tracking-wide">Data sync running</strong>
          {Math.floor(summary.percent)}% overall · {eta(summary, slowestOverrun)}. Figures may change when it finishes.
        </span>
      </div>
      <Bar percent={summary.percent} />
      {summary.active.map((item) => <TierProgress key={item.run.tier} item={item} now={now} />)}
      <p className="text-muted">ETA uses each step's duration in its previous run; tiers run in parallel and share some stages, so treat it as approximate.</p>
    </div>
  )
}
