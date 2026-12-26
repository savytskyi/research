import { LabelBadge } from './SignalBadge'
import { instant } from '../lib/dataSources'
import type { RecoveryUpload } from '../types/recovery'
import { formatBytes, stageLabel } from '../lib/recovery'

export function UploadRow({ upload }: { upload: RecoveryUpload }) {
  const ok = upload.status === 'completed'
  const result = upload.result as {
    message?: string;
    vintage?: string;
    revision?: boolean;
    breakdown_cells?: number;
    changes?: {
      latest_after?: string;
      production_cells?: number;
      forecast_cells?: number;
      forecast_revisions?: number
    }
  } | null
  return (
    <li className="rounded border border-edge p-2 text-[11px]">
      <div className="flex flex-wrap items-center gap-2">
        <LabelBadge label={upload.status} tone={ok ? 'positive' : upload.status === 'rejected' || upload.status === 'failed' ? 'negative' : 'neutral'} />
        <span className="font-semibold text-foreground">{upload.filename}</span>
        <span className="text-muted">{formatBytes(upload.size)} · {upload.file_type?.toUpperCase() ?? '?'} · {instant(upload.uploaded_at)}</span>
      </div>
      <p className="mt-1 font-mono text-[10px] text-muted">sha256 {upload.sha256}</p>
      {!ok && upload.error && upload.status !== 'processing' && upload.status !== 'queued' ? <p className="mt-1 text-negative">
        {upload.stage ? `${stageLabel[upload.stage] ?? upload.stage}: ` : ''}
        {upload.error}
      </p> : null}
      {ok && result ? (
        <p className="mt-1 text-subtle">
          {result.message ?? `Published ${result.vintage}${result.revision ? ' as a new revision' : ''}`}
          {typeof result.breakdown_cells === 'number' && <> · {result.breakdown_cells.toLocaleString()} supported breakdown cells</>}
          {result.changes ? ` · ${result.changes.production_cells} production and ${result.changes.forecast_cells} forecast cells · ${result.changes.forecast_revisions} forecast revisions vs previous report · latest report now ${result.changes.latest_after}` : ''}
        </p>
      ) : null}
      {upload.warnings?.length ? (
        <details className="mt-1 text-amber">
          <summary>{upload.warnings.length} consistency note{upload.warnings.length === 1 ? '' : 's'} (not blocking)</summary>
          <ul className="ml-4 list-disc">{upload.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
        </details>
      ) : null}
    </li>
  )
}
