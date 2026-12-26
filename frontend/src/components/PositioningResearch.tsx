import { CompactSegmented } from './Controls'
import { useMemo, useState } from 'react'
import { RowsChart, parseChartDash, ChartRowTooltip } from '@savytskyi/charts/views/RowsChart'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import {
  boxDomain, boxRows, curveRows, describeTest, DIVERGENCE_OPTIONS, FEATURE_OPTIONS, GROUP_LABELS, hypLabel, numFmt, pctFmt, rankedTests, rejectedHypotheses, selectionFor, selectionIds, STATUS_STYLE, testIndex, type Selection
} from '../lib/positioningResearch'
import { ErrorState, LoadingState } from './LoadingState'
import type { Market, PositioningResearch, Status, Test } from '../types/positioningResearch'
import { DataFreshness } from './DataFreshness'
import { rowAction } from '../lib/rowAction'
import { pValue } from '../lib/numbers'

// COT Positioning Predictability (research) on Market Pulse: does CFTC/ICE trader positioning predict CL returns after
// publication? Collapsed and loaded only when opened. Every number comes from the cached Python study
// (python -m backend.analytics.positioning_research.api build); this panel only presents it.

const NET = '#4cc9f0'
const GROSS = '#8b98a8'
const LONG_ONLY = '#f5b942'

function Badge({ status }: { status: Status }) {
  const s = STATUS_STYLE[status]
  return <span className={`inline-block whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] font-semibold ${s.className}`}>{s.label}</span>
}

function H4({ children }: { children: React.ReactNode }) {
  return <h4 className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">{children}</h4>
}

function Verdict({ data }: { data: PositioningResearch }) {
  const v = data.verdict
  const supported = v.counts.supported > 0
  return (
    <div className={`rounded-lg border px-3 py-2 text-[12px] leading-5 ${supported ? 'border-positive/40 bg-positive/5 text-foreground' : 'border-amber/40 bg-amber/5 text-foreground'}`}>
      <p className="font-semibold text-foreground">
        {!v.tests ? 'Insufficient history' : supported ? 'Statistically supported relationships found' : 'No relationship passed every check'}
      </p>
      <p>{v.text}</p>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {(['supported', 'fragile', 'rejected', 'insufficient'] as Status[]).map(s => (
          <span key={s} className={`rounded border px-1.5 py-0.5 text-[10px] ${STATUS_STYLE[s].className}`}>{STATUS_STYLE[s].label}: {v.counts[s]}</span>
        ))}
      </div>
      <p className="mt-1.5 text-[10px] text-muted">
        “Supported” requires every pre-registered check: q ≤ {data.settings.q_support} in sample and out of sample (Benjamini-Hochberg over all {v.tests} tests), survives momentum/term-structure/volatility controls, walk-forward profitable after base and stress costs,
          same sign in ≥ 3 of 4 eras, and holds without 2008/2020.
        P-value calibration: with features shifted ≥ 1 year against returns, {pctFmt(data.null.reject_05, 1, false)} of {data.null.tests} null tests reject at 5% ({pctFmt(data.null.reject_01, 1, false)} at 1%).
      </p>
      {data.stale ? <p className="mt-1 text-[11px] text-amber">The stored COT inputs or study method have changed. Re-run <code>python -m backend.analytics.positioning_research.api build</code>.</p> : null}
    </div>
  )
}

function RangeRow({ label, n, q, mean, domain, note, tone }: {
  label: string;
  n: number;
  q: Record<string, number>;
  mean: number;
  domain: [number, number];
  note: string;
  tone?: string
}) {
  const x = (v: number) => `${((v - domain[0]) / (domain[1] - domain[0])) * 100}%`
  const clamp = (v: number) => Math.min(domain[1], Math.max(domain[0], v))
  return (
    <div className="grid grid-cols-[minmax(6rem,9rem)_1fr_minmax(7rem,11rem)] items-center gap-2 text-[11px]">
      <span className="text-subtle">{label}<span className="block text-[10px] text-muted">n {n}</span></span>
      <div className="relative h-6">
        <div className="absolute inset-y-0 w-px bg-muted" style={{ left: x(0) }} />
        <div className="absolute top-1/2 h-px bg-line" style={{ left: x(clamp(q['5'])), width: `calc(${x(clamp(q['95']))} - ${x(clamp(q['5']))})` }} />
        <div
          className="absolute top-1 h-4 rounded-sm opacity-70"
          style={{
            left: x(clamp(q['25'])),
            width: `calc(${x(clamp(q['75']))} - ${x(clamp(q['25']))})`,
            background: tone ?? '#4cc9f0'
          }}
        />
        <div className="absolute top-0.5 h-5 w-0.5 bg-foreground" style={{ left: x(clamp(q['50'])) }} title={`median ${pctFmt(q['50'])}`} />
        <div
          className="absolute top-2 h-2 w-2 -translate-x-1 rounded-full border border-edge bg-amber"
          style={{ left: x(clamp(mean)) }}
          title={`mean ${pctFmt(mean)}`}
        />
      </div>
      <span className="font-mono text-[10px] text-subtle">{note}</span>
    </div>
  )
}

