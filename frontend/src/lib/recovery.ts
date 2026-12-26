import type { RecoveryStatus, RecoveryTask } from '../types/recovery'

type Tone = 'positive' | 'negative' | 'warning' | 'neutral'

/** Label, tone, sort order (unresolved first) and what the operator does next, per status. */
export const statusMeta: Record<RecoveryStatus, { label: string; tone: Tone; order: number; help: string }> = {
  pending_download: {
    label: 'Needs manual download',
    tone: 'negative',
    order: 0,
    help: 'Automatic download keeps failing. Open the official link, download the report and upload it.'
  },
  validation_failed: {
    label: 'Validation failed',
    tone: 'negative',
    order: 1,
    help: 'The last file was rejected. Check the error and upload the correct file.'
  },
  processing_failed: {
    label: 'Processing failed',
    tone: 'negative',
    order: 2,
    help: 'Publication failed and was rolled back; stored data is unchanged. Upload again or check the log.'
  },
  pending_upload: { label: 'Pending upload', tone: 'warning', order: 3, help: 'The official link was opened; waiting for the downloaded file.' },
  download_failed: { label: 'Download failed', tone: 'warning', order: 4, help: 'The collector failed and is still retrying automatically.' },
  processing: { label: 'Processing', tone: 'neutral', order: 5, help: 'An uploaded file is being validated, parsed and published.' },
  completed: { label: 'Completed', tone: 'positive', order: 9, help: 'The report is stored and published.' }
}

export const stageLabel: Record<string, string> = {
  discovery: 'Discovery', download: 'Download', validation: 'Validation', parsing: 'Parsing', publication: 'Publication', completed: 'Completed'
}

export const isOpen = (task: Pick<RecoveryTask, 'status'>) => task.status !== 'completed'

/** Unresolved first (by urgency), newest first within each group. */
export function sortTasks<T extends Pick<RecoveryTask, 'status' | 'updated_at' | 'period'>>(tasks: T[]): T[] {
  return [...tasks].sort((a, b) => Number(!isOpen(a)) - Number(!isOpen(b))
    || (isOpen(a) ? statusMeta[a.status].order - statusMeta[b.status].order : 0)
    || b.updated_at.localeCompare(a.updated_at) || b.period.localeCompare(a.period))
}

export type RecoveryFilters = { source: string; status: string; reason: string; showResolved: boolean }

export function filterTasks<T extends Pick<RecoveryTask, 'source' | 'status' | 'reason'>>(tasks: T[], filters: RecoveryFilters): T[] {
  return tasks.filter((task) => (filters.showResolved || isOpen(task) || filters.status === 'completed')
    && (!filters.source || task.source === filters.source)
    && (!filters.status || (filters.status === 'open' ? isOpen(task) : task.status === filters.status))
    && (!filters.reason || task.reason === filters.reason))
}

export function canUpload(task: Pick<RecoveryTask, 'upload_supported' | 'status'>) {
  return Boolean(task.upload_supported) && task.status !== 'processing' && task.status !== 'completed'
}

/** The file picker's accept list from the report's allowed types (the server still checks the content). */
export function acceptList(types: string[]) {
  const map: Record<string, string> = { pdf: '.pdf,application/pdf', xlsx: '.xlsx', xls: '.xls', zip: '.zip', csv: '.csv,text/csv' }
  return types.map((type) => map[type] ?? `.${type}`).join(',')
}

export function formatBytes(bytes: number) {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`
  return `${bytes} B`
}

export function periodLabel(period: string) {
  const match = /^(\d{4})-(\d{2})$/.exec(period)
  if (!match) return period
  return new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, 1)).toLocaleDateString('en-GB', { month: 'short', year: 'numeric', timeZone: 'UTC' })
}
