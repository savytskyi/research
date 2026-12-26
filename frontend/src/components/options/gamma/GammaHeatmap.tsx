import graphite from '../../../config/graphite.json' with { type: 'json' }
import { useEffect, useMemo, useRef, useState } from 'react'
import { SegmentedControl } from '../../Controls'
import { ErrorState, LoadingState, NoData } from '../../LoadingState'
import { fmtPrice, fmtStrike } from '../../../lib/optionsFlow'
import { CONVENTION_HINT, fmtCoverage, optionExpiryLabel, parseGammaExpiry, type GammaExpiry } from '../../../lib/optionsGamma'
import {
  buildAxis, cellValue, fmtExposure, fmtOi, fmtSession, fmtHeatmapTime, heatColor, maskExpiries, oiNote, priceRow, scaleBound,
  SLOT_LABEL, HEATMAP_COLORS, HEATMAP_DAYS, HEATMAP_RANGES, HEATMAP_VALUES, HEATMAP_ZONES, type AxisSlot, type HeatmapAxis, type HeatmapValue,
  type HeatmapZone
} from '../../../lib/optionsGammaHeatmap'
import type { GammaSnapshotHeatmapColumn, GammaSnapshotHeatmapResponse, GammaSnapshotHeatmapUnit, SlotStatus } from '../../../../shared/types/optionsGamma'
import { Panel, UpdatingTag } from '../OptionsShared'
import { useGamma } from './GammaContext'
import { NoGamma, PanelNote, SignedHint, TipRow, tooltipBox, useGammaQuery } from './GammaShared'

const select = 'rounded border border-edge bg-ink px-2 py-1.5 text-xs text-foreground'
const LEFT = 54, RIGHT = 6, TOP = 6, BOTTOM = 6, SIDE_W = 232
const LEVEL = { call: '#34d399', put: '#f5b942', gross: '#f8fafc', move: 'rgba(226,232,240,0.75)', flip: '#e879f9', roll: '#f5b942', missed: '#f5b942' }
/** Marker per slot state without a snapshot (completed slots are the snapshot cells themselves). */
const SLOT_MARK: Record<Exclude<SlotStatus, 'completed'>, { glyph: string; color: string }> = {
  missed: { glyph: '▼', color: LEVEL.missed }, failed: { glyph: '✕', color: '#f87171' },
  running: { glyph: '●', color: '#38bdf8' }, open: { glyph: '○', color: '#94a3b8' }, upcoming: { glyph: '▽', color: '#5b6878' }
}
const SLOT_ORDER = ['missed', 'failed', 'running', 'open', 'upcoming'] as const

function slotTitle(m: AxisSlot) {
  const head = `Scheduled ${m.name} slot ${m.start.slice(11, 16)}–${m.end.slice(11, 16)} UTC: ${SLOT_LABEL[m.status]}`
  const tries = (m.slot.attempts ?? []).map(a => `${a.started_at?.slice(11, 16) ?? '—'} ${a.status ?? ''}${a.run_id ? ` run ${a.run_id}` : ''}`
    + ` (${a.kind === 'tws' ? 'TWS not reachable' : a.kind === 'lines_busy' ? 'IBKR market-data lines busy' : 'collection'})${a.error ? `: ${a.error.slice(
      0,
      120
    )}` : ''}`)
  return [
    head,
    m.status === 'running' && m.slot.run_id ? `run ${m.slot.run_id} started ${m.slot.started_at?.slice(
      11,
      16
    )} UTC` : '',
    ...tries
  ].filter(Boolean).join('\n')
}

/** Re-render every minute so slot states follow the clock (window opening and closing) between data changes. */
function useMinute() {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 60_000)
    return () => clearInterval(id)
  }, [])
  return now
}
type Overlay = 'price' | 'call_oi' | 'put_oi' | 'gross' | 'move' | 'flip'
const OVERLAYS: { value: Overlay; label: string; color: string; hint: string }[] = [
  {
    value: 'price',
    label: 'Futures price',
    color: '#ffffff',
    hint: 'Dot = the reference price F each snapshot\'s gamma uses (mean of its options\' underlying prices); white path = the future\'s quotes captured during the run. Dotted = no price data between snapshots (not a path); nothing is joined overnight or across a roll. Whisker at the session\'s right edge = full-Globex-session high–low (IBKR daily bar).'
  },
  {
    value: 'call_oi',
    label: 'Largest call OI',
    color: LEVEL.call,
    hint: 'Strike with the most call open interest in that snapshot. A concentration of contracts, not resistance; OI does not show who is long.'
  },
  {
    value: 'put_oi',
    label: 'Largest put OI',
    color: LEVEL.put,
    hint: 'Strike with the most put open interest in that snapshot. A concentration of contracts, not support; OI does not show who is long.'
  },
  {
    value: 'gross',
    label: 'Largest gamma',
    color: LEVEL.gross,
    hint: 'Strike with the largest gross (calls + puts) gamma exposure in that snapshot. Where gamma sits, no positioning claim.'
  },
  {
    value: 'move',
    label: '±1σ move',
    color: LEVEL.move,
    hint: 'F ± F·σ_ATM·√T using the OTM smile at K = F and time to the chosen expiry’s trading cut-off. The options-implied one-standard-deviation range.'
  },
  {
    value: 'flip',
    label: 'Signed-GEX zero (proxy)',
    color: LEVEL.flip,
    hint: 'Price where the static-IV signed GEX proxy changes sign, ASSUMING dealers are long calls and short puts. OI has no side, so this is not an observed dealer gamma flip. All expiries only.'
  }
]

type Pick = { under: string | null; contract: string; expiry: GammaExpiry }

