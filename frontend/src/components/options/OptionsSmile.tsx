import { useMemo, useState } from 'react'
import { ScatterRowsChart } from '@savytskyi/charts/views/ScatterRowsChart'
import { parseChartDash } from '@savytskyi/charts/views/RowsChart'
import { SegmentedControl } from '../Controls'
import { ErrorState, LoadingState, NoData } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import {
  fmtCount, fmtIv, fmtPct, fmtPrice, fmtStrike, NO_SNAPSHOT, resolutionSummary, SERIES_STYLE, smileLines, snapshotLabel, strikeBounds, utcMinute,
  type SmileAxis, type SmileLine, type SmilePlotPoint, type SmileView
} from '../../lib/optionsFlow'
import type { OptionsIvDetail, OptionsSmileResponse } from '../../../shared/types/optionsAnalytics'
import { useOptionsFlow } from './OptionsFlowContext'
import { Panel, UpdatingTag } from './OptionsShared'

const VIEWS: Array<{ value: SmileView; label: string }> = [
  { value: 'otm', label: 'OTM Smile' }, { value: 'calls', label: 'Calls' }, { value: 'puts', label: 'Puts' }, { value: 'both', label: 'Both' }
]
const AXES: Array<{ value: SmileAxis; label: string }> = [{ value: 'moneyness', label: 'Moneyness' }, { value: 'strike', label: 'Strike' }]
const styleOf = (key: string) => SERIES_STYLE[key] ?? SERIES_STYLE.custom

function DetailRows({ detail, right }: { detail: Partial<OptionsIvDetail> & { iv?: number | null }; right: string }) {
  const rows: Array<[string, string]> = [
    ['Bid IV', fmtIv(detail.bid_iv, 2)], ['Ask IV', fmtIv(detail.ask_iv, 2)], ['Model IV', fmtIv(detail.model_iv, 2)],
    ['OI', fmtCount(detail.open_interest)], ['Volume', fmtCount(detail.volume)]
  ]
  return <div className="mt-1.5 border-t border-edge pt-1.5">
    <p className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted">
      {right === 'C' ? 'Call' : 'Put'}
      {detail.iv != null ? ` · IV ${fmtIv(
        detail.iv,
        2
      )}` : ''}
    </p>
    {rows.map(([label, value]) => <div
      key={label}
      className="flex justify-between gap-6"
    >
      <span className="text-muted">
        {label}
      </span>
      <span className="font-mono">
        {value}
      </span>
    </div>)}
  </div>
}

function SmileTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: SmilePlotPoint }> }) {
  const point = active && payload?.[0]?.payload
  if (!point) return null
  const side = point.right === 'blend' ? 'Call/put blend (ATM band)' : point.right === 'C' ? 'Call' : 'Put'
  return <div className="min-w-56 rounded-lg border border-edge bg-ink/95 p-3 text-xs text-foreground shadow-2xl backdrop-blur">
    <p className="mb-1.5 flex items-center gap-1.5 font-medium">
      <span
        className="h-2 w-2 rounded-full"
        style={{ background: styleOf(point.seriesKey).color }}
      />
      {point.seriesLabel}
      <span className="text-muted">· {point.tradingDate ?? '—'} {point.capturedAt ? utcMinute(point.capturedAt).slice(11) : ''}</span>
    </p>
    {([
      ['Strike', fmtStrike(point.strike)], ['Moneyness', fmtPct(point.moneyness_pct)], ['Future price', fmtPrice(point.futurePrice)],
      ['Call/put', side], ['IV', fmtIv(point.iv, 2)]
    ] as Array<[string, string]>).map(([label, value]) => <div
      key={label}
      className="flex justify-between gap-6"
    >
      <span className="text-muted">
        {label}
      </span>
      <span className="font-mono">
        {value}
      </span>
    </div>)}
    {point.contracts ? point.contracts.map(contract => <DetailRows key={contract.right} detail={contract} right={contract.right} />)
      : point.right !== 'blend' ? <DetailRows detail={point} right={point.right} /> : null}
    {!point.quoted ? <p className="mt-1.5 text-[10px] text-amber">No two-sided quote at this strike</p> : null}
  </div>
}

