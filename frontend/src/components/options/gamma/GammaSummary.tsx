import { fmtPct, fmtPrice, fmtShare, fmtStrike, fmtUsd } from '../../../lib/optionsFlow'
import { DEFAULT_SCENARIO, findComparison, fmtDeltaOi, fmtGex, GAMMA_COMPARE_LABELS, scenarioLabel } from '../../../lib/optionsGamma'
import type { GammaChange, GammaWall } from '../../../../shared/types/optionsGamma'
import { useGamma } from './GammaContext'
import { SignedHint, useGammaQuery } from './GammaShared'

type Card = { id: string; label: React.ReactNode; value: string; detail?: React.ReactNode; tone?: 'positive' | 'negative' }

function Cards({ items }: { items: Card[] }) {
  return <dl className="grid overflow-hidden rounded-xl border border-edge bg-panel shadow-panel sm:grid-cols-2 lg:grid-cols-5">
    {items.map(item => <div key={item.id} className="border-b border-r border-edge px-4 py-3">
      <dt className="flex items-center text-[10px] font-semibold uppercase tracking-[0.14em] text-muted">{item.label}</dt>
      <dd className={`mt-1 font-mono text-sm font-semibold ${item.tone === 'positive' ? 'text-positive' : item.tone === 'negative' ? 'text-negative' : 'text-foreground'}`}>
        {item.value}
      </dd>
      {item.detail ? <dd className="mt-0.5 truncate text-[10px] text-muted">{item.detail}</dd> : null}
    </div>)}
  </dl>
}

const toneOf = (value: number | null | undefined) => value == null || value === 0 ? undefined : value > 0 ? 'positive' as const : 'negative' as const

/** "+$12M (+20.0%) vs Previous" from a server-side change. */
function changeText(change: GammaChange | undefined, label: string) {
  if (!change || change.change == null) return null
  return `${fmtUsd(change.change, true)}${change.pct != null ? ` (${fmtPct(change.pct, 1)})` : ''} vs ${label}`
}

function wallDetail(wall: GammaWall | null | undefined, move: GammaChange | undefined, label: string, contract: string) {
  if (!wall) return 'No gamma on this side'
  const moved = move?.change != null ? (move.change === 0 ? ` · unchanged vs ${label}` : ` · ${move.change > 0 ? '+' : ''}${fmtStrike(move.change)} vs ${label}`) : ''
  return `${fmtShare(wall.share)} of side · ${fmtPct(wall.distance_pct, 1)} vs F${moved}${contract}`
}

/** Headline figures. Totals follow the view (aggregate / contract / expiry); walls and the flip proxy are strike-level,
 * so the aggregate view reads them from the focus contract and says so. */
