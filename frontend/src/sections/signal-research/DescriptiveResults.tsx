import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import { DollarTable, RobustnessSection, TailTable } from './RobustnessResults'
import { useMemo, useState } from 'react'
import { useApi } from '../../hooks/useApi'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { classTone, signalRequest } from '../../lib/tradingSignals'
import { CLASS_SHORT, CLASS_TONE, checkMark, excludes, histogramBars, interval, num, pct, ratePair, share, usd, WARNING_LABEL, WARNING_TONE } from '../../lib/signalResearch'
import type { EventRow, HorizonStats, ResearchEvent, ResearchReport, ResearchSignal, RuleRow, TestClass } from '../../types/signalResearch'
import { Observations, Tree } from '../../components/SignalEvidence'
import { Chip } from '../../components/Chip'
import { Panel } from '../../components/ResearchPanel'

import { TierBadge } from './TierBadge'
import { rowAction } from '../../lib/rowAction'

const EVENT_COLOR = '#3a9fd0'
const BASE_COLOR = '#b97d24'

// Descriptive -----------------------------------------------------------------------------------------------------------
export function Descriptive({ r }: { r: ResearchReport }) {
  const [cls, setCls] = useState<'all' | TestClass>('all')
  const [open, setOpen] = useState<string | null>(null)
  const rows = useMemo(() => r.rules.filter(x => cls === 'all' || x.category === cls), [r, cls])
  return (
    <Panel bodyClassName="p-4"
      inputs={[
        'pricing',
        'eia_weekly',
        'cftc_cot'
      ]}
      title="All 32 candidate rules"
      aside="20-session horizon · independent onsets · events vs the rule's own baseline"
    >
      <div className="mb-3 flex flex-wrap items-center gap-3 text-xs">
        <label>Testability <select className="ml-1 rounded border border-edge bg-panel px-1" value={cls} onChange={e => setCls(e.target.value as typeof cls)}>
          <option value="all">All</option>{(Object.keys(r.classes) as TestClass[]).map(c => <option key={c} value={c}>{r.classes[c]}</option>)}</select></label>
        <span className="text-muted">Return = CL front-contract return after the onset; RV = forward realized volatility (annualized); large move = beyond ±2σ of trailing volatility.</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1180px] text-left text-xs">
          <thead className="text-muted"><tr>
            <th className="py-1 pr-3">Rule</th>
            <th className="pr-3">Testability</th>
            <th className="pr-3">Onsets (priced)</th>
            <th className="pr-3">Independent</th>
            <th className="pr-3">Return: events / baseline</th>
            <th className="pr-3">$/bbl: events / baseline</th>
            <th className="pr-3">Hit rate / baseline</th>
            <th className="pr-3">RV / baseline</th>
            <th className="pr-3">Large moves / baseline</th>
            <th className="pr-3">Robustness checks</th>
            <th>Stability</th>
          </tr></thead>
          <tbody>{rows.map(x => <RuleLine key={x.id} x={x} open={open === x.id} onToggle={() => setOpen(open === x.id ? null : x.id)} />)}</tbody>
        </table>
      </div>
    </Panel>
  )
}

