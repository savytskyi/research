import { useState } from 'react'
import { RowsChart, parseChartDash, rowTooltipEntries } from '@savytskyi/charts/views/RowsChart'
import { ChartSyncGroup } from '@savytskyi/charts/sync'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { formatDate } from '../../shared/lib/format'
import {
  CHANGE_KEYS, CHANGE_SHORT, CURVE_KEYS, KIND_LABEL, deliveryMonthRows, deliveryMonthText, KIND_TITLE, MATURITY_NOTATION, curveNotes, liquidity, maturityAlias, maturityTicks, curveOf, pointDetail, spreadRows, structureText, tenorRows, usd,
  type ChangeKey, type CurvePoint, type DeliveryRow, type LineKey, type ForwardCurvePayload, type ForwardProduct, type TenorRow
} from '../lib/forwardCurve'
import { DataFreshness } from './DataFreshness'
import { FuturesCurveChange } from './FuturesCurveChange'
import { ErrorState, LoadingState } from './LoadingState'

// WTI (CL) and Brent (BZ) forward curves on Market Pulse:
// Latest, 1 week ago and 1 month ago over configurable depth (12M/24M/36M), with same-contract
// changes underneath. Every curve is one CME session's own stored contract closes (pricing/forward_curve.py);
// history is never filled from today's prices.

type Instrument = 'CL' | 'BZ'
type RangeMonths = 12 | 24 | 36

const INSTRUMENT_NAME: Record<Instrument, string> = { CL: 'WTI', BZ: 'Brent' }
const INSTRUMENT_DESC: Record<Instrument, string> = {
  CL: 'NYMEX CL · WTI crude oil futures strip by months to expiry: where the market prices crude for each delivery month, now and one week and one month ago.',
  BZ: 'NYMEX BZ · Brent last-day-financial futures strip by months to expiry: where the market prices Brent crude for each delivery month, now and one week and one month ago. BZ and CL expire on different days; the same M+k is not the same delivery month.',
}
// 36M is the full configured depth: 37 maturities, M+0 (prompt) .. M+36.
const RANGE_OPTIONS: { key: RangeMonths; text: string; title: string }[] = [
  { key: 12, text: '12M', title: '12 maturities: M+0..M+11' }, { key: 24, text: '24M', title: '24 maturities: M+0..M+23' },
  { key: 36, text: '36M', title: 'Full configured depth: 37 maturities, M+0..M+36' },
]

// Market Structure's curve palette (validated for the dark panel surface); dashes are the secondary encoding.
const STYLE: Record<LineKey, { color: string; dash?: string; width: number }> = {
  latest: { color: '#2a9fc9', width: 2.25 },
  week: { color: '#b87c14', dash: '6 3', width: 1.75 },
  month: { color: '#d55181', dash: '2 3', width: 1.75 }
}
const BENCH = '#8b98a8'
const PANEL = 'rgb(var(--color-panel))'

// Liquidity markers: a close from a session with no trades (volume 0) is drawn as a hollow ring on its line; traded closes
// keep the normal line (and filled dots on short ranges). Both are real IBKR closes; a missing close stays a gap.
function liquidityDot(key: LineKey | 'benchmark', color: string, tradedDots: boolean) {
  return (row: TenorRow) => {
    const point = key === 'benchmark' ? row.benchmarkPoint : row.points[key]
    const state = point ? liquidity(point.price, point.volume) : null
    if (state === 'no_trades') return { radius: 3, fill: PANEL, stroke: color, width: 1.4 }
    return state && tradedDots ? { radius: 2.5, fill: color, stroke: color } : undefined
  }
}

function HollowSwatch() {
  return <svg
    width="10"
    height="10"
    className="mr-1 inline-block align-middle"
    aria-hidden
  >
    <circle
      cx="5"
      cy="5"
      r="3.5"
      fill="none"
      stroke="#c4cdd8"
      strokeWidth="1.4"
    />
  </svg>
}

function Swatch({ color, dash }: { color: string; dash?: string }) {
  return <svg
    width="18"
    height="6"
    className="mr-1 inline-block align-middle"
    aria-hidden
  >
    <line
      x1="0"
      y1="3"
      x2="18"
      y2="3"
      stroke={color}
      strokeWidth="2"
      strokeDasharray={dash}
    />
  </svg>
}

function KindChip({ kind }: { kind?: string | null }) {
  if (!kind) return null
  const tone = kind === 'captured' ? 'border-emerald-400/30 text-emerald-300' : 'border-amber/40 text-amber'
  return <span
    title={KIND_TITLE[kind as keyof typeof KIND_TITLE]}
    className={`ml-1 rounded border px-1 py-px text-[9px] font-semibold uppercase tracking-wide ${tone}`}
  >
    {KIND_LABEL[kind as keyof typeof KIND_LABEL]}
  </span>
}