export function GammaSummary() {
  const g = useGamma()
  const strikes = useGammaQuery('gamma-strikes', g.expiry && g.focusParams ? g.focusParams : null)
  const compare = useGammaQuery('gamma-compare', g.focusParams ? { ...g.focusParams, compare: g.compareList } : null)
  const walls = useGammaQuery('gamma-walls', g.focusParams ? { ...g.focusParams, compare: g.compareList } : null)
  const profile = useGammaQuery('gamma-profile', g.focusParams ? { ...g.focusParams, scenario: g.scenario } : null)

  const aggregate = g.view.kind === 'aggregate'
  const totals = g.expiry ? strikes.data?.totals ?? null : aggregate ? g.contracts?.total ?? null : g.focusRow
  const scope = aggregate ? 'All CL futures' : g.expiry ? 'Selected expiry' : g.code(g.focus)
  const at = aggregate && g.focus ? ` · ${g.code(g.focus)}` : ''
  const compareName = g.compareKey ? GAMMA_COMPARE_LABELS[g.compareKey] ?? g.compareKey : 'comparison'
  // Contract-level changes only: the API compares one actual contract, never the curve total.
  const comparison = aggregate ? null : findComparison(compare.data?.series, g.compareKey)
  const changes = comparison?.summary_changes
  const coverage = changes?.gross_gamma_exposure.coverage
  const wallMoves = findComparison(walls.data?.comparisons, g.compareKey)?.moves ?? undefined
  const current = walls.data?.current
  const p = profile.data?.status === 'ok' ? profile.data : null
  const flip = p?.nearest_zero_crossing ?? null
  const crossings = p?.zero_crossings.length ?? 0
  const scenario = scenarioLabel(g.scenario)

  const signedDetail = g.scenario !== DEFAULT_SCENARIO && p?.at_current
    ? <>{scenario}: {fmtGex(p.at_current.signed_gex, true)} (model{at || ` · ${g.code(g.focus)}`})</>
    : changeText(changes?.signed_gex_proxy, compareName) ?? 'Calls + / Puts − convention'

  const items: Card[] = [
    { id: 'gross', label: 'Gross Gamma', value: fmtGex(totals?.gross_gamma_exposure), detail: changeText(changes?.gross_gamma_exposure, compareName) ?? scope },
    {
      id: 'signed',
      label: <>Signed GEX Proxy<SignedHint /></>,
      value: fmtGex(
        totals?.signed_gex_proxy,
        true
      ),
      tone: toneOf(totals?.signed_gex_proxy),
      detail: signedDetail
    },
    {
      id: 'call',
      label: 'Call Gamma',
      value: fmtGex(totals?.call_gross_gamma_exposure),
      detail: changeText(
        changes?.call_gross_gamma_exposure,
        compareName
      ) ?? 'Gross, calls'
    },
    {
      id: 'put',
      label: 'Put Gamma',
      value: fmtGex(totals?.put_gross_gamma_exposure),
      detail: changeText(
        changes?.put_gross_gamma_exposure,
        compareName
      ) ?? 'Gross, puts'
    },
    {
      id: 'delta',
      label: 'Delta Exposure',
      value: fmtUsd(
        totals?.delta_notional ?? null,
        true
      ),
      detail: `${fmtDeltaOi(
        totals?.delta_oi ?? null,
        true
      )} (Δ × OI)`
    },
    {
      id: 'flip',
      label: <>Gamma Flip Proxy<SignedHint /></>,
      value: flip ? fmtPrice(flip.price) : '—',
      detail: profile.loading && !p ? 'Loading profile…' : p ? `${crossings ? `${crossings} crossing${crossings === 1 ? '' : 's'}` : `No zero crossing within the grid`} · ${scenario}${at}` : profile.data?.reason ?? 'Static-IV profile'
    },
    {
      id: 'distance', label: 'Distance to Gamma Flip', value: flip ? `${flip.distance > 0 ? '+' : ''}${fmtPrice(flip.distance)}` : '—',
      detail: flip ? `${fmtPct(flip.distance_pct, 2)} · flip ${flip.distance < 0 ? 'below' : 'above'} F ${fmtPrice(p?.future_price)}` : 'No flip proxy'
    },
    {
      id: 'callwall',
      label: 'Call Gamma Wall',
      value: current?.call_wall ? fmtStrike(current.call_wall.strike) : '—',
      detail: wallDetail(
        current?.call_wall,
        wallMoves?.call_wall,
        compareName,
        at
      )
    },
    {
      id: 'putwall',
      label: 'Put Gamma Wall',
      value: current?.put_wall ? fmtStrike(current.put_wall.strike) : '—',
      detail: wallDetail(
        current?.put_wall,
        wallMoves?.put_wall,
        compareName,
        at
      )
    },
    {
      id: 'dominant',
      label: 'Dominant Gamma Strike',
      value: current?.largest_gross_gamma_strike != null ? fmtStrike(current.largest_gross_gamma_strike) : '—',
      detail: current?.gross_wall ? `${fmtShare(current.gross_wall.share_of_total_gross)} of gross · ${fmtPct(
        current.gross_wall.distance_pct,
        1
      )} vs F${at}` : 'Largest calls + puts gross'
    }
  ]
  return <>
    <Cards items={items} />
    {coverage ? <p className="text-xs text-muted">
      {coverage.compared} contracts compared for gross gamma vs {compareName}
      {Object.entries(coverage.excluded).map(([reason, count]) => ` · ${count} ${reason.replaceAll('_', ' ')}`)}
    </p> : comparison?.reason ? <p className="text-xs text-muted">{comparison.reason}</p> : null}
  </>
}