/** 10. Multi-day gamma / OI heatmap: every full-chain snapshot of the last N sessions at its capture time x listed strikes. */
export function GammaHeatmap() {
  const g = useGamma()
  const [open, setOpen] = useState(true)
  const [pick, setPick] = useState<Pick | null>(null)
  const followed = g.view.kind === 'aggregate' ? 'front' : g.focus ?? 'front'
  const contract = pick && pick.under === g.focus ? pick.contract : followed
  const expiry = contract === 'front' ? null : pick && pick.under === g.focus ? pick.expiry : contract === g.focus ? g.expiry : null
  const [days, setDays] = useState<number>(5)
  const [choice, setChoice] = useState<HeatmapValue>('gross')
  const [unit, setUnit] = useState<GammaSnapshotHeatmapUnit>('usd_1pct')
  const [rangePct, setRangePct] = useState<number>(20)
  const [zone, setZone] = useState<HeatmapZone>('America/New_York')
  const [rowH, setRowH] = useState(9)
  const [contrast, setContrast] = useState<'sqrt' | 'linear'>('sqrt')
  const [overlays, setOverlays] = useState<Set<Overlay>>(() => new Set<Overlay>(['price', 'call_oi', 'put_oi']))
  const [selectedRun, setSelectedRun] = useState<number | null>(null)
  const [strike, setStrike] = useState<number | null>(null)
  const query = useGammaQuery('gamma-snapshot-heatmap', open ? {
    future: contract, ...(expiry ? { expiry: expiry.expiry, class: expiry.tradingClass } : {}), days, unit, range_pct: rangePct, end: g.snapshotDate
  } : null)
  const data = query.data
  const columns = data?.status === 'ok' ? data.columns : []
  const selected = columns.find(c => c.run_id === selectedRun) ?? columns.at(-1) ?? null
  const contracts = [...new Set(columns.map(c => c.contract))]
  const flipOn = overlays.has('flip') && !expiry
  const range = data?.sessions.length ? { start: data.sessions[0].trading_date, end: data.sessions.at(-1)!.trading_date } : null
  const flipA = useGammaQuery('gamma-flip-history', flipOn && range && contracts[0] ? { future: contracts[0], granularity: 'snapshot', ...range } : null)
  const flipB = useGammaQuery('gamma-flip-history', flipOn && range && contracts[1] ? { future: contracts[1], granularity: 'snapshot', ...range } : null)
  const flips = useMemo(() => {
    const out = new Map<number, number | null>()
    for (const f of [flipA.data, flipB.data]) for (const p of f?.points ?? []) out.set(p.snapshot_run_id, p.gamma_flip_proxy ?? null)
    return out
  }, [flipA.data, flipB.data])
  const toggle = (o: Overlay) => setOverlays(current => {
    const next = new Set(current)
    if (next.has(o)) next.delete(o)
    else next.add(o)
    return next
  })
  const kind = HEATMAP_VALUES.find(v => v.value === choice)!
  const contractOptions = (g.contracts?.contracts ?? []).filter(item => item.status === 'ok')
  const row = g.contracts?.contracts.find(item => item.contract === contract) ?? null

  return <Panel
    title={<button type="button" onClick={() => setOpen(value => !value)} aria-expanded={open} className="inline-flex items-center gap-2">
      <span className={`inline-block text-muted transition ${open ? 'rotate-90' : ''}`}>▸</span>10 · Gamma &amp; OI Heatmap{choice === 'signed' ? <SignedHint text={CONVENTION_HINT} /> : null}
    </button>}
    subtitle={open ? `${kind.label} by listed strike and snapshot time · last ${days} CME session${days === 1 ? '' : 's'} · ${contract === 'front' ? 'front contract with options data at each snapshot (rolls marked)' : g.code(contract)} · ${expiry ? optionExpiryLabel({
      option_expiry: expiry.expiry,
      trading_class: expiry.tradingClass
    }) : 'all expiries summed'}`
      : 'How gamma and open interest by strike changed across snapshots and sessions'}
    actions={open ? <UpdatingTag loading={query.loading && data != null} /> : null}
  >
    {!open ? null : <>
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Heatmap contract"
          className={select}
          value={contract}
          onChange={event => setPick({
            under: g.focus,
            contract: event.target.value,
            expiry: null
          })}
        >
          <option value="front">Front (rolling)</option>
          {contractOptions.map(item => <option key={item.contract} value={item.contract}>{g.label(item.contract_rank, item.contract)}</option>)}
        </select>
        <select
          aria-label="Heatmap option expiry"
          className={select}
          disabled={contract === 'front'}
          value={expiry ? `${expiry.expiry}:${expiry.tradingClass}` : 'all'}
          onChange={event => setPick({ under: g.focus, contract, expiry: parseGammaExpiry(event.target.value) })}
          title={contract === 'front' ? 'An option expiry belongs to one contract: pick a contract first' : undefined}
        >
          <option value="all">All expiries</option>
          {(row?.option_expiries ?? []).map(item => <option
            key={`${item.option_expiry}:${item.trading_class}`}
            value={`${item.option_expiry}:${item.trading_class}`}
          >
            {optionExpiryLabel(item)}
          </option>)}
        </select>
        <SegmentedControl
          label="Heatmap sessions"
          value={String(days)}
          onChange={value => setDays(Number(value))}
          options={HEATMAP_DAYS.map(d => ({
            value: String(d),
            label: `${d}D`
          }))}
        />
        <select aria-label="Heatmap value" className={select} value={choice} onChange={event => setChoice(event.target.value as HeatmapValue)}>
          {HEATMAP_VALUES.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}
        </select>
        {kind.measure === 'gamma' ? <SegmentedControl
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
        /> : null}
        <select aria-label="Strike range" className={select} value={rangePct} onChange={event => setRangePct(Number(event.target.value))}>
          {HEATMAP_RANGES.map(r => <option key={r} value={r}>Strikes ±{r}% of F</option>)}
        </select>
        <SegmentedControl label="Time zone" value={zone} onChange={setZone} options={HEATMAP_ZONES} />
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
        <span>Overlays:</span>
        {OVERLAYS.map(o => <label key={o.value} className="inline-flex cursor-pointer items-center gap-1" title={o.hint}>
          <input
            type="checkbox"
            checked={overlays.has(o.value)}
            onChange={() => toggle(o.value)}
            disabled={o.value === 'flip' && expiry != null}
            className="accent-muted"
          />
          <span className="inline-block h-2 w-3 rounded-sm" style={{ background: o.color }} />
          {o.label}
        </label>)}
        <span className="ml-auto inline-flex items-center gap-1">Row height
          <button
            type="button"
            className="rounded border border-edge px-1.5"
            onClick={() => setRowH(h => Math.max(
              4,
              h - 2
            ))}
            aria-label="Smaller rows"
          >−</button>
          <button
            type="button"
            className="rounded border border-edge px-1.5"
            onClick={() => setRowH(h => Math.min(
              24,
              h + 2
            ))}
            aria-label="Larger rows"
          >+</button>
          <button
            type="button"
            className="ml-2 rounded border border-edge px-1.5"
            onClick={() => setContrast(c => c === 'sqrt' ? 'linear' : 'sqrt')}
            title="Color mapping of |value| to the global bound"
          >
            {contrast === 'sqrt' ? '√ scale' : 'linear scale'}
          </button>
        </span>
      </div>
      {query.error ? <ErrorState message={query.error} /> : !data ? <LoadingState label="Loading gamma heatmap…" />
        : data.status !== 'ok' ? <NoGamma reason={data.reason} />
        : !data.strikes.length ? <NoData label="No listed strikes in this range." /> : <>
          <HeatmapBody data={data} choice={choice} contrast={contrast} rowH={rowH} zone={zone} overlays={overlays} flips={flipOn ? flips : null}
            selected={selected} strike={strike} onSelect={(run, k) => {
                setSelectedRun(run)
                setStrike(k)
              }} onStrike={setStrike} code={g.code} />
          {selected ? <HeatmapMetrics data={data} column={selected} zone={zone} code={g.code} /> : null}
          <HeatmapNotes data={data} choice={choice} />
        </>}
    </>}
  </Panel>
}

