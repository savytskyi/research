import { StatsStrip, type StatItem } from '../StatsStrip'
import { ErrorState, LoadingState } from '../LoadingState'
import { isUnavailable, useOptions } from '../../hooks/useOptions'
import { COMPARE_LABELS, fmtCount, fmtIv, fmtIvChange, fmtPct, fmtPrice, fmtQuote, fmtRatio, fmtStrike, fmtUsd } from '../../lib/optionsFlow'
import type { OptionsMoverRow, OptionsMoversResponse, OptionsSummary } from '../../../shared/types/optionsAnalytics'
import { useOptionsFlow, useOverview } from './OptionsFlowContext'
import { MissingSnapshot, Panel, SignedGexNote } from './OptionsShared'

type CardSpec = { key: keyof OptionsSummary; label: string; format: (v: number | null) => string; change: (v: number | null) => string }
const CARDS: CardSpec[] = [
  { key: 'future_price', label: 'Futures price', format: fmtPrice, change: v => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}` },
  { key: 'atm_iv', label: 'ATM IV', format: v => fmtIv(v), change: fmtIvChange },
  { key: 'call_oi', label: 'Total call OI', format: v => fmtCount(v), change: v => fmtCount(v, true) },
  { key: 'put_oi', label: 'Total put OI', format: v => fmtCount(v), change: v => fmtCount(v, true) },
  { key: 'put_call_oi_ratio', label: 'Put/call OI', format: v => fmtRatio(v), change: v => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}` },
  { key: 'call_volume', label: 'Call volume', format: v => fmtCount(v), change: v => fmtCount(v, true) },
  { key: 'put_volume', label: 'Put volume', format: v => fmtCount(v), change: v => fmtCount(v, true) },
  { key: 'put_call_volume_ratio', label: 'Put/call volume', format: v => fmtRatio(v), change: v => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}` },
  { key: 'gross_gamma_exposure', label: 'Gross gamma (per 1%)', format: v => fmtUsd(v), change: v => fmtUsd(v, true) },
  { key: 'signed_gex_proxy', label: 'Signed GEX Proxy', format: v => fmtUsd(v), change: v => fmtUsd(v, true) }
]

type Column = { label: string; value: (row: OptionsMoverRow) => string; title?: string }
const TABLES: Array<{ id: string; side: 'combined' | 'calls' | 'puts'; metric: string; title: string; columns: Column[] }> = [
  { id: 'oi_increase', side: 'combined', metric: 'oi_increase', title: 'Largest OI increases', columns: [
    {
        label: 'ΔOI',
        value: r => fmtCount(
          r.oi_change,
          true
        )
      },
      {
        label: 'ΔOI %',
        value: r => fmtPct(
          r.oi_change_pct,
          1
        )
      },
      {
        label: 'OI',
        value: r => fmtCount(r.open_interest)
      }
    ] },
  { id: 'oi_decrease', side: 'combined', metric: 'oi_decrease', title: 'Largest OI decreases', columns: [
    {
        label: 'ΔOI',
        value: r => fmtCount(
          r.oi_change,
          true
        )
      },
      {
        label: 'ΔOI %',
        value: r => fmtPct(
          r.oi_change_pct,
          1
        )
      },
      {
        label: 'OI',
        value: r => fmtCount(r.open_interest)
      }
    ] },
  { id: 'call_volume', side: 'calls', metric: 'volume', title: 'Largest call volume', columns: [
    { label: 'Volume', value: r => fmtCount(r.volume) }, { label: 'OI', value: r => fmtCount(r.open_interest) }, { label: 'IV', value: r => fmtIv(r.iv) }] },
  { id: 'put_volume', side: 'puts', metric: 'volume', title: 'Largest put volume', columns: [
    { label: 'Volume', value: r => fmtCount(r.volume) }, { label: 'OI', value: r => fmtCount(r.open_interest) }, { label: 'IV', value: r => fmtIv(r.iv) }] },
  { id: 'volume_spike', side: 'combined', metric: 'volume_spike', title: 'Largest volume spikes', columns: [
    { label: 'Spike', value: r => r.volume_spike == null ? '—' : `${r.volume_spike.toFixed(2)}×`, title: 'Current volume / trailing average' },
    { label: 'Volume', value: r => fmtCount(r.volume) }, { label: 'Avg', value: r => fmtCount(r.volume_avg) }] },
  { id: 'gross_gamma', side: 'combined', metric: 'gross_gamma', title: 'Largest gamma concentrations', columns: [
    { label: 'Gross γ', value: r => fmtUsd(r.gross_gamma_exposure), title: 'USD per 1% move' },
    { label: 'Signed GEX Proxy', value: r => fmtUsd(r.signed_gex_proxy) }, { label: 'OI', value: r => fmtCount(r.open_interest) }] }
]
const COMBINED_METRICS = TABLES.filter(t => t.side === 'combined').map(t => t.metric).join(',')

function MoverTable({ spec, data, futurePrice }: { spec: (typeof TABLES)[number]; data: OptionsMoversResponse | null; futurePrice: number | null }) {
  const { openStrike } = useOptionsFlow()
  const ranking = data?.rankings[spec.metric]
  const against = COMPARE_LABELS[data?.against ?? 'previous']
  let body: React.ReactNode
  if (!data || !ranking) body = <p className="py-6 text-center text-xs text-muted">Loading…</p>
  else if (ranking.status === 'no_comparison') body = <MissingSnapshot compact label={against} resolution={data.snapshots.comparison} />
  else if (ranking.status === 'insufficient_history') body = <p className="text-xs text-amber">Volume spikes need a trailing volume history (5+ prior trading days); collection has not reached that yet.</p>
  else if (!ranking.rows.length) body = <p className="text-xs text-muted">No strike qualifies in this snapshot.</p>
  else body = <table className="w-full text-left text-xs">
    <thead className="text-muted"><tr>
      <th className="py-1 pr-2 font-medium">Strike</th>
      {spec.columns.map(column => <th key={column.label} title={column.title} className="py-1 pl-2 text-right font-medium">{column.label}</th>)}
    </tr></thead>
    <tbody>{ranking.rows.map(row => {
      const right = row.right ?? (futurePrice != null && row.strike < futurePrice ? 'P' : 'C')
      return <tr
        key={`${row.strike}${row.right ?? ''}`}
        onClick={() => openStrike(
          row.strike,
          right
        )}
        className="cursor-pointer border-t border-edge/70 hover:bg-hover"
      >
        <td className="py-1.5 pr-2 font-mono">{fmtStrike(row.strike)}{row.right ? <span className="ml-1 text-muted">{row.right}</span> : null}</td>
        {spec.columns.map(column => <td key={column.label} className="py-1.5 pl-2 text-right font-mono">{column.value(row)}</td>)}
      </tr>
    })}</tbody>
  </table>
  return <Panel
    title={spec.title}
    subtitle={spec.metric.startsWith('oi_') ? `vs ${against}` : spec.side === 'combined' ? 'Calls + puts per strike' : undefined}
  >
    {body}
  </Panel>
}

export function OptionsOverview() {
  const { base, comparePreset, filters, symbol } = useOptionsFlow()
  const overview = useOverview()
  const commodity = symbol !== 'CL'
  const against = comparePreset ?? 'previous'
  const movers = (side: string, metrics: string) => base ? { ...base, side, against, metrics, limit: 6 } : null
  const combined = useOptions('movers', movers('combined', commodity ? COMBINED_METRICS.replace(',gross_gamma', '') : COMBINED_METRICS))
  const calls = useOptions('movers', movers('calls', 'volume'))
  const puts = useOptions('movers', movers('puts', 'volume'))

  if (overview.loading && !overview.data) return <LoadingState label="Loading options overview…" />
  if (overview.error) return <ErrorState message={overview.error} />
  const data = overview.data
  if (!data || isUnavailable(data)) return null
  if (data.status !== 'ok' || !data.summary) return <MissingSnapshot label="Current" resolution={data.snapshots.current} />
  const summary = data.summary
  const compareName = COMPARE_LABELS[filters.compare]
  const comparisonOk = data.snapshots.comparison.status === 'ok'
  const items: StatItem[] = CARDS.filter(card => !commodity || !['gross_gamma_exposure', 'signed_gex_proxy'].includes(card.key)).map(card => {
    const change = data.changes?.[card.key] ?? null
    return {
      label: card.label,
      value: commodity && card.key === 'future_price' ? fmtQuote(summary[card.key]) : card.format(summary[card.key]),
      detail: comparisonOk ? `vs ${compareName}: ${card.change(change)}` : `vs ${compareName}: no snapshot`,
      tone: comparisonOk && change != null && card.key !== 'put_call_oi_ratio' && card.key !== 'put_call_volume_ratio' ? change > 0 ? 'positive' : change < 0 ? 'negative' : 'neutral' : 'neutral'
    }
  })
  const coverage = data.coverage
  const pick = (response: typeof combined.data) => response && !isUnavailable(response) ? response : null
  const tableData = { combined: pick(combined.data), calls: pick(calls.data), puts: pick(puts.data) }
  const moverError = combined.error || calls.error || puts.error

  return <div className="space-y-4">
    <StatsStrip items={items} />
    {coverage ? <p className="text-[11px] text-muted">
      Totals sum the contracts that have a value: call OI {coverage.call_oi}, put OI {coverage.put_oi}, call volume {coverage.call_volume}, put volume {coverage.put_volume}{commodity ? '' : `, gamma ${coverage.gamma}`} of {coverage.contracts} contracts.
      {data.comparison_coverage && ` Matched changes use ${data.comparison_coverage.oi} OI and ${data.comparison_coverage.volume} time-matched volume observations.`}
      {data.comparison_coverage?.gross_gamma_exposure && <>
        {' '}Gross gamma uses {data.comparison_coverage.gross_gamma_exposure.compared} matched contracts
        {Object.entries(data.comparison_coverage.gross_gamma_exposure.excluded).map(([reason, count]) => ` · ${count} ${reason.replaceAll('_', ' ')}`)}.
      </>}
      {filters.compare === 'custom' ? ' Rankings below compare against Previous: the ranking endpoint takes Previous / 1W / 1M only.' : ''}
    </p> : null}
    {moverError ? <ErrorState message={moverError} /> : null}
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      {TABLES.filter(spec => !commodity || spec.metric !== 'gross_gamma').map(spec => <MoverTable
        key={spec.id}
        spec={spec}
        data={tableData[spec.side]}
        futurePrice={summary.future_price}
      />)}
    </div>
    {commodity ? null : <SignedGexNote definition={data.definitions.signed_gex_proxy} />}
  </div>
}
