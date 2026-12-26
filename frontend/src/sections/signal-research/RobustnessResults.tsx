import { useState } from 'react'
import { classTone } from '../../lib/tradingSignals'
import { checkMark, excludes, interval, num, pct, qValue, share, usd, VALIDATION_LABEL, VALIDATION_TONE } from '../../lib/signalResearch'
import type { HorizonStats, ResearchReport, Robustness, RobustTest, TailHorizon } from '../../types/signalResearch'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'

import { TierBadge } from './TierBadge'

const ci = (c: number[] | null | undefined, digits = 2) => interval(c, x => num(x, digits, true))

export function DollarTable({ rows }: { rows: HorizonStats[] }) {
  const withUsd = rows.filter(h => h.usd)
  if (!withUsd.length) return null
  return (
    <section>
      <h3 className="mb-1 font-semibold text-foreground">Dollar outcomes (USD/bbl, one barrel of the held contract through the rolls; independent onsets)</h3>
      <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Sessions</th>
            <th className="pr-3">Mean change / baseline</th>
            <th className="pr-3">Median change / baseline</th>
          <th className="pr-3">Median max rise / baseline</th>
            <th className="pr-3">Median max fall / baseline</th>
            <th>Median entry price / baseline</th>
          </tr>
        </thead>
        <tbody>{withUsd.map(h => {
          const u = h.usd!
          return (
          <tr key={h.h} className="border-t border-edge">
            <td className="pr-3">{h.h}</td>
            <td className="pr-3">{usd(u.change.event.mean)} / {usd(u.change.baseline.mean)}</td>
            <td className="pr-3">{usd(u.change.event.median)} / {usd(u.change.baseline.median)}</td>
            <td className="pr-3">{usd(u.max_rise.event.median, 2, false)} / {usd(u.max_rise.baseline.median, 2, false)}</td>
            <td className="pr-3">{usd(u.max_fall.event.median, 2, false)} / {usd(u.max_fall.baseline.median, 2, false)}</td>
            <td>{usd(u.entry_price.event.median, 2, false)} / {usd(u.entry_price.baseline.median, 2, false)}</td>
          </tr>)
        })}</tbody>
      </table></div>
      <p className="mt-1 text-muted">Dollar thresholds mean more at $30 oil than at $100: compare entry prices before reading a dollar difference as a signal effect.</p>
    </section>
  )
}