function RuleLine({ x, open, onToggle }: { x: RuleRow; open: boolean; onToggle: () => void }) {
  const h = x.headline
  const priced = x.category !== 'insufficient'
  return <>
    <tr className="cursor-pointer border-t border-edge align-top hover:bg-hover" {...rowAction(onToggle, open)}>
      <td className="py-1.5 pr-3"><div className="flex items-center gap-2"><Chip tone={classTone(x.classification)} label={x.classification} />
        <span className="font-semibold text-foreground">{x.title}</span></div><div className="text-muted">{x.id}</div></td>
      <td className="pr-3">
        {x.tier ? <TierBadge tier={x.tier} /> : <Chip
          tone={CLASS_TONE[x.category]}
          label={CLASS_SHORT[x.category]}
          title={x.category_reason ?? x.category_label}
        />}
      </td>
      <td className="pr-3">{x.counts.onsets} ({x.counts.onsets_with_outcome}){x.event_basis === 'activated' ? <div className="text-amber">activation onsets</div> : null}</td>
      <td className="pr-3">{h.n} {priced && <Chip tone={WARNING_TONE[x.warning]} label={WARNING_LABEL[x.warning]} />}</td>
      <td className="pr-3">{priced ? `${pct(h.ret_mean)} / ${pct(h.ret_baseline)}` : '—'}</td>
      <td className="pr-3">{priced ? `${usd(h.usd_mean)} / ${usd(h.usd_baseline)}` : '—'}</td>
      <td className="pr-3">{priced && h.hit_rate != null ? `${share(h.hit_rate)} / ${share(h.hit_baseline)}` : '—'}</td>
      <td className="pr-3">{priced ? `${num(h.rv_mean)} / ${num(h.rv_baseline)}` : '—'}</td>
      <td className="pr-3">{priced ? `${share(h.large)} / ${share(h.large_baseline)}` : '—'}</td>
      <td className="pr-3">{x.verdict && x.verdict.applicable > 1 ? <span title={x.verdict.checks.map(c => `${checkMark(c)} ${c.label}`).join('\n')}>
        {x.verdict.passed}/{x.verdict.applicable}{x.verdict.robust ? <span className="text-accent-text"> robust</span> : null}</span> : '—'}</td>
      <td className="text-muted">{priced ? x.stability.note : x.category_reason ?? x.notes[0] ?? 'No usable history.'}</td>
    </tr>
    {open && <tr><td colSpan={11} className="pb-3"><RuleDetail id={x.id} /></td></tr>}
  </>
}

