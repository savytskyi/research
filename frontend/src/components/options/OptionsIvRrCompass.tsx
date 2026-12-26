import { useMemo, useState } from 'react'
import { SegmentedControl } from '../Controls'
import { DataFreshness } from '../DataFreshness'
import { NoData } from '../LoadingState'
import { TimeSeriesChart } from '../TimeSeriesChart'
import { } from '../../lib/optionsVolatility'
import { compassFlag, initialWindow, ivRows, ordinal, RR_HELP, rankBadge, rrAbsolute, rrRelative, rrRows, signed, tenorFor, trailPoints, windowNote, type CompassYAxis, type PlotPoint } from '../../lib/optionsCompass'
import type { VolatilityDailyRow } from '../../types/options'
import type { CompassChange, CompassLeg, CompassQuadrant, CompassRank, CompassTenor, VolatilityCompass } from '../../types/optionsCompass'
import { percent } from '../../lib/numbers'

// IV rank × 25Δ risk-reversal percentile for CL (options/volatility/compass.py). Describes option pricing relative to
// CL's own history; it is not a directional signal.

const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-4'
const LATEST = '#f8fafc'
const TRAIL = '#4cc9f0'
const QUADRANT_STYLE: Record<CompassQuadrant, { x: number; y: number; anchor: 'start' | 'end' }> = {
  top_left: { x: 2, y: 97, anchor: 'start' }, top_right: { x: 98, y: 97, anchor: 'end' },
  bottom_left: { x: 2, y: 3, anchor: 'start' }, bottom_right: { x: 98, y: 3, anchor: 'end' }
}
const HELP = {
  ivRank: 'IV rank = (current 30-day ATM IV − window minimum) / (maximum − minimum) × 100. Where today sits inside the range, so one spike compresses every other day toward 0. Not the same as IV percentile.',
  ivPct: 'IV percentile = share of daily values in the window below today (ties count half). Robust to one-off spikes.',
  rr: `${RR_HELP} RR25 = IV(25Δ call) − IV(25Δ put), vol points, at constant maturity; negative = puts richer.`,
  rrPct: `${RR_HELP} 0 = among the most negative (most put-skewed) RR25 values of the window, 100 = among the most positive. A low percentile with a positive RR25 means calls are still richer than puts, just less than usual.`
}

function Help({ text }: { text: string }) {
  return <span
    title={text}
    aria-label={text}
    role="img"
    className="ml-1 inline-flex h-4 w-4 cursor-help items-center justify-center rounded-full border border-edge text-[9px] text-muted"
  >?</span>
}

function Stat({ label, value, sub, help, missing, note, badge }: {
  label: string;
  value: string | null;
  sub?: string;
  help?: string;
  missing?: string;
  note?: string | null;
  badge?: CompassRank
}) {
  return <div className="min-w-0 rounded-lg border border-edge bg-ink/40 p-3">
    <p className="text-xs text-muted">{label}{help && <Help text={help} />}</p>
    {value == null || value === '—' ? <p className="mt-1 text-sm text-amber">
      {missing || '—'}
    </p> : <p className="mt-1 font-mono text-xl text-white">
      {value}
    </p>}
    {note && <p className="mt-0.5 text-xs text-foreground">{note}</p>}
    {sub && <p className="mt-0.5 text-xs text-muted">{sub}</p>}
    {badge && <RankBadge rank={badge} />}
  </div>
}

/** Compact maturity label of a rank: insufficient / provisional / standard / extended, from the actual counts. */
function RankBadge({ rank }: { rank: CompassRank }) {
  const b = rankBadge(rank)
  return <p
    title={b.title}
    className={`mt-1 inline-block cursor-help rounded border px-1.5 py-0.5 text-[10px] leading-tight ${b.warn ? 'border-amber/40 text-amber' : 'border-edge text-muted'}`}
  >
    {b.label}
  </p>
}

