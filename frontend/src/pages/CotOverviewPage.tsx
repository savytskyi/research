import { Link, useSearchParams } from 'react-router-dom'
import { PageHeader } from '../components/PageHeader'
import { SpecPositioningPanel } from '../components/SpecPositioning'
import { POSITIONING_ANCHOR, readPanelState, REPORTS } from '../lib/specPositioning'

// COT overview (/cot): the aggregate Speculative Oil Positioning panel, open and first on the page, plus links to the
// per-instrument COT pages. The panel is the same component Market Pulse renders (variant only changes its framing),
// so both pages share data, selectors (URL ?report=…&coverage=…&market=…&chart=…), calculations and methodology.

const INSTRUMENTS: Array<{ id: string; label: string; detail: string }> = [
  { id: 'wti', label: 'NYMEX WTI', detail: 'CFTC 067651' },
  { id: 'brent', label: 'ICE Brent', detail: 'ICE Futures Europe' },
  { id: 'wti_ice', label: 'ICE WTI', detail: 'CFTC 067411' }
]

export function CotOverviewPage() {
  const [params] = useSearchParams()
  const { report } = readPanelState(params)
  const suffix = report === 'combined' ? '?report=combined' : ''
  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow="COT · Overview"
        title="Commitments of Traders"
        subtitle="Aggregate speculative oil positioning across NYMEX WTI, ICE Brent and ICE WTI, then each instrument's own report. Weekly comparisons use the final scheduled observation from each market. CFTC normally publishes Monday positions on Wednesday and Wednesday positions on Friday. ICE publishes Tuesday positions on Friday, subject to holidays."
      />
      <nav aria-label="COT instruments" className="flex flex-wrap items-center gap-2 rounded-xl border border-edge bg-panel px-4 py-2.5 text-[11px]">
        <a href={`#${POSITIONING_ANCHOR}`} className="font-semibold text-accent-text hover:underline">Speculative Oil Positioning ↓</a>
        <span className="text-muted">· Instrument pages ({REPORTS[report].label}):</span>
        {INSTRUMENTS.map(item => (
          <Link
            key={item.id}
            to={`/cot/${item.id}/managed-money${suffix}`}
            className="rounded border border-edge px-2 py-1 text-foreground hover:border-accent/50 hover:text-accent-text"
          >
            {item.label} <span className="text-muted">{item.detail}</span>
          </Link>
        ))}
        <Link to={`/cot/wti/positioning${suffix}`} className="text-muted hover:text-accent-text">all categories →</Link>
      </nav>
      <SpecPositioningPanel variant="cot" />
    </div>
  )
}