function ChipToggle<T extends string | number>({ label, value, options, onChange }: {
  label: string; value: T; options: Array<{ key: T; text: string; disabled?: boolean; title?: string }>; onChange: (v: T) => void
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex rounded-md border border-edge p-0.5">
      {options.map(o => <button
        key={o.key}
        type="button"
        aria-pressed={o.key === value}
        onClick={() => onChange(o.key)}
        disabled={o.disabled}
        title={o.title}
        className={`rounded px-2 py-0.5 text-[11px] font-semibold disabled:opacity-40 ${o.key === value ? 'bg-accent/15 text-accent-text' : 'text-muted hover:text-foreground'}`}
      >
        {o.text}
      </button>)}
    </div>
  )
}

function CurveTooltip({ active, payload, product, benchmark }: {
  active?: boolean;
  payload?: Array<{ payload: TenorRow }>;
  product: ForwardProduct;
  benchmark: ForwardProduct | null
}) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const entries: Array<[string, string, CurvePoint]> = CURVE_KEYS.filter(k => row.points[k]).map(k => [
    curveOf(
      product,
      k
    )!.label,
    STYLE[k].color,
    row.points[k]!
  ])
  if (row.benchmarkPoint && benchmark) entries.push([`${benchmark.product} latest (benchmark)`, BENCH, row.benchmarkPoint])
  return (
    <div className="max-w-[340px] space-y-1.5 rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label} <span className="font-normal text-muted">({maturityAlias(
        row.tenor,
        product.product
      )})</span> · {row.tenor === 0 ? 'prompt contract' : `${row.tenor} month${row.tenor > 1 ? 's' : ''} after the prompt`}</p>
      {entries.map(([label, color, p]) => (
        <div key={label}>
          <p style={{ color }} className="font-semibold">{label}: <span className="font-mono">{usd(p.price)}</span></p>
          {pointDetail(p).map(line => <p key={line} className="text-[10px] text-muted">{line}</p>)}
        </div>
      ))}
    </div>
  )
}

function Stat({ label, value, detail, tone }: { label: string; value: string; detail?: string; tone?: 'up' | 'down' | null }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-ink/40 px-3 py-2">
      <p className="text-[10px] uppercase tracking-wider text-muted">{label}</p>
      <p className={`font-mono text-base font-semibold ${tone === 'up' ? 'text-emerald-300' : tone === 'down' ? 'text-rose-300' : 'text-foreground'}`}>
        {value}
      </p>
      {detail ? <p className="truncate text-[10px] text-muted" title={detail}>{detail}</p> : null}
    </div>
  )
}