function RuleDetail({ id }: { id: string }) {
  const detail = useApi(signal => signalRequest<ResearchSignal>('research_signal', new URLSearchParams({ id }), 60_000, signal), [id])
  if (detail.loading) return <LoadingState label="Loading rule research…" />
  if (detail.error) return <ErrorState message={detail.error} />
  const d = detail.data
  if (!d) return null
  const rule = d.rule
  const primary = rule.horizons.find(h => h.h === 20)
  const directional = rule.classification === 'bullish' || rule.classification === 'bearish'
  return (
    <div className="mt-2 space-y-4 rounded-lg border border-edge bg-black/20 p-3 text-xs">
      {d.definition && <p className="text-subtle">{d.definition.description} <span className="text-muted">Thresholds as written: {Object.entries(d.definition.thresholds).map(([k, v]) => `${k} = ${String(v)}`).join(' · ') || 'none'}.</span></p>}
      <Feasibility d={d} />
      {rule.category === 'insufficient' && rule.counts.onsets_with_outcome === 0 ? null : <>
        <section>
          <h3 className="mb-1 font-semibold text-foreground">Outcomes by horizon ({rule.event_basis === 'confirmed' ? 'confirmed onsets' : 'activation onsets'}; intervals use independent onsets only)</h3>
          <HorizonTable rows={rule.horizons} directional={directional} />
          <p className="mt-1 text-muted">Baseline: every session in the rule's decidable window with a complete outcome. p (random) compares the event mean
            with 4,000 random same-size draws from the baseline; with 32 rules × 5 horizons, some differences will clear any threshold by chance.</p>
        </section>
        {primary?.distribution && <div className="grid gap-4 lg:grid-cols-2">
          <PairedHistogram
            title="20-session return distribution"
            unit="%"
            edges={primary.distribution.return_edges}
            event={primary.distribution.event}
            baseline={primary.distribution.baseline}
            n={primary.n_independent}
          />
          {primary.rv_distribution && <PairedHistogram
            title="20-session forward realized volatility"
            unit=" vol"
            edges={primary.rv_distribution.edges}
            event={primary.rv_distribution.event}
            baseline={primary.rv_distribution.baseline}
            n={primary.n_independent}
          />}
        </div>}
        <DollarTable rows={rule.horizons} />
        {rule.robustness && <RobustnessSection rb={rule.robustness} />}
        {rule.tail && <TailTable tail={rule.tail} title="Volatility and tail-risk outcomes (cluster-weighted, all horizons)" />}
        <div className="grid gap-4 lg:grid-cols-2">
          <section>
            <h3 className="mb-1 font-semibold text-foreground">Stability through time (20 sessions; {rule.primary_effect.measure})</h3>
            <table className="w-full text-left">
              <thead className="text-muted">
                <tr>
                  <th className="pr-3">Era</th>
                  <th className="pr-3">Independent</th>
                  <th className="pr-3">Events</th>
                  <th className="pr-3">Baseline</th>
                  <th>Excess</th>
                </tr>
              </thead>
              <tbody>
                {rule.eras.map(e => <tr
                  key={e.start}
                  className="border-t border-edge"
                >
                  <td className="pr-3">{e.start.slice(
                    0,
                    4
                  )}–{e.end.slice(
                    0,
                    4
                  )}</td>
                  <td className="pr-3">
                    {e.n}
                  </td>
                <td className="pr-3">
                    {num(
                      e.event_mean,
                      2
                    )}
                  </td>
                  <td className="pr-3">
                    {num(
                      e.baseline_mean,
                      2
                    )}
                  </td>
                  <td>
                    {num(
                      e.excess,
                      2,
                      true
                    )}
                  </td>
                </tr>)}
              </tbody>
            </table>
            <p className="mt-1 text-muted">{rule.stability.note} Onsets by year: {Object.entries(rule.counts.by_year).map(([y, n]) => `${y}: ${n}`).join(' · ') || 'none'}.</p>
          </section>
          <section>
            <h3 className="mb-1 font-semibold text-foreground">Regime at entry (20 sessions, independent onsets)</h3>
            <table className="w-full text-left">
              <thead className="text-muted">
                <tr>
                  <th className="pr-3">Regime</th>
                  <th className="pr-3">n</th>
                  <th className="pr-3">Return / baseline</th>
                  <th>RV / baseline</th>
                </tr>
              </thead>
              <tbody>{Object.entries(rule.regimes).flatMap(([kind, cells]) => Object.entries(cells).map(([label, c]) => (
                <tr key={`${kind}:${label}`} className="border-t border-edge"><td className="pr-3">{label.replace('_', ' ')}</td><td className="pr-3">{c.n}</td>
                  <td className="pr-3">{pct(c.ret)} / {pct(c.ret_baseline)}</td><td>{num(c.rv)} / {num(c.rv_baseline)}</td></tr>)))}</tbody>
            </table>
            <p className="mt-1 text-muted">Trend: sign of the 200-session return; vol: trailing 20-session RV vs its one-year median; curve: CL1 − CL2 sign. All known at entry.</p>
          </section>
        </div>
      </>}
      <Events rows={rule.events} id={rule.id} />
      <p className="text-muted">State episodes reconstructed: {d.episodes.filter(e => e.state === 'active').length} active, {d.episodes.filter(e => e.state === 'pending_confirmation').length} awaiting confirmation,
        {' '}{rule.counts.unknown_days.toLocaleString()} of {rule.counts.days.toLocaleString()} days unknown (missing, stale or non-contemporaneous inputs). Decidable {rule.counts.decided_first ?? '—'} → {rule.counts.decided_last ?? '—'}.</p>
    </div>
  )
}