// Quadrant plot --------------------------------------------------------------------------------------------
const W = 560, H = 400, PAD = { left: 44, right: 14, top: 14, bottom: 40 }
const sx = (x: number) => PAD.left + (x / 100) * (W - PAD.left - PAD.right)
const sy = (y: number) => H - PAD.bottom - (y / 100) * (H - PAD.top - PAD.bottom)

function QuadrantPlot({ points, compass, yAxis, tenor }: { points: PlotPoint[]; compass: VolatilityCompass; yAxis: CompassYAxis; tenor: CompassTenor }) {
  const [hover, setHover] = useState<PlotPoint | null>(null)
  const byDate = useMemo(() => new Map(tenor.series.map(row => [row.date, row])), [tenor.series])
  const mid = compass.midline
  const yLabel = yAxis === 'ivRank' ? `IV rank (${tenor.days}D ATM)` : `IV percentile (${tenor.days}D ATM)`
  const hovered = hover && byDate.get(hover.date)
  return <div className="relative">
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full max-w-[640px]" role="img"
      aria-label={`CL ${tenor.days}-day ${yLabel} versus 25-delta risk-reversal percentile, ${points.length} daily points`}>
      <rect x={sx(0)} y={sy(100)} width={sx(100) - sx(0)} height={sy(0) - sy(100)} fill="rgb(var(--color-ink))" stroke="rgb(var(--color-edge))" />
      {[25, 75].map(v => <g key={v}>
        <line x1={sx(v)} x2={sx(v)} y1={sy(0)} y2={sy(100)} stroke="rgb(var(--color-edge))" strokeDasharray="2 4" />
        <line x1={sx(0)} x2={sx(100)} y1={sy(v)} y2={sy(v)} stroke="rgb(var(--color-edge))" strokeDasharray="2 4" />
      </g>)}
      <line x1={sx(mid)} x2={sx(mid)} y1={sy(0)} y2={sy(100)} stroke="#64748b" />
      <line x1={sx(0)} x2={sx(100)} y1={sy(mid)} y2={sy(mid)} stroke="#64748b" />
      {(Object.keys(QUADRANT_STYLE) as CompassQuadrant[]).map(q => {
        const s = QUADRANT_STYLE[q]
        return <text key={q} x={sx(s.x)} y={sy(s.y) + (s.y > 50 ? 10 : -2)} textAnchor={s.anchor} fill="rgb(var(--color-muted))" fontSize={11}>{compass.quadrants[q]}</text>
      })}
      {[0, 25, 50, 75, 100].map(v => <g key={v}>
        <text x={sx(v)} y={H - PAD.bottom + 14} textAnchor="middle" fill="rgb(var(--color-muted))" fontSize={10}>{v}</text>
        <text x={PAD.left - 6} y={sy(v) + 3} textAnchor="end" fill="rgb(var(--color-muted))" fontSize={10}>{v}</text>
      </g>)}
      <text
        x={(sx(0) + sx(100)) / 2}
        y={H - 6}
        textAnchor="middle"
        fill="rgb(var(--color-subtle))"
        fontSize={11}
      >← relatively put-skewed · RR25 percentile ({tenor.days}D) · relatively call-skewed →</text>
      <text transform={`translate(12 ${(sy(0) + sy(100)) / 2}) rotate(-90)`} textAnchor="middle" fill="rgb(var(--color-subtle))" fontSize={11}>{yLabel} →</text>
      {points.slice(1).map((p, i) => <line key={`seg-${p.date}`} x1={sx(points[i].x)} y1={sy(points[i].y)} x2={sx(p.x)} y2={sy(p.y)}
        stroke={TRAIL} strokeWidth={2} strokeOpacity={p.opacity * 0.8} />)}
      {points.map(p => {
        const degraded = byDate.get(p.date)?.quality === 'degraded'
        return <g
          key={p.date}
          onMouseEnter={() => setHover(p)}
          onMouseLeave={() => setHover(null)}
          onFocus={() => setHover(p)}
          onBlur={() => setHover(null)}
          tabIndex={0}
        >
          <circle cx={sx(p.x)} cy={sy(p.y)} r={12} fill="transparent" />
          {p.latest
            ? <circle cx={sx(p.x)} cy={sy(p.y)} r={7} fill={LATEST} stroke="rgb(var(--color-panel))" strokeWidth={2} />
            : <circle
              cx={sx(p.x)}
              cy={sy(p.y)}
              r={4.5}
              fill={degraded ? 'rgb(var(--color-panel))' : TRAIL}
              stroke={TRAIL}
              strokeWidth={degraded ? 1.5 : 0}
              fillOpacity={p.opacity}
              strokeOpacity={p.opacity}
            />}
          {p.latest && <text
            x={sx(p.x) + (p.x > 70 ? -12 : 12)}
            y={sy(p.y) - 10}
            textAnchor={p.x > 70 ? 'end' : 'start'}
            fill={LATEST}
            fontSize={11}
            fontWeight={700}
            stroke="rgb(var(--color-panel))"
            strokeWidth={3}
            paintOrder="stroke"
          >CL {p.date}</text>}
        </g>
      })}
    </svg>
    {hover && hovered && <div className="pointer-events-none absolute right-2 top-2 min-w-52 rounded-lg border border-edge bg-ink/95 p-3 text-xs shadow-2xl">
      <p className="mb-1 font-medium text-subtle">{hover.date}{hover.latest ? ' · latest' : ''}{hovered.quality === 'degraded' ? ' · degraded' : ''}</p>
      <Row label="IV rank" value={hover.ivRank?.toFixed(0) ?? '—'} /><Row label="IV percentile" value={hover.ivPercentile?.toFixed(0) ?? '—'} />
      <Row label="RR25 percentile" value={hover.rrPercentile != null ? ordinal(hover.rrPercentile) : '—'} />
      <Row label={`${tenor.days}D ATM IV`} value={percent(hovered.atmIv)} /><Row label="RR25 (call − put)" value={signed(hovered.rr, 2, ' vp')} />
      {rrAbsolute(hovered.rr) && <p className="mt-1 text-subtle">RR25 {rrAbsolute(hovered.rr)}</p>}
      {rrRelative(hovered.rr, hover.rrPercentile) && <p className="text-subtle">Percentile {rrRelative(hovered.rr, hover.rrPercentile)}</p>}
      {hover.quadrant && <p className="mt-1 text-muted">{compass.quadrants[hover.quadrant]}</p>}
    </div>}
  </div>
}

