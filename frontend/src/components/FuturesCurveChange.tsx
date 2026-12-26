import { CompactSegmented } from './Controls'
import { useState } from 'react'
import { RowsChart } from '@savytskyi/charts/views/RowsChart'
import type { ChartSyncGroup } from '@savytskyi/charts/sync'
import { formatDate } from '../../shared/lib/format'
import {
  BASIS_LABEL, CHANGE_KEYS, CHANGE_SHORT, KIND_LABEL, KIND_TITLE, changeAxis, changeLiquidity, priceBasis, changeBars, changeTone, concentrationText, deliveryMonthText, coverageText, curveCoverage, curveOf, observationText, pct, segmentCoverageText, spreadChangeText, usd,
  type ChangeBar, type ChangeKey, type ForwardProduct, type SegmentCoverage
} from '../lib/forwardCurve'

// Futures Curve Change: same-contract change bars under the futures curve, for NYMEX CL. Each outright bar is
// Latest − Historical close of the same dated contract (pricing/forward_curve.py curve_change); the calendar-spread view
// shows how M+k − M+k+1 of the same two contracts moved. The maturity axis is the forward curve's (same domain, ticks,
// margins, y-axis width and syncId, one entry per tenor in the same order).

const UP = '#37d39a', DOWN = '#ff6b6b'
// Spread mode uses a different pair so a spread bar is never read as an outright move: blue = toward backwardation.
const SPREAD_UP = '#2a9fc9', SPREAD_DOWN = '#b87c14'
const GAP = '#8b98a8'
type Mode = 'outright' | 'spread'
const SEGMENT_LABEL: Record<string, string> = { front: 'Front', middle: 'Middle', back: 'Back' }

function ChangeTooltip({ active, payload, mode }: { active?: boolean; payload?: Array<{ payload: ChangeBar }>; mode: Mode }) {
  const b = active ? payload?.[0]?.payload : null
  if (!b) return null
  const r = b.row, s = b.spreadRow
  return (
    <div className="max-w-[360px] space-y-1 rounded border border-edge bg-panel px-2.5 py-2 text-[11px] text-subtle shadow-panel">
      <p className="font-semibold text-foreground">
        {b.label}
        {r ? <> · {r.contract_id} <span className="font-normal text-muted">({r.local_symbol})</span></> : null}
      </p>
      {r ? <p
        className="text-[10px] text-muted"
        data-testid="delivery-month"
      >{deliveryMonthText(r.delivery_month)} delivery · last trade {r.expiration_date}</p> : null}
      {!r ? <p className="text-muted">{b.reason}</p> : <>
        {r.baseline_tenor != null && r.baseline_tenor !== r.tenor ? <p className="text-[10px] text-muted">Same contract: M+{r.baseline_tenor} on {r.baseline_session}, M+{r.tenor} now</p> : null}
        <p>Current <b className="font-mono">
          {usd(r.latest)}
        </b> <span className="text-[10px] text-muted">
            {r.latest != null ? observationText(
              r.latest_session,
              r.latest_fetched_at,
              r.latest_capture
            ) : r.reason}
          </span></p>
        {r.latest != null && 'latest_volume' in r ? <p
          className="text-[10px] text-muted"
          data-testid="latest-basis"
        >
          {BASIS_LABEL[priceBasis(
            r.latest,
            r.latest_volume,
            r.latest_settlement
          )!]}
        </p> : null}
        <p>Comparison <b className="font-mono">
          {usd(r.baseline)}
        </b> <span className="text-[10px] text-muted">
            {r.baseline != null ? observationText(
              r.baseline_session,
              r.baseline_fetched_at,
              r.baseline_capture
            ) : `${r.baseline_session}: no bar`}
          </span></p>
        {r.baseline != null && 'baseline_volume' in r ? <p
          className="text-[10px] text-muted"
          data-testid="baseline-basis"
        >
          {BASIS_LABEL[priceBasis(
            r.baseline,
            r.baseline_volume,
            r.baseline_settlement
          )!]}
        </p> : null}
        {changeLiquidity(r).flagged ? <p className="text-[10px] text-amber">No trades on the {changeLiquidity(r).sides.join(' and ')} session (volume 0): the change uses IBKR&apos;s close, not a traded price.</p> : null}
        {r.change == null ? <p className="text-amber">No change: {r.reason}</p>
          : <p className={mode === 'outright' ? 'font-semibold' : ''}>Outright change <b className="font-mono">
            {usd(
              r.change,
              true
            )}
          </b> <span className="font-mono">({pct(r.pct_change)})</span></p>}
      </>}
      {s ? <div className={`border-t border-edge pt-1 ${mode === 'spread' ? '' : 'text-[10px] text-muted'}`}>
        <p className={mode === 'spread' ? 'font-semibold' : ''}>Calendar spread {s.near} − {s.far} ({s.label})</p>
        {s.change == null ? <p className="text-muted">{s.reason}</p>
          : <p><span className="font-mono">{usd(
            s.baseline,
            true
          )} → {usd(
            s.latest,
            true
          )}</span>, change <b className="font-mono">
              {usd(
                s.change,
                true
              )}
            </b> {s.change > 0 ? '(near gained on far)' : s.change < 0 ? '(near lost to far)' : ''}</p>}
      </div> : null}
    </div>
  )
}

