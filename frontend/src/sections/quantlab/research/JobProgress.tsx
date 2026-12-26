import { button } from '../../../components/ResearchControls'
import type { JobState } from '../../../lib/quantlabResearch.ts'

export function JobProgress({ job, onCancel }: { job: JobState<unknown> | null; onCancel: () => void }) {
  const progress = job?.progress
  const text = job?.status === 'queued' ? `Waiting for ${job.ahead ?? 1} earlier ${job.ahead === 1 ? 'study' : 'studies'}`
    : progress ? `${progress.label} · ${progress.done} of ${progress.total}` : 'Starting'
  return <div role="status" className="flex flex-wrap items-center gap-3 rounded-panel border border-edge bg-panel px-3 py-2 text-xs text-muted">
    <progress className="h-1.5 w-40 accent-[rgb(var(--color-accent))]" aria-label="Research progress"
      {...(progress ? { value: progress.done, max: progress.total } : {})} />
    <span className="min-w-0 flex-1 break-words">{text}</span>
    <button type="button" className={button} onClick={onCancel}>Cancel</button>
  </div>
}