function Feasibility({ d }: { d: ResearchSignal }) {
  const f = d.feasibility
  if (!f) return null
  return (
    <section className="space-y-2">
      <h3 className="flex items-center gap-2 font-semibold text-foreground">Data feasibility <Chip
        tone={CLASS_TONE[d.rule.category]}
        label={d.rule.category_label}
      /></h3>
      {d.rule.category_reason && <p className="text-amber">{d.rule.category_reason}</p>}
      {f.notes.map(n => <p key={n} className="text-amber">{n}</p>)}
      <div className="overflow-x-auto"><table className="w-full text-left">
        <thead className="text-muted">
          <tr>
            <th className="pr-3">Source</th>
            <th className="pr-3">Class</th>
            <th className="pr-3">Observations</th>
            <th className="pr-3">Vintages</th>
            <th className="pr-3">Reconstruction</th>
            <th className="pr-3">Limitations</th>
            <th>Licensing</th>
          </tr>
        </thead>
        <tbody>{f.sources.map(s => <tr key={s.id} className="border-t border-edge align-top">
          <td className="pr-3 text-subtle">
            {s.label}
            <div className="text-muted">
              {f.inputs.filter(i => i.source === s.id).map(i => `${i.metric} (${i.role.join('/')})`).join(', ')}
            </div>
          </td>
          <td className="pr-3"><Chip tone={CLASS_TONE[s.cls]} label={CLASS_SHORT[s.cls]} /></td>
          <td className="pr-3">{s.coverage?.first ?? '—'} → {s.coverage?.last ?? '—'}<div className="text-muted">{s.coverage?.observations?.toLocaleString() ?? 0} obs</div></td>
          <td className="pr-3 text-muted">{s.coverage?.release_vintages ?? s.vintages}</td>
          <td className="pr-3 text-muted">
            {s.reconstruction}
          </td>
          <td className="pr-3 text-muted">
            {s.limitations}
          </td>
          <td className="text-muted">
            {s.licensing}
          </td>
        </tr>)}</tbody>
      </table></div>
    </section>
  )
}

function HorizonTable({ rows, directional }: { rows: HorizonStats[]; directional: boolean }) {
  const fmt = (x: number) => pct(x)
  return (
    <div className="overflow-x-auto"><table className="w-full min-w-[1100px] text-left">
      <thead className="text-muted"><tr>
        <th className="pr-3">Sessions</th>
        <th className="pr-3">Onsets / independent</th>
        <th className="pr-3">Mean return [95% CI]</th>
        <th className="pr-3">Baseline mean</th>
        <th className="pr-3">Median</th>
        <th className="pr-3">p (random)</th>
        <th className="pr-3">
          {directional ? 'Hit rate vs baseline' : 'Up share vs baseline'}
        </th>
        <th className="pr-3">{directional ? 'Median MFE / MAE' : 'Median max rise / fall'}</th>
        <th className="pr-3">RV [95% CI] vs baseline</th>
        <th className="pr-3">Vol expansion</th>
        <th className="pr-3">Tail up / down</th>
        <th>Large / jump</th>
      </tr></thead>
      <tbody>{rows.map(h => {
        const ex = h.excursion
        const a = directional ? ex.favorable : ex.up
        const b = directional ? ex.adverse : ex.down
        const rv = h.volatility?.rv
        return (
          <tr key={h.h} className="border-t border-edge align-top">
            <td className="pr-3">{h.h}</td>
            <td className="pr-3">{h.n_events} / {h.n_independent} <Chip tone={WARNING_TONE[h.warning]} label={WARNING_LABEL[h.warning]} /></td>
            <td className={`pr-3 ${excludes(h.return.excess_ci) ? 'text-foreground' : ''}`}>{pct(h.return.event.mean)} <span className="text-muted">
              {interval(
                h.return.mean_ci,
                fmt
              )}
            </span></td>
            <td className="pr-3">{pct(h.return.baseline.mean)}</td>
            <td className="pr-3">{pct(h.return.event.median)} <span className="text-muted">vs {pct(h.return.baseline.median)}</span></td>
            <td className="pr-3">{h.return.p_random == null ? '—' : h.return.p_random.toFixed(3)}</td>
            <td className="pr-3">{ratePair(directional ? h.hit_rate : h.up_share)} <span className="text-muted">
              {interval(
                (directional ? h.hit_rate : h.up_share)?.ci,
                share
              )}
            </span></td>
            <td className="pr-3">{pct(
              a?.event.median,
              1,
              false
            )} / {pct(
              b?.event.median,
              1,
              false
            )} <span className="text-muted">vs {pct(
              a?.baseline.median,
              1,
              false
            )} / {pct(
              b?.baseline.median,
              1,
              false
            )}</span></td>
            <td className="pr-3">
              {rv ? <>{num(rv.event.mean)} <span className="text-muted">
                {interval(
                  rv.mean_ci,
                  x => num(x)
                )}
              </span> vs {num(rv.baseline.mean)}</> : '—'}
            </td>
            <td className="pr-3">{h.volatility ? ratePair(h.volatility.vol_ratio.expansion) : '—'}</td>
            <td className="pr-3">{ratePair(h.tails.tail_up)} / {ratePair(h.tails.tail_down)}</td>
            <td>{ratePair(h.tails.large)} / {ratePair(h.tails.jump)}</td>
          </tr>
        )
      })}</tbody></table></div>
  )
}

