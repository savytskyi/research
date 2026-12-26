import { moveLabel } from './ExpectedMove'
import { fetchJson } from '../../lib/http.ts'
import { useMemo, useState } from 'react'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { parseChartDash } from '@savytskyi/charts/views/RowsChart'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState, NoData } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { useApi } from '../../hooks/useApi'
import { fmtEt } from '../../lib/optionsGammaCalendar'
import {
  axisTick, COMPARE_PRESETS, curvesOf, dailyRuns, dayMs, flagText, fmtDte, fmtPts, hasTerm, IV_TERM_COLORS, IV_TERM_RANGES, isCurve,
  realizedMarkers, runLabel, SHAPE_TEXT, shapeBasis, shapeLabel, shapeName, statusText, termGaps, termSegments, utcTime,
  type IvTermAxis, type IvTermPlotPoint, type IvTermRange
} from '../../lib/ivTerm'
import type { IvTermCurve, IvTermResponse } from '../../../shared/types/ivTerm'
import type { VolatilityCurveResponse } from '../../types/options'
import { Help, Panel, UpdatingTag } from './OptionsShared'
import { percent } from '../../lib/numbers'

type Term = Extract<IvTermResponse, { status: 'ok' }>
const AXES: Array<{ value: IvTermAxis; label: string }> = [{ value: 'dte', label: 'Days to expiry' }, { value: 'date', label: 'Expiry date' }]
const RANGES = IV_TERM_RANGES.map(days => ({ value: String(days) as `${IvTermRange}`, label: `0–${days}d` }))
const RV_COLOR = '#94a3b8'
const OVX_COLOR = '#f87171'
const HELP = {
  atm: 'ATM IV per option expiry: Black-76 implied volatility of our own filtered bid/ask midpoints, OTM put at the strike at/below the futures price and OTM call at the strike above, interpolated to the futures price (a straddle average when F sits on a strike). Annualized over calendar time (ACT/365) to each series’ trading cut-off. IBKR model IV is shown only as a cross-check.',
  cm: 'Constant-maturity IV: linear in total variance (σ²·t) between the two valid expiries that bracket the target, expiries under 2 DTE excluded. Without a bracket the nearest expiry is held flat only within max(2 d, 25% of the target) — flagged — otherwise no value.',
  pct: 'Percentile of today’s constant-maturity IV among one daily snapshot per trading date since the options collector started (ties count half). Needs the configured minimum number of daily values.',
  shape: 'Slope = longest available constant-maturity IV minus the shortest. A middle tenor at least the threshold (1 vol pt) above both ends = hump-shaped, below both = dipped; otherwise |slope| within the threshold = flat, else upward or inverted. Describes the curve’s shape only, not whether IV is high or low.',
  ovx: 'OVX is Cboe’s 30-day volatility index uses USO ETF options and requires an entitled feed. This curve measures CL futures-option ATM volatility.',
  rv: 'Realized volatility of the front CL contract’s daily settlements (sample SD of log returns × √252), plotted at n·365/252 calendar days. Backward-looking price movement, not an options price.'
}

const loadVolatility = (signal: AbortSignal) =>
  fetchJson<VolatilityCurveResponse>('/api/options/volatility', { cache: 'no-store', signal })

function Row({ label, value, tone }: { label: string; value: React.ReactNode; tone?: string }) {
  return <div className="flex justify-between gap-6"><span className="text-muted">{label}</span><span className={`font-mono ${tone ?? ''}`}>{value}</span></div>
}

type RvMarker = { x: number; y: number; window: number; days: number; kind: 'rv' }