function SmileChart({ lines, axis, atm, view, onSelect }: {
  lines: SmileLine[];
  axis: SmileAxis;
  atm: number | null;
  view: SmileView;
  onSelect: (point: SmilePlotPoint) => void
}) {
  if (!lines.some(line => line.points.length)) return <NoData label="No IV points for the selected series and view." />
  return <div className="h-[460px] w-full" role="img" aria-label={`IV smile by ${axis}: ${lines.map(line => line.label).join(', ')}`}>
    <ScatterRowsChart
      title={`IV smile by ${axis}`}
      height={430}
      x={{
        value: 'px',
        label: axis === 'strike' ? 'Strike' : 'Moneyness (K/F − 1)',
        format: value => (axis === 'strike' ? fmtStrike(value) : `${value > 0 ? '+' : ''}${value.toFixed(0)}%`),
      }}
      y={{ value: 'py', label: 'Implied volatility', format: value => `${value.toFixed(0)}%` }}
      references={
        atm == null
          ? []
          : [{ axis: 'x', value: atm, label: axis === 'strike' ? `ATM · F ${fmtPrice(atm)}` : 'ATM', dash: [3, 3] }]
      }
      series={lines.map(line => {
        const { color, width, dash } = styleOf(line.seriesKey)
        const square = view === 'both' && line.right === 'puts'
        return {
          label: line.label,
          color,
          rows: line.points,
          path: { width, dash: parseChartDash(dash) },
          appearance: (point: SmilePlotPoint) => ({
            shape: square ? 'square' : 'circle',
            radius: square ? 2.6 : 2.8,
            fill: point.quoted ? color : 'rgb(var(--color-panel))',
            stroke: color,
            width: 1.2,
          }),
        }
      })}
      tooltip={point => <SmileTooltip active payload={[{ payload: point }]} />}
      onSelect={onSelect}
    />
  </div>
}

function SeriesToggles({ response, visible, toggle }: { response: OptionsSmileResponse; visible: ReadonlySet<string>; toggle: (key: string) => void }) {
  return <div className="flex flex-wrap gap-2">
    {response.series.map(series => {
      const style = styleOf(series.key)
      const missing = series.status !== 'ok'
      const on = visible.has(series.key)
      const summary = resolutionSummary(series)
      const duplicate = series.duplicate_of ? response.series.find(item => item.key === series.duplicate_of)?.label : null
      return <button
        key={series.key}
        type="button"
        aria-pressed={on}
        onClick={() => toggle(series.key)}
        title={summary.detail ?? undefined}
        className={`flex min-w-36 flex-col items-start rounded-lg border px-2.5 py-1.5 text-left text-xs transition ${on ? 'border-line bg-white/5' : 'border-edge opacity-60 hover:opacity-90'} ${missing ? 'border-dashed border-amber/50' : ''}`}
      >
        <span className="flex items-center gap-1.5 font-semibold text-foreground">
          <svg
            width="22"
            height="8"
            aria-hidden="true"
          >
            <line
              x1="0"
              y1="4"
              x2="22"
              y2="4"
              stroke={style.color}
              strokeWidth={style.width}
              strokeDasharray={style.dash}
            />
          </svg>
          {series.label}
          {series.atm_iv != null ? <span className="font-mono font-normal text-muted">ATM {fmtIv(series.atm_iv)}</span> : null}
        </span>
        <span className={`text-[10px] ${missing ? 'text-amber' : 'text-muted'}`}>
          {missing ? NO_SNAPSHOT : `${series.snapshot ? snapshotLabel(series.snapshot) : ''}${series.future_price != null ? ` · F ${fmtPrice(series.future_price)}` : ''}`}
        </span>
        {duplicate ? <span className="text-[10px] text-amber">Same snapshot as {duplicate}</span> : null}
        {!missing && summary.detail ? <span className="text-[10px] text-amber">{summary.detail}</span> : null}
      </button>
    })}
  </div>
}