function ProductView({ product, benchmark, axisMax, period, onPeriod, compact = false }: {
  product: ForwardProduct; benchmark: ForwardProduct | null; axisMax: number; period?: ChangeKey; onPeriod?: (k: ChangeKey) => void; compact?: boolean
}) {
  const [showBench, setShowBench] = useState(false)
  const [sync] = useState(() => new ChartSyncGroup({ spacing: 'calendar' }))
  const latest = curveOf(product, 'latest')
  // The axis always spans the selected range (12M = M+0..M+11, 24M = M+0..M+23, 36M = M+0..M+36); maturities beyond
  // what is configured or collected are shaded, never dropped from the axis and never interpolated.
  const rows = tenorRows(product, showBench ? benchmark : null).filter(r => r.tenor <= axisMax)
  const spreads = spreadRows(product)
  const notes = curveNotes(product)
  const m = latest?.metrics
  const front = spreads.find(s => s.tenor === 1)
  const ftb = m?.front_to_back
  const maxTenor = axisMax
  const configuredEnd = product.max_tenor
  const domain: [number, number] = [-0.5, maxTenor + 0.5]
  const ticks = maturityTicks(maxTenor)
  // Missing depth of the LATEST curve in this range (its session's contract table ends there, or the product is not
  // configured that deep). A historical curve can list a deeper maturity: that point stays drawn inside the shading;
  // it is a genuine observation of that session.
  const latestLast = latest?.available ? latest.points.at(-1)?.tenor ?? null : null
  const missingFrom = latestLast != null && latestLast < maxTenor ? latestLast + 1 : null
  const missingLabel = missingFrom == null ? null
    : missingFrom > configuredEnd ? `M+${missingFrom}..M+${maxTenor}: beyond the configured depth (M+0..M+${configuredEnd})`
    : maxTenor > configuredEnd ? `M+${missingFrom}..M+${configuredEnd} not collected yet; M+${configuredEnd + 1}..M+${maxTenor} not configured`
    : `M+${missingFrom}..M+${maxTenor} not collected yet`
  const historicalOnly = missingFrom == null ? [] : CURVE_KEYS.filter(k => k !== 'latest').flatMap(k => {
    const c = curveOf(product, k)
    const deeper = c?.available ? c.points.filter(p => p.tenor >= missingFrom && p.tenor <= maxTenor) : []
    return deeper.length ? [`${c!.label} (${c!.session}) has ${deeper.map(p => `M+${p.tenor} ${p.contract_id}`).join(', ')}`] : []
  })
  // Coverage of the range on the latest curve: configured maturities vs contracts listed for the session vs priced.
  const inRange = latest?.available ? latest.points.filter(p => p.tenor <= maxTenor) : []
  const coverage = {
    priced: inRange.filter(p => p.price != null).length,
    listed: inRange.length,
    configured: Math.min(
      configuredEnd,
      maxTenor
    ) + 1,
    target: maxTenor + 1
  }
  // Zero-volume closes visible in this range, per drawn curve (kept on the curve, marked hollow).
  const noTrades = CURVE_KEYS.flatMap(k => curveOf(
    product,
    k
  )?.available ? rows.filter(r => liquidity(
    r.points[k]?.price,
    r.points[k]?.volume
  ) === 'no_trades').map(() => k) : [])
  const latestNoTrades = noTrades.filter(k => k === 'latest').length
  const shapeTone = m?.shape === 'backwardation' ? 'up' : m?.shape === 'contango' ? 'down' : null
  // Coverage: how many of the display-range months have a price on the latest curve.
  return (
    <div className="space-y-3">
      <div className={`grid gap-2 sm:grid-cols-2 ${compact ? '' : 'lg:grid-cols-4'}`}>
        <Stat label="Structure" value={m?.shape ?? 'unknown'} tone={shapeTone} detail={structureText(m)} />
        <Stat
          label="Prompt spread M+0 − M+1"
          value={usd(
            front?.latest?.value,
            true
          )}
          tone={front?.latest?.value == null ? null : front.latest.value >= 0 ? 'up' : 'down'}
          detail={front?.latest ? `${front.latest.near} − ${front.latest.far} · 1W ${usd(
            front.weekChange,
            true
          )} · 1M ${usd(
            front.monthChange,
            true
          )}` : undefined}
        />
        <Stat
          label={`Front to back M+0 − M+${ftb?.tenor ?? '?'}`}
          value={usd(ftb?.value, true)}
          tone={ftb == null ? null : ftb.value >= 0 ? 'up' : 'down'}
          detail={ftb ? `${usd(
            ftb.per_month,
            true,
            3
          )}/month to ${ftb.far}${ftb.tenor < product.max_tenor ? ` · deepest priced month, target M+${product.max_tenor}` : ''}` : 'Needs two priced months'}
        />
        <Stat
          label="Prompt (M+0)"
          value={usd(latest?.points[0]?.price)}
          detail={latest?.points[0] ? `${latest.points[0].contract_id} · ${latest.session} close · expires ${latest.points[0].expiration_date}` : undefined}
        />
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-subtle">
        {CURVE_KEYS.map(k => {
          const c = curveOf(product, k)
          if (!c) return null
          return <span key={k} className={c.available ? '' : 'text-muted line-through'} title={c.reason ?? undefined}>
            <Swatch
              color={STYLE[k].color}
              dash={STYLE[k].dash}
            />
            {c.label}
            {c.session ? <span className="text-muted"> · {formatDate(c.session)}</span> : <span className="text-muted"> · unavailable</span>}
            <KindChip kind={c.kind} />
          </span>
        })}
        {benchmark?.available ? <label className="inline-flex cursor-pointer items-center gap-1.5 text-muted">
          <input type="checkbox" checked={showBench} onChange={e => setShowBench(e.target.checked)} />
          <Swatch color={BENCH} dash="8 2 2 2" />{benchmark.product} latest as benchmark (M+0..M+{curveOf(benchmark, 'latest')?.points.at(-1)?.tenor ?? 0})
        </label> : null}
        {noTrades.length ? <span
          className="text-muted"
          data-testid="no-trade-legend"
          title="Hollow rings: IBKR daily closes of sessions with no trades (volume 0) for that contract. The close is kept and drawn (it is IBKR's value for the session, not a traded price); solid line without a ring = a traded session's settlement-basis close; a gap = no close stored."
        >
          <HollowSwatch />no trades (volume 0){latestNoTrades ? ` · ${latestNoTrades} on latest` : ''}
        </span> : null}
        <span
          className="ml-auto text-[10px] text-muted"
          data-testid="curve-coverage"
          title={`Latest curve (${latest?.session ?? 'n/a'}) over M+0..M+${maxTenor}: ${coverage.configured} maturities configured for collection (depth ${product.depth}), ${coverage.listed} contracts listed by IBKR for that session, ${coverage.priced} with a stored close.`}
        >
          {coverage.priced} priced · {coverage.listed} listed · {coverage.configured} configured of {coverage.target}
        </span>
      </div>

      <figure className="min-w-0">
        <figcaption className="sr-only">{product.name} forward curve by months to expiry, USD per barrel</figcaption>
        <div
          className="h-72"
          role="img"
          aria-label={`${product.name} forward curves: ${CURVE_KEYS.map(k => curveOf(
            product,
            k
          )?.session ?? 'unavailable').join(', ')}`}
        >
          <RowsChart
            rows={rows}
            height="100%"
            legend={false}
            hideXTicks
            sync={sync}
            x={{ kind: 'numeric', value: 'tenor', ticks, domain, tick: value => `M+${value}` }}
            formatAxis={{ left: value => `$${value.toFixed(0)}` }}
            shading={
              missingFrom == null
                ? []
                : [{ from: missingFrom - 0.5, to: maxTenor + 0.5, fill: 'rgb(var(--color-muted))', opacity: 0.06 }]
            }
            vertical={
              missingLabel != null && !compact
                ? [
                    {
                      at: (missingFrom! + maxTenor) / 2,
                      color: 'rgb(var(--color-muted))',
                      width: 0,
                      label: `Latest (${latest?.session}): ${missingLabel}`,
                    },
                  ]
                : []
            }
            series={[
              ...[...CURVE_KEYS].reverse().flatMap(k => {
                const curve = curveOf(product, k)
                if (!curve?.available) return []
                const { color, dash, width } = STYLE[k]
                return [
                  {
                    id: k,
                    value: k,
                    label: curve.label,
                    color,
                    dash: parseChartDash(dash),
                    width,
                    interpolation: 'monotone' as const,
                    dots: liquidityDot(k, color, rows.length <= 14),
                  },
                ]
              }),
              ...(showBench
                ? [
                    {
                      id: 'benchmark',
                      value: 'benchmark',
                      label: 'Benchmark',
                      color: BENCH,
                      width: 1.5,
                      dash: [8, 2, 2, 2],
                      interpolation: 'monotone' as const,
                      dots: liquidityDot('benchmark', BENCH, true),
                    },
                  ]
                : []),
            ]}
            tooltip={(row, _, entries) => (
              <CurveTooltip product={product} benchmark={benchmark} active payload={rowTooltipEntries(row, entries)} />
            )}
          />
        </div>
        <FuturesCurveChange
          product={product}
          sync={sync}
          tenors={rows.map(r => r.tenor)}
          domain={domain}
          ticks={ticks}
          uncollectedFrom={missingFrom}
          period={period}
          onPeriod={onPeriod}
        />
      </figure>
      {missingFrom != null ? <p className="text-[11px] text-muted" data-testid="missing-depth">
        Shaded: the latest curve ({latest?.session}) has no contract at {missingLabel}{historicalOnly.length ? `; ${historicalOnly.join('; ')}, drawn as a valid observation of that session` : ''}.
      </p> : null}

      {spreads.length ? <div className="overflow-x-auto">
        <table className="w-full min-w-[560px] text-left text-xs">
          <caption className="pb-1 text-left text-[10px] uppercase tracking-wider text-muted">Front-to-back spreads · positive = backwardation, negative = contango</caption>
          <thead className="text-[10px] uppercase tracking-wider text-muted"><tr className="border-b border-edge">
            <th className="px-2 py-1">Spread</th><th className="px-2 py-1">Contracts</th>
            <th className="px-2 py-1 text-right">Latest</th><th className="px-2 py-1 text-right">1W ago</th><th className="px-2 py-1 text-right">Δ 1W</th>
            <th className="px-2 py-1 text-right">1M ago</th><th className="px-2 py-1 text-right">Δ 1M</th><th className="px-2 py-1">Regime</th>
          </tr></thead>
          <tbody>{spreads.map(s => (
            <tr key={s.id} className="border-b border-edge/50">
              <td className="px-2 py-1 font-semibold text-white">{s.label}</td>
              <td className="px-2 py-1 text-[10px] text-muted">{s.latest?.near && s.latest.far ? `${s.latest.near} − ${s.latest.far}` : s.latest?.reason}</td>
              <td className="px-2 py-1 text-right font-mono text-foreground">{usd(s.latest?.value, true)}</td>
              <td
                className="px-2 py-1 text-right font-mono"
                title={s.week?.near && s.week.far ? `${s.week.near} − ${s.week.far}` : s.week?.reason ?? undefined}
              >
                {usd(
                  s.week?.value,
                  true
                )}
              </td>
              <td className="px-2 py-1 text-right font-mono">
                {usd(
                  s.weekChange,
                  true
                )}
                {product.rolls?.week?.rolled && s.weekChange != null ? <sup
                  className="text-amber"
                  title="Front contract rolled: different contracts at this tenor"
                > roll</sup> : null}
              </td>
              <td
                className="px-2 py-1 text-right font-mono"
                title={s.month?.near && s.month.far ? `${s.month.near} − ${s.month.far}` : s.month?.reason ?? undefined}
              >
                {usd(
                  s.month?.value,
                  true
                )}
              </td>
              <td className="px-2 py-1 text-right font-mono">
                {usd(
                  s.monthChange,
                  true
                )}
                {product.rolls?.month?.rolled && s.monthChange != null ? <sup
                  className="text-amber"
                  title="Front contract rolled: different contracts at this tenor"
                > roll</sup> : null}
              </td>
              <td className={`px-2 py-1 ${s.latest?.regime === 'backwardation' ? 'text-emerald-300' : s.latest?.regime === 'contango' ? 'text-rose-300' : 'text-muted'}`}>
                {s.latest?.regime ?? '—'}
              </td>
            </tr>))}
          </tbody>
        </table>
      </div> : null}

      {notes.map(n => <p key={n} className="text-[11px] text-amber/90">{n}</p>)}

      <details className="text-[11px] text-muted">
        <summary className="cursor-pointer">Curve table ({rows.length} maturities)</summary>
        <div className="mt-1 overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-[11px]">
            <thead className="text-[10px] uppercase tracking-wider"><tr className="border-b border-edge">
              <th className="px-2 py-1">Tenor</th>
              {CURVE_KEYS.map(k => <th
                key={k}
                className="px-2 py-1"
              >{curveOf(
                product,
                k
              )?.label} {curveOf(
                product,
                k
              )?.session ? `(${curveOf(
                product,
                k
              )!.session})` : ''}</th>)}
            </tr></thead>
            <tbody>{rows.map(r => (
              <tr key={r.tenor} className="border-b border-edge/40">
                <td className="px-2 py-0.5 text-subtle">{r.label}</td>
                {CURVE_KEYS.map(k => {
                  const p = r.points[k]
                  return <td key={k} className="px-2 py-0.5" title={p ? pointDetail(p).join('\n') : undefined}>
                    {p ? <><span className="text-muted">
                      {p.contract_id}
                    </span> <span className="font-mono text-foreground">
                        {usd(p.price)}
                      </span>{p.capture === 'backfilled' ? <sup
                        className="text-amber"
                        title="Backfilled from IBKR historical bars"
                      > bf</sup> : null}{p.price != null && p.volume === 0 ? <sup
                        className="text-muted"
                        title="No trades this session (volume 0): IBKR close kept, not a traded price"
                      > ○ no trades</sup> : null}</> : '—'}
                  </td>
                })}
              </tr>))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  )
}

type View = Instrument | 'both'

function Body({ data, view, range }: { data: ForwardCurvePayload; view: View; range: RangeMonths }) {
  const [period, setPeriod] = useState<ChangeKey>('week')
  const cl = data.products.CL
  const bz = data.products.BZ ?? null
  const axisMax = range === 36 ? 36 : range - 1
  const shown: Instrument[] = view === 'both' ? ['CL', 'BZ'] : [view]
  const productOf = (i: Instrument) => (i === 'CL' ? cl : bz)
  return (
    <div className="space-y-3 px-4 py-3">
      <p className="text-[11px] text-muted">
        {view === 'both' ? 'NYMEX CL (WTI) and NYMEX BZ (Brent last day financial) futures strips side by side, same maturity range and change window. CL and BZ expire on different days, so the same M+k is not the same delivery month.' : INSTRUMENT_DESC[view]}
        {' '}Notation: {view === 'BZ' ? MATURITY_NOTATION.replace(
          /CL(\d)/g,
          'BZ$1'
        ) : view === 'both' ? `${MATURITY_NOTATION} (BZ1, BZ2 for Brent)` : MATURITY_NOTATION}.
        A curve sloping down from the prompt is backwardation (tight prompt supply); sloping up is contango. Hover any
          maturity for its contract, expiry, session and price.
      </p>
      {data.reason ? <p className="text-[11px] text-amber">{data.reason}</p> : null}
      {view === 'both' ? <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">Change window for both:
        <ChipToggle label="Change window (both)" value={period} onChange={setPeriod} options={CHANGE_KEYS.map(k => ({ key: k, text: CHANGE_SHORT[k] }))} />
      </div> : null}
      <div className={view === 'both' ? 'grid gap-4 xl:grid-cols-2' : ''}>
        {shown.map(i => {
          const p = productOf(i)
          const other = productOf(i === 'CL' ? 'BZ' : 'CL')
          return <div key={i} className="min-w-0 space-y-2">
            {view === 'both' ? <h3 className="text-[11px] font-bold uppercase tracking-[0.14em] text-subtle">{INSTRUMENT_NAME[i]} · NYMEX {i}{p?.latest_session ? <span className="font-normal normal-case tracking-normal text-muted"> · latest {p.latest_session}</span> : null}</h3> : null}
            {!p?.available ? <p className="text-[11px] text-amber">{p?.reason ?? `No ${i} curve published.`}</p>
              : <ProductView product={p} benchmark={view === 'both' ? null : (other?.available ? other : null)} axisMax={axisMax}
                  period={view === 'both' ? period : undefined} onPeriod={view === 'both' ? setPeriod : undefined} compact={view === 'both'} />}
          </div>
        })}
      </div>
      <details className="text-[10px] leading-4 text-muted">
        <summary className="cursor-pointer">Method, coverage and caveats</summary>
        <div className="mt-1 space-y-1">
          <p><b className="text-subtle">Prices:</b> {data.basis} Each curve is one CME session: the contracts whose last trade day is not before that session, ordered by delivery
            month (M+0 is the front contract through its last trade day).</p>
          <p><b className="text-subtle">History is never borrowed:</b> the 1W and 1M curves are the closes of those sessions&apos; own contracts (the newest stored session on or before the
            target, at most 4 days earlier). A maturity without a bar is a gap; a session without data shows as
            unavailable. Futures Curve Change bars compare the same contract (Latest − its own close on the 1D, 1W or
            1M session; the 1D session is exactly the previous CME session, never an older one); the calendar-spread
            view compares the same two adjacent contracts; the front-to-back table compares the same tenor and is
            flagged after a front roll. Contracts that expired in between are listed, not matched to whatever sits at
            their old tenor. Repricing location: mean change over front M+0–M+5, middle M+6–M+17 and back M+18–M+36; a
            segment without compared contracts is reported as missing, not estimated.</p>
          <p><b className="text-subtle">Recorded vs reconstructed:</b> a point is <i>recorded at the time</i> when its bar was stored by the day after the next CME session, and <i>backfilled</i> when it came later from IBKR&apos;s historical bars (initial 1-year request for a newly collected contract). Both are
            that contract&apos;s own close for that session; the label says when we obtained it.</p>
          <p><b className="text-subtle">Liquidity and price basis:</b> a close is <i>settlement</i> where it equals the retained IBKR settlement for that contract and session, a <i>settlement-basis close</i> when the session traded (volume above 0) and no settlement was retained to confirm it, and an <i>indicative close</i> when IBKR reports a close for a session with no trades (volume 0). Indicative closes stay on the curve as hollow
            rings; they are not dropped or treated as invalid. Change bars are muted and outlined when either compared close had no trades.</p>
          <p><b className="text-subtle">Coverage:</b> &ldquo;configured&rdquo; is the collection depth (37 maturities = M+0..M+36), &ldquo;listed&rdquo; the contracts IBKR
            reported for the latest session, &ldquo;priced&rdquo; those with a stored close. Shaded maturities are not
            configured or not collected yet; nothing is extrapolated.</p>
          {shown.map(i => productOf(i)).filter(p => p?.available).map(p => <div key={p!.product} className="space-y-1">
            <p><b className="text-subtle">{p!.product} depth:</b> configured M+0..M+{p!.max_tenor} ({p!.depth} listed months; the live curve job quotes {p!.core_months}). Contracts known for the latest session: {p!.coverage?.contracts_known}. Months beyond the core are collected by the daily-bar job under its own per-run budget; until a contract has been
              collected the curve ends where the contract table ends, it is not extrapolated.</p>
            {p!.coverage ? <p><b className="text-subtle">Stored {p!.product} bars:</b> {p!.coverage.sessions} sessions, {p!.coverage.first_session} to {p!.coverage.last_session}. Recent depth (priced/listed): {p!.coverage.recent.slice(-10).map(r => `${r.session.slice(5)} ${r.priced}/${r.listed}`).join(' · ')}.</p> : null}
            {curveOf(
              p!,
              'latest'
            )?.settlement_check?.compared ? <p><b className="text-subtle">{p!.product} settlement cross-check (latest):</b> {curveOf(
              p!,
              'latest'
            )!.settlement_check!.matched} of {curveOf(
              p!,
              'latest'
            )!.settlement_check!.compared} bar closes equal the retained IBKR settlement for the same contract and session.</p> : null}
          </div>)}
          <p><b className="text-subtle">Brent:</b> NYMEX BZ (Brent last day financial), collected from IBKR. ICE Brent is not collected. BZ and CL expire on different
            days, so the same M+k is not the same delivery month.</p>
        </div>
      </details>
    </div>
  )
}

export function BrentCfdGap() {
  return (
    <div role="note" aria-label="Known data gap: weekly physical Brent CFDs" data-testid="brent-cfd-gap"
      className="mx-4 mb-3 rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] leading-4 text-amber">
      <p><b>Known data gap · Weekly physical Brent CFDs:</b> not available. The front-week Brent CFD strip (Dated Brent minus forward BFOE, by
        loading week) is published only by licensed sources (S&amp;P Global Platts, Argus, ICE or CME settlement data) and IBKR lists none of the
        exchange CFD contracts, so no quotes are shown.</p>
      <p className="text-muted">Monthly BZ futures spreads are not a substitute: they compare delivery months about two months forward, not prompt physical
        weeks.</p>
    </div>
  )
}

/** Open by default (it pairs with the WTI price vs futures structure chart above it). */
export function ForwardCurvePanel() {
  const result = useApi(signal => api.forwardCurve(signal), [])
  const [view, setView] = useState<View>('CL')
  const [range, setRange] = useState<RangeMonths>(36)
  const data = result.data
  const bz = data?.products.BZ
  const title = view === 'both' ? 'WTI & Brent Futures Curves' : `${INSTRUMENT_NAME[view]} Futures Curve`
  return (
    <section aria-labelledby="forward-curve" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-edge px-4 py-2.5">
        <h2 id="forward-curve" className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">{title}</h2>
        <ChipToggle label="Instrument" value={view} onChange={setView} options={[
          { key: 'CL', text: 'WTI', title: 'NYMEX CL · WTI crude oil' },
          { key: 'BZ', text: 'Brent', title: bz?.available ? 'NYMEX BZ · Brent last day financial' : (bz?.reason ?? 'Brent (BZ) curve not published yet') },
          { key: 'both', text: 'Both', title: 'WTI and Brent side by side, same maturity range and change window' },
        ]} />
        <ChipToggle label="Maturity range" value={range} onChange={setRange} options={RANGE_OPTIONS.map(o => ({ key: o.key, text: o.text, title: o.title }))} />
        <span className="ml-auto text-[11px] text-muted">
          {view === 'both' ? 'NYMEX CL + BZ' : `NYMEX ${view}`} · latest vs 1 week and 1 month ago · curve change 1D/1W/1M · USD/bbl
        </span>
        <DataFreshness sources={['ibkr_futures_history']} className="basis-full" dataThrough={data?.products[view === 'both' ? 'CL' : view]?.latest_session} />
      </div>
      {result.error ? <div className="p-4">
        <ErrorState message={/not found/i.test(result.error) ? 'Forward curve not published yet: it appears after the next pricing build (python pricing/sync.py --prepare-only).' : result.error} />
      </div>
        : !data ? <LoadingState label="Loading futures curves…" /> : <Body data={data} view={view} range={range} />}
      <BrentCfdGap />
    </section>
  )
}

// WTI vs Brent on Market Structure: the same published curves (/api/pricing?curve=forward), CL and NYMEX BZ on one axis by
// delivery month. Only the months each curve lists are drawn; BZ is collected less deep than CL, so its line ends earlier.
const PRODUCT_STYLE: Record<Instrument, { color: string; dash?: string }> = { CL: { color: '#2a9fc9' }, BZ: { color: '#b87c14', dash: '6 3' } }
const CURVE_DATE: Record<LineKey, string> = { latest: 'Latest', week: '1W ago', month: '1M ago' }

function DeliveryTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: DeliveryRow }> }) {
  const row = active ? payload?.[0]?.payload : null
  if (!row) return null
  const cl = row.points.CL, bz = row.points.BZ
  const sameSession = cl?.price != null && bz?.price != null && cl.session === bz.session
  return (
    <div className="max-w-[340px] space-y-1.5 rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">{row.label} delivery</p>
      {(['CL', 'BZ'] as const).map(i => {
        const p = row.points[i]
        return <div key={i}>
          <p
            style={{ color: PRODUCT_STYLE[i].color }}
            className="font-semibold"
          >{INSTRUMENT_NAME[i]} ({i}): <span className="font-mono">
              {p ? usd(p.price) : 'not listed on this curve'}
            </span></p>
          {p ? pointDetail(p).map(line => <p key={line} className="text-[10px] text-muted">{line}</p>) : null}
        </div>
      })}
      {sameSession ? <p className="border-t border-edge pt-1">BZ − CL, same delivery month and session: <span className="font-mono text-foreground">
        {usd(
          bz!.price! - cl!.price!,
          true
        )}
      </span></p> : null}
    </div>
  )
}