type BodyProps = {
  data: GammaSnapshotHeatmapResponse; choice: HeatmapValue; contrast: 'sqrt' | 'linear'; rowH: number; zone: HeatmapZone; overlays: Set<Overlay>
  flips: Map<number, number | null> | null; selected: GammaSnapshotHeatmapColumn | null; strike: number | null
  onSelect: (run: number, strike: number) => void; onStrike: (strike: number | null) => void; code: (local: string | null | undefined) => string
}

function HeatmapBody(props: BodyProps) {
  const { data, choice, rowH } = props
  const strikesDesc = useMemo(() => [...data.strikes].reverse(), [data.strikes])
  const now = useMinute()
  const axis = useMemo(() => buildAxis(data, data.schedule.interval_hours, now), [data, now])
  const scale = useMemo(() => scaleBound(data, choice), [data, choice])
  const height = TOP + strikesDesc.length * rowH + BOTTOM
  const scroller = useRef<HTMLDivElement>(null)
  // Open centred on the latest futures price; later scrolling is the reader's.
  const reference = data.reference_price ?? null
  useEffect(() => {
    const element = scroller.current
    const row = priceRow(strikesDesc, reference)
    if (element && row != null) element.scrollTop = Math.max(0, TOP + row * rowH - element.clientHeight / 2)
  }, [strikesDesc, reference, rowH])
  const [mode, setMode] = useState<PanelMode>('oi')
  const column = props.selected
  const bar = 'sticky z-10 flex bg-ink'
  return <div className="space-y-2">
    <Legend data={data} choice={choice} scale={scale} axis={axis} />
    <div ref={scroller} className="max-h-[680px] overflow-y-auto rounded-lg border border-edge bg-ink/40">
      <div className={`${bar} top-0 border-b border-edge`}>
        <div className="relative h-9 min-w-0 flex-1"><AxisDays data={data} axis={axis} code={props.code} /></div>
        <div className="hidden shrink-0 items-center border-l border-edge px-2 md:flex" style={{ width: SIDE_W }}>
          <SegmentedControl
            label="Strike panel measure"
            value={mode}
            onChange={setMode}
            options={[
              {
                value: 'oi',
                label: 'OI'
              },
              {
                value: 'oi_change',
                label: 'OI Δ'
              },
              {
                value: 'gamma',
                label: 'Gamma'
              }
            ]}
          />
        </div>
      </div>
      <div className="flex min-w-0">
        <div className="min-w-0 flex-1"><HeatmapCanvas {...props} strikesDesc={strikesDesc} axis={axis} bound={scale.bound} height={height} /></div>
        <div className="hidden shrink-0 border-l border-edge md:block" style={{ width: SIDE_W }}>
          <StrikePanel
            data={data}
            column={column}
            strikesDesc={strikesDesc}
            rowH={rowH}
            height={height}
            strike={props.strike}
            onStrike={props.onStrike}
            mode={mode}
          />
        </div>
      </div>
      <div className={`${bar} bottom-0 border-t border-edge`}>
        <div className="relative h-6 min-w-0 flex-1"><AxisTimes data={data} axis={axis} zone={props.zone} /></div>
        <div className="hidden shrink-0 border-l border-edge px-2 py-1 text-[10px] leading-tight text-muted md:block" style={{ width: SIDE_W }}>
          <div className="flex justify-between">
            <span style={{ color: mode === 'oi_change' ? undefined : PUT_COLOR }}>◀ puts</span>
            <span>
              {column ? fmtHeatmapTime(
                column.first_captured_at,
                props.zone
              ) : '—'}
            </span>
            <span style={{ color: mode === 'oi_change' ? undefined : CALL_COLOR }}>calls ▶</span>
          </div>
        </div>
      </div>
    </div>
    <p className="text-[11px] text-muted">Strike panel: {mode === 'gamma' ? `gross gamma per side at the selected snapshot; ● = signed proxy (calls − puts, an assumption). Bars left/right separate puts and calls only` : mode === 'oi_change' ? (column ? `${oiNote(column)}. Blue added, red removed` : '') : 'open interest per side at the selected snapshot (contracts); left/right separates puts and calls only, not direction'}. Click a strike to highlight its row.</p>
  </div>
}