export function RobustnessSection({ rb }: { rb: Robustness }) {
  const v = rb.verdict
  const tests = Object.entries(rb.tests).flatMap(([, ms]) => Object.values(ms))
  const primary = rb.tests['20']?.[v.measure]
  return (
    <section className="space-y-2">
      <h3 className="font-semibold text-foreground">Robustness of the primary measure ({v.measure === 'rv' ? 'forward realized volatility' : 'return in the rule direction'}, 20 sessions)
        {v.robust ? <span className="ml-2 text-accent-text">passes every applicable check</span> : <span className="ml-2 text-amber">{v.passed}/{v.applicable} checks pass</span>}</h3>
      <ul className="grid gap-1 lg:grid-cols-2">
        {v.checks.map(c => <li
          key={c.key}
          className={c.passed === false ? 'text-amber' : c.passed ? 'text-subtle' : 'text-muted'}
        >
        <span className="mr-1 font-bold">{checkMark(c)}</span>{c.label} <span className="text-muted">{c.detail}</span></li>)}
      </ul>
      <div className="overflow-x-auto"><table className="w-full min-w-[1100px] text-left">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Measure</th>
            <th className="pr-3">Sessions</th>
            <th className="pr-3">Clusters (onsets)</th>
            <th className="pr-3">Events / baseline</th>
          <th className="pr-3">Excess [cluster CI]</th>
            <th className="pr-3">Year-block CI</th>
            <th className="pr-3">p</th>
            <th className="pr-3">q (BH)</th>
          <th className="pr-3">Excl. 2008 &amp; 2020</th>
            <th className="pr-3">Without most influential event</th>
            <th>Periods (excess, clusters)</th>
          </tr>
        </thead>
        <tbody>{tests.map(t => <TestLine key={`${t.measure}:${t.h}`} t={t} />)}</tbody>
      </table></div>
      {primary?.cluster_list && <details className="text-muted">
        <summary className="cursor-pointer text-subtle">Event clusters behind the primary 20-session result ({primary.cluster_list.length})</summary>
        <div className="max-h-64 overflow-auto">
          <table className="mt-1 w-full text-left">
            <thead>
              <tr>
                <th className="pr-3">First onset entry</th>
                <th className="pr-3">Last onset entry</th>
                <th className="pr-3">Onsets</th>
                <th>Cluster mean</th>
              </tr>
            </thead>
          <tbody>
              {primary.cluster_list.map(c => <tr
                key={c.first}
                className={`border-t border-edge ${primary.leave_one_out?.removed.first === c.first ? 'text-amber' : ''}`}
              >
            <td className="pr-3">
                  {c.first}
                </td>
                <td className="pr-3">
                  {c.last}
                </td>
                <td className="pr-3">
                  {c.onsets}
                </td>
                <td>
                  {num(
                    c.value,
                    2,
                    true
                  )}
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
        <p>Highlighted: the cluster whose removal moves the result furthest toward the baseline.</p>
      </details>}
      {rb.overlaps.length > 0 && <p className="text-amber">Overlaps with {rb.overlaps.map(o => `${o.other} (phi ${num(
        o.phi,
        2
      )}, ${share(o.onset_share)} of onsets coincide)`).join('; ')}: not an independent confirmation.</p>}
    </section>
  )
}

function TestLine({ t }: { t: RobustTest }) {
  const ex = t.excluding_2008_2020, loo = t.leave_one_out
  return (
    <tr className="border-t border-edge align-top">
      <td className="pr-3">{t.measure}</td><td className="pr-3">{t.h}</td><td className="pr-3">{t.n_clusters} ({t.n_onsets})</td>
      <td className="pr-3">{num(t.event, 2)} / {num(t.baseline, 2)}</td>
      <td className={`pr-3 ${excludes(t.ci) ? 'text-foreground' : ''}`}>{num(t.excess, 2, true)} <span className="text-muted">{ci(t.ci)}</span></td>
      <td className="pr-3 text-muted">{ci(t.ci_year) || '—'}</td>
      <td className="pr-3">{qValue(t.p)}</td><td className={`pr-3 ${t.q != null && t.q <= 0.1 ? 'text-cyan' : ''}`}>{qValue(t.q)}</td>
      <td className="pr-3">{num(ex.excess, 2, true)} <span className="text-muted">{ci(ex.ci)} n {ex.n_clusters}</span></td>
      <td className="pr-3">{loo ? <>{num(loo.excess, 2, true)} <span className="text-muted">{ci(loo.ci)} w/o {loo.removed.first}</span></> : '—'}</td>
      <td className="text-muted">{t.periods.map(p => `${p.label}: ${p.n_clusters >= 5 ? num(p.excess, 2, true) : '—'} (${p.n_clusters})`).join(' · ')}</td>
    </tr>
  )
}

const TAIL_ROWS = ['rv', 'abs_ret', 'mae_pct', 'mfe_pct', 'mae_usd', 'mfe_usd', 'end_abs_3', 'end_abs_5', 'end_abs_10', 'touch_down_3', 'touch_down_5',
  'touch_down_10', 'touch_up_3', 'touch_up_5', 'touch_up_10', 'below_p05', 'below_p10', 'above_p90', 'above_p95', 'ovx_entry', 'rv_minus_ovx',
  'rv_over_ovx', 'rv_above_ovx', 'price_entry']

export function TailTable({ tail, title }: { tail: Record<string, TailHorizon>; title: string }) {
  const hs = Object.keys(tail).filter(h => tail[h])
  if (!hs.length) return null
  const first = tail[hs[0]]!
  const names = TAIL_ROWS.filter(n => hs.some(h => tail[h]!.measures[n]))
  const cell = (h: string, n: string) => {
    const m = tail[h]?.measures[n]
    if (!m || m.event == null) return <span className="text-muted">—</span>
    const f = (x: number | null) => m.kind === 'rate' ? share(x) : num(x, 2)
    const sig = m.q != null && m.q <= 0.1
    return <span
      className={sig ? 'text-cyan' : excludes(m.ci) ? 'text-foreground' : ''}
      title={`q ${qValue(m.q)} · p ${qValue(m.p)} · ${m.n_clusters} clusters`}
    >
      {f(m.event)} <span className="text-muted">vs {f(m.baseline)}</span></span>
  }
  return (
    <section>
      <h3 className="mb-1 font-semibold text-foreground">{title}</h3>
      <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Measure (events vs baseline)</th>
            {hs.map(h => <th
              key={h}
              className="pr-3"
            >{h} sessions ({tail[h]!.n_clusters} clusters)</th>)}
          </tr>
        </thead>
        <tbody>
          {names.map(n => <tr
            key={n}
            className="border-t border-edge"
          >
            <td className="pr-3 text-subtle">
              {hs.map(h => tail[h]!.measures[n]?.label).find(Boolean) ?? first.measures[n]?.label}
            </td>
          {hs.map(h => <td key={h} className="pr-3">{cell(h, n)}</td>)}
          </tr>)}
        </tbody>
      </table></div>
      <p className="mt-1 text-muted">Bright: 95% interval of the difference excludes the baseline; cyan: also Benjamini-Hochberg q ≤ 0.10 across the whole
        tail-risk family. Rates use a Wilson interval and an exact
        binomial test on the cluster count. Excursions use daily settlements, not intraday extremes. OVX rows compare
        a USO options index with CL realized volatility:
        a volatility measurement, not an executable options-selling profit (no premium, skew, hedging cost, path or margin is modelled).</p>
    </section>
  )
}

export function RobustnessView({ r }: { r: ResearchReport }) {
  const v = r.validation, rob = r.robustness, audit = r.prices.audit
  const [pick, setPick] = useState(r.priority?.[0]?.id ?? '')
  if (!v || !rob) return <Panel bodyClassName="p-4"
    inputs={[
      'pricing',
      'eia_weekly',
      'cftc_cot'
    ]}
    title="Robustness"
  >
    <p className="text-xs text-amber">This research run predates the robustness analysis; run <code>python -m backend.analytics.trading_signals.research reanalyze</code>.</p>
  </Panel>
  const chosen = r.priority?.find(p => p.id === pick)
  return <>
    <Panel bodyClassName="p-4"
      inputs={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title="Validation ranking after robustness checks"
      aside="which rules merit further validation, not trades · candidates are never promoted automatically"
    >
      <p className="mb-2 text-xs text-muted">{v.method} Benjamini-Hochberg family: {rob.tests.all} tests (every rule with ≥ {rob.min_clusters} clusters × 5/10/20/40 sessions × its measures); q ≤ {rob.fdr}.
        A cluster is one independent event: onsets whose forward windows overlap count once.</p>
      <div className="overflow-x-auto"><table className="w-full min-w-[1200px] text-left text-xs">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">#</th>
            <th className="pr-3">Rule</th>
            <th className="pr-3">Evidence</th>
            <th className="pr-3">Measure</th>
          <th className="pr-3">Clusters (onsets)</th>
            <th className="pr-3">Excess [cluster CI]</th>
            <th className="pr-3">Year-block CI</th>
            <th className="pr-3">p</th>
            <th className="pr-3">q all / q primary</th>
          <th className="pr-3">Checks</th>
            <th className="pr-3">Group</th>
            <th>Failed checks</th>
          </tr>
        </thead>
        <tbody>{v.items.map(x => <tr key={x.id} className="border-t border-edge align-top">
          <td className="pr-3">{x.rank}</td>
          <td className="pr-3"><Chip tone={classTone(x.classification)} label={x.classification} /> <span className="text-foreground">{x.id}</span>
            {x.overlaps.length > 0 && <div className="text-muted">overlaps {x.overlaps.join(', ')}</div>}</td>
          <td className="pr-3"><TierBadge tier={x.tier} /></td>
          <td className="pr-3">{x.measure === 'rv' ? 'fwd RV' : 'directional return'}</td>
          <td className="pr-3">{x.clusters} ({x.onsets})</td>
          <td className={`pr-3 ${excludes(x.ci) ? 'text-foreground' : ''}`}>{num(x.excess, 2, true)} <span className="text-muted">{ci(x.ci)}</span></td>
          <td className="pr-3 text-muted">{ci(x.ci_year) || '—'}</td>
          <td className="pr-3">{qValue(x.p)}</td><td className="pr-3">{qValue(x.q)} / {qValue(x.q_primary)}</td>
          <td className="pr-3">{x.applicable > 1 ? `${x.passed}/${x.applicable}` : '—'}</td>
          <td className="pr-3">
            <Chip tone={VALIDATION_TONE[x.group]} label={VALIDATION_LABEL[x.group]} />
            {x.first_method_ci_excluded && x.group !== 'further_validation' ? <div className="text-amber">first method: interval excluded baseline</div> : null}
          </td>
          <td className="text-muted">{x.failed.join('; ') || '—'}</td></tr>)}</tbody>
      </table></div>
    </Panel>
    {r.priority && r.priority.length > 0 && <Panel bodyClassName="p-4" inputs={['pricing']} title="Volatility and tail-risk studies" aside={
      <select className="rounded border border-edge bg-panel px-1 text-xs" value={pick} onChange={e => setPick(e.target.value)} aria-label="Rule">
        {r.priority.map(p => <option key={p.id} value={p.id}>{p.id}</option>)}</select>}>
      {chosen && <div className="space-y-2 text-xs">
        <p className="flex items-center gap-2"><span className="font-semibold text-foreground">{chosen.title}</span><TierBadge tier={chosen.tier} />
          <span className="text-muted">tail-risk family: {rob.tests.tail} tests</span></p>
        {chosen.profile && <p className="text-muted">Horizons whose interval excludes the baseline: {Object.entries(chosen.profile).map(([k, p]) =>
          `${k} ${p.horizons_excluding_baseline.length ? p.horizons_excluding_baseline.join('/') : 'none'}`).join(' · ')}.</p>}
        <TailTable tail={chosen.tail} title="Cluster-weighted events vs baseline" />
      </div>}
    </Panel>}
    <Panel bodyClassName="p-4" inputs={['pricing', 'eia_weekly', 'cftc_cot']} title="Overlapping and correlated rules">
      <p className="mb-2 text-xs text-muted">{rob.overlap.note}</p>
      <table className="w-full text-left text-xs">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Rule A</th>
            <th className="pr-3">Rule B</th>
            <th className="pr-3">phi</th>
        <th className="pr-3">A onsets near B</th>
            <th>B onsets near A</th>
          </tr>
        </thead>
        <tbody>
          {rob.overlap.pairs.map(p => <tr
            key={`${p.a}:${p.b}`}
            className="border-t border-edge"
          >
            <td className="pr-3">{p.a} ({p.onsets_a})</td>
            <td className="pr-3">{p.b} ({p.onsets_b})</td>
          <td className="pr-3">{num(p.phi, 2)}</td>
            <td className="pr-3">{share(p.onset_share_a)}</td>
            <td>{share(p.onset_share_b)}</td>
          </tr>)}
        </tbody>
      </table>
    </Panel>
    {audit && <Panel bodyClassName="p-4" inputs={['pricing', 'ibkr_futures_history']} title="CL return series audit" aside="raw rank-1 levels vs back-adjusted vs contract holding">
      <div className="space-y-2 text-xs">
        <p className="text-muted">{audit.note} Non-positive settlements in the file: {audit.nonpositive_settlements.map(x => `${x.day} contract ${x.rank} ${usd(x.price)}`).join(', ') || 'none'};
          held contract never below {audit.held_min_price ? usd(
            audit.held_min_price[0],
            2,
            false
          ) : '—'} and never closer than {audit.min_sessions_to_last_trade_held ?? '—'} sessions to its last trade.
          Reference expiries: {audit.reference_expiries.map(x => `${x.contract} ${x.exchange} ${x.ok ? '✓' : '✗ ' + (x.inferred ?? '—')}`).join(', ')}.
          Calendar corrections: {audit.calendar_corrections.repeated_rows} repeated rows ({Object.entries(audit.calendar_corrections.repeated_rows_by_reason).map(([k, n]) => `${n} ${k}`).join(', ')});
          expiries moved: {audit.calendar_corrections.expiries_changed.map(x => x.corrected ? `→ ${x.corrected}` : `${x.uncorrected}`).join(' ')}.</p>
        <div className="overflow-x-auto"><table className="w-full min-w-[960px] text-left">
          <thead className="text-muted">
            <tr>
              <th className="pr-3">Window</th>
              <th className="pr-3">Contracts held</th>
              <th className="pr-3">Raw rank-1 change</th>
              <th className="pr-3">Raw rank-1 worst day</th>
            <th className="pr-3">Holding change</th>
              <th className="pr-3">Holding worst day</th>
              <th>Back-adjusted change</th>
            </tr>
          </thead>
          <tbody>{audit.stress_windows.map(w => <tr key={w.start} className="border-t border-edge align-top">
            <td className="pr-3 text-subtle">
              {w.label}
              <div className="text-muted">{w.start} → {w.end}</div>
            </td>
            <td className="pr-3">
              {w.contracts.join(', ')}
            </td>
            <td className="pr-3">{usd(w.rank1_change_usd)} ({pct(
              w.rank1_change_pct,
              1
            )}){w.rank1_nonpositive_days.length ? <div className="text-amber">non-positive: {w.rank1_nonpositive_days.join(', ')}</div> : null}</td>
            <td className="pr-3">{pct(w.rank1_worst_day_pct, 1)}</td>
            <td className="pr-3">{usd(w.holding_usd)} ({pct(w.holding_pct, 1)})</td>
            <td className="pr-3">{pct(w.holding_worst_day_pct, 1)}</td>
            <td>{usd(w.back_adjusted_change)}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="text-muted">Every session's held contract, rank and both return bases: <code>reports/signal_research_cl_contracts.csv</code>.</p>
      </div>
    </Panel>}
  </>
}