function TermTooltip({ active, payload, term, axis }: {
  active?: boolean;
  payload?: Array<{ payload: IvTermPlotPoint | RvMarker }>;
  term: Term;
  axis: IvTermAxis
}) {
  const item = active && payload?.[0]?.payload
  if (!item) return null
  const box = 'min-w-64 max-w-80 rounded-lg border border-edge bg-ink/95 p-3 text-xs text-foreground shadow-2xl backdrop-blur'
  if (item.kind === 'rv') return <div className={box}>
    <p className="mb-1 font-medium" style={{ color: RV_COLOR }}>Realized volatility · RV{item.window}</p>
    <Row label="Value" value={percent(item.y)} />
    <Row label="Horizon" value={`${item.window} sessions ≈ ${item.days.toFixed(0)} calendar days`} />
    <p className="mt-1.5 text-[10px] text-muted">Historical settlement moves of one dated contract. Not implied volatility.</p>
  </div>
  const { point, curve } = item
  const comparisons = term.comparisons.filter(isCurve).filter(c => c.key !== curve.key)
  const used = point.quotes ?? []
  const maxAge = used.reduce<number | null>((max, q) => q.age_seconds == null ? max : Math.max(max ?? 0, q.age_seconds), null)
  return <div className={box}>
    <p className="mb-1.5 flex items-center gap-1.5 font-medium"><span className="h-2 w-2 rounded-full" style={{ background: item.color }} />{curve.label}
      <span className="text-muted">· {curve.trading_date}</span></p>
    <Row label="Expiration" value={`${point.expiry}${point.weekday ? ` (${point.weekday.slice(0, 3)})` : ''}`} />
    {point.expires_at ? <Row label="Trading cut-off" value={fmtEt(point.expires_at)} /> : null}
    <Row
      label="Option class"
      value={`${point.trading_class} · ${point.kind === 'monthly' ? 'monthly' : 'weekly'}`}
      tone={point.kind === 'monthly' ? 'text-white' : 'text-subtle'}
    />
    <Row label="Futures contract" value={`${point.future}${point.future_price != null ? ` @ ${point.future_price.toFixed(2)}` : ''}`} />
    <Row label="DTE" value={fmtDte(point.dte)} />
    <Row label="ATM IV" value={percent(point.atm_iv, 2)} tone="text-white" />
    <Row label="±1σ implied move" value={moveLabel(point.implied_move)} />
    <Row label="Quoted straddle" value={point.straddle_move
      ? `${moveLabel(point.straddle_move.move, undefined, false)} at $${point.straddle_move.strike}` : '—'} />
    {point.straddle_move?.flags.length ? <p className="text-[10px] text-amber">Straddle · {flagText(point.straddle_move.flags).join(' · ')}</p> : null}
    <Row label="ATM options" value={used.map(q => `${q.right === 'P' ? 'put' : 'call'} ${q.strike}`).join(' / ') || '—'} />
    {curve.key === 'latest' ? comparisons.map(c => {
      const change = point.changes?.[c.key]
      return <Row key={c.key} label={`Δ vs ${c.label}`} value={axis === 'dte'
        ? `${fmtPts(change?.same_maturity, 2)}${change?.same_expiry != null ? ` (same expiry ${fmtPts(change.same_expiry, 2)})` : ''}`
        : `${fmtPts(change?.same_expiry, 2)}${change?.same_maturity != null ? ` (same DTE ${fmtPts(change.same_maturity, 2)})` : ''}`} />
    }) : null}
    <Row label="IBKR model ATM" value={point.ibkr_atm_iv != null ? `${percent(point.ibkr_atm_iv, 2)} (${fmtPts(point.ibkr_difference, 2)})` : '—'} />
    <Row label="Quotes captured" value={utcTime(point.as_of)} />
    <Row label="ATM quote age" value={maxAge == null ? '—' : maxAge < 90 ? `${Math.round(maxAge)} s` : `${(maxAge / 60).toFixed(1)} min`} />
    {point.flags.length ? <p className="mt-1.5 text-[10px] text-amber">{flagText(point.flags).join(' · ')}</p> : null}
  </div>
}

function Tile({ label, value, sub, help, tone }: { label: string; value: string; sub?: React.ReactNode; help?: string; tone?: string }) {
  return <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
    <p className="text-[10px] uppercase tracking-wider text-muted">{label}{help ? <Help text={help} /> : null}</p>
    <p className={`font-mono text-base ${tone ?? 'text-white'}`}>{value}</p>
    {sub ? <div className="text-[10px] text-muted">{sub}</div> : null}
  </div>
}

const changeTone = (value: number | null | undefined) => value == null ? 'text-muted' : value > 0.05 ? 'text-negative' : value < -0.05 ? 'text-positive' : 'text-muted'