function DistributionChart({ data, sel }: { data: PositioningResearch; sel: Selection }) {
  const rows = boxRows(data, sel)
  if (!rows.length) return <p className="text-[11px] text-muted">No distribution for this selection.</p>
  const domain = boxDomain(rows)
  const tone: Record<string, string> = { low: '#ff6b6b', neutral: '#8b98a8', high: '#37d39a', all: '#4cc9f0' }
  return (
    <div className="space-y-1.5">
      {rows.map(r => <RangeRow key={r.key} label={r.label} n={r.n} q={r.q} mean={r.mean} domain={domain} tone={tone[r.key]}
        note={`mean ${pctFmt(r.mean)} · med ${pctFmt(r.median)} · up ${(r.hit * 100).toFixed(0)}%`} />)}
      <div className="grid grid-cols-[minmax(6rem,9rem)_1fr_minmax(7rem,11rem)] gap-2 text-[10px] text-muted">
        <span />
        <div className="flex justify-between font-mono"><span>{pctFmt(domain[0], 0)}</span><span>0</span><span>{pctFmt(domain[1], 0)}</span></div>
        <span />
      </div>
      <p className="text-[10px] text-muted">CL log return from the first settlement after publication to {data.settings.horizon_labels[String(sel.h)]} later. Whisker 5th–95th, box 25th–75th, white tick median, amber dot mean. Percentile buckets use each report's
        trailing 3-year percentile (point in time). Overlapping windows: see the independent-event counts in the table.</p>
    </div>
  )
}

function QuintileChart({ t }: { t: Test }) {
  const qs = t.insample?.quintiles ?? []
  if (!qs.length) return null
  const rows = qs.map((q, index) => ({ ...q, quintile: index + 1 })).filter(q => q.n > 0 && q.mean != null)
  const m = Math.max(0.01, ...rows.flatMap(q => [Math.abs(q.mean!), ...(q.mean_ci ?? []).map(Math.abs)])) * 1.15
  const domain: [number, number] = [-m, m]
  const x = (v: number) => `${((v - domain[0]) / (domain[1] - domain[0])) * 100}%`
  const lab = (r: [number | null, number | null] | undefined) => !r ? '' : r[0] == null ? `z ≤ ${numFmt(r[1])}` : r[1] == null ? `z > ${numFmt(r[0])}` : `${numFmt(r[0])} < z ≤ ${numFmt(r[1])}`
  return (
    <div className="space-y-1.5">
      {rows.map((q, k) => (
        <div key={k} className="grid grid-cols-[minmax(6rem,9rem)_1fr_minmax(7rem,11rem)] items-center gap-2 text-[11px]">
          <span className="text-subtle">Q{q.quintile}<span className="block text-[10px] text-muted">{lab(q.range)} · n {q.n}</span></span>
          <div className="relative h-6">
            <div className="absolute inset-y-0 w-px bg-muted" style={{ left: x(0) }} />
            <div
              className="absolute top-1 h-4 rounded-sm"
              style={{
                left: x(Math.min(
                  0,
                  q.mean!
                )),
                width: `calc(${x(Math.max(
                  0,
                  q.mean!
                ))} - ${x(Math.min(
                  0,
                  q.mean!
                ))})`,
                background: q.mean! >= 0 ? '#37d39a' : '#ff6b6b',
                opacity: 0.7
              }}
            />
            {q.mean_ci ? <div
              className="absolute top-1/2 h-px bg-foreground"
              style={{
                left: x(Math.max(
                  domain[0],
                  q.mean_ci[0]
                )),
                width: `calc(${x(Math.min(
                  domain[1],
                  q.mean_ci[1]
                ))} - ${x(Math.max(
                  domain[0],
                  q.mean_ci[0]
                ))})`
              }}
            /> : null}
          </div>
          <span className="font-mono text-[10px] text-subtle">mean {pctFmt(q.mean)} · up {pctFmt(q.hit, 0, false)}</span>
        </div>
      ))}
      <p className="text-[10px] text-muted">Mean forward CL log return by feature quintile (fixed standard-normal cut-offs on the point-in-time z-score), with a
        95% block-bootstrap interval. Description only: the test is the HAC slope below.</p>
    </div>
  )
}