/** Paired histogram: events (blue) and baseline (ochre) as shares of their own samples, on shared bins. */
function PairedHistogram({ title, unit, edges, event, baseline, n }: {
  title: string;
  unit: string;
  edges: number[];
  event: number[];
  baseline: number[];
  n: number
}) {
  const bars = histogramBars(edges, event, baseline)
  const plotted = bars.map((bin, index) => ({ ...bin, slot: String(index) }))
  const ticks = ['0', String(Math.floor(bars.length / 2)), String(bars.length - 1)]
  const label = (x: number) => `${x > 0 ? '+' : ''}${x}${unit}`
  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 flex flex-wrap items-center gap-3 font-semibold text-foreground">
        {title}
        <span className="flex items-center gap-1 font-normal text-subtle"><span
          className="inline-block h-2.5 w-2.5 rounded-sm"
          style={{ background: EVENT_COLOR }}
        />Onsets (n = {n})</span>
        <span className="flex items-center gap-1 font-normal text-subtle"><span
          className="inline-block h-2.5 w-2.5 rounded-sm"
          style={{ background: BASE_COLOR }}
        />Baseline</span>
      </figcaption>
      <RowsChart
        rows={plotted}
        height={168}
        legend={false}
        x={{
          kind: 'category',
          value: 'slot',
          ticks,
          tick: value => {
            const index = Number(value),
              bin = bars[index]
            return index === 0 ? `≤ ${label(bin.high)}` : index === bars.length - 1 ? `≥ ${label(bin.low)}` : label(bin.low)
          },
        }}
        formatAxis={{ left: value => share(value) }}
        series={[
          { id: 'event', value: 'event', label: 'Onsets', kind: 'bar', color: EVENT_COLOR, barRadius: 2 },
          { id: 'baseline', value: 'baseline', label: 'Baseline', kind: 'bar', color: BASE_COLOR, barRadius: 2 },
        ]}
        ariaLabel={`${title}: onsets versus baseline, share of each sample per bin`}
        tooltip={bin => (
          <div className="rounded border border-edge bg-panel p-2 text-[11px]">
            <p>
              {label(bin.low)} to {label(bin.high)} (end bins include everything beyond)
            </p>
            <p>
              Onsets {share(bin.event)} · Baseline {share(bin.baseline)}
            </p>
          </div>
        )}
      />
    </figure>
  )
}