/** Segment averages are outright same-contract changes, so the chip always counts outright maturities. */
function SegmentChip({ segment, mean, leader }: { segment: SegmentCoverage; mean: number | null; leader: boolean }) {
  const tone = mean == null ? 'text-muted' : mean >= 0 ? 'text-emerald-300' : 'text-rose-300'
  return (
    <div className={`min-w-0 rounded-lg border px-3 py-1.5 ${leader ? 'border-accent/50 bg-accent/5' : 'border-edge bg-ink/40'}`}>
      <p className="text-[10px] uppercase tracking-wider text-muted">{SEGMENT_LABEL[segment.key] ?? segment.label} · M+{segment.first}–M+{segment.last} · outright{leader ? ' · largest' : ''}</p>
      <p className={`font-mono text-sm font-semibold ${tone}`}>{mean == null ? '—' : `${usd(mean, true)} avg`}</p>
      <p className="text-[10px] text-muted" data-testid={`segment-${segment.key}`}>{segmentCoverageText(segment, 'outright')}</p>
    </div>
  )
}

/** Directly under the forward curve; ``tenors``/``domain``/``ticks`` come from the curve chart so the axes match. */
/** ``period``/``onPeriod`` make the change window controlled (the WTI + Brent view shares one window); otherwise it is
 * local state starting at 1W. A controlled window this product lacks shows that window's reason, never another one. */
