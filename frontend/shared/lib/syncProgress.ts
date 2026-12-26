// Live per-step progress of running sync tiers: state/sync_progress_<tier>.json written by
// orchestration/run_status.py, served by /api/sync-progress.
export type ProgressStepStatus = 'pending' | 'running' | 'ok' | 'failed' | 'timeout' | 'skipped' | 'not_run'

export type ProgressStep = {
  step: string
  status: ProgressStepStatus
  expected_seconds: number | null
  started_at?: string | null
  finished_at?: string | null
  duration_seconds?: number
  timeout_seconds?: number
  rows?: { datasets?: number; new_rows?: number; revised_rows?: number; errors?: number; catalog_observations?: number } | null
  reason?: string
}

export type ProgressRun = {
  tier: string
  description: string
  focused: boolean
  pid: number
  started_at: string
  finished_at: string | null
  updated_at: string
  alive: boolean
  steps: ProgressStep[]
}

export type SyncProgressResponse = { now: string; runs: ProgressRun[] }

export type RunEstimate = {
  run: ProgressRun
  done: number
  total: number
  /** 0..100, weighted by each step's duration in the previous run. */
  percent: number
  elapsedSeconds: number
  remainingSeconds: number
  eta: Date
  current: ProgressStep | null
  currentElapsedSeconds: number
  /** The running step has taken longer than last time, so the ETA is a lower bound. */
  overrun: boolean
  /** Remaining steps without a previous duration; estimated with the tier's median step. */
  unknown: number
  newRows: number
  datasets: number
  failed: number
}

// Steps never timed before are assumed to take this long when no other step of the tier has history.
const DEFAULT_STEP_SECONDS = 60

const seconds = (from: string | null | undefined, now: Date) => from ? Math.max(0, (now.getTime() - new Date(from).getTime()) / 1000) : 0

function median(values: number[]) {
  if (!values.length) return DEFAULT_STEP_SECONDS
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

export function estimateRun(run: ProgressRun, now = new Date()): RunEstimate {
  const fallback = median(run.steps.map((step) => step.expected_seconds).filter((value): value is number => value != null && value > 0))
  let completed = 0
  let remaining = 0
  let unknown = 0
  let current: ProgressStep | null = null
  let currentElapsed = 0
  let overrun = false
  for (const step of run.steps) {
    const expected = step.expected_seconds ?? fallback
    if (step.status === 'running') {
      current = step
      currentElapsed = seconds(step.started_at, now)
      completed += currentElapsed
      remaining += Math.max(expected - currentElapsed, 0)
      overrun = currentElapsed > expected
      if (step.expected_seconds == null) unknown += 1
    } else if (step.status === 'pending') {
      remaining += expected
      if (step.expected_seconds == null) unknown += 1
    } else {
      completed += step.duration_seconds ?? 0
    }
  }
  const finished = run.steps.filter((step) => step.status !== 'pending' && step.status !== 'running')
  const total = completed + remaining
  const percent = total > 0 ? (completed / total) * 100 : run.steps.length ? (finished.length / run.steps.length) * 100 : 100
  return {
    run,
    done: finished.length,
    total: run.steps.length,
    percent: Math.min(run.finished_at ? 100 : 99, percent),
    elapsedSeconds: seconds(run.started_at, now),
    remainingSeconds: remaining,
    eta: new Date(now.getTime() + remaining * 1000),
    current,
    currentElapsedSeconds: currentElapsed,
    overrun,
    unknown,
    newRows: finished.reduce((sum, step) => sum + (step.rows?.new_rows ?? 0), 0),
    datasets: finished.reduce((sum, step) => sum + (step.rows?.datasets ?? 0), 0),
    failed: finished.filter((step) => step.status === 'failed' || step.status === 'timeout').length
  }
}

export type ProgressSummary = { active: RunEstimate[]; interrupted: ProgressRun[]; percent: number; remainingSeconds: number; eta: Date | null }

/** Tiers run in parallel, so the sync finishes with its slowest tier. */
export function summarizeProgress(response: SyncProgressResponse | null, now = new Date()): ProgressSummary {
  const runs = response?.runs ?? []
  const active = runs.filter((run) => run.alive).map((run) => estimateRun(run, now))
    .sort((a, b) => b.remainingSeconds - a.remainingSeconds)
  const interrupted = runs.filter((run) => !run.alive && !run.finished_at)
  const remainingSeconds = Math.max(0, ...active.map((item) => item.remainingSeconds))
  const completed = active.reduce((sum, item) => sum + item.percent * (item.elapsedSeconds + item.remainingSeconds), 0)
  const weight = active.reduce((sum, item) => sum + item.elapsedSeconds + item.remainingSeconds, 0)
  return {
    active,
    interrupted,
    percent: weight ? completed / weight : active.length ? active[0].percent : 0,
    remainingSeconds,
    eta: active.length ? new Date(now.getTime() + remainingSeconds * 1000) : null
  }
}

export function duration(totalSeconds: number) {
  const total = Math.round(totalSeconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (hours) return `${hours}h ${String(minutes).padStart(2, '0')}m`
  if (minutes) return `${minutes}m ${String(total % 60).padStart(2, '0')}s`
  return `${total}s`
}

export function clock(date: Date) {
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}
