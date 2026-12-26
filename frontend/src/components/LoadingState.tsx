import { button } from './ResearchControls'

export function LoadingState({ label = 'Loading local data…', compact = false }: { label?: string; compact?: boolean }) {
  return (
    <div role="status" className={`flex ${compact ? 'min-h-12' : 'min-h-24'} items-center justify-center gap-2 rounded-panel border border-edge bg-panel px-3 text-center text-xs text-muted`}>
      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent motion-safe:animate-pulse" aria-hidden="true" />
      {label}
    </div>
  )
}

export function ErrorState({ message, title, context, hint, details, retry, critical = false }: {
  message: string
  title?: string
  context?: string
  hint?: string | null
  details?: string
  retry?: () => void
  critical?: boolean
}) {
  return (
    <div role="alert" className={`flex flex-wrap items-start justify-between gap-2 rounded-panel border border-edge border-l-2 bg-panel px-3 py-2 text-sm ${critical ? 'border-l-negative' : 'border-l-amber'}`}>
      <div className="min-w-0 flex-1 break-words">
        {title && <p className="font-semibold text-foreground">{title}</p>}
        <p className={title ? 'text-subtle' : 'text-foreground'}>{message}</p>
        {context && <p className="text-xs text-muted">{context}</p>}
        {hint && <p className="mt-1 text-xs text-muted">{hint}</p>}
        {details && <details className="mt-1 text-xs text-muted">
          <summary className="cursor-pointer">Technical details</summary>
          <p className="mt-1 whitespace-pre-wrap font-mono">{details}</p>
        </details>}
      </div>
      {retry && <button className={button} type="button" onClick={retry}>Retry</button>}
    </div>
  )
}

export function RefreshStatus({ refreshing, error, context, retry }: {
  refreshing: boolean
  error?: string | null
  context?: string
  retry?: () => void
}) {
  if (error) return <ErrorState title="Refresh failed" message="Showing the last successful response." context={context} details={error} retry={retry} />
  return <p role="status" className="min-h-4 text-xs text-muted">{refreshing ? 'Refreshing · showing the last successful response' : null}</p>
}

export function NoData({ label = 'No usable observations in this view.' }: { label?: string }) {
  return <div className="flex min-h-16 items-center justify-center rounded-panel border border-dashed border-edge px-3 text-center text-sm text-muted">{label}</div>
}