function Events({ rows, id }: { rows: EventRow[]; id: string }) {
  const [day, setDay] = useState<string | null>(null)
  const [all, setAll] = useState(false)
  if (!rows.length) return <p className="text-muted">No historical onsets were reconstructed for this rule.</p>
  const shown = all ? rows : rows.slice(-40)
  const o = (e: EventRow, h: number) => e.outcomes?.[h] ?? null
  return (
    <section>
      <h3 className="mb-1 font-semibold text-foreground">Historical onsets ({rows.length}){rows.length > 40 && !all ? <button
        className="ml-2 text-accent-text"
        onClick={() => setAll(true)}
      >show all</button> : null}</h3>
      <div className="max-h-96 overflow-auto"><table className="w-full min-w-[900px] text-left">
        <thead className="sticky top-0 bg-panel text-muted">
          <tr>
            <th className="pr-3">Evaluated</th>
            <th className="pr-3">State</th>
            <th className="pr-3">Entry (contract, settle)</th>
          <th className="pr-3">5d</th>
            <th className="pr-3">20d</th>
            <th className="pr-3">40d</th>
            <th className="pr-3">20d $/bbl</th>
            <th className="pr-3">20d max rise / fall</th>
            <th className="pr-3">20d RV (trailing)</th>
            <th className="pr-3">Regime</th>
            <th />
          </tr>
        </thead>
        <tbody>{shown.map(e => <tr key={e.day} className="border-t border-edge">
          <td className="pr-3">{e.day}</td>
          <td className="pr-3">{e.state.replace('_', ' ')}</td>
          <td className="pr-3">
            {e.entry ? `${e.entry} (${e.contract ?? '—'}, ${num(
              e.price,
              2
            )})` : <span className="text-muted">after CL price history</span>}
          </td>
          <td className="pr-3">
            {pct(o(
              e,
              5
            )?.ret)}
          </td>
          <td className="pr-3">
            {pct(o(
              e,
              20
            )?.ret)}
            {e.independent === false ? <span className="text-muted"> (overlaps)</span> : null}
          </td>
          <td className="pr-3">{pct(o(e, 40)?.ret)}</td>
          <td className="pr-3">{usd(o(e, 20)?.usd)}</td>
          <td className="pr-3">{pct(
            o(
              e,
              20
            )?.up,
            1
          )} / {pct(
            o(
              e,
              20
            )?.down,
            1
          )} <span className="text-muted">({usd(
            o(
              e,
              20
            )?.usd_up,
            2,
            false
          )} / {usd(
            o(
              e,
              20
            )?.usd_down,
            2,
            false
          )})</span></td>
          <td className="pr-3">{num(o(e, 20)?.rv)} ({num(e.rv20_trailing)})</td>
          <td className="pr-3 text-muted">{e.regime ? [e.regime.trend, e.regime.vol?.replace('_', ' '), e.regime.curve].filter(Boolean).join(' · ') : '—'}</td>
          <td><button className="text-accent-text" onClick={() => setDay(day === e.day ? null : e.day)}>{day === e.day ? 'hide' : 'evidence'}</button></td>
        </tr>)}</tbody>
      </table></div>
      {day && <EventDetail id={id} day={day} />}
    </section>
  )
}

function EventDetail({ id, day }: { id: string; day: string }) {
  const ev = useApi(signal => signalRequest<ResearchEvent>('research_event', new URLSearchParams({ id, day }), 60_000, signal), [id, day])
  if (ev.loading) return <LoadingState label="Recomputing the stored evaluation…" />
  if (ev.error) return <ErrorState message={ev.error} />
  const e = ev.data
  if (!e) return null
  return (
    <div className="mt-2 space-y-3 rounded border border-edge p-3">
      <p className={e.reproduce.reproducible ? 'text-subtle' : 'text-amber'}>
        Evaluated {e.evaluated_at.replace(
          'T',
          ' '
        )} · {e.reproduce.reproducible ? `reproducible: recomputing from the stored snapshot gives digest ${e.reproduce.recomputed_digest.slice(
          0,
          16
        )}` : 'NOT reproducible from the stored snapshot'} · {e.note}</p>
      <div className="grid gap-3 lg:grid-cols-3">
        <Tree title="Activation" node={e.record.activation} />
        {e.record.confirmation && <Tree title="Confirmation" node={e.record.confirmation} />}
        {e.record.invalidation && <Tree title="Invalidation" node={e.record.invalidation} />}
      </div>
      <Observations rows={e.record.observations} />
    </div>
  )
}
