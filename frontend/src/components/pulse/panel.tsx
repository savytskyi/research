import { Panel } from '../ResearchPanel'
import { AXIS as axisTick } from '../../lib/researchChartStyle'
import type { StructureRow } from '../../lib/wtiStructure'
import type { GlobalBalanceMonth } from '../../../shared/types/marketPulse'
export { Chip } from '../Chip'
export { Panel } from '../ResearchPanel'

export function PulsePending({ title, id, error }: { title: string; id: string; error: string | null }) {
  return (
    <Panel id={id} title={title}>
      <p role={error ? 'alert' : 'status'} className={`px-4 py-6 text-sm ${error ? 'text-red-200' : 'text-muted'}`}>
        {error ? `Market Pulse could not be loaded: ${error}` : 'Loading with the Market Pulse readings…'}
      </p>
    </Panel>
  )
}

export const AXIS = { tick: axisTick, tickLine: false } as const
export const statusLabel = (status: GlobalBalanceMonth['status']) => status === 'historical' ? 'Reported history' : 'Estimate / forecast'
export const usd = (value: number | null, digits = 2) => value == null ? '—' : `$${value.toFixed(digits)}`
export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const SURPLUS = '#4cc9f0', DEFICIT = '#f5b942'
export const EIA_LINE = '#3987e5', LISTED_LINE = '#d95926', ROLL_LINE = '#9085e9', GAP_FILL = '#8b98a8'

export function BarLegs({ row }: { row: StructureRow }) {
  if (row.listedSource !== 'bars' || !row.legs) return null
  const leg = (i: 0 | 1, value: number | null | undefined) =>
    <p className="text-muted">CL{i + 1} <span className="font-mono">
      {row.legs![i] ?? '—'}
    </span>: {value == null ? 'no bar' : usd(value)}{row.expirations?.[i] ? ` · last trade ${row.expirations[i]}` : ''}</p>
  return <>{leg(0, row.cl1)}{leg(1, row.cl2)}</>
}

export function LegendSwatch({ color, dashed, label }: { color: string; dashed?: boolean; label: string }) {
  return <span><i className="mr-1 inline-block h-0 w-4 align-middle" style={{ borderTop: `2px ${dashed ? 'dashed' : 'solid'} ${color}` }} />{label}</span>
}

/**
 * WTI price above, CL1 − CL2 below, one date axis. Hover and drag-to-zoom are shared by both charts. The archival EIA rank
 * spread and the listed-contract spread are separate series; sessions without a valid spread stay gaps.
 */