function Summary({ term }: { term: Term }) {
  const { summary, percentiles, settings } = term
  const spread = (id: string) => summary.spreads.find(s => s.id === id)
  const s730 = spread('7-30'), s3060 = spread('30-60')
  const shape = summary.shape
  return <div className="space-y-2">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
      {summary.tenors.map(t => {
        const pct = percentiles[String(t.days)]
        return <Tile key={t.days} label={`${t.days}D ATM IV`} help={HELP.cm} value={percent(t.value)}
          tone={t.value == null ? 'text-muted' : t.flags.length ? 'text-amber' : 'text-white'}
          sub={<>
            {t.value == null ? <span className="text-amber">{statusText(t.status)}</span>
              : <span>1d <span className={changeTone(t.change_day)}>
                {fmtPts(t.change_day)}
              </span> · 1w <span className={changeTone(t.change_week)}>
                  {fmtPts(t.change_week)}
                </span></span>}
            <div title={HELP.pct}>{pct?.status === 'ok' ? `percentile ${pct.percentile?.toFixed(0)} (${pct.observations} days)`
              : `percentile: ${pct?.observations ?? 0}/${settings.percentile_min_observations} days`}</div>
            {t.flags.length ? <div className="text-amber">{flagText(t.flags).join(' · ')}</div> : null}
          </>} />
      })}
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
      <Tile
        label="7D − 30D spread"
        value={fmtPts(s730?.value)}
        sub={`prev day ${fmtPts(s730?.previous_day)}`}
        tone={s730?.value == null ? 'text-muted' : undefined}
      />
      <Tile
        label="30D − 60D spread"
        value={fmtPts(s3060?.value)}
        sub={`prev day ${fmtPts(s3060?.previous_day)}`}
        tone={s3060?.value == null ? 'text-muted' : undefined}
      />
      <Tile
        label={`${summary.short_term_change_day.days ?? 7}D IV vs previous day`}
        value={fmtPts(summary.short_term_change_day.value)}
        tone={changeTone(summary.short_term_change_day.value)}
        sub={term.summary_basis.previous_day ? `vs ${term.summary_basis.previous_day.trading_date}` : <span className="text-amber">no previous-session snapshot</span>}
      />
      <Tile
        label="30D IV vs previous week"
        value={fmtPts(summary.thirty_day_change_week.value)}
        tone={changeTone(summary.thirty_day_change_week.value)}
        sub={term.summary_basis.previous_week ? `vs ${term.summary_basis.previous_week.trading_date}` : <span className="text-amber">no snapshot 5 sessions back</span>}
      />
      <Tile label="Term-structure shape" help={HELP.shape} value={shapeName(shape)}
        tone={shape.shape === 'inverted' || shape.shape === 'humped' ? 'text-amber' : shape.shape ? 'text-white' : 'text-muted'}
        sub={shapeBasis(shape)} />
    </div>
    {shape.shape ? <p className="text-[11px] text-muted"><span className="text-white">{shapeLabel(shape)}</span> — {SHAPE_TEXT[shape.shape]}</p> : null}
  </div>
}

function Selector({ label, value, onChange, children }: { label: string; value: string; onChange: (value: string) => void; children: React.ReactNode }) {
  return <label className="flex flex-col gap-1 text-[10px] uppercase tracking-wider text-muted">{label}
    <select value={value} onChange={event => onChange(event.target.value)}
      className="max-w-[18rem] rounded-md border border-edge bg-ink/60 px-2 py-1.5 text-xs normal-case tracking-normal text-foreground">{children}</select>
  </label>
}

function CurveChips({ term }: { term: Term }) {
  const curves = [term.latest, ...term.comparisons]
  let colorIndex = 0
  return <div className="flex flex-wrap gap-2">
    {curves.map(item => {
      if (!isCurve(item)) return <div key={item.key} className="flex min-w-40 flex-col rounded-lg border border-dashed border-amber/50 px-2.5 py-1.5 text-xs">
        <span className="font-semibold text-amber">{item.label}: no snapshot</span>
        <span className="text-[10px] text-muted">
          {item.reason === 'same_as_latest' ? 'same run as the latest curve' : item.reason === 'after_current_capture'
            ? 'requested capture is later than the selected curve' : `nothing collected on ${item.requested.trading_date ?? '—'}`}
          {item.nearest_earlier ? ` · nearest earlier ${item.nearest_earlier.trading_date} (select it explicitly)` : ''}
        </span>
      </div>
      const color = IV_TERM_COLORS[colorIndex++ % IV_TERM_COLORS.length]
      return <div key={item.key} className="flex min-w-40 flex-col rounded-lg border border-edge px-2.5 py-1.5 text-xs">
        <span className="flex items-center gap-1.5 font-semibold text-foreground">
          <span
            className="h-2 w-2 rounded-full"
            style={{ background: color }}
          />
          {item.label}
        </span>
        <span className="text-[10px] text-muted">{item.trading_date} · options {item.first_capture?.slice(11, 16)}–{item.last_capture?.slice(11, 16)} UTC</span>
        <span className={`text-[10px] ${item.coverage === 'full_chain' ? 'text-muted' : 'text-amber'}`}>
          {item.coverage === 'full_chain' ? `full chain · ${item.valid_points} expiries with ATM IV` : `monthly LO only · ${item.valid_points} expiries (no weeklies)`}
        </span>
      </div>
    })}
  </div>
}