export function FuturesCurveChange({ product, tenors, domain, ticks, uncollectedFrom, period, onPeriod, sync }: {
  sync?: ChartSyncGroup;
  product: ForwardProduct;
  tenors: number[];
  domain: [number, number];
  ticks: number[];
  uncollectedFrom: number | null;
  period?: ChangeKey;
  onPeriod?: (k: ChangeKey) => void
}) {
  const firstAvailable = CHANGE_KEYS.find(k => product.changes[k]) ?? 'week'
  const [localKey, setLocalKey] = useState<ChangeKey>(product.changes.week ? 'week' : firstAvailable)
  const key = period ?? localKey
  const setKey = onPeriod ?? setLocalKey
  const [mode, setMode] = useState<Mode>('outright')
  const change = product.changes[key]
  const baseline = curveOf(product, key)
  const latest = curveOf(product, 'latest')
  const bars = changeBars(product, key, tenors)
  const field = mode === 'outright' ? 'change' : 'spread'
  const yAxis = changeAxis(bars.map(b => b[field]))
  // A maturity on the latest curve with no comparison: a grey ring at zero, so "no data" never reads as "no change".
  // In spread mode the deepest maturity has no next month, so it has no spread at all (not a gap).
  const gaps = bars.filter(b => (mode === 'outright' ? b.row : b.spreadRow) && b[field] == null)
  // Muted, outlined bars: either compared close had no trades (volume 0); spread bars use both legs' rows.
  const flaggedAt = (i: number) => mode === 'outright' ? changeLiquidity(bars[i].row).flagged
    : bars[i][field] != null && (changeLiquidity(bars[i].row).flagged || changeLiquidity(bars[i + 1]?.row).flagged)
  const flagged = bars.map((_, i) => flaggedAt(i))
  const flaggedCount = flagged.filter(Boolean).length
  const roll = product.rolls?.[key]
  const coverage = curveCoverage(product, key, mode)
  // Segment averages are outright same-contract changes; their coverage counts are always the outright ones.
  const outrightCoverage = mode === 'outright' ? coverage : curveCoverage(product, key, 'outright')
  return (
    <section aria-labelledby="futures-curve-change" className="mt-2 border-t border-edge pt-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 id="futures-curve-change" className="text-[11px] font-bold uppercase tracking-[0.14em] text-foreground">Futures Curve Change</h3>
          <p className="text-[10px] text-muted">
            {mode === 'outright' ? 'Outright price change of each contract' : 'Calendar spread change M+k − M+k+1 (same two contracts)'} · USD/bbl ·{' '}
            <span title="Completed-session IBKR daily bar closes, which equal the exchange settlement wherever both are retained; the session still trading is never used">settlement-basis closes</span> ·{' '}
            {change ? <>{formatDate(change.latest_session)} vs {formatDate(change.session)}{baseline?.kind ? <span title={KIND_TITLE[baseline.kind]}> ({KIND_LABEL[baseline.kind]})</span> : null} · <span data-testid="curve-coverage">
              {coverageText(coverage)}
            </span></>
              : <span className="text-amber">{baseline?.reason ?? 'comparison unavailable'}</span>}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <CompactSegmented variant="outline" label="Price or spread change" value={mode} onChange={setMode} options={[
            { value: 'outright', label: 'Outright', title: 'Latest − previous close of each contract: level and slope together' },
            { value: 'spread', label: 'Calendar spreads', title: 'Change of each adjacent spread M+k − M+k+1: slope only, the common move cancels' }]} />
          <CompactSegmented variant="outline" label="Change window" value={key} onChange={setKey} options={CHANGE_KEYS.map(k => ({
            value: k, label: CHANGE_SHORT[k], disabled: !product.changes[k],
            title: product.changes[k] ? `${curveOf(product, k)?.label}: ${product.changes[k]!.session}` : curveOf(product, k)?.reason ?? 'unavailable' }))} />
        </div>
      </div>

      <div
        className="h-40"
        role="img"
        aria-label={`${mode === 'outright' ? 'Same-contract price change' : 'Calendar spread change'} by maturity, ${CHANGE_SHORT[key]}`}
      >
        <RowsChart
          axisLabels={{ x: `Contract month (M+0 = M1 = ${product.product}1 prompt)` }}
          rows={bars}
          height="100%"
          legend={false}
          sync={sync}
          x={{ kind: 'numeric', value: 'tenor', domain, ticks, tick: value => `M+${value}` }}
          fixedAxis={{ left: yAxis.domain }}
          yTicks={{ left: yAxis.ticks }}
          formatAxis={{
            left: value => {
              const step = Math.abs(yAxis.ticks[1] - yAxis.ticks[0])
              return `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(step < 0.1 ? 2 : step < 1 ? 1 : 0)}`
            },
          }}
          references={[{ value: 0, label: '', color: 'rgb(var(--color-muted))' }]}
          vertical={[5.5, 17.5].map(at => ({ at, label: '', color: 'rgb(var(--color-edge))', dash: [2, 3] }))}
          shading={
            uncollectedFrom == null
              ? []
              : [{ from: uncollectedFrom - 0.5, to: domain[1], fill: 'rgb(var(--color-muted))', opacity: 0.06 }]
          }
          points={gaps.map(b => ({ at: b.tenor, value: 0, label: '', radius: 2.5, fill: 'none', stroke: GAP, width: 1 }))}
          series={[
            {
              id: field,
              value: field,
              label: 'Change',
              kind: 'bar',
              maxBarWidth: 14,
              bars: (row, index) => {
                const down = changeTone(row[field]) === 'down'
                const fill = mode === 'outright' ? (down ? DOWN : UP) : down ? SPREAD_DOWN : SPREAD_UP
                return flagged[index] ? { fill, opacity: 0.3, stroke: fill, dash: [2, 1.5] } : { fill }
              },
            },
          ]}
          tooltip={row => <ChangeTooltip mode={mode} active payload={[{ payload: row }]} />}
        />
      </div>

      {change ? <div className="mt-1 space-y-1.5">
        <div className="grid gap-2 sm:grid-cols-3">
          {change.concentration.segments.map((s, i) => <SegmentChip
            key={s.key}
            segment={outrightCoverage.segments[i]}
            mean={s.mean}
            leader={change.concentration.leader === s.key}
          />)}
        </div>
        <p className="text-[11px] text-subtle"><b className="text-foreground">Where:</b> {concentrationText(change.concentration, product.max_tenor)}</p>
        <p className="text-[11px] text-subtle"><b className="text-foreground">Outright vs spreads:</b> {spreadChangeText(
          change,
          product.max_tenor
        )} Outright bars include the move shared by the whole curve; <i>Calendar spreads</i> bars remove it and show only the slope between neighbouring months.</p>
        {roll?.rolled ? <p className="text-[11px] text-amber/90">Front rolled since {change.session}: {roll.from_contract} → {roll.to_contract}. Each bar still compares one contract with itself; M+0 now was M+1 then.</p> : null}
        {change.expired.length ? <p className="text-[11px] text-amber/90">Expired since {change.session}, not on the latest curve: {change.expired.map(e => `${e.contract_id} (last trade ${e.expiration_date}, was M+${e.baseline_tenor} at ${usd(e.baseline)})`).join(', ')}. They have no latest price, so no bar.</p> : null}
        {mode === 'spread' ? <p className="text-[11px] text-muted">Spread mode counts adjacent pairs: a spread needs both neighbouring months priced, so {coverage.available} spreads are available from {coverage.priced} priced maturities (target {coverage.target} pairs, M+0/M+1..M+{coverage.target - 1}/M+{coverage.target}).</p> : null}
        {flaggedCount ? <p
          className="text-[11px] text-muted"
          data-testid="no-trade-bars"
        ><span
            className="mr-1 inline-block h-2.5 w-2 border border-dashed border-muted bg-muted/30 align-middle"
            aria-hidden
          />Muted, outlined bars ({flaggedCount}): {mode === 'outright' ? 'the current or comparison close' : 'a leg\'s current or comparison close'} had no trades (volume 0). The change is still computed from IBKR&apos;s closes; it is not a traded move.</p> : null}
        {gaps.length ? <p className="text-[11px] text-amber/90">No {mode === 'outright' ? 'comparison' : 'spread comparison'} at {gaps.length} maturit{gaps.length === 1 ? 'y' : 'ies'} (grey rings): {Array.from(new Set(gaps.map(b => (mode === 'outright' ? b.reason : b.spreadRow?.reason) ?? 'no bar'))).slice(
          0,
          3
        ).join('; ')}{gaps.length > 3 ? '; …' : ''}. Nothing is filled from other sessions or contracts.</p> : null}
        {latest?.session && change.latest_session !== latest.session ? <p className="text-[11px] text-amber">Latest change session {change.latest_session} differs from the latest curve {latest.session}.</p> : null}
      </div> : null}
    </section>
  )
}