function Row({ label, value }: { label: string; value: string }) {
  return <div className="flex justify-between gap-4 py-0.5">
    <span className="text-muted">
      {label}
    </span>
    <span className="font-mono text-foreground">
      {value}
    </span>
  </div>
}

const short = (r: { status: string; observations: number; required: number }) =>
  r.status === 'insufficient_history' ? `Warming up · ${r.observations}/${r.required} days` : r.status.replaceAll('_', ' ')

// Summary ------------------------------------------------------------------------------------------------------
const changeText = (items: CompassChange[] | undefined, unit: string) => (items ?? []).map(c =>
  `${c.sessions}D ${c.status === 'ok' ? signed(c.value, 2, unit) : c.status === 'missing_base' ? `— (no value ${c.base})` : '—'}`).join(' · ')

function Legs({ legs, label }: { legs: CompassLeg[]; label: string }) {
  if (!legs.length) return <span className="text-amber">{label}: no expiry</span>
  return <span>{label}: {legs.map(l => `${l.contract} LO ${l.optionExpiry} (${l.dte.toFixed(1)} DTE, F ${l.futurePrice?.toFixed(2) ?? '—'}, w ${(l.weight * 100).toFixed(0)}%)`).join(' + ')}</span>
}

function ageText(timestamp: string | null) {
  if (!timestamp) return '—'
  const minutes = Math.round((Date.now() - Date.parse(timestamp)) / 60_000)
  return minutes < 90 ? `${minutes} min ago` : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h ago` : `${Math.round(minutes / 1440)} d ago`
}

// Panel ----------------------------------------------------------------------------------------------------------
export function OptionsIvRrCompass({ compass, daily }: { compass: VolatilityCompass; daily: VolatilityDailyRow[] }) {
  const [days, setDays] = useState(compass.defaultTenor)
  const tenor = tenorFor(compass, days)
  const [windowChoice, setWindowChoice] = useState<string | null>(null)
  const windowId = windowChoice ?? initialWindow(tenor, compass.defaultWindow)
  const [yAxis, setYAxis] = useState<CompassYAxis>('ivRank')
  const [trailLength, setTrailLength] = useState(String(compass.trailSessions[1] ?? 20))
  const ovx = useMemo(() => new Map(daily.map(row => [row.tradingDate, row.ovx ?? null])), [daily])
  const win = tenor?.windows.find(w => w.id === windowId) ?? tenor?.windows[0]
  const points = useMemo(() => tenor && win ? trailPoints(tenor.trails[win.id] ?? [], Number(trailLength), yAxis) : [], [tenor, win, trailLength, yAxis])
  const ivData = useMemo(() => tenor ? ivRows(tenor, win, ovx) : [], [tenor, win, ovx])
  const rrData = useMemo(() => tenor ? rrRows(tenor) : [], [tenor])
  if (compass.status !== 'ok' || !tenor || !win) return null
  const latest = tenor.latest
  const current = win.current
  const spec = compass.windows.find(w => w.id === win.id)
  const hasOvx = ivData.some(row => typeof row.ovx === 'number')
  const fallback = win.id !== compass.defaultWindow && windowChoice == null
  const allHistory = tenor.windows.find(w => !w.iv.sessions && w.id !== win.id && w.current.ivRank == null)
  return <section className={panel} aria-labelledby="iv-rr-compass-title">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 id="iv-rr-compass-title" className="font-semibold">IV rank × risk-reversal percentile · CL</h2>
        <DataFreshness sources={['options']} />
        <p className="text-xs text-muted">Where CL option prices sit against CL’s own history: vertical = how expensive {tenor.days}-day ATM volatility is; horizontal = how call-rich or put-rich the {tenor.days}-day 25Δ skew is. <strong className="text-foreground">RR25 = call IV − put IV</strong> (positive = calls richer). This describes option pricing, not a direction.</p>
      </div>
    </div>
    <div className="flex flex-wrap gap-2">
      <SegmentedControl label="Constant maturity" value={String(tenor.days)} onChange={v => {
        setDays(Number(v))
        setWindowChoice(null)
      }}
        options={compass.tenors.map(t => ({ value: String(t.days), label: `${t.days}D` }))} />
      <SegmentedControl label="Lookback window" value={win.id} onChange={setWindowChoice}
        options={tenor.windows.map(w => ({ value: w.id, label: w.label }))} />
      <SegmentedControl label="Vertical axis" value={yAxis} onChange={v => setYAxis(v as CompassYAxis)}
        options={[{ value: 'ivRank', label: 'IV rank' }, { value: 'ivPercentile', label: 'IV percentile' }]} />
      <SegmentedControl label="Trail" value={trailLength} onChange={setTrailLength}
        options={compass.trailSessions.map(n => ({ value: String(n), label: `${n} sessions` }))} />
    </div>
    {fallback && <p className="rounded-lg border border-amber/40 bg-amber/10 p-2 text-xs text-amber">The {compass.windows.find(w => w.id === compass.defaultWindow)?.label ?? compass.defaultWindow} window is still warming up; showing {win.label} instead. Ranks over a short history are provisional.</p>}
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
      <span>{win.label}:</span>
      <span>IV</span>
      <RankBadge rank={win.iv} />
      <span>RR25</span>
      <RankBadge rank={win.rr} />
    </div>
    <div className="grid gap-4 lg:grid-cols-[minmax(0,640px)_1fr]">
      <div>
        {points.length ? <QuadrantPlot points={points} compass={compass} yAxis={yAxis} tenor={tenor} /> :
          <NoData label={`No ranked point yet for ${win.label}. IV: ${windowNote(win.iv)}. RR: ${windowNote(win.rr)}.${allHistory && allHistory.id !== win.id ? ` ${allHistory.label} (provisional rank from ${allHistory.iv.required} daily values): ${rankBadge(allHistory.iv).label}.` : ''} Daily observations so far: ${tenor.history.observations} (${tenor.history.start ?? '—'} → ${tenor.history.end ?? '—'}). Missing days are never filled.`} />}
        <p className="mt-1 text-xs text-muted">Trail: last {trailLength} sessions with both ranks, older points fade; hollow = degraded input; the white point is the latest. Each point is
          ranked within its own trailing window as of that date. Midlines at {compass.midline}.</p>
      </div>
      <div className="grid content-start grid-cols-2 gap-3">
        <Stat
          label={`${tenor.days}D ATM IV`}
          value={percent(latest?.atmIv)}
          sub={changeText(
            tenor.changes?.atmIv,
            ' vp'
          )}
          missing={latest?.atmStatus.replaceAll(
            '_',
            ' '
          )}
        />
        <Stat
          label={`RR25 (${tenor.days}D, call − put)`}
          value={signed(
            latest?.rr,
            2,
            ' vp'
          )}
          note={rrAbsolute(latest?.rr)}
          sub={changeText(
            tenor.changes?.rr,
            ' vp'
          )}
          help={HELP.rr}
          missing={latest?.rrStatus.replaceAll(
            '_',
            ' '
          )}
        />
        <Stat
          label="IV rank"
          value={current.ivRank?.toFixed(0) ?? null}
          sub={win.iv.min != null ? `range ${percent(win.iv.min)} – ${percent(win.iv.max)}` : undefined}
          help={HELP.ivRank}
          missing={short(win.iv)}
          badge={win.iv}
        />
        <Stat label="IV percentile" value={current.ivPercentile?.toFixed(0) ?? null} help={HELP.ivPct} missing={short(win.iv)} />
        <Stat
          label={`RR25 percentile (${win.label})`}
          value={current.rrPercentile != null ? ordinal(current.rrPercentile) : null}
          note={rrRelative(
            latest?.rr,
            current.rrPercentile
          )}
          sub={win.rr.min != null ? `range ${signed(
            win.rr.min,
            1
          )} to ${signed(
            win.rr.max,
            1
          )} vp` : undefined}
          help={HELP.rrPct}
          missing={short(win.rr)}
          badge={win.rr}
        />
        <div className="min-w-0 rounded-lg border border-edge bg-ink/40 p-3">
          <p className="text-xs text-muted">Quadrant (pricing relative to CL’s own history, not direction)</p>
          {current.quadrant ? <p className="mt-1 text-sm font-semibold text-white">
            {compass.quadrants[current.quadrant]}
          </p> : <p className="mt-1 text-sm text-amber">Needs both ranks</p>}
          {current.quadrant && latest?.rr != null && <p className="mt-0.5 text-xs text-muted">Absolute: RR25 {rrAbsolute(latest.rr)}. Relative: {rrRelative(
            latest.rr,
            current.rrPercentile
          )}. The horizontal axis is the percentile, not the sign.</p>}
        </div>
        <div className="col-span-2 rounded-lg border border-edge p-3 text-xs text-muted space-y-1">
          <p>History ({win.label}): IV {windowNote(win.iv)}; RR {windowNote(win.rr)}.{spec ? ` Needs ${spec.min_observations} daily values${spec.sessions ? ` in ${spec.sessions} sessions` : ''}.` : ''}</p>
          <p>Snapshot: {compass.tradingDate} · calculated {compass.timestamp?.replace(
            'T',
            ' '
          ).slice(
            0,
            16
          )} UTC ({ageText(compass.timestamp)}) · run {compass.runId}{latest?.quality === 'degraded' ? ' · degraded' : ''}{latest?.flags.length ? ` · ${latest.flags.map(compassFlag).join(', ')}` : ''}</p>
          {latest && <p><Legs legs={latest.atmLegs} label="ATM IV" /><br /><Legs legs={latest.rrLegs} label="RR25" /></p>}
        </div>
      </div>
    </div>
    <div className="grid gap-4 lg:grid-cols-2">
      <div>
        <h3 className="text-sm font-semibold">A · {tenor.days}-day ATM implied volatility</h3>
        {ivData.filter(r => typeof r.atm === 'number').length < 2 ? <NoData label="Needs at least two daily values." /> :
          <TimeSeriesChart data={ivData} unit="%" lineType="linear" height={240} showDots series={[
            { key: 'atm', name: `${tenor.days}D ATM IV`, color: TRAIL },
            ...(win.iv.min != null ? [
              {
                key: 'max',
                name: `${win.label} max`,
                color: '#94a3b8',
                dashed: true
              },
              {
                key: 'min',
                name: `${win.label} min`,
                color: '#64748b',
                dashed: true
              }
            ] : []),
            ...(hasOvx ? [{ key: 'ovx', name: 'OVX (USO options, external)', color: '#a78bfa', dashed: true }] : [])
          ]} />}
        <p className="text-xs text-muted">Annualized, one value per trading date. Min/max lines span the selected window only (shown once it has enough
          history). OVX is context only and never enters a rank.</p>
      </div>
      <div>
        <h3 className="text-sm font-semibold">B · {tenor.days}-day 25Δ risk reversal (call − put)</h3>
        {rrData.filter(r => typeof r.rr === 'number').length < 2 ? <NoData label="Needs at least two daily values." /> :
          <TimeSeriesChart data={rrData} unit="vol pts" lineType="linear" height={240} zeroLine showDots series={[
            { key: 'rr', name: 'RR25 (call − put IV)', color: '#f5b942' }
          ]} />}
        <p className="text-xs text-muted">Vol points, not a percentile. Above zero: 25Δ calls priced above 25Δ puts (call-rich); below zero: put-rich. The zero line is equal call and put IV.</p>
      </div>
    </div>
    <details className="rounded-lg border border-edge p-3 text-xs text-muted">
      <summary className="cursor-pointer text-foreground">How to read this for short puts, short calls and strangles</summary>
      <div className="mt-2 space-y-1">
        <p><strong className="text-foreground">Vertical (premium level).</strong> High IV rank/percentile: options are expensive against CL’s own past, so premium sellers collect more per unit of
          expected movement than usual. That alone does not mean volatility will fall. Compare it with realized volatility (IV − RV20 above).</p>
        <p><strong className="text-foreground">Horizontal (which wing is paid).</strong> A high RR percentile means calls are unusually rich relative to puts: a short call or a call-heavy strangle collects
          unusually much for the upside wing. In oil this is often supply-risk hedging. A low RR percentile means puts
          are unusually rich (often demand or recession hedging), which favours the put wing. Skew shows where hedging demand is, not where the price is going.</p>
        <p><strong className="text-foreground">Strangles.</strong> Top half: richer premium overall. Lean strikes or sizing toward the wing the market overpays relative to history,
          keeping both sides defined by delta. Bottom half: thin premium for the same risk.</p>
        <p>Ranks over short or provisional history can flip quickly; degraded points and wide expiry brackets carry the flags shown.</p>
      </div>
    </details>
  </section>
}
