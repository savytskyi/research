import { DataFreshness } from './DataFreshness'
import { panel } from './ResearchControls'

export function ContentPanel({ title, subtitle, actions, children, className = '', sources = [] }: {
  title: React.ReactNode; subtitle?: React.ReactNode; actions?: React.ReactNode; children?: React.ReactNode; className?: string
  sources?: string[]
}) {
  return <section className={`${panel} space-y-stack ${className}`}>
    <div className="flex flex-wrap items-start justify-between gap-stack">
      <div className="min-w-0">
        <h2 className="text-section font-semibold text-foreground">{title}</h2>
        {subtitle ? <p className="mt-0.5 text-xs text-muted">{subtitle}</p> : null}
        {sources.length ? <DataFreshness sources={sources} className="mt-0.5" /> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
    {children}
  </section>
}

export function Help({ text }: { text: string }) {
  return <span
    title={text}
    aria-label={text}
    role="img"
    className="ml-1 inline-flex h-4 w-4 cursor-help items-center justify-center rounded-full border border-edge text-[9px] text-muted"
  >?</span>
}
