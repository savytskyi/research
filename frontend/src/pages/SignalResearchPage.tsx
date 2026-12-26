import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { signalRequest } from '../lib/tradingSignals'
import { share } from '../lib/signalResearch'
import type { EvidenceBadge } from '../lib/signalResearch'
import type { ResearchReport, TestClass } from '../types/signalResearch'
import { Panel } from '../components/ResearchPanel'

import { Descriptive } from '../sections/signal-research/DescriptiveResults'
import { OutOfSample, Priorities } from '../sections/signal-research/ResearchOutcomes'
import { RobustnessView } from '../sections/signal-research/RobustnessResults'
import { TierBadge } from '../sections/signal-research/TierBadge'

// Historical, in-sample research and the prospective record use the API's published results.
type LatestResearch = (ResearchReport & { status: 'published' })
  | { status: 'unpublished' }
  | { status: 'building'; started_at: string }

type Tab = 'descriptive' | 'robustness' | 'oos' | 'priorities'

export function SignalResearchPage() {
  const report = useApi(signal => signalRequest<LatestResearch>('research', new URLSearchParams(), 60_000, signal), [])
  const [tab, setTab] = useState<Tab>('descriptive')
  const r = report.data
  return (
    <div className="space-y-4 text-sm">
      <header className="space-y-1">
        <h1 className="text-page font-semibold text-foreground">Signal Research</h1>
        <p className="max-w-5xl text-muted">
          What the 32 candidate rules of the <Link className="text-accent-text" to="/signals">Signal Monitor</Link> did historically, reconstructed with the
          same registry and engine. Source coverage identifies releases with verified editions and inputs that may include later revisions.{' '}
          <strong className="text-amber">Descriptive and in-sample: no rule is validated, predictive or a trade recommendation, and thresholds were not optimized.</strong>
        </p>
      </header>
      {report.loading ? <LoadingState label="Loading the latest research run…" /> : report.error ? (
        <ErrorState message={report.error} />
      ) : r?.status === 'unpublished' ? (
        <p className="text-muted">No historical study has been published for this installation yet.</p>
      ) : r?.status === 'building' ? (
        <p className="text-muted">The first historical study is being prepared. Started {r.started_at}.</p>
      ) : r ? <>
        <RunBar r={r} />
        <nav className="flex flex-wrap gap-2" aria-label="Research views">
          {([
            [
              'descriptive',
              'Descriptive research (in-sample)'
            ],
            [
              'robustness',
              'Robustness & validation ranking'
            ],
            [
              'oos',
              'Out-of-sample validation'
            ],
            [
              'priorities',
              'Prioritization (first method) & data gaps'
            ]
          ] as const).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              aria-pressed={tab === id}
              className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${tab === id ? 'border-accent text-accent-text' : 'border-edge text-muted'}`}
            >
              {label}
            </button>
          ))}
        </nav>
        {tab === 'descriptive' && <Descriptive r={r} />}
        {tab === 'robustness' && <RobustnessView r={r} />}
        {tab === 'oos' && <OutOfSample r={r} />}
        {tab === 'priorities' && <Priorities r={r} />}
      </> : null}
    </div>
  )
}

function RunBar({ r }: { r: ResearchReport }) {
  const check = r.prices.calendar_check
  return (
    <Panel bodyClassName="p-4"
      inputs={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title={`Research run #${r.run_id}`}
      aside={`${r.engine_version} · registry ${r.registry_digest.slice(
        0,
        10
      )}`}
    >
      {r.obsolete_reason ? <p className="mb-3 text-sm text-amber" role="status">{r.obsolete_reason}</p> : null}
      <div className="grid gap-3 text-xs lg:grid-cols-3">
        <div className="space-y-1">
          <p>{r.research_days.toLocaleString()} weekdays, {r.params.start} → {r.params.end}, evaluated at {r.params.eval_time}.</p>
          <p className="text-amber">{r.params.provenance === 'strict'
            ? 'Strict point-in-time inputs. Positioning, market structure and volatility were excluded.'
            : 'Reconstructed inputs may include later-vintage observations and estimated release dates.'}</p>
          <p className="text-muted">Generated {r.generated_at.slice(0, 16).replace('T', ' ')} UTC.{' '}
            {r.registry_current ? 'Registry unchanged since.' : <span className="text-amber">The registry has changed since this run; rebuild to match.</span>}</p>
        </div>
        <div className="space-y-1">
          <p>CL outcomes: {r.prices.source}, {r.prices.first} → {r.prices.last}.</p>
          <p className="text-muted">{r.prices.method} Inferred expiry calendar matches the price data on {share(check.rule.rate)} of checkable rolls (vs {share(check.one_session_earlier.rate)} / {share(check.one_session_later.rate)} shifted one session)
            {r.prices.spread_calendar_check && <>; spread-continuity check {share(r.prices.spread_calendar_check.rule.rate)} (vs {share(r.prices.spread_calendar_check.one_session_earlier.rate)} / {share(r.prices.spread_calendar_check.one_session_later.rate)})</>}.
            {r.prices.repeated_rows_removed ? ` ${r.prices.repeated_rows_removed} repeated-price EIA rows (exchange holidays) are not counted as sessions.` : ''}</p>
        </div>
        <p className="text-amber">{r.prices.limitation}</p>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(Object.keys(r.classes) as TestClass[]).map(c => (
          <div key={c} className="rounded-lg border border-edge p-3">
            <div className="text-[10px] uppercase tracking-widest text-muted">{r.classes[c]}</div>
            <div className="text-2xl font-bold text-foreground">{r.class_counts[c] ?? 0}</div>
          </div>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">Evidence badges:
        {(['point_in_time', 'exploratory_partial', 'exploratory_revised', 'prospective'] as EvidenceBadge[]).map(t => <TierBadge key={t} tier={t} />)}
      </div>
      <p className="mt-2 text-xs text-muted">{r.disclaimer}</p>
    </Panel>
  )
}