function Checks({ data, t }: { data: PositioningResearch; t: Test }) {
  if (!t.checks) return null
  const core = new Set(data.settings.core_checks)
  return (
    <ul className="grid gap-x-4 gap-y-0.5 text-[11px] sm:grid-cols-2">
      {Object.entries(t.checks).map(([k, ok]) => (
        <li key={k} className={ok ? 'text-positive' : 'text-muted'}>
          <span className="mr-1 font-mono">
            {ok ? '✓' : '✗'}
          </span>
          {data.settings.check_labels[k] ?? k}
          {core.has(k) ? '' : <span className="text-[10px] text-muted"> (informative)</span>}
        </li>
      ))}
    </ul>
  )
}

function StatsTable({ data, tests }: { data: PositioningResearch; tests: Test[] }) {
  const ev = tests.filter(t => t.insample)
  if (!ev.length) return <p className="text-[11px] text-muted">Too few events for this selection.</p>
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-left text-[11px]">
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            <th className="py-1 pr-2">Test</th>
            <th className="pr-2">Status</th>
            <th className="pr-2">Effect</th>
            <th className="pr-2">95% CI / t</th>
            <th className="pr-2">Hit</th>
            <th className="pr-2">n (indep.)</th>
            <th className="pr-2">Avg drawdown</th>
            <th className="pr-2">p</th>
            <th className="pr-2">q (BH)</th>
            <th className="pr-2">p w/ controls</th>
            <th className="pr-2">OOS net SR</th>
            <th>OOS q</th>
          </tr>
        </thead>
        <tbody className="font-mono text-subtle">
          {ev.map(t => {
            const i = t.insample!
            const hyp = data.hypotheses.find(h => h.id === t.hyp)!
            const ext = hyp.kind !== 'continuous'
            const b = t.sim?.base
            return (
              <tr key={t.id} className="border-t border-edge/60">
                <td className="py-1 pr-2 font-sans">{ext ? (hyp.kind === 'extreme_high' ? 'High vs neutral' : 'Low vs neutral') : 'Slope per 1 sd'}</td>
                <td className="pr-2"><Badge status={t.status} /></td>
                <td className="pr-2">{pctFmt(i.effect, 2)}</td>
                <td className="pr-2">{ext ? (i.ci_neutral ? `${pctFmt(i.ci_neutral[0])} … ${pctFmt(i.ci_neutral[1])}` : '—') : `t ${numFmt(i.t_hac)}`}</td>
                <td className="pr-2">
                  {ext && i.event?.hit != null ? `${(i.event.hit * 100).toFixed(0)}% vs ${((i.neutral?.hit ?? 0) * 100).toFixed(0)}%` : i.ic != null ? `IC ${numFmt(i.ic)}` : '—'}
                </td>
                <td className="pr-2">{i.n} ({i.n_indep})</td>
                <td className="pr-2">{ext ? pctFmt(i.event?.mae_mean) : '—'}</td>
                <td className="pr-2">{pValue(i.p)}</td>
                <td className={`pr-2 ${t.q != null && t.q <= data.settings.q_support ? 'text-positive' : ''}`}>{pValue(t.q)}</td>
                <td className="pr-2">{pValue(i.controls?.p)}</td>
                <td className="pr-2">{numFmt(b?.sharpe_net)}</td>
                <td>{pValue(t.q_oos)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function EquityCurve({ data, t }: { data: PositioningResearch; t: Test }) {
  const b = t.sim?.base
  const id = b ? t.id : null
  const curve = useApi(signal => id ? api.positioningResearchCurve(id, signal) : Promise.resolve(null), [id])
  const current = curve.data?.test === id ? curve.data : null
  const rows = useMemo(() => curveRows(current), [current])
  const [showLong, setShowLong] = useState(false)
  const s = t.sim?.stress
  if (!b) return <p className="text-[11px] text-muted">{t.simulation_reason ?? `No walk-forward history (fewer than ${data.settings.min_train} matured training decisions).`}</p>
  return (
    <div className="space-y-1">
      <div className="grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4 lg:grid-cols-6">
        {[
          ['Net ann. return', pctFmt(b.ann_return_net)], ['Net Sharpe (base / stress)', `${numFmt(b.sharpe_net)} / ${numFmt(s?.sharpe_net)}`],
          ['Alpha vs CL (t)', `${pctFmt(b.alpha_ann)} (${numFmt(b.alpha_t)})`], ['Max drawdown', pctFmt(-b.max_dd_net, 0)],
          ['Trades · hit', `${b.trades} · ${b.trade_hit == null ? '—' : (b.trade_hit * 100).toFixed(0) + '%'}`], ['Costs paid', pctFmt(-b.total_cost)]
        ].map(([k, v]) => <div
          key={k}
          className="rounded border border-edge px-2 py-1"
        >
          <p className="text-[10px] text-muted">
            {k}
          </p>
          <p className="font-mono text-foreground">
            {v}
          </p>
        </div>)}
      </div>
      <div className="h-56">
        {curve.error ? <ErrorState message={curve.error} /> : !current ? <LoadingState label="Loading the walk-forward curve…" /> : (
          <RowsChart
            rows={rows}
            height={'100%'}
            x={{ kind: 'category', value: 'date', tick: (d: string) => d.slice(0, 4) }}
            formatAxis={{ left: (v: number) => `${v.toFixed(0)}%` }}
            legend={true}
            references={[{ value: 0, color: '#475569', label: '' }]}
            series={[
              {
                id: 'net',
                value: 'net',
                label: 'Strategy, net of base costs',
                color: NET,
                width: 1.5,
                interpolation: 'monotone' as const,
              },
              {
                id: 'gross',
                value: 'gross',
                label: 'Strategy, gross',
                color: GROSS,
                width: 1,
                dash: parseChartDash('3 3'),
                interpolation: 'monotone' as const,
              },
              ...(showLong
                ? [
                    {
                      id: 'longOnly',
                      value: 'longOnly',
                      label: 'Long CL (reference)',
                      color: LONG_ONLY,
                      width: 1,
                      interpolation: 'monotone' as const,
                    },
                  ]
                : []),
            ]}
            tooltip={(row, label, entries) => (
              <ChartRowTooltip
                row={row}
                label={label}
                entries={entries}
                format={(v, name) => [`${Number(v).toFixed(1)}%`, String(name)]}
                formatLabel={d => formatDate(String(d))}
              />
            )}
          />
        )}
      </div>
      <label className="flex items-center gap-1.5 text-[11px] text-muted">
        <input
          type="checkbox"
          checked={showLong}
          onChange={e => setShowLong(e.target.checked)}
        /> Show long CL over the same span (flat across missing returns)
      </label>
      <p className="text-[10px] text-muted">Out of sample from {formatDate(b.first)}: each week the direction is re-estimated only from decisions whose outcomes were known by the release day, the position (±1 notional, {t.h / 5} overlapping tranche{t.h > 5 ? 's' : ''} of {t.h} sessions) is entered at the next settlement, and costs are charged on every change and roll. Cumulative additive
        returns on one unit of notional. One-sided p {pValue(t.p_oos)}, q {pValue(t.q_oos)}.</p>
    </div>
  )
}

function Regimes({ data, t }: { data: PositioningResearch; t: Test }) {
  const r = t.insample?.regimes ?? {}
  const keys = Object.keys(r)
  if (!keys.length) return null
  const hyp = data.hypotheses.find(h => h.id === t.hyp)
  const ext = hyp?.kind !== 'continuous'
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[480px] text-left text-[11px]">
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            <th className="py-1 pr-2">Regime at decision</th>
            <th className="pr-2">n</th>
            <th className="pr-2">
              {ext ? 'Event − neutral' : 'Slope per 1 sd'}
            </th>
            <th>
              {ext ? 'Independent events' : 't (HAC)'}
            </th>
          </tr>
        </thead>
        <tbody className="font-mono text-subtle">
          {keys.map(k => {
            const v = r[k]
            const eff = ext ? v.diff : v.slope
            const same = eff != null && Math.sign(eff) === Math.sign(t.insample!.effect)
            return <tr key={k} className="border-t border-edge/60"><td className="py-1 pr-2 font-sans">{k}</td><td className="pr-2">{v.n}</td>
              <td className={`pr-2 ${same ? 'text-foreground' : 'text-negative'}`}>{pctFmt(eff, 2)}</td><td>{ext ? v.n_indep : numFmt(v.t)}</td></tr>
          })}
          {t.insample?.ex_crisis ? <tr className="border-t border-edge/60">
            <td className="py-1 pr-2 font-sans">Excluding 2008 and 2020</td>
            <td className="pr-2">
              {t.insample.ex_crisis.n}
            </td>
            <td className="pr-2">{pctFmt(t.insample.ex_crisis.effect, 2)}</td>
            <td>p {pValue(t.insample.ex_crisis.p)}</td>
          </tr> : null}
        </tbody>
      </table>
      <p className="text-[10px] text-muted">Red: opposite sign to the full-sample effect. Regimes are read at the decision day: 20-session volatility vs its
        trailing-year median, 12-week momentum sign, front calendar spread sign.</p>
    </div>
  )
}

function Explorer({ data, sel, setSel }: { data: PositioningResearch; sel: Selection; setSel: (s: Selection) => void }) {
  const idx = useMemo(() => testIndex(data), [data])
  const ids = selectionIds(sel)
  const tests = [ids.high, ids.low, ids.continuous].filter((x): x is string => !!x).map(id => idx.get(`${id}@${sel.h}`)).filter((t): t is Test => !!t)
  const focus = sel.side ?? 'high'
  const primary = ids.continuous ? tests[0] : tests.find(t => t.hyp.endsWith(`extreme_${focus}`))
  const isDiv = sel.group === 'div'
  const featureOptions = isDiv
    ? DIVERGENCE_OPTIONS.filter(d => d.markets.includes(sel.market)).flatMap(d => [
      {
        value: d.id,
        label: d.label
      },
      {
        value: `extreme:${d.id}`,
        label: `${d.label} · extremes`
      }
    ])
    : FEATURE_OPTIONS.map(({ id, label }) => ({ value: id, label }))
  const setGroup = (g: string) => setSel({ ...sel, group: g, feature: g === 'div' ? 'mm_pmpu' : 'extreme' })
  const setMarket = (m: Market) => setSel({ ...sel, market: m, feature: isDiv && sel.feature.includes('wti_brent') ? 'mm_pmpu' : sel.feature })
  return (
    <section className="space-y-3 rounded-lg border border-edge p-3">
      <div className="flex flex-wrap gap-2">
        <CompactSegmented variant="radio" wrap
          label="Market"
          value={sel.market}
          onChange={setMarket}
          options={[
            {
              value: 'wti' as Market,
              label: 'NYMEX WTI COT'
            },
            {
              value: 'brent' as Market,
              label: 'ICE Brent COT'
            }
          ]}
        />
        <CompactSegmented variant="radio" wrap label="Category" value={sel.group} onChange={setGroup} options={Object.entries(GROUP_LABELS).map(([id, label]) => ({ value: id, label }))} />
        <CompactSegmented variant="radio" wrap
          label="Horizon"
          value={sel.h}
          onChange={h => setSel({
            ...sel,
            h
          })}
          options={data.settings.horizons.map(h => ({
            value: h,
            label: data.settings.horizon_labels[String(h)]
          }))}
        />
      </div>
      <CompactSegmented variant="radio" wrap label="Feature" value={sel.feature} onChange={f => setSel({ ...sel, feature: f })} options={featureOptions} />
      <h3 className="text-sm font-semibold text-foreground">{primary ? hypLabel(
        data,
        primary.hyp
      ).replace(
        / (above|below) the (90th|10th).*$/,
        ''
      ) : '—'} → CL return over {data.settings.horizon_labels[String(sel.h)]}</h3>
      {ids.continuous ? (primary ? <QuintileChart t={primary} /> : null) : <DistributionChart data={data} sel={sel} />}
      <StatsTable data={data} tests={tests} />
      {!ids.continuous ? <CompactSegmented variant="radio" wrap
        label="Side"
        value={focus}
        onChange={side => setSel({ ...sel, side })}
        options={[
          {
            value: 'high' as const,
            label: 'High extreme: checks & walk-forward'
          },
          {
            value: 'low' as const,
            label: 'Low extreme: checks & walk-forward'
          }
        ]}
      /> : null}
      {primary ? <>
        <p className="text-[11px] leading-4 text-subtle">{describeTest(data, primary)} {primary.status === 'supported' ? '' : primary.status === 'fragile'
          ? 'It passes some checks but not all, so it is a research lead, not a signal.' : 'The data does not support a predictive relationship.'}</p>
        <div><H4>Pre-registered checks</H4><Checks data={data} t={primary} /></div>
        <div><H4>Walk-forward, after costs</H4><EquityCurve data={data} t={primary} /></div>
        <div><H4>Regimes and eras</H4><Regimes data={data} t={primary} /></div>
      </> : <p className="text-[11px] text-muted">No test for this selection.</p>}
    </section>
  )
}

function Ranked({ data, onPick }: { data: PositioningResearch; onPick: (t: Test) => void }) {
  const [all, setAll] = useState(false)
  const leads = rankedTests(data).filter(t => all || t.status === 'supported' || t.status === 'fragile')
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
        <H4>Ranked relationships</H4>
        <button
          className="text-[11px] text-accent-text hover:underline"
          onClick={() => setAll(!all)}
        >
          {all ? 'Show leads only' : `Show all ${data.verdict.tests}`}
        </button>
      </div>
      <div className="max-h-96 overflow-auto">
        <table className="w-full min-w-[760px] text-left text-[11px]">
          <thead className="sticky top-0 bg-panel text-[10px] uppercase tracking-wider text-muted">
            <tr>
              <th className="py-1 pr-2">#</th>
              <th className="pr-2">Relationship</th>
              <th className="pr-2">Horizon</th>
              <th className="pr-2">Status</th>
              <th className="pr-2">Effect</th>
              <th className="pr-2">p</th>
              <th className="pr-2">q</th>
              <th className="pr-2">Controls p</th>
              <th className="pr-2">OOS SR net</th>
              <th className="pr-2">OOS q</th>
              <th className="pr-2">Eras</th>
              <th>Checks</th>
            </tr>
          </thead>
          <tbody className="text-subtle">
            {leads.map((t, k) => (
              <tr key={t.id} className="cursor-pointer border-t border-edge/60 hover:bg-hover/40" {...rowAction(() => onPick(t))}>
                <td className="py-1 pr-2 font-mono text-muted">{k + 1}</td>
                <td className="pr-2">{hypLabel(data, t.hyp)}</td>
                <td className="pr-2 font-mono">{data.settings.horizon_labels[String(t.h)]}</td>
                <td className="pr-2"><Badge status={t.status} /></td>
                <td className="pr-2 font-mono">{pctFmt(t.insample?.effect, 2)}</td>
                <td className="pr-2 font-mono">{pValue(t.insample?.p)}</td>
                <td className="pr-2 font-mono">{pValue(t.q)}</td>
                <td className="pr-2 font-mono">{pValue(t.insample?.controls?.p)}</td>
                <td className="pr-2 font-mono">{numFmt(t.sim?.base?.sharpe_net)}</td>
                <td className="pr-2 font-mono">{pValue(t.q_oos)}</td>
                <td className="pr-2 font-mono">{t.eras_agree}/{t.eras_n}</td>
                <td className="font-mono">
                  {t.checks ? `${data.settings.core_checks.filter(c => t.checks![c]).length}/${data.settings.core_checks.length}` : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1 text-[10px] text-muted">Click a row to open it above. Effect: continuous features, log return per 1 sd; extremes, event mean minus neutral mean. Checks counts the {data.settings.core_checks.length} core checks.</p>
    </div>
  )
}

function LeadLag({ data }: { data: PositioningResearch }) {
  const cell = (c: { corr: number | null; p: number | null } | null) => !c || c.corr == null ? '—'
    : <span className={c.p != null && c.p <= 0.05 ? 'text-foreground' : 'text-muted'}>{numFmt(c.corr)}{c.p != null && c.p <= 0.05 ? '*' : ''}</span>
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] text-left text-[11px]">
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            <th className="py-1 pr-2">COT</th>
            <th className="pr-2">Category</th>
            <th className="pr-2">Same week (contemporaneous)</th>
            <th className="pr-2">Next Tue→Tue (before publication)</th>
            <th>1 week after release (tradable)</th>
          </tr>
        </thead>
        <tbody className="font-mono text-subtle">
          {(Object.keys(data.lead_lag) as Market[]).flatMap(m => Object.entries(data.lead_lag[m]).map(([c, v]) => (
            <tr key={`${m}.${c}`} className="border-t border-edge/60">
              <td className="py-1 pr-2 font-sans">{m === 'wti' ? 'WTI' : 'Brent'}</td>
              <td className="pr-2 font-sans">{GROUP_LABELS[c]}</td>
              <td className="pr-2">
                {cell(v.d1_raw.contemporaneous)}
              </td>
              <td className="pr-2">
                {cell(v.d1_raw.naive_next_week)}
              </td>
              <td>
                {cell(v.d1_raw.tradable_1w)}
              </td>
            </tr>
          )))}
        </tbody>
      </table>
      <p className="mt-1 text-[10px] text-muted">Correlation of the weekly change in net % OI with CL returns. * p ≤ 0.05 (HAC). Positions move with prices in the same
        week (managed money buys rallies; producers and swap dealers take the other side), but that co-movement is
        gone by the time the report is public. Contemporaneous correlation is not predictability.</p>
    </div>
  )
}

function Rejected({ data }: { data: PositioningResearch }) {
  const rows = rejectedHypotheses(data)
  return (
    <details className="text-[11px]">
      <summary className="cursor-pointer font-semibold text-accent-text">Rejected hypotheses: {rows.length} relationships not supported at any horizon</summary>
      <ul className="mt-1 max-h-72 space-y-0.5 overflow-auto pl-1 text-subtle">
        {rows.map(r => <li key={r.id}>{r.label} <span className="font-mono text-[10px] text-muted">· best p {pValue(r.minP)} · q {pValue(r.minQ)}</span></li>)}
      </ul>
    </details>
  )
}

function Baseline({ data }: { data: PositioningResearch }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px] text-left text-[11px]">
        <thead className="text-[10px] uppercase tracking-wider text-muted">
          <tr>
            <th className="py-1 pr-2">Horizon</th>
            <th className="pr-2">Decisions</th>
            <th className="pr-2">Mean (95% CI)</th>
            <th className="pr-2">Median</th>
            <th className="pr-2">Up</th>
            <th className="pr-2">Avg drawdown (long)</th>
            <th>All sessions mean</th>
          </tr>
        </thead>
        <tbody className="font-mono text-subtle">
          {Object.entries(data.baseline).map(([h, b]) => (
            <tr key={h} className="border-t border-edge/60">
              <td className="py-1 pr-2 font-sans">{data.settings.horizon_labels[h]}</td>
              <td className="pr-2">{b.n} ({b.n_indep})</td>
              <td className="pr-2">{pctFmt(b.mean, 2)} ({b.mean_ci ? `${pctFmt(b.mean_ci[0])} … ${pctFmt(b.mean_ci[1])}` : '—'})</td>
              <td className="pr-2">
                {pctFmt(
                  b.median,
                  2
                )}
              </td>
              <td className="pr-2">{pctFmt(b.hit, 1, false)}</td>
              <td className="pr-2">
                {pctFmt(b.mae_mean)}
              </td>
              <td>
                {pctFmt(
                  b.all_sessions.mean,
                  2
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Methodology({ data }: { data: PositioningResearch }) {
  const s = data.settings
  const p = data.inputs.prices
  const tw = data.inputs.timing
  return (
    <details className="text-[11px] leading-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent-text">Data, timing, tests and execution</summary>
      <div className="mt-2 space-y-1.5">
        <p><b className="text-subtle">Positions:</b> NYMEX WTI disaggregated futures-only COT, {tw.wti.reports} reports {formatDate(tw.wti.first)} – {formatDate(tw.wti.last)}; ICE Brent COT, {tw.brent.reports} reports from {formatDate(tw.brent.first)}. Net = long − short as % of open interest; 3-year ({s.window_reports}-report) trailing z-scores and percentiles, defined after {s.min_history} reports. Divergences: z<sub>MM</sub> + z<sub>PMPU</sub>, z<sub>MM</sub> + z<sub>SD</sub>, z<sub>MM</sub> − z<sub>OTH</sub>, z<sub>MM,WTI</sub> − z<sub>MM,Brent</sub>.</p>
        <p><b className="text-subtle">Publication timing:</b> Weekly finals use each publisher’s calendar and recorded collection evidence from December 2026. Earlier reconstructed history uses a conservative Friday rule with holiday and shutdown delays for WTI and an extra business day for Brent. Entry is the settlement of the first CL session after release; median {tw.wti.median_days_position_to_entry} days after the position date. Timing violations found: {tw.wti.entry_after_release_violations + tw.brent.entry_after_release_violations}.</p>
        <p><b className="text-subtle">Prices:</b> roll-adjusted CL front contract (hold contract 1 until 5 sessions before last trade, same-contract returns only): EIA contract ranks {formatDate(p.cl_eia.first)} – {formatDate(p.cl_eia.last)}, IBKR listed bars {p.cl_ibkr.first ? formatDate(p.cl_ibkr.first) : '—'} – {p.cl_ibkr.last ? formatDate(p.cl_ibkr.last) : '—'}. The {p.spot_info_only.sessions} sessions between them have only Cushing spot, used for momentum/volatility controls but never as a tradable outcome.</p>
        <p><b className="text-subtle">Tests:</b> continuous features: OLS slope of the forward log return with Newey-West errors (lag = weeks + 1) and, separately, on
          non-overlapping subsamples (one per offset); the reported p is the larger. Extremes (≥ {s.high}th / ≤ {s.low}th trailing percentile) against neutral ({s.neutral[0]}–{s.neutral[1]}th) and against all decisions: HAC dummy regression and a circular block bootstrap ({s.boot_reps} draws), larger p. Hit rates use Wilson intervals on independent (non-overlapping) events. Controls: 1/4/12-week
          vol-normalized momentum, front calendar spread (term structure) and 20-session realized volatility. Benjamini-Hochberg and Holm across every test.</p>
        <p><b className="text-subtle">Walk-forward:</b> expanding window, at least {s.min_train} matured decisions; a decision trains only on outcomes complete by its release day. Continuous: position = sign(slope)
          × clip(feature, −1, 1). Extremes: trade the sign of (bucket mean − overall mean) once {s.min_train_events} independent training events exist. Costs: base {s.costs.base.label}; stress {s.costs.stress.label}.</p>
        <p><b className="text-subtle">Fixed in advance:</b> every window, threshold, horizon, cost and check was set before results were seen and none was tuned; every combination tested is reported.</p>
      </div>
    </details>
  )
}

function Body({ data }: { data: PositioningResearch }) {
  const [sel, setSel] = useState<Selection>({ market: 'wti', group: 'mm', feature: 'extreme', h: 20 })
  const pick = (t: Test) => {
    const s = selectionFor(t, data.hypotheses)
    if (s) setSel(s)
    document.getElementById('positioning-research-explorer')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  return (
    <div className="space-y-4 px-4 py-3">
      <Verdict data={data} />
      <div id="positioning-research-explorer"><Explorer data={data} sel={sel} setSel={setSel} /></div>
      <Ranked data={data} onPick={pick} />
      <div><H4>Contemporaneous correlation vs future predictability</H4><LeadLag data={data} /></div>
      <Rejected data={data} />
      <div><H4>Unconditional CL forward returns (all WTI decisions)</H4><Baseline data={data} /></div>
      <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-muted">{data.caveats.map(c => <li key={c}>{c}</li>)}</ul>
      <Methodology data={data} />
      <p className="text-[10px] text-muted">Built {formatDate(data.generated_at.slice(
        0,
        10
      ))} · method v{data.method_version} · {data.fingerprint}. Research only: nothing here feeds the Signal Monitor or any trade.</p>
    </div>
  )
}

/** Collapsed by default; the first open loads the cached study. */
export function PositioningResearchPanel() {
  const [requested, setRequested] = useState(false)
  const [reconstructed, setReconstructed] = useState(false)
  const result = useApi(signal => requested && reconstructed ? api.positioningResearch(signal) : Promise.resolve(null), [requested, reconstructed])
  return (
    <details id="positioning-research" className="group min-w-0 rounded-xl border border-edge bg-panel"
      onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) setRequested(true) }}>
      <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 px-4 py-2.5">
        <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground"><span className="mr-1 inline-block transition group-open:rotate-90">▸</span>COT Positioning Predictability (research)</h2>
        <span className="text-[11px] text-muted"><b className="font-semibold text-amber">Research only.</b> Does trader positioning predict CL returns after publication? Walk-forward, after costs, corrected for multiple testing</span>
      </summary>
      <DataFreshness inputs={['cftc_cot', 'ice_cot', 'pricing']} className="px-4 pt-2" />
      <div className="border-t border-edge">
        {requested ? <label className="flex items-start gap-2 px-4 py-2 text-[11px] text-amber">
          <input type="checkbox" checked={reconstructed} onChange={e => setReconstructed(e.target.checked)} />
          <span>Show reconstructed research. Strict results require verified CFTC and ICE COT values and release dates.</span>
        </label> : null}
        {!requested || !reconstructed ? null : result.error ? <div className="p-4"><ErrorState message={result.error} /></div>
          : !result.data ? <LoadingState label="Loading the positioning study…" /> : <Body data={result.data} />}
      </div>
    </details>
  )
}
