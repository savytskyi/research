import { Observations, Tree } from '../components/SignalEvidence'
import { Chip } from '../components/Chip'
import { Panel } from '../components/ResearchPanel'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { ErrorState, LoadingState } from '../components/LoadingState'
import { TONE_TEXT } from '../lib/marketPulse'
import {
  classTone, formatValue, observationStamp, SECTION_ORDER, signalRequest, STATE_LABEL, stateTone,
  strengthPercent, toCompact, transitionLabel, triLabel, triTone, USAGE_LABEL
} from '../lib/tradingSignals'
import type { CompactSignal, EvidenceItem, SignalDetail, SignalHorizon, SignalMonitor, SignalRecord, SignalState, Transition } from '../../shared/types/tradingSignals'

// Signal Monitor. States, thresholds and observations come from /api/trading-signals; the page
// only lays them out. Every rule is an unvalidated candidate and none is an entry trigger.

type Evaluation = { evaluated_at: string; results: SignalRecord[]; stored: false; note: string; providers: SignalMonitor['evaluation']['providers'] }

const stamp = (iso: string | null | undefined) => (iso ? `${iso.slice(0, 16).replace('T', ' ')} UTC` : '—')

export function SignalMonitorPage() {
  const [refresh, setRefresh] = useState(0)
  const monitor = useApi(signal => signalRequest<SignalMonitor>('monitor', new URLSearchParams(), 30_000, signal), [], { refreshKey: refresh })
  const [live, setLive] = useState<Evaluation | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [reproduced, setReproduced] = useState<{ reproducible: boolean; stored_digest?: string; recomputed_digest?: string; reason?: string } | null>(null)
  const [family, setFamily] = useState('all')
  const [horizon, setHorizon] = useState<'all' | SignalHorizon>('all')
  const [showInactive, setShowInactive] = useState(false)

  async function evaluateNow() {
    setBusy('evaluate')
    setActionError(null)
    try {
      setLive(await signalRequest<Evaluation>('evaluate', new URLSearchParams(), 240_000))
    }
    catch (e) {
      setActionError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }
  async function reproduce() {
    setBusy('reproduce')
    setActionError(null)
    try {
      setReproduced(await signalRequest('reproduce', new URLSearchParams({ id: String(monitor.data?.evaluation.id ?? '') }), 60_000))
    }
    catch (e) {
      setActionError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  const data = monitor.data
  const sections = useMemo(() => {
    const base: Record<SignalState, Array<CompactSignal & { record?: SignalRecord }>> = live
      ? Object.fromEntries(SECTION_ORDER.map(s => [s.state, live.results.filter(r => r.state === s.state).map(r => ({ ...toCompact(r), record: r }))])) as never
      : data?.sections ?? ({} as never)
    const keep = (r: CompactSignal) => (family === 'all' || r.family === family) && (horizon === 'all' || r.horizons.includes(horizon))
    return Object.fromEntries(SECTION_ORDER.map(s => [s.state, (base[s.state] ?? []).filter(keep)])) as typeof base
  }, [data, live, family, horizon])

  return (
    <div className="space-y-4 text-sm">
      <header className="space-y-1">
        <h1 className="text-page font-semibold text-foreground">Signal Monitor</h1>
        <p className="max-w-4xl text-muted">
          Deterministic candidate rules over the existing Inventory, Supply & Demand, Market Structure, positioning and options engines.
          {' '}<strong className="text-amber">None is validated as profitable or predictive, none is an entry or exit trigger, and no trade is opened or closed.</strong>
          {' '}Rules and thresholds: <code className="text-subtle">config/trading_signals.json</code>.
        </p>
      </header>
      {monitor.loading ? <LoadingState label="Loading the latest stored evaluation…" /> : monitor.error ? (
        <div className="space-y-2">
          <ErrorState message={monitor.error} />
          <p className="text-muted">The monitor reads evaluations written by <code>python -m backend.analytics.trading_signals.sync</code> (part of every sync tier).</p>
          <button
            className="rounded border border-edge px-3 py-1"
            disabled={busy != null}
            onClick={evaluateNow}
          >
            {busy === 'evaluate' ? 'Evaluating…' : 'Evaluate now (not stored)'}
          </button>
          {actionError && <p role="alert" className="text-negative">{actionError}</p>}
          {live && <Sections sections={sections} showInactive={showInactive} setShowInactive={setShowInactive} />}
        </div>
      ) : data ? <>
        <EvaluationBar
          data={data}
          live={live}
          busy={busy}
          onEvaluate={evaluateNow}
          onReproduce={reproduce}
          onRefresh={() => {
            setLive(null)
            setReproduced(null)
            setRefresh(v => v + 1)
          }}
          reproduced={reproduced}
          error={actionError}
        />
        <Summary data={data} />
        <div className="grid gap-4 lg:grid-cols-2">
          <TransitionList title={`Recently triggered (${data.recent_days} days)`} rows={data.recently_triggered} empty="Nothing triggered in the window." />
          <TransitionList
            title={`Recently invalidated (${data.recent_days} days)`}
            rows={data.recently_invalidated}
            empty="Nothing invalidated in the window."
          />
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <label>Family <select className="ml-1 rounded border border-edge bg-panel px-1" value={family} onChange={e => setFamily(e.target.value)}>
            <option value="all">All</option>{Object.entries(data.families).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
          <label>Horizon <select
            className="ml-1 rounded border border-edge bg-panel px-1"
            value={horizon}
            onChange={e => setHorizon(e.target.value as typeof horizon)}
          >
            <option value="all">All</option>
            <option value="short">1–3 days</option>
            <option value="swing">1–6 weeks</option>
            <option value="long">3–12 months</option>
          </select></label>
          {live && <Chip tone="warning" label="Showing an unstored fresh evaluation" title={live.note} />}
        </div>
        <Sections sections={sections} showInactive={showInactive} setShowInactive={setShowInactive} />
      </> : null}
    </div>
  )
}

function EvaluationBar({ data, live, busy, onEvaluate, onReproduce, onRefresh, reproduced, error }: {
  data: SignalMonitor; live: Evaluation | null; busy: string | null; onEvaluate: () => void; onReproduce: () => void; onRefresh: () => void
  reproduced: { reproducible: boolean; stored_digest?: string; recomputed_digest?: string; reason?: string } | null; error: string | null
}) {
  const e = data.evaluation
  const providers = live?.providers ?? e.providers
  return (
    <Panel bodyClassName="p-4"
      sources={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title="Evaluation"
      aside={`engine ${e.engine_version} · registry ${e.registry_digest.slice(
        0,
        10
      )}`}
    >
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <span>Stored evaluation #{e.id}: {stamp(e.evaluated_at)}{e.last_confirmed_at !== e.evaluated_at ? ` · unchanged through ${stamp(e.last_confirmed_at)}` : ''}</span>
        <span className={e.stale ? 'text-amber' : 'text-muted'}>{e.age_hours} h old{e.stale ? ` · older than ${e.stale_after_hours} h: data may have moved since` : ''}</span>
        <span className="flex gap-2">
          <button className="rounded border border-edge px-2 py-0.5" onClick={onRefresh} disabled={busy != null}>Reload</button>
          <button
            className="rounded border border-edge px-2 py-0.5"
            onClick={onReproduce}
            disabled={busy != null}
            title="Recompute the stored evaluation from its stored snapshot and compare digests"
          >
            {busy === 'reproduce' ? 'Recomputing…' : 'Check reproducibility'}
          </button>
          <button
            className="rounded border border-edge px-2 py-0.5"
            onClick={onEvaluate}
            disabled={busy != null}
            title="Runs every engine now (about 30 s); the result is shown here and not written to history"
          >
            {busy === 'evaluate' ? 'Evaluating…' : 'Evaluate now (not stored)'}
          </button>
        </span>
      </div>
      {reproduced && <p className={`mt-2 ${reproduced.reproducible ? 'text-subtle' : 'text-amber'}`}>
        {reproduced.reproducible ? `Reproducible: recomputed digest ${reproduced.recomputed_digest?.slice(0, 16)} equals the stored one.`
          : `Not reproducible: ${reproduced.reason ?? `stored ${reproduced.stored_digest?.slice(
            0,
            16
          )} vs recomputed ${reproduced.recomputed_digest?.slice(
            0,
            16
          )}`}`}</p>}
      {error && <p role="alert" className="mt-2 text-negative">{error}</p>}
      <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-5">
        {Object.entries(providers).map(([name, p]) => (
          <div key={name} className="rounded border border-edge p-2">
            <div className="flex items-center justify-between"><span className="font-semibold text-foreground">{name.replace('_', ' ')}</span>
              <Chip label={p.status} tone={p.status === 'ok' ? 'neutral' : 'warning'} /></div>
            <div className="mt-1 text-muted">
              {p.error ?? Object.entries(p.vintage ?? {}).filter(([, v]) => v != null && typeof v !== 'object').map(([k, v]) => `${k.replaceAll(
                '_',
                ' '
              )}: ${String(v)}`).join(' · ')}
            </div>
          </div>
        ))}
      </div>
    </Panel>
  )
}

function Summary({ data }: { data: SignalMonitor }) {
  const c = data.summary.counts
  const ind = data.summary.independent
  return (
    <section className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
      {SECTION_ORDER.map(s => (
        <div key={s.state} className="rounded-lg border border-edge bg-panel p-3">
          <div className="text-[10px] uppercase tracking-widest text-muted">{STATE_LABEL[s.state]}</div>
          <div className={`text-2xl font-bold ${TONE_TEXT[stateTone(s.state)]}`}>{c[s.state] ?? 0}</div>
        </div>
      ))}
      <div className="col-span-2 rounded-lg border border-edge bg-panel p-3 text-xs sm:col-span-3 lg:col-span-6">
        <span className="text-muted">Independent active evidence (correlated rules counted once): </span>
        {(['bullish', 'bearish', 'risk'] as const).map(k => (
          <span
            key={k}
            className="mr-4"
          ><Chip
              tone={classTone(k)}
              label={k}
            /> {ind[k]?.independent ?? 0} cluster{(ind[k]?.independent ?? 0) === 1 ? '' : 's'} from {ind[k]?.active ?? 0} active rule{(ind[k]?.active ?? 0) === 1 ? '' : 's'}
            {Object.keys(ind[k]?.overlapping ?? {}).length ? <span className="text-muted"> · overlapping: {Object.entries(ind[k].overlapping).map(([id, by]) => `${id} (in ${by.join(', ')})`).join('; ')}</span> : null}</span>
        ))}
        <span className="text-muted">{data.summary.note}</span>
      </div>
    </section>
  )
}

function TransitionList({ title, rows, empty }: { title: string; rows: Transition[]; empty: string }) {
  return (
    <Panel bodyClassName="p-4" sources={['pricing', 'eia_weekly', 'cftc_cot']} title={title}>
      {rows.length === 0 ? <p className="text-muted">{empty}</p> : (
        <ul className="space-y-1">
          {rows.slice(0, 12).map(t => (
            <li key={`${t.evaluation_id}:${t.signal_id}`} className="flex flex-wrap items-center gap-2">
              <Chip tone={classTone(t.classification)} label={t.classification} />
              <span className="text-foreground">{t.title ?? t.signal_id}</span>
              <span className="text-muted">{transitionLabel(t.transition)} {stamp(t.evaluated_at)}{t.previous_state == null ? ' (first evaluation: earlier state unknown)' : ''}</span>
              {t.current_state && t.current_state !== t.state ? <span className="text-muted">· now {STATE_LABEL[t.current_state]}</span> : null}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

function Sections({ sections, showInactive, setShowInactive }: { sections: Record<SignalState, Array<CompactSignal & { record?: SignalRecord }>>
  showInactive: boolean; setShowInactive: (v: boolean) => void }) {
  return <>{SECTION_ORDER.map(s => {
    const rows = sections[s.state] ?? []
    if (s.state === 'inactive' && !showInactive) {
      return <button key={s.state} className="text-xs text-accent-text" onClick={() => setShowInactive(true)}>Show {rows.length} inactive rules</button>
    }
    return (
      <Panel bodyClassName="p-4" sources={['pricing', 'eia_weekly', 'cftc_cot']} key={s.state} title={`${s.title} (${rows.length})`}>
        {rows.length === 0 ? <p className="text-muted">
          {s.empty}
        </p> : <div className="divide-y divide-edge">
          {rows.map(r => <SignalRow
            key={r.id}
            row={r}
          />)}
        </div>}
      </Panel>
    )
  })}</>
}

function SignalRow({ row }: { row: CompactSignal & { record?: SignalRecord } }) {
  const [open, setOpen] = useState(false)
  const note = row.state === 'unknown' ? row.reasons[0]
    : row.state === 'pending_confirmation' ? `Missing: ${row.missing_confirmations.map(m => m.label).join('; ')}`
    : row.triggered_by.length ? row.triggered_by.map(t => `${t.label}${t.value != null ? ` (${formatValue(t.value)})` : ''}`).join(' · ')
    : row.reasons[0] ?? ''
  return (
    <div className="py-2">
      <button className="flex w-full flex-wrap items-center gap-2 text-left" onClick={() => setOpen(v => !v)} aria-expanded={open}>
        <Chip tone={classTone(row.classification)} label={row.classification} />
        <span className="font-semibold text-foreground">{row.title}</span>
        <span className="text-xs text-muted">{USAGE_LABEL[row.usage]} · {row.horizons.join('/')} · {row.cadences.join('+') || '—'}</span>
        {row.strength != null && <span className="text-xs text-subtle">strength {strengthPercent(row.strength)}</span>}
        {row.confidence && <span className="text-xs text-muted">confidence {row.confidence.label}</span>}
        {row.observed_through && <span className="text-xs text-muted">data through {row.observed_through}</span>}
        {row.transition && <Chip tone="muted" label={transitionLabel(row.transition)} />}
        <Chip tone="muted" label={row.research_status} title="Unvalidated candidate rule" />
      </button>
      {note && <p className="mt-1 text-xs text-muted">{note}</p>}
      {open && <SignalDetailView id={row.id} record={row.record} />}
    </div>
  )
}

function SignalDetailView({ id, record }: { id: string; record?: SignalRecord }) {
  const detail = useApi(signal => signalRequest<SignalDetail>('signal', new URLSearchParams({ id, limit: '30' }), 30_000, signal), [id])
  if (detail.loading) return <LoadingState label="Loading signal detail…" />
  if (detail.error && !record) return <ErrorState message={detail.error} />
  const d = detail.data
  const r = record ?? d?.record
  const def = d?.definition
  return (
    <div className="mt-3 space-y-3 rounded-lg border border-edge bg-black/20 p-3 text-xs">
      {def && <div className="grid gap-3 lg:grid-cols-2">
        <div className="space-y-1">
          <p className="text-foreground">{def.description}</p>
          <p className="text-muted"><span className="text-subtle">Rationale:</span> {def.rationale}</p>
          <p className="text-muted"><span className="text-subtle">Use:</span> {d?.usage_note}</p>
          {def.horizon_note && <p className="text-muted"><span className="text-subtle">Horizon:</span> {def.horizon_note}</p>}
        </div>
        <div className="space-y-1 text-muted">
          <p><span className="text-subtle">Thresholds:</span> {Object.entries(def.thresholds).map(([k, v]) => `${k} = ${formatValue(v)}`).join(' · ') || 'none'}</p>
          {def.expiration?.max_active_days && <p><span className="text-subtle">Expires</span> after {def.expiration.max_active_days} days continuously active{def.expiration.note ? ` (${def.expiration.note})` : ''}.</p>}
          {def.alignment && <p><span className="text-subtle">Alignment:</span> inputs within {def.alignment.max_gap_days} days of each other.</p>}
          {def.quality?.map(q => <p key={q.note}><span className="text-subtle">Quality:</span> {q.note} (−{q.penalty})</p>)}
          <p><span className="text-subtle">Data requirements:</span> {def.data_requirements.join('; ')}</p>
        </div>
      </div>}
      {r && <>
        {r.reasons.length > 0 && <ul className="list-disc pl-5 text-amber">{r.reasons.map(x => <li key={x}>{x}</li>)}</ul>}
        <div className="grid gap-3 lg:grid-cols-3">
          <Tree title="Activation" node={r.activation} />
          {r.confirmation && <Tree title="Confirmation" node={r.confirmation} />}
          {r.invalidation && <Tree title={`Invalidation${r.invalidation_checked ? '' : ' (checked only once live)'}`} node={r.invalidation} />}
        </div>
        {r.confidence && <p className="text-muted">Confidence {r.confidence.label} ({r.confidence.score.toFixed(2)}){r.confidence.notes.length ? `: ${r.confidence.notes.join('; ')}` : ''}</p>}
        {r.alignment.checked && <p className="text-muted">Alignment: {r.alignment.earliest?.input} {r.alignment.earliest?.date} → {r.alignment.latest?.input} {r.alignment.latest?.date} ({r.alignment.gap_days} of {r.alignment.max_gap_days} days allowed)</p>}
        <Evidence title="Supporting evidence" items={r.supporting} />
        <Evidence title="Contradicting evidence" items={r.contradicting} />
        <Observations rows={r.observations} />
      </>}
      {d && d.history.length > 0 && <div>
        <h3 className="mb-1 font-semibold text-foreground">History (stored live evaluations)</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead className="text-muted">
              <tr>
                <th className="pr-3">Evaluated</th>
                <th className="pr-3">State</th>
                <th className="pr-3">Transition</th>
                <th className="pr-3">Strength</th>
                <th className="pr-3">Data through</th>
                <th>Source vintages</th>
              </tr>
            </thead>
          <tbody>{d.history.map(h => <tr key={h.evaluation_id} className="border-t border-edge">
            <td className="pr-3">
                {stamp(h.evaluated_at)}
              </td>
              <td className="pr-3">
                {STATE_LABEL[h.state]}
              </td>
              <td className="pr-3">
                {transitionLabel(h.transition)}
              </td>
            <td className="pr-3">{strengthPercent(h.strength)}</td>
              <td className="pr-3">{h.observed_through ?? '—'}</td>
            <td className="text-muted">
                {Object.entries(h.providers).map(([k, v]) => `${k}: ${Object.values(v ?? {}).filter(x => x != null && typeof x !== 'object').slice(
                  0,
                  2
                ).join(' / ')}`).join(' · ')}
              </td>
          </tr>)}</tbody>
          </table>
        </div>
      </div>}
      <p className="text-muted">No forecast, expected return or trade is derived from this rule. <Link
        className="text-accent-text"
        to="/market-structure"
      >Market Structure</Link> · <Link
        className="text-accent-text"
        to="/inventories"
      >Inventories</Link> · <Link
        className="text-accent-text"
        to="/supply-demand"
      >Supply & Demand</Link> · <Link
        className="text-accent-text"
        to="/risk"
      >Positioning & Risk</Link></p>
    </div>
  )
}

function Evidence({ title, items }: { title: string; items: EvidenceItem[] }) {
  if (!items.length) return null
  return <div><h3 className="mb-1 font-semibold text-foreground">{title}</h3><ul className="space-y-0.5">{items.map(e => (
    <li
      key={e.label}
      className="flex flex-wrap items-center gap-2"
    >
      <Chip
        tone={triTone(e.result)}
        label={triLabel(e.result)}
      />
      <span className="text-subtle">
        {e.label}
      </span>
      {e.context && <span className="text-amber">context: {e.cadences.join('/')} data, not contemporaneous with the rule's inputs</span>}
      <span className="text-muted">{e.observations.map(o => `${formatValue(o.value, o.unit)} (${observationStamp(o)})`).join(' · ')}</span>
    </li>
  ))}</ul></div>
}
