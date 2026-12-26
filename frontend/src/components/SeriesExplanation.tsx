import type { SeriesDescription } from '../../shared/types/data'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { AssessmentBadge, MovementBadge } from './SignalBadge'

export function SeriesExplanation({
  definition,
  current,
  historical,
  signal,
  caveat
}: {
  definition: SeriesDefinition
  current: string
  historical: string
  signal?: SeriesDescription
  caveat?: string
}) {
  return (
    // Collapsed by default so the chart leads the page; every block below is unchanged and one click away
    // (browser find-in-page also opens a closed <details> when it matches inside).
    <details className="group rounded-xl border border-edge bg-panel shadow-panel" aria-labelledby="series-explanation-title">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 hover:bg-white/[0.02] lg:px-5 [&::-webkit-details-marker]:hidden">
        <span aria-hidden="true" className="text-xs text-muted transition-transform group-open:rotate-90">▶</span>
        <h2 id="series-explanation-title" className="text-xs font-bold uppercase tracking-[0.18em] text-subtle">What does this mean?</h2>
        <span className="text-xs text-muted">What it measures · why traders care · current interpretation · historical context · caveats</span>
      </summary>
      <div className="border-t border-edge" />
      <div className="grid gap-px bg-edge lg:grid-cols-3">
        <ExplanationBlock
          title="What it measures"
          body={definition.description}
          meta={`${definition.source} · ${definition.frequency} · ${definition.unit} · ${definition.sourceCode}`}
        />
        <ExplanationBlock title="Why traders care" body={definition.whyItMatters} />
        <div className="bg-panel p-5">
          <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-positive">Bullish when…</p>
          <p className="mt-2 text-sm leading-6 text-subtle">{definition.bullishWhen}</p>
          <p className="mt-4 text-[10px] font-bold uppercase tracking-[0.14em] text-negative">Bearish when…</p>
          <p className="mt-2 text-sm leading-6 text-subtle">{definition.bearishWhen}</p>
        </div>
      </div>
      <div className="grid gap-4 border-t border-edge p-5 lg:grid-cols-[1.25fr_1fr]">
        <div>
          <div className="flex items-center gap-3">
            <h3 className="text-[10px] font-bold uppercase tracking-[0.14em] text-muted">Current interpretation</h3>
            {signal ? <MovementBadge description={signal} /> : null}
            <AssessmentBadge sourceSeriesId={definition.sourceCode} />
          </div>
          <p className="mt-2 text-sm leading-6 text-foreground">{current}</p>
          {signal?.reasons.length ? (
            <ul className="mt-3 space-y-1 text-xs text-muted">
              {signal.reasons.map((reason) => <li key={reason}>— {reason}</li>)}
            </ul>
          ) : null}
        </div>
        <div className="space-y-4">
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-[0.14em] text-muted">Historical context</h3>
            <p className="mt-2 text-sm leading-6 text-subtle">
              {historical}
            </p>
          </div>
          <div>
            <h3 className="text-[10px] font-bold uppercase tracking-[0.14em] text-amber">Caveats</h3>
            <p className="mt-2 text-xs leading-5 text-muted">
              {caveat || definition.caveats}
            </p>
          </div>
        </div>
      </div>
    </details>
  )
}

function ExplanationBlock({ title, body, meta }: { title: string; body: string; meta?: string }) {
  return (
    <div className="bg-panel p-5">
      <h3 className="text-[10px] font-bold uppercase tracking-[0.14em] text-muted">{title}</h3>
      <p className="mt-2 text-sm leading-6 text-subtle">{body}</p>
      {meta ? <p className="mt-3 font-mono text-[10px] text-muted">{meta}</p> : null}
    </div>
  )
}