export function ForwardCurveComparison() {
  const result = useApi(signal => api.forwardCurve(signal), [])
  const [key, setKey] = useState<LineKey>('latest')
  const data = result.data
  const cl = data?.products.CL ?? null, bz = data?.products.BZ ?? null
  const rows = data ? deliveryMonthRows(cl, bz, key) : []
  const curves = (['CL', 'BZ'] as const).map(i => [i, curveOf(i === 'CL' ? cl : bz, key), i === 'CL' ? cl : bz] as const)
  const ticks = rows.filter((_, n) => n % 3 === 0).map(r => r.month)
  const sessions = curves.map(([, c]) => (c?.available ? c.session : null))
  return (
    <section aria-labelledby="wti-brent-curves" className="min-w-0 rounded-xl border border-edge bg-panel">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-edge px-4 py-2.5">
        <h2 id="wti-brent-curves" className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">WTI vs Brent forward curves</h2>
        <ChipToggle label="Curve date" value={key} onChange={setKey} options={CURVE_KEYS.map(k => ({ key: k, text: CURVE_DATE[k] }))} />
        <span className="ml-auto text-[11px] text-muted">NYMEX CL + BZ · by delivery month · USD/bbl</span>
        <DataFreshness sources={['ibkr_futures_history']} className="basis-full" dataThrough={cl?.latest_session} />
      </div>
      {result.error ? <div className="p-4">
        <ErrorState message={/not found/i.test(result.error) ? 'Forward curve not published yet: it appears after the next pricing build.' : result.error} />
      </div>
        : !data ? <LoadingState label="Loading futures curves…" /> : (
        <div className="space-y-2 px-4 py-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-subtle" data-testid="wti-brent-legend">
            {curves.map(([i, c, p]) => <span key={i} className={c?.available ? '' : 'text-muted line-through'} title={c?.reason ?? p?.reason ?? undefined}>
              <Swatch color={PRODUCT_STYLE[i].color} dash={PRODUCT_STYLE[i].dash} />{INSTRUMENT_NAME[i]} · NYMEX {i}
              {c?.available ? <span className="text-muted"> · {formatDate(c.session!)} · {c.points.filter(x => x.price != null).length} of {c.points.length} listed months priced, {deliveryMonthText(c.points.find(x => x.price != null)?.delivery_month)}–{deliveryMonthText(c.points.filter(x => x.price != null).at(-1)?.delivery_month)}</span> : <span className="text-muted"> · unavailable</span>}
              <KindChip kind={c?.kind} />
            </span>)}
          </div>
          {rows.length ? <figure className="min-w-0">
            <figcaption className="sr-only">WTI and Brent futures prices by delivery month, USD per barrel</figcaption>
            <div
                className="h-72"
                role="img"
                aria-label={`WTI and Brent forward curves by delivery month: ${curves.map(([i, c]) => `${i} ${c?.available ? c.session : 'unavailable'}`).join(', ')}`}
              >
              <RowsChart
                rows={rows}
                height="100%"
                legend={false}
                x={{
                  kind: 'category',
                  value: 'month',
                  ticks,
                  tick: month => deliveryMonthText(month).replace(/ 20(\d\d)$/, ' ’$1'),
                }}
                formatAxis={{ left: value => `$${value.toFixed(0)}` }}
                series={curves.flatMap(([i, curve]) =>
                  curve?.available
                    ? [
                        {
                          id: i,
                          value: i,
                          label: INSTRUMENT_NAME[i],
                          color: PRODUCT_STYLE[i].color,
                          width: 2,
                          dash: parseChartDash(PRODUCT_STYLE[i].dash),
                          interpolation: 'monotone' as const,
                          dots: rows.length <= 14 ? { radius: 2.5 } : undefined,
                        },
                      ]
                    : []
                )}
                tooltip={(row, _, entries) => <DeliveryTooltip active payload={rowTooltipEntries(row, entries)} />}
              />
            </div>
          </figure> : <p className="text-[11px] text-amber">No CL or BZ curve published for this date.</p>}
          {curves.filter(([, c]) => c && !c.available).map(([i, c]) => <p key={i} className="text-[11px] text-amber">{INSTRUMENT_NAME[i]}: {c!.reason}</p>)}
          <p className="text-[10px] leading-4 text-muted">
            Each line is one CME session&apos;s own contract closes (IBKR daily bars, the Market Pulse futures curve).
            Contracts are aligned by delivery month, not by rank: CL and BZ
            expire on different days, so CL1 and BZ1 usually deliver in different months. Only the months a curve
            lists are drawn; BZ is collected less deep than CL, so its line ends
            earlier. Brent here is NYMEX BZ (last day financial); ICE Brent is not collected and is not mixed in.
            {sessions[0] && sessions[1] && sessions[0] !== sessions[1] ? ` The curves are from different sessions (CL ${sessions[0]}, BZ ${sessions[1]}), so no Brent − WTI difference is shown.` : ''}
          </p>
        </div>
      )}
    </section>
  )
}