/** Session labels, rolls and slots without a snapshot above the plot (sticky while the strikes scroll). */
function AxisDays({ data, axis, code }: { data: GammaSnapshotHeatmapResponse; axis: HeatmapAxis; code: (l: string | null | undefined) => string }) {
  return <div className="absolute inset-y-0" style={{ left: LEFT, right: RIGHT }}>
    {axis.days.map(day => <div
      key={day.date}
      className={`absolute top-0 h-full overflow-hidden whitespace-nowrap border-l border-line pl-1 pt-0.5 text-[10px] ${day.closed ? 'text-muted' : 'text-subtle'}`}
      style={{
        left: `${day.x0 * 100}%`,
        width: `${(day.x1 - day.x0) * 100}%`
      }}
      title={day.holiday ? `CME holiday (${day.holiday}): no settlement` : day.columns.length ? undefined : 'No full-chain snapshot this session'}
    >
      {day.closed ? `${day.date.slice(5)} ${day.holiday ?? 'closed'}` : fmtSession(day.date)}
      {!day.closed && !day.columns.length ? <span className="text-muted"> · no snapshot</span> : null}
    </div>)}
    {axis.cells.filter(c => data.columns[c.col].roll).map(c => <span
      key={`roll-${c.col}`}
      className="absolute top-4 whitespace-nowrap text-[10px]"
      style={{
        left: `${c.x0 * 100}%`,
        color: LEVEL.roll
      }}
    >roll → {code(data.columns[c.col].contract)}</span>)}
    {axis.slots.map(m => {
      const mark = SLOT_MARK[m.status as keyof typeof SLOT_MARK]
      return <span
        key={`${m.date}-${m.name}`}
        className="absolute bottom-0 -translate-x-1/2 text-[9px] leading-none"
        style={{
          left: `${m.x * 100}%`,
          color: mark.color
        }}
        title={slotTitle(m)}
      >
        {mark.glyph}
      </span>
    })}
  </div>
}

/** Snapshot start times under the plot, in the chosen zone (sticky). */
function AxisTimes({ data, axis, zone }: { data: GammaSnapshotHeatmapResponse; axis: HeatmapAxis; zone: HeatmapZone }) {
  let last = -1
  const shown = axis.cells.filter(c => {
    if (c.x0 - last < 0.035) return false
    last = c.x0
    return true
  })
  return <div className="absolute inset-y-0" style={{ left: LEFT, right: RIGHT }}>
    {shown.map(c => <span key={c.col} className="absolute top-1 whitespace-nowrap font-mono text-[10px] text-muted" style={{ left: `${c.x0 * 100}%` }}>
      {fmtHeatmapTime(data.columns[c.col].first_captured_at, zone, false)}
    </span>)}
  </div>
}

