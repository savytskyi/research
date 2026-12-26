import { useEmbedded } from '../lib/embedded'
import { DataFreshness } from './DataFreshness'

export function PageHeader({
  eyebrow,
  title,
  subtitle,
  actions,
  sources,
  dataThrough,
  updated
}: {
  eyebrow?: string
  title: string
  subtitle?: React.ReactNode
  actions?: React.ReactNode
  /** config/data_sources.json ids behind the whole page (freshness line under the subtitle). */
  sources?: string[]
  /** Latest observation of the page's own data, when a source probe cannot report one (see DataFreshness). */
  dataThrough?: string
  /** The page's own collector success time for "Updated" ('' omits it); see DataFreshness. */
  updated?: string
}) {
  // On a subject page the block heading names the page; the eyebrow is left out and the title is a sub-heading.
  const embedded = useEmbedded()
  const Heading = embedded ? 'h3' : 'h1'
  return (
    <div className="mb-stack flex flex-wrap items-end justify-between gap-stack">
      <div className="min-w-0 flex-[1_1_24rem]">
        {!embedded && eyebrow && eyebrow.toLowerCase() !== title.toLowerCase() ? <p className="text-label font-medium text-muted">{eyebrow}</p> : null}
        <Heading className={embedded ? 'text-section font-semibold text-foreground' : 'text-page font-semibold text-foreground'}>{title}</Heading>
        {subtitle ? <p className={embedded ? 'mt-0.5 max-w-4xl text-xs leading-5 text-muted' : 'mt-0.5 max-w-3xl text-body text-muted'}>{subtitle}</p> : null}
        {sources?.length ? <DataFreshness sources={sources} dataThrough={dataThrough} updated={updated} className="mt-1" /> : null}
      </div>
      {actions ? <div className="min-w-0 max-w-full">{actions}</div> : null}
    </div>
  )
}
