import graphite from '../../../config/graphite.json' with { type: 'json' }
import { useEffect, useMemo, useRef, useState } from 'react'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState } from '../../LoadingState'
import { fmtPrice, fmtStrike } from '../../../lib/optionsFlow'
import {
  CALENDAR_CHANGE_LAYERS, CALENDAR_HORIZONS, CALENDAR_IV_SHIFTS, CALENDAR_RANGES, CALENDAR_SIGNS, cellValue, daysToExpiry, dominantOf,
  expiryDayNote, expiryLabel, expiryMarkers, fmtDay, fmtDays, fmtEt, isDiverging, rankedSteps, rowPosition, scaleBound, signed, signedPeak, topExpiries,
  type CalendarLayer, type CalendarSign
} from '../../../lib/optionsGammaCalendar'
import { fmtExposure, heatColor } from '../../../lib/optionsGammaHeatmap'
import type { GammaCalendarExpiry, GammaCalendarKind, GammaCalendarResponse, GammaSnapshotHeatmapUnit } from '../../../../shared/types/optionsGamma'
import { Panel, UpdatingTag } from '../OptionsShared'
import { GammaCalendarExpiries } from './GammaCalendarExpiries'
import { useGamma } from './GammaContext'
import { NoGamma, PanelNote, QualityWarnings, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

const select = 'rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground'
const LEFT = 52, RIGHT = 8, TOP = 4, BOTTOM = 4, PLOT_H = 520
const LEVEL = {
  reference: '#ffffff',
  oi: '#34d399',
  gamma: '#f8fafc',
  flip: '#e879f9',
  cone: 'rgba(226,232,240,0.7)',
  monthly: '#f5b942',
  weekly: '#64748b',
  future: '#fb923c',
  selected: '#22d3ee'
}
type Overlay = 'reference' | 'oi' | 'gamma' | 'flip' | 'cone' | 'monthly' | 'weekly' | 'futures'
const OVERLAYS: { value: Overlay; label: string; color: string; hint: string }[] = [
  {
    value: 'reference',
    label: 'Current CL',
    color: LEVEL.reference,
    hint: 'Reference price of the axis future at the snapshot (mean of its options\' underlying prices).'
  },
  {
    value: 'oi',
    label: 'Major OI strikes',
    color: LEVEL.oi,
    hint: 'The three strikes with the most open interest (calls + puts) at the snapshot. A concentration of contracts, not support or resistance.'
  },
  {
    value: 'gamma',
    label: 'Gamma concentrations',
    color: LEVEL.gamma,
    hint: 'The three strikes with the largest observed (IBKR) gross gamma at the snapshot.'
  },
  {
    value: 'flip',
    label: 'Sign change (proxy)',
    color: LEVEL.flip,
    hint: 'Hypothetical price where the scenario-signed surface changes sign, per date (A and B share it). Assumes a dealer side; not an observed gamma flip. Signed views only.'
  },
  {
    value: 'cone',
    label: '±1σ implied move',
    color: LEVEL.cone,
    hint: 'F·(1 ± σ_ATM·√t): ATM IV of each expiry, total variance interpolated in time. The options-implied range, not a forecast.'
  },
  {
    value: 'monthly',
    label: 'Monthly OPEX',
    color: LEVEL.monthly,
    hint: 'Monthly option expiries. The line sits after the last column on which they are live.'
  },
  { value: 'weekly', label: 'Weekly expiries', color: LEVEL.weekly, hint: 'CL weekly options (Mon ML, Tue NL, Wed WL, Thu XL, Fri LO1–5).' },
  { value: 'futures', label: 'Futures expiry', color: LEVEL.future, hint: 'Last trade date of a CL futures contract in the selection.' }
]

type Expiries = { mode: 'all' | 'weekly' | 'monthly' | 'one'; one: { expiry: string; tradingClass: string } | null }

/** 11. Calendarized gamma surface: the current option book repriced at future dates x hypothetical CL prices. */
export function GammaCalendar() {
  const g = useGamma()
  const [open, setOpen] = useState(true)
  const [future, setFuture] = useState<string>('all')
  const [expiries, setExpiries] = useState<Expiries>({ mode: 'all', one: null })
  const [days, setDays] = useState<number>(30)
  const [range, setRange] = useState<string>('20')
  const [custom, setCustom] = useState<{ min: string; max: string }>({ min: '', max: '' })
  const [sign, setSign] = useState<CalendarSign>('gross')
  const [ivShift, setIvShift] = useState<number>(0)
  const [unit, setUnit] = useState<GammaSnapshotHeatmapUnit>('usd_1pct')
  const [compare, setCompare] = useState(false)
  const [layer, setLayer] = useState<CalendarLayer>('surface')
  const [ownScale, setOwnScale] = useState(false)
  const [contrast, setContrast] = useState<'linear' | 'sqrt'>('linear')
  const [overlays, setOverlays] = useState<Set<Overlay>>(() => new Set<Overlay>(['reference', 'oi', 'cone', 'monthly', 'weekly', 'futures']))
  const customOk = range !== 'custom' || (Number(custom.min) > 0 && Number(custom.max) > Number(custom.min))
  const kind: GammaCalendarKind = expiries.mode === 'one' ? 'all' : expiries.mode
  const shared = {
    future, days, unit, iv_shift: ivShift, as_of: g.asOf,
    ...(range === 'custom' ? { price_min: custom.min, price_max: custom.max } : { range_pct: range })
  }
  const base = useGammaQuery('gamma-calendar', open && customOk ? { ...shared, kind, compare: compare ? 'previous' : 'none' } : null)
  const one = expiries.mode === 'one' && expiries.one
  const focused = useGammaQuery('gamma-calendar', open && customOk && one ? { ...shared, expiry: one.expiry, class: one.tradingClass } : null)
  const data = one ? focused.data : base.data
  const query = one ? focused : base
  const reference = base.data?.status === 'ok' ? base.data : null
  const effectiveLayer: CalendarLayer = compare && !one && data?.comparison ? layer : 'surface'
  const toggle = (o: Overlay) => setOverlays(current => {
    const next = new Set(current)
    if (next.has(o)) next.delete(o)
    else next.add(o)
    return next
  })
  const contractOptions = (g.contracts?.contracts ?? []).filter(item => item.status === 'ok')
  const pickExpiry = (e: GammaCalendarExpiry | null) => setExpiries(e ? {
    mode: 'one',
    one: {
      expiry: e.option_expiry,
      tradingClass: e.trading_class
    }
  } : {
    mode: 'all',
    one: null
  })
  const allExpiries = reference?.expiries ?? []
  // Clicking the selected expiry again (chip or bar) goes back to all expirations.
  const onExpiry = (e: GammaCalendarExpiry | null) => pickExpiry(e && one && expiries.one?.expiry === e.option_expiry && expiries.one?.tradingClass === e.trading_class ? null : e)

  return <Panel
    title={<button type="button" onClick={() => setOpen(value => !value)} aria-expanded={open} className="inline-flex items-center gap-2">
      <span className={`inline-block text-muted transition ${open ? 'rotate-90' : ''}`}>▸</span>11 · Calendarized Gamma Surface{sign !== 'gross' ? <SignedHint text={CALENDAR_SIGNS.find(s => s.value === sign)!.hint} /> : null}
    </button>}
    subtitle={open ? `Modeled from the latest snapshot: open interest and IV frozen, only time and the hypothetical CL price change · next ${days} calendar days · ${future === 'all' ? 'all futures (front-equivalent price, every future moved by the same %)' : g.code(future)}`
      : 'Where today\'s option gamma would sit at future dates and hypothetical CL prices'}
    actions={open ? <UpdatingTag loading={query.loading && data != null} /> : null}
  >
    {!open ? null : <>
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Surface futures"
          className={select}
          value={future}
          onChange={event => {
            setFuture(event.target.value)
            setExpiries({
              mode: 'all',
              one: null
            })
          }}
        >
          <option value="all">All futures (front-equivalent)</option>
          {contractOptions.map(item => <option key={item.contract} value={item.contract}>{g.label(item.contract_rank, item.contract)}</option>)}
        </select>
        <select
          aria-label="Surface expirations"
          className={select}
          value={expiries.mode === 'one' && expiries.one ? `one:${expiries.one.expiry}:${expiries.one.tradingClass}` : expiries.mode}
          onChange={event => {
            const v = event.target.value
            if (v.startsWith('one:')) {
              const [, expiry, tradingClass] = v.split(':')
              setExpiries({ mode: 'one', one: { expiry, tradingClass } })
            }
            else setExpiries({ mode: v as Expiries['mode'], one: null })
          }}
        >
          <option value="all">All expirations</option>
          <option value="weekly">Weekly options</option>
          <option value="monthly">Monthly options (LO)</option>
          {allExpiries.map(e => <option key={e.index} value={`one:${e.option_expiry}:${e.trading_class}`}>Only {expiryLabel(e)}</option>)}
        </select>
        <SegmentedControl
          label="Horizon"
          value={String(days)}
          onChange={value => setDays(Number(value))}
          options={CALENDAR_HORIZONS.map(d => ({
            value: String(d),
            label: `${d}D`
          }))}
        />
        <SegmentedControl
          label="Price range"
          value={range}
          onChange={setRange}
          options={[
            ...CALENDAR_RANGES.map(r => ({
              value: String(r),
              label: `±${r}%`
            })),
            {
              value: 'custom',
              label: 'Custom'
            }
          ]}
        />
        {range === 'custom' ? <span className="inline-flex items-center gap-1 text-xs text-muted">
          <input
            aria-label="Lowest price"
            className={`${select} w-20`}
            inputMode="decimal"
            placeholder="min $"
            value={custom.min}
            onChange={event => setCustom(c => ({
              ...c,
              min: event.target.value
            }))}
          />–
          <input
            aria-label="Highest price"
            className={`${select} w-20`}
            inputMode="decimal"
            placeholder="max $"
            value={custom.max}
            onChange={event => setCustom(c => ({
              ...c,
              max: event.target.value
            }))}
          />
        </span> : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <SegmentedControl label="Sign" value={sign} onChange={setSign} options={CALENDAR_SIGNS.map(s => ({ value: s.value, label: s.label }))} />
        <select aria-label="Volatility scenario" className={select} value={ivShift} onChange={event => setIvShift(Number(event.target.value))}
          title="Every option's observed IV shifted in parallel; 0 = flat current IV. A what-if, not an IV forecast.">
          {CALENDAR_IV_SHIFTS.map(v => <option key={v} value={v}>{v === 0 ? 'IV: flat current' : `IV ${v > 0 ? '+' : '−'}${Math.abs(v)} vol pts`}</option>)}
        </select>
        <SegmentedControl
          label="Gamma unit"
          value={unit}
          onChange={setUnit}
          options={[
            {
              value: 'usd_1pct',
              label: 'USD /1%'
            },
            {
              value: 'futures_1usd',
              label: 'Futures /$1'
            }
          ]}
        />
        <label
          className="inline-flex cursor-pointer items-center gap-1 text-xs text-muted"
          title={one ? 'Comparison applies to the whole selection, not one expiry' : 'Compare with the latest full-chain snapshot of the previous trading day'}
        >
          <input
            type="checkbox"
            checked={compare}
            disabled={!!one}
            onChange={event => {
              setCompare(event.target.checked)
              if (!event.target.checked) setLayer('surface')
            }}
            className="accent-muted"
          />vs previous trading day
        </label>
        {compare && !one ? <select
          aria-label="Comparison layer"
          className={select}
          value={layer}
          onChange={event => setLayer(event.target.value as CalendarLayer)}
        >
          <option value="surface">Show: current surface</option>
          {CALENDAR_CHANGE_LAYERS.map(l => <option key={l.value} value={l.value} title={l.hint}>Show: {l.label}</option>)}
        </select> : null}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
        <span>Overlays:</span>
        {OVERLAYS.map(o => <label key={o.value} className="inline-flex cursor-pointer items-center gap-1" title={o.hint}>
          <input
            type="checkbox"
            checked={overlays.has(o.value)}
            onChange={() => toggle(o.value)}
            disabled={o.value === 'flip' && sign === 'gross'}
            className="accent-muted"
          />
          <span className="inline-block h-2 w-3 rounded-sm" style={{ background: o.color }} />
          {o.label}
        </label>)}
        <button
          type="button"
          className="ml-auto rounded border border-edge px-1.5"
          onClick={() => setContrast(c => c === 'sqrt' ? 'linear' : 'sqrt')}
          title="Color mapping of |value| to the surface-wide bound; √ lifts small values"
        >
          {contrast === 'sqrt' ? '√ scale' : 'linear scale'}
        </button>
        {one ? <label
          className="inline-flex inline-flex cursor-pointer items-center gap-1"
          title="Off: the colors use the all-expirations scale, so this expiry's share of the whole surface stays visible"
        >
          <input type="checkbox" checked={ownScale} onChange={event => setOwnScale(event.target.checked)} className="accent-muted" />own color scale
        </label> : null}
      </div>
      {!customOk ? <p className="text-xs text-amber">Enter a custom range with 0 &lt; min &lt; max (USD/bbl of the axis future).</p>
        : query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Modeling gamma surface…" />
        : data.status !== 'ok' ? <NoGamma reason={data.reason} />
        : <>
          <QualityWarnings quality={data.quality} />
          {compare && !one && !data.comparison ? <p className="text-[11px] text-amber">No comparison: {data.comparison_reason ?? 'no previous snapshot'}.</p> : null}
          <GammaCalendarExpiries data={reference ?? data} sign={sign} selected={one ? expiries.one : null} days={days} onExpiry={onExpiry} code={g.code} />
          <CalendarBody data={data} layer={effectiveLayer} sign={sign} overlays={overlays} code={g.code} contrast={contrast}
            scaleFrom={one && !ownScale && reference ? reference : data} selected={one ? expiries.one : null}
            markers={reference ?? data} onExpiry={onExpiry} />
          <CalendarMetrics data={data} sign={sign} code={g.code} />
          {compare && !one && data.comparison ? <ComparisonSummary data={data} sign={sign} /> : null}
          <CalendarNotes data={data} sign={sign} />
        </>}
    </>}
  </Panel>
}

type BodyProps = {
  data: GammaCalendarResponse; layer: CalendarLayer; sign: CalendarSign; overlays: Set<Overlay>; code: (l: string | null | undefined) => string
  scaleFrom: GammaCalendarResponse; selected: { expiry: string; tradingClass: string } | null; markers: GammaCalendarResponse
  onExpiry: (e: GammaCalendarExpiry | null) => void; contrast: 'linear' | 'sqrt'
}

function CalendarBody(props: BodyProps) {
  const { data, layer, sign, scaleFrom } = props
  const diverging = isDiverging(layer, sign)
  const scale = useMemo(() => scaleBound(scaleFrom, scaleFrom === data ? layer : 'surface', sign), [scaleFrom, data, layer, sign])
  const unit = data.model?.unit ?? 'usd_1pct'
  const stops = diverging ? [-1, -0.5, 0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted">
      <span className="inline-flex items-center gap-2">
        {diverging ? <span>{layer === 'surface' ? 'negative' : 'fell'}</span> : null}
        <span className="inline-flex h-2.5 w-36 overflow-hidden rounded-sm">
          {stops.map(t => <span
            key={t}
            className="flex-1"
            style={{ background: heatColor(
                t * (scale.bound || 1),
                scale.bound || 1,
                diverging ? 'diverging' : 'sequential',
                'linear'
              ) ?? undefined }}
          />)}
        </span>
        <span>{diverging ? (layer === 'surface' ? 'positive' : 'rose') : 'more gamma'}</span>
        <span className="font-mono">{diverging ? '±' : '0 → '}{scale.bound ? fmtExposure(scale.bound, unit) : '—'}</span>
        {scale.clipped ? <span>({scale.clipped} cell{scale.clipped === 1 ? '' : 's'} above, at full color; max {fmtExposure(scale.max, unit)})</span> : null}
      </span>
      <span>{scaleFrom !== data ? 'scale of all expirations' : 'one scale for the whole surface'} · {props.contrast === 'sqrt' ? '√' : 'linear'} contrast</span>
      {layer !== 'surface' ? <span className="text-subtle">{CALENDAR_CHANGE_LAYERS.find(l => l.value === layer)?.label} vs {data.previous_snapshot?.trading_date}</span> : null}
    </div>
    <div className="overflow-x-auto rounded-lg border border-edge bg-ink/40">
      <div className="min-w-[640px]">
        <ExpiryStrip {...props} />
        <CalendarCanvas {...props} bound={scale.bound} diverging={diverging} />
        <DateAxis data={data} />
      </div>
    </div>
    <p className="text-[11px] text-muted">Click an expiry chip above the surface to show only that expiration's contribution (click again for all). Shaded date
      labels are weekends or CME holidays. The model still ages the book in calendar time there. <span className="text-[#f5b942]">⌛</span> marks columns where options expiring that day are still live. Hover for their trading cut-offs.</p>
  </div>
}

const colX = (data: GammaCalendarResponse, col: number) => col / (data.columns?.length || 1)

/** Expiry chips above their last live column; clickable. */
function ExpiryStrip({ data, markers, overlays, selected, onExpiry }: BodyProps) {
  const items = expiryMarkers(markers).filter(m => (m.expiry.monthly ? overlays.has('monthly') : overlays.has('weekly')))
  const n = data.columns?.length || 1
  const futures = overlays.has('futures') ? (markers.futures_expiring ?? []) : []
  const stack = new Map<number, number>()
  return <div className="relative h-14 border-b border-edge" style={{ marginLeft: LEFT, marginRight: RIGHT }}>
    {items.map(m => {
      const level = stack.get(m.col) ?? 0
      stack.set(m.col, level + 1)
      const active = selected && selected.expiry === m.expiry.option_expiry && selected.tradingClass === m.expiry.trading_class
      return <button
        key={m.expiry.index}
        type="button"
        onClick={() => onExpiry(m.expiry)}
        className={`absolute whitespace-nowrap rounded px-1 text-[9px] leading-[13px] ${active ? 'ring-1 ring-accent' : ''}`}
        style={{
          left: `${((m.col + 1) / n) * 100}%`,
          top: 1 + (level % 4) * 13,
          transform: 'translateX(-100%)',
          background: active ? '#0e3a44' : '#111823',
          color: m.expiry.monthly ? LEVEL.monthly : '#a3b1c2',
          border: `1px solid ${m.expiry.monthly ? LEVEL.monthly : '#334155'}`
        }}
        title={`${expiryLabel(m.expiry)} · ${m.expiry.kind ?? ''} · cut-off ${fmtEt(m.expiry.cutoff)} · ${m.expiry.share_at_reference != null ? `${(m.expiry.share_at_reference * 100).toFixed(1)}% of gross at the reference now` : ''}${m.live ? '' : ' · expired before this column'}`}
      >
        {m.expiry.trading_class}{m.expiry.monthly ? ` ${m.expiry.contract.slice(2)}` : ''}
      </button>
    })}
    {futures.map(f => {
      const col = (data.columns ?? []).findIndex(c => c.date === f.date)
      return col < 0 ? null : <span
        key={f.contract}
        className="absolute bottom-0 whitespace-nowrap text-[9px]"
        style={{
          left: `${((col + 1) / n) * 100}%`,
          transform: 'translateX(-100%)',
          color: LEVEL.future
        }}
        title={`${f.contract} last trade date ${f.date}`}
      >{f.contract} LTD ▾</span>
    })}
  </div>
}

function DateAxis({ data }: { data: GammaCalendarResponse }) {
  const cols = data.columns ?? []
  const every = cols.length > 46 ? 7 : cols.length > 16 ? 2 : 1
  return <div className="relative h-11 border-t border-edge" style={{ marginLeft: LEFT, marginRight: RIGHT }}>
    {cols.map((c, i) => {
      const note = expiryDayNote(data, i)
      return note ? <span key={`x-${c.date}`} className="absolute bottom-0 cursor-help text-center text-[10px] leading-none text-[#f5b942]"
        style={{ left: `${colX(data, i) * 100}%`, width: `${100 / (cols.length || 1)}%` }} title={note.text} aria-label={note.text} role="img">⌛</span> : null
    })}
    {cols.map((c, i) => i % every === 0 || i === 0 ? <span
      key={c.date}
      className={`absolute top-0.5 whitespace-nowrap text-[10px] leading-tight ${c.session ? 'text-subtle' : 'text-muted'}`}
      style={{ left: `${colX(
          data,
          i
        ) * 100}%` }}
      title={c.holiday ? `CME holiday (${c.holiday})` : c.weekend ? 'Weekend' : undefined}
    >
      {i === 0 ? 'Snapshot' : fmtDay(
        c.date,
        c.weekday
      )}
      <br />
      <span className="text-muted">
        {i === 0 ? fmtDay(c.date) : c.holiday ? 'holiday' : c.weekend ? '' : `+${i}d`}
      </span>
    </span> : null)}
  </div>
}

function CalendarCanvas({ data, layer, sign, overlays, bound, diverging, code, markers, contrast }: BodyProps & { bound: number; diverging: boolean }) {
  const wrap = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [width, setWidth] = useState(0)
  const [hover, setHover] = useState<{ cx: number; cy: number; col: number; row: number } | null>(null)
  const rowsAsc = useMemo(() => data.rows ?? [], [data.rows])
  const cols = useMemo(() => data.columns ?? [], [data.columns])
  const nR = rowsAsc.length, nC = cols.length
  const rowH = PLOT_H / Math.max(1, nR)
  const height = TOP + PLOT_H + BOTTOM
  const plotW = Math.max(0, width - LEFT - RIGHT)
  const colW = plotW / Math.max(1, nC)

  useEffect(() => {
    const element = wrap.current
    if (!element) return
    const observer = new ResizeObserver(entries => setWidth(Math.floor(entries[0].contentRect.width)))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const element = canvas.current
    const ctx = element?.getContext('2d')
    if (!element || !ctx || !width) return
    const xs = (col: number) => LEFT + col * colW
    const yPrice = (price: number | null | undefined) => {
      const r = rowPosition(rowsAsc, price ?? null)
      return r == null ? null : TOP + r * rowH
    }
    const ratio = window.devicePixelRatio || 1
    element.width = width * ratio
    element.height = height * ratio
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    ctx.clearRect(0, 0, width, height)
    // Cells: row 0 at the top = highest price.
    for (let c = 0; c < nC; c++) {
      for (let r = 0; r < nR; r++) {
        const v = cellValue(data, layer, sign, c, nR - 1 - r)
        ctx.fillStyle = heatColor(v ?? 0, bound, diverging ? 'diverging' : 'sequential', contrast) ?? graphite.base.ink
        ctx.fillRect(xs(c), TOP + r * rowH, Math.max(1, colW - (colW > 6 ? 1 : 0)), Math.max(1, rowH - (rowH > 5 ? 0.5 : 0)))
      }
    }
    // Weekend / holiday columns: a thin dark band at the top and bottom.
    for (let c = 0; c < nC; c++) if (!cols[c].session) {
      ctx.fillStyle = 'rgba(6,9,13,0.85)'
      ctx.fillRect(xs(c), 0, colW - 1, TOP)
      ctx.fillRect(xs(c), TOP + PLOT_H, colW - 1, BOTTOM)
    }
    // Snapshot column separator.
    ctx.strokeStyle = graphite.base.line
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.moveTo(xs(1) - 0.5, 0)
    ctx.lineTo(xs(1) - 0.5, height)
    ctx.stroke()
    // Price labels.
    ctx.font = '10px ui-monospace, monospace'
    ctx.textAlign = 'right'
    ctx.textBaseline = 'middle'
    ctx.fillStyle = graphite.base.muted
    const every = Math.max(1, Math.ceil(14 / rowH))
    for (let r = 0; r < nR; r++) if ((nR - 1 - r) % every === 0) ctx.fillText(fmtStrike(rowsAsc[nR - 1 - r]), LEFT - 6, TOP + r * rowH + rowH / 2)
    const hline = (y: number | null, color: string, dash: number[], w = 1.25, label?: string) => {
      if (y == null) return
      ctx.setLineDash(dash)
      ctx.strokeStyle = color
      ctx.lineWidth = w
      ctx.beginPath()
      ctx.moveTo(LEFT, y)
      ctx.lineTo(LEFT + plotW, y)
      ctx.stroke()
      ctx.setLineDash([])
      if (label) {
        ctx.textAlign = 'left'
        ctx.fillStyle = color
        ctx.fillText(label, LEFT + 3, y - 6)
        ctx.textAlign = 'right'
      }
    }
    const vline = (col: number, color: string, dash: number[], w = 1) => {
      const x = xs(col + 1) - 0.5
      ctx.setLineDash(dash)
      ctx.strokeStyle = color
      ctx.lineWidth = w
      ctx.beginPath()
      ctx.moveTo(x, TOP)
      ctx.lineTo(x, TOP + PLOT_H)
      ctx.stroke()
      ctx.setLineDash([])
    }
    // Vertical markers sit after the last live column of each expiry.
    for (const m of expiryMarkers(markers)) {
      if (m.expiry.monthly ? overlays.has('monthly') : overlays.has('weekly')) vline(
        m.col,
        m.expiry.monthly ? LEVEL.monthly : LEVEL.weekly,
        m.expiry.monthly ? [] : [
          2,
          3
        ],
        m.expiry.monthly ? 1.5 : 1
      )
    }
    if (overlays.has('futures')) for (const f of markers.futures_expiring ?? []) {
      const col = cols.findIndex(c => c.date === f.date)
      if (col >= 0) vline(col, LEVEL.future, [6, 3], 1.5)
    }
    if (overlays.has('cone') && data.implied_move) {
      for (const side of ['upper', 'lower'] as const) {
        ctx.setLineDash([3, 3])
        ctx.strokeStyle = LEVEL.cone
        ctx.lineWidth = 1.25
        ctx.beginPath()
        let started = false
        data.implied_move.forEach((m, c) => {
          const y = m ? yPrice(m[side]) : null
          if (y == null) {
            started = false
            return
          }
          const x = xs(c) + colW / 2
          if (started) ctx.lineTo(x, y); else {
            ctx.moveTo(x, y)
            started = true
          }
        })
        ctx.stroke()
        ctx.setLineDash([])
      }
    }
    if (overlays.has('oi')) for (const l of data.levels?.open_interest ?? []) hline(
      yPrice(l.axis_price),
      LEVEL.oi,
      [
        1,
        3
      ],
      1.5,
      `OI ${fmtStrike(l.strike)}${data.futures && data.futures.length > 1 ? ` ${code(l.contract)}` : ''}`
    )
    if (overlays.has('gamma')) for (const l of data.levels?.gross_gamma ?? []) hline(yPrice(l.axis_price), LEVEL.gamma, [6, 4], 1, `Γ ${fmtStrike(l.strike)}`)
    if (overlays.has('reference')) hline(yPrice(data.reference_price), LEVEL.reference, [5, 3], 1.5, `CL ${fmtPrice(data.reference_price)}`)
    if (overlays.has('flip') && sign !== 'gross' && data.flips) {
      ctx.fillStyle = LEVEL.flip
      data.flips.forEach((f, c) => {
        const y = f.nearest ? yPrice(f.nearest.price) : null
        if (y != null) ctx.fillRect(xs(c) + 1, y - 1.5, Math.max(2, colW - 2), 3)
      })
    }
  }, [data, markers, layer, sign, overlays, bound, diverging, contrast, width, height, nR, nC, rowH, colW, plotW, cols, rowsAsc, code])

  const locate = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - box.left, y = event.clientY - box.top
    const col = Math.floor((x - LEFT) / (colW || 1)), r = Math.floor((y - TOP) / rowH)
    return col >= 0 && col < nC && r >= 0 && r < nR ? { cx: event.clientX, cy: event.clientY, col, row: nR - 1 - r } : null
  }
  return <div ref={wrap} className="relative w-full">
    <canvas ref={canvas} style={{ width: '100%', height }} className="block cursor-crosshair" role="img"
      aria-label="Modeled gamma exposure by future date (columns) and hypothetical CL price (rows)"
      onMouseMove={event => setHover(locate(event))} onMouseLeave={() => setHover(null)} />
    {hover ? <div className={`${tooltipBox} pointer-events-none fixed z-50 w-80`}
      style={{ left: Math.min(hover.cx + 16, window.innerWidth - 336), top: Math.min(hover.cy + 16, window.innerHeight - 440) }}>
      <CellTip data={data} layer={layer} sign={sign} col={hover.col} row={hover.row} code={code} />
    </div> : null}
  </div>
}

function CellTip({ data, layer, sign, col, row, code }: {
  data: GammaCalendarResponse;
  layer: CalendarLayer;
  sign: CalendarSign;
  col: number;
  row: number;
  code: (l: string | null | undefined) => string
}) {
  const column = data.columns![col]
  const price = data.rows![row]
  const unit = data.model?.unit ?? 'usd_1pct'
  const calls = data.calls?.[col]?.[row] ?? null, puts = data.puts?.[col]?.[row] ?? null
  const scenario = CALENDAR_SIGNS.find(s => s.value === sign)!
  const dominant = dominantOf(data, col, row)
  const live = (data.expiries ?? []).map(e => ({ e, d: daysToExpiry(column, e) })).filter(x => x.d > 0).sort((a, b) => a.d - b.d)
  const ratio = data.axis && data.futures && data.futures.length > 1 ? data.futures : null
  return <>
    <p className="mb-1 font-semibold text-foreground">CL {fmtPrice(price)} (hypothetical) · {col === 0 ? 'snapshot' : `${column.weekday} ${column.date}`}</p>
    {expiryDayNote(data, col) ? <p className="mb-1 text-[11px] text-[#f5b942]">{expiryDayNote(data, col)!.text}</p> : null}
    <p className="mb-1 text-[11px] text-muted">
      {col === 0 ? `each option at its capture time (${data.snapshot?.captured_at.slice(
        0,
        16
      ).replace(
        'T',
        ' '
      )}Z)` : `evaluated ${data.model?.eval_time ?? ''} that day`}
      {!column.session ? ` · ${column.holiday ? `CME holiday (${column.holiday})` : 'weekend'}` : ''}
    </p>
    {layer !== 'surface' && data.comparison ? <>
      {(['total', 'oi_change', 'iv_change', 'contract_set'] as const).map(k => <TipRow key={k} label={CALENDAR_CHANGE_LAYERS.find(l => l.value === k)!.label}
        value={fmtExposure(signed(data.comparison![k].calls[col]?.[row] ?? null, data.comparison![k].puts[col]?.[row] ?? null, sign), unit, true)} />)}
      <p className="text-[11px] text-muted">vs {data.previous_snapshot?.trading_date} on the same date and price; time and price are axes here, so they do not enter the change.</p>
      <div className="my-1 border-t border-edge" />
    </> : null}
    <TipRow
      label={sign === 'gross' ? 'Total gross gamma' : <span>Total, scenario {sign}</span>}
      value={fmtExposure(
        signed(
          calls,
          puts,
          sign
        ),
        unit,
        sign !== 'gross'
      )}
    />
    <TipRow label="Call contribution" value={fmtExposure(sign === 'B' ? -(calls ?? 0) : calls, unit, sign !== 'gross')} />
    <TipRow label="Put contribution" value={fmtExposure(sign === 'A' ? -(puts ?? 0) : puts, unit, sign !== 'gross')} />
    <p className="py-0.5">
      <span className="text-muted">Dominant expirations: </span>
      <span className="font-mono text-foreground">
        {dominant.length ? dominant.map(d => `${expiryLabel(d.expiry)} ${(d.share * 100).toFixed(0)}% (${fmtDays(daysToExpiry(
          column,
          d.expiry
        ))} left)`).join(', ') : '—'}
      </span>
    </p>
    <TipRow label="Nearest live expiry" value={live[0] ? `${expiryLabel(live[0].e, false)} · ${fmtDays(live[0].d)}` : 'none live'} />
    <TipRow
      label="Live contracts / OI"
      value={`${column.live_contracts} / ${column.live_oi_share != null ? `${(column.live_oi_share * 100).toFixed(0)}%` : '—'}`}
    />
    {ratio ? <p className="text-[11px] text-muted">Front-equivalent: {ratio.slice(
      0,
      3
    ).map(f => `${code(f.contract)} ${fmtPrice(price * f.ratio_to_axis)}`).join(' · ')}</p> : null}
    <div className="mt-1 border-t border-edge pt-1 text-[11px] text-muted">
      <p>Positioning: {sign === 'gross' ? 'none assumed (unsigned)' : `${scenario.label}, assumed, not observed`}.</p>
      <p>Volatility: {data.model?.iv}. OI frozen.</p>
      <p>Source: snapshot run {data.snapshot?.run_id}, {data.snapshot?.trading_date} ({data.snapshot?.captured_at.slice(11, 16)}Z).</p>
    </div>
  </>
}

function Stat({ label, value, children }: { label: React.ReactNode; value: React.ReactNode; children?: React.ReactNode }) {
  return <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
    <p className="text-[11px] text-muted">{label}</p>
    <p className="font-mono text-sm text-foreground">{value}</p>
    {children ? <div className="mt-1 space-y-0.5 text-[11px] text-muted">{children}</div> : null}
  </div>
}

function CalendarMetrics({ data, sign, code }: { data: GammaCalendarResponse; sign: CalendarSign; code: (l: string | null | undefined) => string }) {
  const unit = data.model?.unit ?? 'usd_1pct'
  const at = data.at_reference
  const peaks = data.peaks ?? {}
  const strike = data.levels?.gross_gamma[0]
  const neg = sign === 'gross' ? null : signedPeak(data, sign, 'negative')
  const pos = sign === 'gross' ? null : signedPeak(data, sign, 'positive')
  const steps = rankedSteps(data)
  const expiries = topExpiries(data)
  const cell = (c: {
    date: string;
    price: number;
    value: number
  } | null | undefined, signedValue = false) => c ? `${fmtExposure(
    c.value,
    unit,
    signedValue
  )} at ${fmtPrice(c.price)}, ${fmtDay(c.date)}` : '—'
  return <div className="space-y-1">
    <p className="text-[11px] text-muted">Descriptive model outputs, not trade signals.</p>
    <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
      <Stat label={`Now at the reference (CL ${fmtPrice(at?.price)})`} value={fmtExposure(at?.gross ?? null, unit)}>
        {sign !== 'gross' ? <div>Scenario {sign}: <span className="font-mono text-foreground">
          {fmtExposure(
            sign === 'A' ? at?.signed_a ?? null : at?.signed_a != null ? -at.signed_a : null,
            unit,
            true
          )}
        </span> <span className="italic">assumption</span></div> : null}
        <div title={at?.note}>Observed IBKR gamma, same rows: <span className="font-mono text-foreground">
          {fmtExposure(
            at?.observed_gross ?? null,
            unit
          )}
        </span> (model/observed {at?.model_to_observed != null ? at.model_to_observed.toFixed(3) : '—'})</div>
      </Stat>
      <Stat
        label="Largest absolute gamma strike now (observed)"
        value={strike ? `${fmtStrike(strike.strike)}${data.futures && data.futures.length > 1 ? ` ${code(strike.contract)}` : ''}` : '—'}
      >
        {strike ? <div>{fmtExposure(
          strike.gross_gamma_exposure,
          'usd_1pct'
        )} gross · OI {Math.round(strike.open_interest).toLocaleString('en-US')} ({Math.round(strike.call_open_interest).toLocaleString('en-US')} C / {Math.round(strike.put_open_interest).toLocaleString('en-US')} P)</div> : null}
      </Stat>
      <Stat
        label="Date with the largest modeled gamma concentration"
        value={peaks.gross_date ? `${fmtDay(peaks.gross_date.date)} · peak ${fmtExposure(
          peaks.gross_date.value,
          unit
        )}` : '—'}
      >
        <div>At the reference price: largest on {peaks.reference_date ? `${fmtDay(peaks.reference_date.date)} (${fmtExposure(
          peaks.reference_date.value,
          unit
        )})` : '—'}</div>
      </Stat>
      <Stat label="Largest modeled |exposure| (price, date)" value={sign === 'gross' ? cell(peaks.gross) : cell(neg, true)}>
        {sign === 'gross' ? <div>Gross, unsigned</div> : <>
          <div>Most negative under {sign} (shown); most positive: {cell(pos, true)}</div>
        </>}
      </Stat>
      <Stat
        label="Expirations contributing most (at the reference, now)"
        value={expiries[0] ? `${expiryLabel(expiries[0])} ${((expiries[0].share_at_reference ?? 0) * 100).toFixed(0)}%` : '—'}
      >
        {expiries.slice(1).map(e => <div key={e.index}>{expiryLabel(e)} <span className="font-mono text-foreground">{((e.share_at_reference ?? 0) * 100).toFixed(1)}%</span></div>)}
      </Stat>
      <Stat
        label="Gamma at the reference before → after expirations"
        value={steps[0] ? `${fmtDay(steps[0].date)}: ${fmtExposure(
          steps[0].before,
          unit
        )} → ${fmtExposure(
          steps[0].after,
          unit
        )}` : 'no expiry in the horizon'}
      >
        {steps.slice(1).map(s => <div key={`${s.expiry}-${s.date}`}>{fmtDay(s.date)} {data.expiries?.[s.expiry] ? expiryLabel(
          data.expiries[s.expiry],
          false
        ) : ''}: <span className="font-mono text-foreground">
            {fmtExposure(
              s.change,
              unit,
              true
            )}
          </span></div>)}
        <div>Next-day column, CL held at the reference; includes one day of decay of the rest.</div>
      </Stat>
    </div>
  </div>
}

function ComparisonSummary({ data, sign }: { data: GammaCalendarResponse; sign: CalendarSign }) {
  const c = data.comparison
  if (!c) return null
  const unit = data.model?.unit ?? 'usd_1pct'
  const h = c.headline
  const v = (k: keyof typeof h) => fmtExposure(signed(h[k].calls, h[k].puts, sign), unit, true)
  return <div className="rounded-lg border border-edge bg-ink/40 px-3 py-2 text-[11px] text-muted">
    <p className="mb-1 text-subtle">At the reference, {sign === 'gross' ? 'gross' : `scenario ${sign}`}: {data.previous_snapshot?.trading_date} {fmtExposure(
      signed(
        h.previous.calls,
        h.previous.puts,
        sign
      ),
      unit,
      sign !== 'gross'
    )} → now {fmtExposure(
      signed(
        h.current.calls,
        h.current.puts,
        sign
      ),
      unit,
      sign !== 'gross'
    )}</p>
    <div className="grid gap-x-4 sm:grid-cols-3 xl:grid-cols-6">
      <TipRow label="Time decay" value={v('time_decay')} />
      <TipRow label={`Futures move (${fmtPrice(c.previous_reference_price)} → ${fmtPrice(data.reference_price)})`} value={v('price_move')} />
      <TipRow label="Reported OI changes" value={v('oi_change')} />
      <TipRow label="IV repricing" value={v('iv_change')} />
      <TipRow
        label="Listed / not collected"
        value={fmtExposure(
          signed(
            (h.listed_or_new.calls ?? 0) + (h.not_in_current.calls ?? 0),
            (h.listed_or_new.puts ?? 0) + (h.not_in_current.puts ?? 0),
            sign
          ),
          unit,
          true
        )}
      />
      <TipRow label="Dealer-model change" value={v('dealer_model_change')} />
    </div>
    <p className="mt-1">Exact sequential split (time, then price, then OI, then IV), contract by contract ({c.matched_contracts.toLocaleString('en-US')} matched, {c.current_only} only now, {c.previous_only} only before
      {Object.entries(c.coverage.excluded).map(([reason, count]) => `, ${count} ${reason.replaceAll('_', ' ')}`)}). The sign model is a fixed convention, so it never changes between snapshots.</p>
  </div>
}

function CalendarNotes({ data, sign }: { data: GammaCalendarResponse; sign: CalendarSign }) {
  return <>
    <details className="text-[11px] text-muted">
      <summary className="cursor-pointer text-subtle">Model assumptions and how to read the colors</summary>
      <ul className="mt-1 list-disc space-y-0.5 pl-5">{data.assumptions.map(a => <li key={a}>{a}</li>)}</ul>
      <p className="mt-1">{sign === 'gross' ? data.definitions.gross : `${data.definitions.negative_region} ${data.definitions.positive_region}`}</p>
      <p className="mt-1">{data.definitions.multi_future}</p>
    </details>
    <PanelNote>
      Each column ages the {data.snapshot?.trading_date} option book to a future date; each row is a hypothetical CL price, not a forecast. Unit: {data.units[data.model?.unit ?? 'usd_1pct']}.
      Black-76 with each option's own IV, strike, trading cut-off and its own future; options drop out after expiry,
        which is why the surface thins after each OPEX line.
      Gamma of options in their last day is very sensitive to price and to the IV assumption; read expiry-day columns as indicative.
    </PanelNote>
  </>
}