function Legend({ data, choice, scale, axis }: {
  data: GammaSnapshotHeatmapResponse;
  choice: HeatmapValue;
  scale: ReturnType<typeof scaleBound>;
  axis: HeatmapAxis
}) {
  const kind = HEATMAP_VALUES.find(v => v.value === choice)!
  const fmt = (v: number) => kind.measure === 'oi' ? fmtOi(v, kind.kind === 'diverging') : fmtExposure(v, data.unit, kind.kind === 'diverging')
  const stops = kind.kind === 'diverging' ? [-1, -0.5, 0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted">
    <span className="inline-flex items-center gap-2">
      {kind.kind === 'diverging' ? <span>{choice === 'oi_change' ? 'removed' : 'negative'}</span> : null}
      <span className="inline-flex h-2.5 w-36 overflow-hidden rounded-sm">
        {stops.map(t => <span
          key={t}
          className="flex-1"
          style={{ background: heatColor(
              t * (scale.bound || 1),
              scale.bound || 1,
              kind.kind,
              'linear'
            ) ?? undefined }}
        />)}
      </span>
      <span>{kind.kind === 'diverging' ? (choice === 'oi_change' ? 'added' : 'positive') : 'more'}</span>
      <span className="font-mono">{kind.kind === 'diverging' ? '±' : '0 → '}{scale.bound ? fmt(scale.bound) : '—'}</span>
      {scale.clipped ? <span>({scale.clipped} cell{scale.clipped === 1 ? '' : 's'} above, shown at full color; max {fmt(scale.max)})</span> : null}
    </span>
    <span>one scale for every snapshot</span>
    <span className="inline-flex items-center gap-1"><span
      className="inline-block h-2.5 w-3 rounded-sm border border-edge"
      style={{ background: 'repeating-linear-gradient(135deg,#0d131b 0 3px,#2a3544 3px 4px)' }}
    />not observed (never 0)</span>
    {choice === 'oi_change' ? <span className="inline-flex items-center gap-1"><span
      className="inline-block h-2.5 w-3 rounded-sm"
      style={{ background: 'repeating-linear-gradient(45deg,#1b2430 0 2px,#3c4a5c 2px 3px)' }}
    />same OI session as previous snapshot</span> : null}
    {SLOT_ORDER.map(status => {
      const n = axis.slots.filter(m => m.status === status).length
      return n ? <span
        key={status}
        style={{ color: SLOT_MARK[status].color }}
      >{SLOT_MARK[status].glyph} {n} slot{n === 1 ? '' : 's'} {SLOT_LABEL[status]}</span> : null
    })}
  </div>
}

function pattern(context: CanvasRenderingContext2D, background: string, line: string, dir: 1 | -1, size = 6) {
  const tile = document.createElement('canvas')
  tile.width = tile.height = size
  const t = tile.getContext('2d')!
  t.fillStyle = background
  t.fillRect(0, 0, size, size)
  t.strokeStyle = line
  t.beginPath()
  if (dir === 1) {
    t.moveTo(0, size)
    t.lineTo(size, 0)
  } else {
    t.moveTo(0, 0)
    t.lineTo(size, size)
  }
  t.stroke()
  return context.createPattern(tile, 'repeat')!
}

function HeatmapCanvas({ data, choice, contrast, rowH, zone, overlays, flips, selected, strike, onSelect, strikesDesc, axis, bound, height, code }: BodyProps & {
  strikesDesc: number[];
  axis: HeatmapAxis;
  bound: number;
  height: number
}) {
  const wrap = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [width, setWidth] = useState(0)
  const [hover, setHover] = useState<{ x: number; y: number; cx: number; cy: number; col: number; row: number } | null>(null)
  const kind = HEATMAP_VALUES.find(v => v.value === choice)!
  const plotW = Math.max(0, width - LEFT - RIGHT)
  const n = strikesDesc.length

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
    const sIndex = (row: number) => n - 1 - row  // layers are indexed by ascending strike
    const xs = (f: number) => LEFT + f * plotW
    const yRow = (row: number) => TOP + row * rowH + rowH / 2
    const ratio = window.devicePixelRatio || 1
    element.width = width * ratio
    element.height = height * ratio
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    ctx.clearRect(0, 0, width, height)
    const plotH = n * rowH
    const empty = pattern(ctx, graphite.base.ink, graphite.base.panel, 1, 8)
    const missing = pattern(ctx, graphite.base.ink, graphite.base.edge, 1)
    const repeat = pattern(ctx, graphite.base.hover, graphite.base.line, -1, 4)
    // Sessions: blank (no snapshot) unless a column covers it; closed days darker.
    ctx.fillStyle = empty
    ctx.fillRect(LEFT, TOP, plotW, plotH)
    for (const day of axis.days) if (day.closed && !day.columns.length) {
      ctx.fillStyle = graphite.base.ink
      ctx.fillRect(xs(day.x0), TOP, xs(day.x1) - xs(day.x0), plotH)
    }
    const gap = rowH > 6 ? 1 : 0
    for (const cell of axis.cells) {
      const x0 = xs(cell.x0), w = Math.max(2, xs(cell.x1) - x0 - 1)
      for (let row = 0; row < n; row++) {
        const v = cellValue(data, choice, sIndex(row), cell.col)
        const color = v.state === 'ok' ? heatColor(v.value, bound, kind.kind, contrast) : null
        ctx.fillStyle = color ?? (v.state === 'no_new_oi' ? repeat : missing)
        ctx.fillRect(x0, TOP + row * rowH, w, Math.max(1, rowH - gap))
      }
    }
    // Session boundaries (labels are HTML above the plot).
    ctx.font = '10px ui-monospace, monospace'
    for (const day of axis.days) {
      const x0 = xs(day.x0)
      ctx.strokeStyle = graphite.base.line
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(x0 + 0.5, 0)
      ctx.lineTo(x0 + 0.5, TOP + plotH + BOTTOM)
      ctx.stroke()
    }
    // Strike labels.
    ctx.textAlign = 'right'
    ctx.textBaseline = 'middle'
    const every = Math.max(1, Math.ceil(12 / rowH))
    strikesDesc.forEach((k, row) => {
      if (row % every === 0 || k === strike) {
        ctx.fillStyle = k === strike ? '#f8fafc' : graphite.base.muted
        ctx.fillText(
          fmtStrike(k),
          LEFT - 6,
          yRow(row)
        )
      }
    })
    // Rolls: a dashed line; nothing is drawn or differenced across it.
    for (const cell of axis.cells) {
      const column = data.columns[cell.col]
      if (!column.roll) continue
      const x = xs(cell.x0) - 1
      ctx.setLineDash([4, 3])
      ctx.strokeStyle = LEVEL.roll
      ctx.lineWidth = 1.5
      ctx.beginPath()
      ctx.moveTo(x, 0)
      ctx.lineTo(x, TOP + plotH + BOTTOM)
      ctx.stroke()
      ctx.setLineDash([])
    }
    const yPrice = (p: number | null) => {
      const r = priceRow(strikesDesc, p)
      return r == null ? null : TOP + r * rowH + rowH / 2
    }
    const hline = (x0: number, x1: number, y: number | null, color: string, dash: number[] = [], widthPx = 1.5) => {
      if (y == null) return
      ctx.setLineDash(dash)
      ctx.strokeStyle = color
      ctx.lineWidth = widthPx
      ctx.beginPath()
      ctx.moveTo(x0, y)
      ctx.lineTo(x1, y)
      ctx.stroke()
      ctx.setLineDash([])
    }
    for (const cell of axis.cells) {
      const column = data.columns[cell.col]
      const x0 = xs(cell.x0), x1 = Math.max(x0 + 3, xs(cell.x1) - 1)
      if (overlays.has('move') && column.implied_move) {
        hline(x0, x1, yPrice(column.implied_move.upper), LEVEL.move, [3, 3], 1)
        hline(x0, x1, yPrice(column.implied_move.lower), LEVEL.move, [3, 3], 1)
      }
      if (flips && flips.has(column.run_id)) hline(x0, x1, yPrice(flips.get(column.run_id) ?? null), LEVEL.flip, [1, 2], 2)
      const marker = (level: { strike: number } | null, color: string, shape: 'up' | 'down' | 'diamond', dx: number) => {
        const y = level ? yPrice(level.strike) : null
        if (y == null) return
        const x = Math.min(x1 - 3, x0 + dx)
        ctx.fillStyle = color
        ctx.strokeStyle = graphite.base.ink
        ctx.lineWidth = 1
        ctx.beginPath()
        if (shape === 'up') {
          ctx.moveTo(x - 4, y + 3)
          ctx.lineTo(x + 4, y + 3)
          ctx.lineTo(x, y - 4)
        }
        else if (shape === 'down') {
          ctx.moveTo(x - 4, y - 3)
          ctx.lineTo(x + 4, y - 3)
          ctx.lineTo(x, y + 4)
        }
        else {
          ctx.moveTo(x, y - 4)
          ctx.lineTo(x + 4, y)
          ctx.lineTo(x, y + 4)
          ctx.lineTo(x - 4, y)
        }
        ctx.closePath()
        ctx.fill()
        ctx.stroke()
      }
      if (overlays.has('call_oi')) marker(column.levels.largest_call_oi, LEVEL.call, 'up', 6)
      if (overlays.has('put_oi')) marker(column.levels.largest_put_oi, LEVEL.put, 'down', 15)
      if (overlays.has('gross')) marker(column.levels.largest_gross, LEVEL.gross, 'diamond', 24)
    }
    if (overlays.has('price')) {
      // Session high-low of the session's future (IBKR daily bar): where it traded between snapshots, no path drawn.
      for (const day of axis.days) {
        const session = data.sessions.find(x => x.trading_date === day.date)
        const r = session?.price_range
        const hi = r ? yPrice(r.high) : null, lo = r ? yPrice(r.low) : null
        if (hi == null || lo == null) continue
        const x = xs(day.x1) - 5
        ctx.strokeStyle = 'rgba(226,232,240,0.55)'
        ctx.lineWidth = 1.5
        ctx.beginPath()
        ctx.moveTo(
          x,
          hi
        )
        ctx.lineTo(
          x,
          lo
        )
        ctx.moveTo(
          x - 3,
          hi
        )
        ctx.lineTo(
          x + 3,
          hi
        )
        ctx.moveTo(
          x - 3,
          lo
        )
        ctx.lineTo(
          x + 3,
          lo
        )
        ctx.stroke()
      }
      let last: { x: number; y: number; contract: string; date: string } | null = null
      for (const cell of axis.cells) {
        const column = data.columns[cell.col]
        const fy = yPrice(column.future_price)
        const quotes = column.quotes.map(([t, p]) => ({ x: xs(axis.x(t, column.trading_date) ?? cell.x0), y: yPrice(p) }))
          .filter((p): p is { x: number; y: number } => p.y != null)
        const fx = quotes.length ? (quotes[0].x + quotes[quotes.length - 1].x) / 2 : xs(cell.x0) + 2
        if (fy == null) {
          last = null
          continue
        }
        if (last && last.contract === column.contract && last.date === column.trading_date && !column.roll) {
          ctx.setLineDash([2, 3])
          ctx.strokeStyle = 'rgba(255,255,255,0.6)'
          ctx.lineWidth = 1
          ctx.beginPath()
          ctx.moveTo(last.x, last.y)
          ctx.lineTo(fx, fy)
          ctx.stroke()
          ctx.setLineDash([])
        }
        if (quotes.length > 1) {
          ctx.strokeStyle = '#ffffff'
          ctx.lineWidth = 1.25
          ctx.beginPath()
          quotes.forEach((p, i) => i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y))
          ctx.stroke()
        }
        ctx.fillStyle = '#ffffff'
        ctx.strokeStyle = graphite.base.ink
        ctx.lineWidth = 1.5
        ctx.beginPath()
        ctx.arc(fx, fy, 3.5, 0, Math.PI * 2)
        ctx.fill()
        ctx.stroke()
        last = { x: fx, y: fy, contract: column.contract, date: column.trading_date }
      }
    }
    // Selection: the snapshot column and the strike row.
    if (selected) {
      const cell = axis.cells.find(c => data.columns[c.col].run_id === selected.run_id)
      if (cell) {
        ctx.strokeStyle = 'rgba(248,250,252,0.8)'
        ctx.lineWidth = 1
        ctx.strokeRect(
          xs(cell.x0) - 0.5,
          TOP - 0.5,
          Math.max(
            2,
            xs(cell.x1) - xs(cell.x0)
          ),
          plotH + 1
        )
      }
    }
    if (strike != null) {
      const row = strikesDesc.indexOf(strike)
      if (row >= 0) {
        ctx.strokeStyle = '#f8fafc'
        ctx.lineWidth = 1.5
        ctx.strokeRect(LEFT - 0.5, TOP + row * rowH - 0.5, plotW + 1, rowH + 1)
      }
    }
  }, [data, choice, contrast, rowH, overlays, flips, selected, strike, strikesDesc, axis, bound, width, height, kind.kind, n, plotW])

  const locate = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - box.left, y = event.clientY - box.top
    const row = Math.floor((y - TOP) / rowH)
    const f = (x - LEFT) / (plotW || 1)
    const cell = axis.cells.find(c => f >= c.x0 && f <= c.x1)
    return cell && row >= 0 && row < n ? { x, y, cx: event.clientX, cy: event.clientY, row, col: cell.col } : null
  }
  const tip = hover ? { column: data.columns[hover.col], s: n - 1 - hover.row, k: strikesDesc[hover.row] } : null
  return <div ref={wrap} className="relative w-full">
    <canvas ref={canvas} style={{ width: '100%', height }} className="block cursor-crosshair"
      role="img" aria-label={`Heatmap of ${kind.label} by strike and snapshot time`}
      onMouseMove={event => setHover(locate(event))} onMouseLeave={() => setHover(null)}
      onClick={event => {
        const at = locate(event)
        if (at) onSelect(data.columns[at.col].run_id, strikesDesc[at.row])
      }} />
    {hover && tip ? <div className={`${tooltipBox} pointer-events-none fixed z-50 w-80`}
      style={{ left: Math.min(hover.cx + 16, window.innerWidth - 336), top: Math.min(hover.cy + 16, window.innerHeight - 400) }}>
      <CellTip data={data} column={tip.column} s={tip.s} col={hover.col} strike={tip.k} zone={zone} code={code} />
    </div> : null}
  </div>
}

