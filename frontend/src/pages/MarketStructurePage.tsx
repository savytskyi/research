import { Chip } from '../components/Chip'
import { Panel } from '../components/ResearchPanel'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { withBase } from '../lib/basePath'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import { TONE_TEXT } from '../lib/marketPulse'
import { formatSpread, freshnessTone, noteGroups, readingTone } from '../lib/marketStructure'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { ForwardCurveComparison } from '../components/ForwardCurve'

import { MarketStructureCurve } from '../sections/market-structure/MarketStructureCurve'
import { CalendarSpreadPanel } from '../sections/market-structure/CalendarSpreadPanel'
import { Matrix } from '../sections/market-structure/ConfirmationMatrix'
import { ChangeCell, DistributionPanel, SpreadTable } from '../sections/market-structure/SpreadPanels'
import { Fold } from '../sections/market-structure/presentation'

// Each spread retains its original listed, spot or archival basis.
/** Divides the page by curve shape, spread history and agreement with fundamentals. */
function SectionHeading({ step, title, hint, id }: { step: string; title: string; hint: string; id?: string }) {
  return (
    <div id={id} className="flex scroll-mt-4 flex-wrap items-baseline gap-x-3 gap-y-0.5 border-t border-edge pt-4">
      <span className="rounded bg-accent/10 px-1.5 py-0.5 text-[10px] font-bold tabular-nums text-accent-text">{step}</span>
      <h2 className="text-sm font-semibold text-white">{title}</h2>
      <p className="text-[11px] text-muted">{hint}</p>
    </div>
  )
}