/** ATM IV term structure for CL: ATM IV by expiry for the latest snapshot and two earlier ones. */
export function OptionsIvTermStructure() {
  const [axis, setAxis] = useState<IvTermAxis>('dte')
  const [range, setRange] = useState<`${IvTermRange}`>('90')
  const [run, setRun] = useState('')
  const [compareA, setCompareA] = useState('-1')
  const [compareB, setCompareB] = useState('-5')
  const [showOvx, setShowOvx] = useState(false)
  const [showRv, setShowRv] = useState(false)
  const compare = [compareA, compareB].filter(Boolean).join(',')
  const query = useOptions('iv-term-structure', { compare: compare || null, run: run || null })
  const volatility = useApi(signal => showRv ? loadVolatility(signal) : Promise.resolve(null), [showRv])
  const data = query.data && !isUnavailable(query.data) ? query.data : null
  const term = hasTerm(data) ? data : null
  const days = Number(range)
  const latestDate = term?.latest.trading_date ?? ''
  const curves: IvTermCurve[] = useMemo(() => term ? curvesOf(term) : [], [term])
  const segments = useMemo(() => term ? termSegments(curves, axis, days, latestDate) : [], [term, curves, axis, days, latestDate])
  const gaps = term ? termGaps(term.latest, axis, days, latestDate) : []
  const overview = volatility.data?.status === 'available' ? volatility.data.metrics?.overview : null
  const rv = showRv ? realizedMarkers(overview?.realized, axis, latestDate, days) : []
  const ovx = showOvx && term?.ovx?.latest ? term.ovx.latest : null
  const daily = term ? dailyRuns(term.runs) : []
  const compareOptions = <>
    <option value="">None</option>
    {COMPARE_PRESETS.map(p => <option key={p.value} value={p.value}>{p.label}</option>)}
    <optgroup label="Daily snapshot of a date">{daily.map(r => <option key={r.run_id} value={r.trading_date}>{runLabel(r)}</option>)}</optgroup>
    <optgroup label="A specific run">
      {term ? term.runs.slice().reverse().map(r => <option
        key={r.run_id}
        value={`run:${r.run_id}`}
      >run {r.run_id} · {runLabel(r)}</option>) : null}
    </optgroup>
  </>

  return <Panel
    title="CL ATM IV Term Structure"
    subtitle="At-the-money implied volatility of CL futures options for every listed weekly and monthly expiration, latest snapshot against earlier ones. Short-dated IV reacts to shocks first; the back of the curve moves less."
    actions={<>
      <UpdatingTag loading={query.loading && data != null} />
      <SegmentedControl label="Maturity axis" value={axis} onChange={setAxis} options={AXES} />
      <SegmentedControl label="Maturity range" value={range} onChange={setRange} options={RANGES} />
    </>}
  >
    {query.error ? <ErrorState message={query.error} /> : query.loading && !data ? <LoadingState label="Calculating ATM IV by expiry…" />
      : data && isUnavailable(data) ? <NoData label="No options database yet." />
      : !term ? <NoData label="No CL option snapshots with quotes yet." /> : <>
        <Summary term={term} />
        <div className="flex flex-wrap items-end gap-3">
          <Selector label="Latest curve" value={run} onChange={setRun}>
            <option value="">Newest snapshot</option>
            {term.runs.slice().reverse().map(r => <option key={r.run_id} value={String(r.run_id)}>run {r.run_id} · {runLabel(r)}</option>)}
          </Selector>
          <Selector label="Compare with" value={compareA} onChange={setCompareA}>{compareOptions}</Selector>
          <Selector label="and" value={compareB} onChange={setCompareB}>{compareOptions}</Selector>
          <label className="flex items-center gap-1.5 text-xs text-subtle" title={HELP.ovx}>
            <input type="checkbox" checked={showOvx} onChange={event => setShowOvx(event.target.checked)} />OVX reference (different measure)</label>
          <label className="flex items-center gap-1.5 text-xs text-subtle" title={HELP.rv}>
            <input type="checkbox" checked={showRv} onChange={event => setShowRv(event.target.checked)} />Realized vol overlay</label>
        </div>
        <CurveChips term={term} />
        {segments.length ? <div
            className="h-[440px] w-full"
            role="img"
            aria-label={`CL ATM implied volatility by ${axis === 'dte' ? 'days to expiry' : 'expiry date'}: ${curves.map(c => c.label).join(', ')}`}
          >
          <ScatterRowsChart<IvTermPlotPoint | RvMarker | { x: number; y: number; kind: 'ovx' }>
            title="CL ATM implied-volatility term structure"
            height={440}
            legend={false}
            x={{
              value: 'x',
              label: axis === 'dte' ? 'Days to expiry (each curve from its own snapshot)' : 'Option expiration date',
              min: axis === 'dte' ? 0 : undefined,
              format: value => axisTick(value, axis),
            }}
            y={{ value: 'y', label: 'Implied volatility', format: value => `${value.toFixed(0)}%` }}
            series={[
              ...segments
                .slice()
                .reverse()
                .map(segment => ({
                  label: segment.label,
                  color: segment.color,
                  rows: segment.points,
                  path: { width: segment.seriesKey === 'latest' ? 2.4 : 1.6, dash: parseChartDash(segment.dash) },
                  appearance: (item: IvTermPlotPoint | RvMarker | { kind: 'ovx' }) => {
                    if (!('point' in item)) return undefined
                    const monthly = item.point.kind === 'monthly'
                    return {
                      radius: monthly ? 4.6 : 2.9,
                      fill: monthly ? segment.color : 'rgb(var(--color-panel))',
                      stroke: segment.color,
                      width: monthly ? 1.2 : 1.6,
                      ring:
                        item.point.quality === 'degraded'
                          ? { radius: monthly ? 7 : 5.5, color: '#f5b942', dash: [2, 2] }
                          : undefined,
                    }
                  },
                })),
              {
                label: 'Realized volatility',
                color: RV_COLOR,
                rows: rv,
                appearance: () => ({ radius: 5, shape: 'diamond', fill: 'none', stroke: RV_COLOR, width: 1.6 }),
              },
              ...(ovx
                ? [
                    {
                      label: 'OVX',
                      color: OVX_COLOR,
                      inspect: false,
                      rows: [
                        { x: axis === 'dte' ? 30 : dayMs(latestDate) + 30 * 86_400_000, y: ovx.value, kind: 'ovx' as const },
                      ],
                      appearance: () => ({ radius: 5, fill: 'none', stroke: OVX_COLOR, width: 1.6 }),
                      annotation: () => `OVX ${ovx.value.toFixed(1)} (USO)`,
                    },
                  ]
                : []),
            ]}
            tooltip={point =>
              point.kind === 'ovx' ? null : <TermTooltip term={term} axis={axis} active payload={[{ payload: point }]} />
            }
          />
        </div> : <NoData label="No expiry with a valid ATM IV in this maturity range." />}
        <div className="space-y-1 text-[11px] text-muted">
          <p>
            <span className="text-subtle">Latest:</span> run {term.latest.run_id} · trading date {term.latest.trading_date} (data through) · options captured {utcTime(term.latest.first_capture)} – {term.latest.last_capture?.slice(
                11,
                16
              )} UTC
            {term.latest.coverage === 'monthly_only' ? <span className="text-amber"> · monthly LO only: weekly expiries were not collected in this run</span> : null}
          </p>
          <p>Large filled markers: monthly LO expiries. Small hollow markers: weeklies (LO1–5 Fri, ML Mon, NL Tue, WL Wed, XL Thu).
            Dashed amber ring: degraded quote quality. A break in a line is an expiry without a valid ATM IV, never filled.</p>
          {gaps.length ? <p className="text-amber">Gaps in the latest curve: {gaps.map(g => `${g.trading_class} ${g.expiry.slice(5)}`).join(', ')} — {[...new Set(gaps.map(g => statusText(g.status)))].join('; ')}.</p> : null}
          {showOvx ? <p style={{ color: OVX_COLOR }}>
              {ovx ? `OVX ${ovx.value.toFixed(2)} on ${ovx.date}${ovx.same_date ? '' : ` (retained Cboe OVX close before ${latestDate})`}: Cboe 30-day index on USO ETF options — a different underlying and method, not a point of this curve.` : `OVX unavailable (${term.ovx_status.detail ?? term.ovx_status.status}).`}
            </p> : null}
          {showRv ? <p>{volatility.loading ? 'Loading realized volatility…' : volatility.error ? `Realized volatility could not be loaded: ${volatility.error}` : rv.length && overview
            ? `Realized vol (◇): ${overview.contract} settlements, ${rv.map(m => `RV${m.window} ${percent(m.y)}`).join(', ')}. IV is forward-looking (options prices, ACT/365); RV is past price movement (√252).`
            : 'No realized volatility with enough settlement history.'}</p> : null}
          <p>{HELP.atm}</p>
          <p>The implied move is F × ATM IV × √(ACT/365 years). The quoted straddle is the sum of filtered call
            and put midpoints at the same near-ATM strike. Both are in USD/bbl. The straddle measures premium paid.</p>
        </div>
        <details className="rounded-lg border border-edge bg-ink/30 p-3 text-xs">
          <summary className="cursor-pointer text-subtle">Expiry table ({term.latest.points.length} expiries in the latest run)</summary>
          <div className="mt-2 overflow-x-auto"><table className="w-full text-left">
            <thead className="text-muted"><tr>
              <th className="p-1.5">Expiry</th>
                <th className="p-1.5">Class</th>
                <th className="p-1.5">Future</th>
                <th className="p-1.5 text-right">DTE</th>
                <th className="p-1.5 text-right">F</th>
              <th className="p-1.5 text-right">ATM IV</th>
              <th className="p-1.5 text-right">±1σ move</th>
              <th className="p-1.5 text-right">Quoted straddle</th>
                <th className="p-1.5 text-right">IBKR model</th>
              {term.comparisons.filter(isCurve).map(c => <th key={c.key} className="p-1.5 text-right">Δ {c.label}</th>)}
              <th className="p-1.5">Quality</th>
            </tr></thead>
            <tbody>{term.latest.points.map(p => <tr key={p.expiry_id} className="border-t border-edge">
              <td className="p-1.5 font-mono">{p.expiry}</td>
              <td className={`p-1.5 ${p.kind === 'monthly' ? 'font-semibold text-white' : ''}`}>{p.trading_class}</td>
              <td className="p-1.5">{p.future}</td>
              <td className="p-1.5 text-right font-mono">{fmtDte(p.dte)}</td>
              <td className="p-1.5 text-right font-mono">{p.future_price?.toFixed(2) ?? '—'}</td>
              <td className="p-1.5 text-right font-mono">{percent(p.atm_iv, 2)}</td>
              <td className="p-1.5 text-right font-mono">{moveLabel(p.implied_move)}</td>
              <td className={`p-1.5 text-right font-mono ${p.straddle_move?.flags.length ? 'text-amber' : ''}`}
                title={p.straddle_move ? [`Strike $${p.straddle_move.strike}`, ...flagText(p.straddle_move.flags)].join(' · ') : undefined}>
                {moveLabel(p.straddle_move?.move, undefined, false)}
              </td>
              <td className="p-1.5 text-right font-mono">{percent(p.ibkr_atm_iv, 2)}</td>
              {term.comparisons.filter(isCurve).map(c => <td key={c.key} className="p-1.5 text-right font-mono" title="Same expiry; same maturity in brackets">
                {fmtPts(
                    p.changes?.[c.key]?.same_expiry,
                    2
                  )}
                  {p.changes?.[c.key]?.same_maturity != null ? <span className="text-muted"> ({fmtPts(
                    p.changes[c.key].same_maturity,
                    2
                  )})</span> : null}
                </td>)}
              <td className={`p-1.5 ${p.quality === 'good' ? 'text-positive' : p.quality === 'degraded' ? 'text-amber' : 'text-negative'}`}>
                {p.quality}{p.quality === 'invalid' ? ` · ${statusText(p.status)}` : p.flags.length ? ` · ${flagText(p.flags).join(', ')}` : ''}</td>
            </tr>)}</tbody>
          </table></div>
        </details>
      </>}
  </Panel>
}