/** Historical IV smile: current vs previous / 1W / 1M (and a custom date), each independently toggleable. */
export function OptionsSmile() {
  const { base, filters, openStrike } = useOptionsFlow()
  const [view, setView] = useState<SmileView>('otm')
  const [axis, setAxis] = useState<SmileAxis>('moneyness')
  const [hidden, setHidden] = useState<Set<string>>(() => new Set())
  const compare = ['prior', 'previous', '1w', '1m', ...(filters.compare === 'custom' && filters.customDate ? [filters.customDate] : [])].join(',')
  // x is always requested as strike: moneyness_pct is in every point, so the axis toggle is client-side.
  const otm = useOptions('smile', base && view === 'otm' ? { ...base, compare, mode: 'otm', x: 'strike' } : null)
  const both = useOptions('smile', base && view !== 'otm' ? { ...base, compare, mode: 'both', x: 'strike' } : null)
  const query = view === 'otm' ? otm : both
  const response = query.data && !isUnavailable(query.data) ? query.data : null
  const visible = useMemo(() => new Set((response?.series ?? []).map(s => s.key).filter(key => !hidden.has(key))), [response, hidden])
  const current = response?.series.find(series => series.key === 'current')
  // Same strike range as every other chart: strikes within ±window of the current F (all series, by strike).
  const bounds = strikeBounds(current?.future_price, filters.window)
  const minStrike = bounds?.min
  const maxStrike = bounds?.max
  const lines = useMemo(() => smileLines(response, view, axis, visible).map(line => minStrike != null && maxStrike != null
    ? { ...line, points: line.points.filter(point => point.strike >= minStrike && point.strike <= maxStrike) } : line),
  [response, view, axis, visible, minStrike, maxStrike])
  const atm = axis === 'moneyness' ? 0 : current?.future_price ?? null
  const toggle = (key: string) => setHidden(previous => {
    const next = new Set(previous)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    return next
  })

  return <Panel
    title="Historical IV Smile"
    subtitle="Implied volatility by strike for the selected expiry. OTM smile: puts below F, calls above, blended inside the ATM band. Hollow markers have no two-sided quote."
    actions={<>
      <UpdatingTag loading={query.loading && response != null} />
      <SegmentedControl label="Smile view" value={view} onChange={setView} options={VIEWS} />
      <SegmentedControl label="X axis" value={axis} onChange={setAxis} options={AXES} />
    </>}
  >
    {!base ? <NoData label="Select an option expiry with collected snapshots to see its smile." /> : query.error ? <ErrorState message={query.error} /> : !response ? (query.loading ? <LoadingState label="Loading IV smile…" /> : null) : <>
      <SeriesToggles response={response} visible={visible} toggle={toggle} />
      {response.series.some(series => series.status !== 'ok' && visible.has(series.key))
        ? <p className="text-[11px] text-amber">Selected periods without a snapshot are listed above and have no line. History starts on the first day the collector ran.</p> : null}
      <SmileChart
        lines={lines}
        axis={axis}
        atm={atm}
        view={view}
        onSelect={point => openStrike(
          point.strike,
          point.right === 'blend' ? (point.moneyness_pct < 0 ? 'P' : 'C') : point.right
        )}
      />
      <p className="text-[11px] text-muted">
        IV per point: IBKR model IV, else bid/ask IV midpoint. Lines differ by color, width and dash; {view === 'both' ? 'circles are calls, squares are puts.' : 'click a point for its strike history.'}
        {response.atm_band ? ` ATM band ±${(response.atm_band * 100).toFixed(1)}% around F.` : ''}
      </p>
    </>}
  </Panel>
}