function CellTip({ data, column, s, col, strike, zone, code }: {
  data: GammaSnapshotHeatmapResponse;
  column: GammaSnapshotHeatmapColumn;
  s: number;
  col: number;
  strike: number;
  zone: HeatmapZone;
  code: (l: string | null | undefined) => string
}) {
  const get = (name: keyof GammaSnapshotHeatmapResponse['layers']) => data.layers[name]?.[s]?.[col] ?? null
  const call = get('call'), put = get('put')
  const observed = call != null || put != null || get('call_oi') != null || get('put_oi') != null
  const gross = call == null && put == null ? null : (call ?? 0) + (put ?? 0)
  const signed = call == null && put == null ? null : (call ?? 0) - (put ?? 0)
  const oiChange = (side: 'call' | 'put') => !column.oi_base ? 'no base' : fmtOi(get(`${side}_oi_change`), true)
  const expiries = maskExpiries(data, get('expiries'))
  return <>
    <p className="mb-1 font-semibold text-foreground">Strike {fmtStrike(strike)} · {fmtHeatmapTime(column.first_captured_at, zone)}</p>
    {zone !== 'America/New_York' ? <p className="mb-1 text-[11px] text-muted">{fmtHeatmapTime(
      column.first_captured_at,
      'America/New_York'
    )} (exchange)</p> : null}
    {!observed ? <p className="text-amber">Strike not observed in this snapshot (not zero).</p> : <>
      <TipRow label="Gross gamma" value={fmtExposure(gross, data.unit)} />
      <TipRow
        label={<span className="inline-flex items-center">Signed proxy<SignedHint text={CONVENTION_HINT} /></span>}
        value={fmtExposure(
          signed,
          data.unit,
          true
        )}
      />
      <TipRow label="Call gamma" value={fmtExposure(call, data.unit)} />
      <TipRow label="Put gamma" value={fmtExposure(put, data.unit)} />
      <TipRow
        label="Δ gross vs previous snapshot"
        value={column.previous ? fmtExposure(
          get('gross_change'),
          data.unit,
          true
        ) : column.roll ? 'roll: not compared' : 'no previous snapshot'}
      />
      <TipRow label="Call OI / put OI" value={`${fmtOi(get('call_oi'))} / ${fmtOi(get('put_oi'))}`} />
      <TipRow label="Net OI change (C / P)" value={`${oiChange('call')} / ${oiChange('put')}`} tone={column.oi_new ? undefined : 'text-muted'} />
      <p className="text-[11px] text-muted">{oiNote(column)}</p>
      <p className="py-0.5">
        <span className="text-muted">Expirations with OI: </span>
        <span className="font-mono text-foreground">
          {expiries.length ? expiries.map(e => `${e.option_expiry.slice(
            4,
            6
          )}-${e.option_expiry.slice(6)} ${e.trading_class}`).join(', ') : '—'}
        </span>
      </p>
    </>}
    <div className="mt-1 border-t border-edge pt-1">
      <TipRow label="Futures reference" value={`${code(column.contract)} ${fmtPrice(column.future_price)}`} />
      <TipRow
        label="Gamma / OI coverage"
        value={`${fmtCoverage(column.coverage.gamma_coverage)} / ${fmtCoverage(column.coverage.oi_coverage)}`}
        tone={(column.coverage.exposure_coverage ?? 1) < 0.9 ? 'text-amber' : undefined}
      />
      <p className="text-[11px] text-muted">Gamma: {column.gamma_sources.join(' + ') || '—'} (IBKR); OI: exchange-reported, session {column.oi_trading_date}; run {column.run_id}. Gamma and OI are market data; any signed figure is an assumption.</p>
    </div>
  </>
}