export function MarketStructurePage() {
  const overview = useApi(signal => api.marketStructure(signal), [])
  const [params, setParams] = useSearchParams()
  const selected = { id: params.get('spread') ?? 'cl1_cl2', basis: params.get('basis') } // no basis: the longest history
  const setSelected = (id: string, basis: string | null) => {
    const next = new URLSearchParams(params)
    next.set('spread', id)
    if (basis) next.set('basis', basis)
    else next.delete('basis')
    setParams(next, { replace: true })
  }
  const header = (
    <div className="mb-4">
      <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-muted">Market Structure & Spreads · WTI</p>
      <h1 className="text-page mt-1 font-semibold text-foreground">Is the futures market confirming the fundamentals?</h1>
      <p className="mt-1 max-w-3xl text-xs leading-5 text-muted">Listed CL/HO/RB/BZ settlements from the contract dashboard, EIA spot assessments and EIA archival futures ranks, each
        kept as its own basis, set against Inventory Intelligence and Supply & Demand readings. Relationships are shown as evidence, not causation.</p>
    </div>
  )
  if (overview.loading && !overview.data) return <div>{header}<LoadingState label="Computing spread statistics and the confirmation matrix…" /></div>
  if (overview.error || !overview.data) return <div>{header}<ErrorState message={overview.error || 'No market structure data returned'} /></div>
  const data = overview.data
  const reading = data.interpretation.reading
  const notes = data.interpretation.notes
  const summary = data.matrix_summary
  // The reading's two spreads with the 1D/1W changes the spread table already shows, only when the table row is the same observation.
  const readingRow = (id: string, value: number | null | undefined) => {
    const row = data.spreads.find(s => s.id === id)?.rows.find(r => r.basis === 'listed')
    return row?.current && value != null && row.current.value === value && row.current.date === reading.date ? row : null
  }
  const keySpreads = reading.reading === 'unknown' ? [] : [
    { label: 'CL1−CL2', value: reading.value, row: readingRow('cl1_cl2', reading.value) },
    { label: 'CL1−CL6', value: reading.depth, row: readingRow('cl1_cl6', reading.depth) },
  ]
  return (
    <div className="space-y-4">
      {header}
      <div className="grid items-start gap-3 lg:grid-cols-[320px_1fr]">
        <div className="grid content-start gap-3">
          <Panel className="scroll-mt-4" sources={['pricing', 'ibkr_futures']} title="Structure reading" aside={<a href="#curve" className="text-accent-text hover:underline">Curve ↓</a>}>
            <div className="space-y-2 p-4">
              <p className={`text-2xl font-bold capitalize ${TONE_TEXT[readingTone(reading.reading)]}`}>
                {reading.reading === 'unknown' ? 'No listed reading' : reading.reading}
              </p>
              {reading.reading === 'unknown' ? <p className="text-xs text-muted">{reading.reason}</p> : <>
                <p className="text-xs text-subtle">{reading.state} · {reading.front}</p>
                <div className="grid grid-cols-2 gap-2">
                  {keySpreads.map(k => (
                    <div key={k.label} className="rounded-lg border border-edge/70 bg-ink/30 px-2.5 py-1.5">
                      <div className="text-[10px] uppercase tracking-wider text-muted">{k.label}</div>
                      <div className="tabular-nums"><span className="text-lg font-bold text-white">
                        {formatSpread(
                          k.value,
                          'USD/barrel',
                          true
                        )}
                      </span> <span className="text-[10px] text-muted">$/bbl</span></div>
                      {k.row ? <div className="flex gap-2 text-[10px] tabular-nums text-muted">
                        <span>1D <ChangeCell row={k.row} horizon="daily" /></span><span>1W <ChangeCell row={k.row} horizon="weekly" /></span>
                      </div> : null}
                    </div>
                  ))}
                </div>
                <p className="text-[11px] text-muted">settlement {reading.date}</p>
              </>}
              <p className="text-[10px] leading-4 text-muted">{data.caveat}</p>
            </div>
          </Panel>
          <Panel className="scroll-mt-4"
            sources={[
              'pricing',
              'eia_weekly',
              'steo',
              'jodi'
            ]}
            title="Fundamentals vs spreads"
            aside={<a
              href="#matrix"
              className="text-accent-text hover:underline"
            >Matrix ↓</a>}
          >
            <div className="space-y-1 p-4">
              <p className={`text-lg font-bold capitalize ${summary.overall === 'confirming' ? 'text-positive' : summary.overall === 'diverging' ? 'text-negative' : 'text-amber'}`}>
                {summary.overall}
              </p>
              <p className="flex flex-wrap gap-1.5 text-[11px] text-muted">
                <Chip label={`${summary.counts.agree} agree`} tone="positive" /><Chip label={`${summary.counts.disagree} disagree`} tone="negative" />
                <Chip label={`${summary.counts.neutral} neutral`} tone="neutral" /><Chip label={`${summary.counts.unavailable} unavailable`} tone="muted" />
              </p>
            </div>
          </Panel>
        </div>
        <Panel className="scroll-mt-4"
          sources={[
            'pricing',
            'eia_weekly',
            'steo'
          ]}
          title="Interpretation"
          aside={<Link
            to="/"
            className="text-accent-text hover:underline"
          >Market Pulse</Link>}
        >
          <div className="divide-y divide-edge/60 px-4 py-1">
            {noteGroups(notes).map(g => (
              <div key={g.topic} className="grid gap-x-2 gap-y-1 py-2 sm:grid-cols-[76px_1fr]">
                <span className="pt-0.5 text-[9px] font-bold uppercase tracking-wider text-muted">{g.topic}</span>
                <ul className="space-y-1">
                  {g.notes.map(n => (
                    <li key={n.id} className={`text-[11px] leading-4 ${n.severity === 'warning' ? 'text-amber' : 'text-subtle'}`}>
                      {n.severity === 'warning' ? <span aria-label="warning" className="mr-1">⚠</span> : null}{n.text}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Panel>
      </div>

      <SectionHeading step="1" title="Current curve shape" hint="Where each listed contract trades now, and the adjacent-month spreads between them." />
      <MarketStructureCurve products={data.curve.products} />
      <ForwardCurveComparison />

      <SectionHeading
        step="2"
        title="Spread changes over time"
        hint="Each spread’s current value, its 1-day and 1-week changes, and where it sits in its own history. Listed, spot and archival rows stay separate."
      />
      <Panel className="scroll-mt-4" sources={['pricing', 'ibkr_futures']} title="Spread overview" aside="Click a row for its distribution">
        <SpreadTable
          spreads={data.spreads}
          selected={`${selected.id}:${selected.basis ?? ''}`}
          select={(id, basis) => {
            setSelected(
              id,
              basis
            )
            document.getElementById('distribution')?.scrollIntoView({
              behavior: 'smooth',
              block: 'start'
            })
          }}
        />
      </Panel>
      <DistributionPanel spreads={data.spreads} selected={selected} setSelected={setSelected} />
      <CalendarSpreadPanel />

      <SectionHeading
        step="3"
        title="Agreement with fundamentals"
        hint="Whether each spread reading points the same way as the matching inventory or supply–demand signal."
      />
      <Matrix rows={data.matrix} summary={summary} />

      <Panel className="scroll-mt-4"
        sources={[
          'pricing',
          'ibkr_futures',
          'ibkr_futures_history'
        ]}
        title="Coverage gaps and sources"
        aside={<Link
          to="/pricing"
          className="text-accent-text hover:underline"
        >Pricing / Spreads</Link>}
      >
        <div className="grid gap-4 p-4 lg:grid-cols-2">
          <ul className="space-y-1 text-[11px] leading-5 text-muted">
            {data.gaps.map(g => <li key={g.id}>• <span className="text-subtle">{g.spread}{g.basis ? ` (${g.basis})` : ''}:</span> {g.reason}</li>)}
            {data.problems.map((p, i) => <li key={i} className="text-amber">• {p}</li>)}
          </ul>
          <div className="space-y-2 text-[11px] leading-5 text-muted">
            {data.sources.map(s => <p key={s.id}><Chip
              label={s.status}
              tone={freshnessTone(s.status)}
            /> <span className="text-subtle">
                {s.label}
              </span>{s.latest ? ` · latest ${s.latest}` : ''}{s.detail ? ` · ${s.detail}` : ''}</p>)}
            {data.curve.note ? <p>{data.curve.note}</p> : null}
            <Fold label="Definitions, thresholds and scoring">
              <p>Definitions, thresholds and scoring: {data.documentation} · <a
                className="text-accent-text hover:underline"
                href={withBase('/api/market-structure/definitions')}
                target="_blank"
                rel="noreferrer"
              >definitions JSON</a>. Computed {formatDate(data.generated_at.slice(
                0,
                10
              ))}.</p>
            </Fold>
          </div>
        </div>
      </Panel>
    </div>
  )
}