type PanelMode = 'oi' | 'oi_change' | 'gamma'
const CALL_COLOR = '#22a3c4', PUT_COLOR = '#d9822b'

function StrikePanel({ data, column, strikesDesc, rowH, height, strike, onStrike, mode }: {
  data: GammaSnapshotHeatmapResponse; column: GammaSnapshotHeatmapColumn | null; strikesDesc: number[]; rowH: number; height: number; strike: number | null
  onStrike: (strike: number | null) => void; mode: PanelMode
}) {
  const col = column ? data.columns.findIndex(c => c.run_id === column.run_id) : -1
  const n = strikesDesc.length
  const rows = strikesDesc.map((k, row) => {
    const s = n - 1 - row
    const get = (name: keyof GammaSnapshotHeatmapResponse['layers']) => col < 0 ? null : data.layers[name]?.[s]?.[col] ?? null
    const [c, p] = mode === 'oi' ? [
      get('call_oi'),
      get('put_oi')
    ] : mode === 'oi_change' ? [
      get('call_oi_change'),
      get('put_oi_change')
    ] : [
      get('call'),
      get('put')
    ]
    return { k, row, c, p }
  })
  const max = Math.max(0, ...rows.flatMap(r => [Math.abs(r.c ?? 0), Math.abs(r.p ?? 0), mode === 'gamma' ? Math.abs((r.c ?? 0) - (r.p ?? 0)) : 0]))
  const W = SIDE_W - 16, center = 8 + W / 2, half = W / 2 - 4
  const len = (v: number | null) => v == null || !max ? 0 : Math.abs(v) / max * half
  const fmt = (v: number | null) => mode === 'gamma' ? fmtExposure(v, data.unit) : fmtOi(v, mode === 'oi_change')
  const stale = mode === 'oi_change' && column && (!column.oi_new || !column.oi_base)
  return <div className="relative" style={{ height }}>
    <svg width={SIDE_W} height={height} className="block" role="img" aria-label="Positioning by strike at the selected snapshot">
      <line x1={center} x2={center} y1={TOP} y2={TOP + n * rowH} stroke="#3c4a5c" />
      {rows.map(r => {
        const y = TOP + r.row * rowH, h = Math.max(1, rowH - (rowH > 6 ? 2 : 0))
        const callColor = mode === 'oi_change' ? ((r.c ?? 0) < 0 ? HEATMAP_COLORS.negative : HEATMAP_COLORS.positive) : CALL_COLOR
        const putColor = mode === 'oi_change' ? ((r.p ?? 0) < 0 ? HEATMAP_COLORS.negative : HEATMAP_COLORS.positive) : PUT_COLOR
        return <g key={r.k} onClick={() => onStrike(strike === r.k ? null : r.k)} className="cursor-pointer">
          <rect x={0} y={y} width={SIDE_W} height={rowH} fill={strike === r.k ? 'rgba(248,250,252,0.12)' : 'transparent'} />
          {r.p != null ? <rect x={center - len(r.p)} y={y + 1} width={len(r.p)} height={h} fill={putColor} opacity={stale ? 0.35 : 0.9} rx={1} /> : null}
          {r.c != null ? <rect x={center} y={y + 1} width={len(r.c)} height={h} fill={callColor} opacity={stale ? 0.35 : 0.9} rx={1} /> : null}
          {mode === 'gamma' && (r.c != null || r.p != null) ? <circle
            cx={center + ((r.c ?? 0) - (r.p ?? 0)) / (max || 1) * half}
            cy={y + rowH / 2}
            r={Math.min(
              3,
              rowH / 2
            )}
            fill={LEVEL.flip}
          /> : null}
          <title>
            {`Strike ${fmtStrike(r.k)} · calls ${fmt(r.c)} · puts ${fmt(r.p)}${mode === 'oi' ? ` · total ${fmtOi((r.c ?? 0) + (r.p ?? 0))}` : ''}${mode === 'gamma' ? ` · signed proxy ${fmtExposure(
              r.c == null && r.p == null ? null : (r.c ?? 0) - (r.p ?? 0),
              data.unit,
              true
            )} (assumption)` : ''}`}
          </title>
        </g>
      })}
    </svg>
  </div>
}

function Stat({ label, value, children }: { label: React.ReactNode; value: React.ReactNode; children?: React.ReactNode }) {
  return <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
    <p className="text-[11px] text-muted">{label}</p>
    <p className="font-mono text-sm text-foreground">{value}</p>
    {children ? <div className="mt-1 space-y-0.5 text-[11px] text-muted">{children}</div> : null}
  </div>
}

function HeatmapMetrics({ data, column, zone, code }: {
  data: GammaSnapshotHeatmapResponse;
  column: GammaSnapshotHeatmapColumn;
  zone: HeatmapZone;
  code: (l: string | null | undefined) => string
}) {
  const u = data.unit
  const change = column.change
  const level = (name: string, l: GammaSnapshotHeatmapColumn['levels']['largest_gross']) => l
    ? <div>{name} <span className="font-mono text-foreground">
      {fmtStrike(l.strike)}
    </span> ({l.distance != null && l.distance >= 0 ? '+' : ''}{fmtPrice(l.distance)}, {l.distance_pct != null ? `${l.distance_pct.toFixed(1)}%` : '—'})</div> : <div>{name} —</div>
  const bandLabel = (b: GammaSnapshotHeatmapColumn['distance_bands'][number]) => b.high_pct == null ? `>${b.low_pct}%` : b.low_pct === 0 ? `≤${b.high_pct}%` : `${b.low_pct}–${b.high_pct}%`
  const bandColors = ['#7dd3fc', '#38a3c9', '#1d6f8c', '#1d3b4f']
  return <div className="space-y-1">
    <p className="text-[11px] text-muted">Selected snapshot (click a cell to change): <span className="text-foreground">
      {fmtHeatmapTime(
        column.first_captured_at,
        zone
      )}
    </span> · {code(column.contract)} F {fmtPrice(column.future_price)} · OI session {column.oi_trading_date}</p>
    <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5">
      <Stat label="Gross gamma (calls + puts)" value={fmtExposure(column.totals.gross, u)}>
        <div>Signed proxy <span className="font-mono text-foreground">
          {fmtExposure(
            column.totals.signed_proxy,
            u,
            true
          )}
        </span> <span className="italic">assumption</span></div>
      </Stat>
      <Stat label="Comparable change vs previous snapshot" value={change ? fmtExposure(change.total, u, true) : '—'}>
        {change ? <>
          <div>OI-driven <span className="font-mono text-foreground">{fmtExposure(change.oi, u, true)}</span>{column.oi_new ? '' : ' (same OI session)'}</div>
          <div>Repricing (F, IV, time) <span className="font-mono text-foreground">{fmtExposure(change.repricing, u, true)}</span></div>
          <div>{change.coverage.compared} contracts compared</div>
          {Object.entries(change.coverage.excluded).map(([reason, item]) =>
            <div key={reason}>{item.contracts} {reason.replaceAll('_', ' ')}</div>)}
        </> : <div>{column.roll ? 'Roll: a different future, not compared' : 'No earlier snapshot of this future in range'}</div>}
      </Stat>
      <Stat
        label="Distance from F to concentrations"
        value={column.levels.largest_gross ? `${fmtStrike(column.levels.largest_gross.strike)} largest gamma` : '—'}
      >
        {level('Largest gamma', column.levels.largest_gross)}
        {level('Largest call OI', column.levels.largest_call_oi)}
        {level('Largest put OI', column.levels.largest_put_oi)}
      </Stat>
      <Stat
        label="Gamma by distance from F"
        value={`${column.distance_bands[0]?.share != null ? (column.distance_bands[0].share * 100).toFixed(0) : '—'}% within 2%`}
      >
        <div className="flex h-2 overflow-hidden rounded-sm">
          {column.distance_bands.map((b, i) => <span
            key={i}
            style={{
              width: `${(b.share ?? 0) * 100}%`,
              background: bandColors[i]
            }}
            title={`${bandLabel(b)}: ${b.share != null ? (b.share * 100).toFixed(1) : '—'}%`}
          />)}
        </div>
        <div>{column.distance_bands.map(b => `${bandLabel(b)} ${b.share != null ? (b.share * 100).toFixed(0) : '—'}%`).join(' · ')}</div>
      </Stat>
      <Stat label="±1σ implied move" value={column.implied_move ? `±${fmtPrice(column.implied_move.move)}` : '—'}>
        {column.implied_move ? <>
          <div>{fmtPrice(column.implied_move.lower)} – {fmtPrice(column.implied_move.upper)}</div>
          <div>to {column.implied_move_expiry ? optionExpiryLabel(column.implied_move_expiry) : '—'}, ATM IV {(column.implied_move.atm_iv * 100).toFixed(1)}%, {column.implied_move.days_to_expiry.toFixed(1)} days</div>
        </> : <div>No live expiry with an ATM IV</div>}
      </Stat>
    </div>
  </div>
}

function HeatmapNotes({ data, choice }: { data: GammaSnapshotHeatmapResponse; choice: HeatmapValue }) {
  return <>
    {data.warnings.length ? <details className="text-[11px] text-amber">
      <summary className="cursor-pointer">{data.warnings.length} data note{data.warnings.length === 1 ? '' : 's'}</summary>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{data.warnings.map(w => <li key={w}>{w}</li>)}</ul>
    </details> : null}
    <PanelNote>
      Each column is one full-chain snapshot at its capture time ({data.schedule.interval_hours ? `collected about every ${data.schedule.interval_hours} h, ${data.schedule.windows.map(w => w.start).join(' / ')} ET` : 'per the collection windows'}); blank stripes are times without a snapshot, never interpolated.
      Gamma: {data.unit === 'usd_1pct' ? 'USD of delta notional per 1% move (|Γ|·OI·1,000·F²·0.01)' : 'futures contracts of delta per +$1/bbl (|Γ|·OI)'}, IBKR Greeks with each option's own future price; one color scale for the whole matrix.
      {choice === 'signed' ? ' Signed = calls − puts assumes dealers are long calls and short puts: OI has no side, so it is not observed dealer gamma.' : ''}
      {' '}Open interest is exchange-reported once per session, so snapshots within a session repeat it; OI change compares with
        the previous OI session of the same future, contract by contract.
    </PanelNote>
  </>
}
